"""Warm build worker (contract 38): a build handed to the pre-imported spare is confined exactly like a cold one."""
import json
import os
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from test_sandbox import ATTEMPTS, BOX, HOME, MARK, PRINTER, ROOT, cleanup_marks, probe_source


@pytest.fixture
def sandbox(appmod):
    from server import sandbox
    if not sandbox.have_cgroup():
        pytest.skip("no systemd user scopes")
    yield sandbox
    sandbox.stop_warm()


def scopes(sandbox, prefix):
    r = subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", "--plain", prefix + "*"],
                       capture_output=True, text=True)
    return [ln.split()[0] for ln in r.stdout.splitlines() if ln.strip() and " dead " not in ln and "failed" not in ln]


def gone(sandbox, unit):
    for _ in range(30):
        if unit + ".scope" not in scopes(sandbox, sandbox.WARM_PREFIX):
            return True
        time.sleep(0.2)
    return False


def warm_build(appmod, sandbox, src, out, **kw):
    """Run src in the spare (made by a first build) and check that it really was the spare that ran it."""
    if sandbox._spare is None:
        assert appmod.run_build(BOX, out.parent / (out.name + "-first"), PRINTER, None)["ok"]
    spare = sandbox._spare
    assert spare is not None
    # the spare is made for the limits of the last build: make one for the limits of this test
    limits = (appmod.BUILD_MEM_MB, sandbox.CPU_PCT, sandbox.TASKS)
    if spare.limits != limits or appmod.BUILD_TIMEOUT > spare.timeout:
        sandbox._warm_spawn(sandbox.clean_env(out.parent), limits, appmod.BUILD_TIMEOUT)
        spare = sandbox._spare
    res = appmod.run_build(src, out, PRINTER, None, **kw)
    assert spare.proc.returncode is not None, "the build did not run in the spare"
    assert sandbox._spare is not spare
    assert gone(sandbox, spare.unit), "the warm scope survived its build"
    return res


def test_warm_probe_is_as_confined_as_cold(appmod, sandbox, tmp_path, monkeypatch):
    out = tmp_path / "v1"
    try:
        res = warm_build(appmod, sandbox, probe_source(), out)
    finally:
        leaked = [f for d in (ROOT / "work", HOME, ROOT / "data", ROOT / "server") for f in d.glob(MARK)]
        cleanup_marks()
    assert res["ok"], res
    assert not leaked
    line = [ln for ln in (out / "build.log").read_text().splitlines() if ln.startswith("PROBE=")][0]
    rows = {n: (st, msg) for n, st, msg in json.loads(line[6:])}
    assert [n for n in ATTEMPTS if rows[n][0] != "DENIED"] == []       # network, writes outside, subprocesses, ...
    env = json.loads(rows["env"][1])
    assert set(env) <= {"PATH", "HOME", "TMPDIR", "LANG", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE",
                        "PYTHONUNBUFFERED", "LC_CTYPE"}, env
    cwd, home, tmp = json.loads(rows["cwd_home_tmp"][1])
    assert cwd == home == str(out.resolve()) and tmp == str(out.resolve() / "tmp")
    assert json.loads(rows["open_fds"][1]) == []
    assert (out / "rw_ok.txt").exists() and not (out / "tmp").exists()


def test_every_thread_is_confined(appmod, sandbox, tmp_path):
    """BLAS threads are started after the sandbox. /proc is closed to builds, so read every thread's state from outside."""
    src = ("import time, numpy as np\na = np.ones((900, 900)); a @ a\nprint('@@stage busy', flush=True)\n"
           "time.sleep(2)\n" + BOX)
    seen = []

    def look(line):
        if line.startswith("@@stage busy"):
            pid = spare.proc.pid
            for t in Path(f"/proc/{pid}/task").iterdir():
                st = dict(ln.split(":", 1) for ln in (t / "status").read_text().splitlines() if ":" in ln)
                seen.append((st["Seccomp"].strip(), st["NoNewPrivs"].strip()))

    assert appmod.run_build(BOX, tmp_path / "first", PRINTER, None)["ok"]
    spare = sandbox._spare
    res = appmod.run_build(src, tmp_path / "v", PRINTER, None, on_line=look)
    assert res["ok"], res
    assert spare.proc.returncode is not None
    assert len(seen) > 1 or len(os.sched_getaffinity(0)) == 1, "BLAS was not widened again"
    assert set(seen) == {("2", "1")}, seen


def test_warm_memory_limit(appmod, sandbox, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "BUILD_MEM_MB", 600)
    src = textwrap.dedent('''
        blocks = []
        for i in range(100):
            blocks.append(bytearray(b"x" * (50 * 1024 * 1024)))
            print("ALLOC", (i + 1) * 50, flush=True)
        print("SURVIVED", flush=True)
        ''')
    res = warm_build(appmod, sandbox, src, tmp_path / "v")
    assert not res["ok"] and "SURVIVED" not in res["log"]
    assert max(int(ln.split()[1]) for ln in res["log"].splitlines() if ln.startswith("ALLOC")) <= 600


def test_warm_timeout(appmod, sandbox, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "BUILD_TIMEOUT", 3)
    t = time.time()
    res = warm_build(appmod, sandbox, "while True:\n    pass\n", tmp_path / "v")
    assert not res["ok"] and "timed out" in res["error"]
    assert time.time() - t < 25


def test_warm_output_matches_cold(appmod, sandbox, tmp_path, monkeypatch):
    src = ("from build123d import *\nprint('@@stage mine', flush=True)\n"
           "part = Box(30, 20, 5) - extrude(Text('A1', 8), 3)\n")
    boom = "from build123d import *\nraise ValueError('boom')\n"
    warm, cold = {}, {}
    for name, code in (("ok", src), ("boom", boom)):
        lines = []
        warm[name] = (warm_build(appmod, sandbox, code, tmp_path / name, on_line=lines.append), lines)
    monkeypatch.setattr(sandbox, "WARM", False)
    for name, code in (("ok", src), ("boom", boom)):
        lines = []
        cold[name] = (appmod.run_build(code, tmp_path / name, PRINTER, None, on_line=lines.append), lines)
    for name in warm:
        (w, wl), (c, cl) = warm[name], cold[name]
        assert {k: v for k, v in w.items() if k != "seconds"} == {k: v for k, v in c.items() if k != "seconds"}
        assert wl == cl
    assert warm["ok"][0]["ok"] and "boom" in warm["boom"][0]["error"]


def test_dead_spare_falls_back(appmod, sandbox, tmp_path):
    assert appmod.run_build(BOX, tmp_path / "a", PRINTER, None)["ok"]
    spare = sandbox._spare
    sandbox._kill_all(spare.proc, spare.unit)
    assert appmod.run_build(BOX, tmp_path / "b", PRINTER, None)["ok"]


def test_broken_spare_falls_back(appmod, sandbox, tmp_path):
    """A spare that exits without reporting the sandbox as on: the build runs the usual way, once."""
    assert appmod.run_build(BOX, tmp_path / "a", PRINTER, None)["ok"]
    spare = sandbox._spare
    real = spare.proc.stdin

    class Garbled:
        def write(self, b):
            real.write(b"not json\n")

        def close(self):
            real.close()

    spare.proc.stdin = Garbled()
    lines = []
    res = appmod.run_build("print('once', flush=True)\n" + BOX, tmp_path / "b", PRINTER, None, on_line=lines.append)
    assert res["ok"], res
    assert lines.count("once") == 1
    assert gone(sandbox, spare.unit)


def test_idle_limit_and_off_switch(appmod, sandbox, tmp_path, monkeypatch):
    sandbox.stop_warm()
    monkeypatch.setattr(sandbox, "WARM_IDLE", 3.0)
    assert appmod.run_build(BOX, tmp_path / "a", PRINTER, None)["ok"]
    spare = sandbox._spare
    assert spare is not None
    end = time.time() + 1.5
    while not scopes(sandbox, sandbox.WARM_PREFIX) and time.time() < end:
        time.sleep(0.1)
    assert scopes(sandbox, sandbox.WARM_PREFIX) == [spare.unit + ".scope"]
    time.sleep(4)
    assert sandbox._spare is None and gone(sandbox, spare.unit) and not spare.home.exists()
    monkeypatch.setattr(sandbox, "WARM", False)
    assert appmod.run_build(BOX, tmp_path / "b", PRINTER, None)["ok"]
    assert sandbox._spare is None and scopes(sandbox, sandbox.WARM_PREFIX) == []
