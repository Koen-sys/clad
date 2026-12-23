"""Contract 21, crash safety of the runner with a fake worker (no engine needed): whatever the worker does, the render
ends, its files are cleaned up and the next render in the queue runs."""
import json
import time
import uuid

import pytest

from server import heavy
from server.render import routes, runner, store
from test_render_api import make_project, pid_of, wait

# the job's sample count picks what the fake worker does
OK, SEGV_DONE, SEGV_HALF, TRUNCATED, SHAPE, NAN, HANG, WAIT, OOM, OOM_SAID, ERROR_EARLY, TINY_PNG = range(1, 13)
FAKE = '''
import json, os, resource, signal, sys, time
from pathlib import Path
import numpy as np

root = Path(sys.argv[1])
job = json.loads((root / "job.json").read_text())
mode, W, H = job["samples"], job["width"], job["height"]

def segfault():
    sys.stdout.flush()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.kill(os.getpid(), signal.SIGSEGV)

frame = np.full((H, W, 3), 0.2, "f4")
if mode == 3:                                   # dies while writing: only the temporary file is there
    (root / "frame_0000.npy.tmp").write_bytes(b"\\x93NUMPY half")
    segfault()
if mode == 9:
    hog = []
    while True:
        hog.append(bytearray(b"x") * (32 << 20))
if mode == 11:
    print("ERROR: rendering failed: RuntimeError: boom", flush=True)
    os._exit(1)
if mode == 7:
    time.sleep(600)
if mode == 5:
    frame = frame[:H // 2]
if mode == 6:
    frame[H // 2, W // 2, 1] = np.nan
np.save(root / "frame_0000.npy", frame)
if mode == 4:
    data = (root / "frame_0000.npy").read_bytes()
    (root / "frame_0000.npy").write_bytes(data[:len(data) // 2])
if mode == 2:
    segfault()
if mode == 8:
    print('P {"stage": "written"}', flush=True)
    time.sleep(600)
if mode == 10:
    print("ERROR: ran out of memory: render a smaller size", flush=True)
    os._exit(1)
os._exit(0)
'''
FAKE_TONE = '''
import json, os, sys
from pathlib import Path
root = Path(sys.argv[1])
if json.loads((root / "job.json").read_text())["samples"] == 12:
    (root / "render.png").write_bytes(b"PNG")
    os._exit(0)
from server.render.tone import main
os._exit(main())
'''


@pytest.fixture(scope="module")
def box(admin):
    return make_project(admin, "Render crash")


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    (tmp_path / "fake_render.py").write_text(FAKE)
    (tmp_path / "fake_tone.py").write_text(FAKE_TONE)
    monkeypatch.setattr(routes.RUNNER, "modules", {"worker": "fake_render", "tone": "fake_tone"})
    monkeypatch.setattr(routes.RUNNER, "ro_paths", (str(tmp_path),))
    monkeypatch.setattr(routes.RUNNER, "env", {"PYTHONPATH": f"{tmp_path}:{runner.sandbox.ROOT}"})
    monkeypatch.setattr(runner, "engine_status", lambda: (True, "fake"))
    monkeypatch.setattr(routes, "engine_status", lambda: (True, "fake"))


def post(admin, box, mode):
    r = admin.post(f"/api/projects/{box}/renders", json={"size": "160x100", "samples": mode})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def files(appmod, box, rid):
    d = store.run_dir(appmod, pid_of(appmod, box), rid)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def settled(appmod, box, rid):
    end = time.time() + 30
    while heavy.busy() and time.time() < end:
        time.sleep(0.1)
    assert not heavy.busy()
    return files(appmod, box, rid)


def run_with_next(appmod, admin, box, mode, during=None):
    """The render under test with a good one queued behind it -> the first one's final row."""
    bad, good = post(admin, box, mode), post(admin, box, OK)
    if during:
        during(bad)
    r = wait(admin, box, bad, timeout=60)
    after = wait(admin, box, good, timeout=60)
    assert after["status"] == "done", after["error"]
    assert settled(appmod, box, good) == ["render.png"]
    return r


def served(admin, box, rid):
    f = admin.get(f"/api/projects/{box}/renders/{rid}/file")
    return f.status_code == 200 and f.content.startswith(b"\x89PNG")


def test_crash_after_all_output(appmod, admin, box, caplog):
    r = run_with_next(appmod, admin, box, SEGV_DONE)
    assert r["status"] == "done", r["error"]
    assert served(admin, box, r["id"]) and files(appmod, box, r["id"]) == ["render.png"]
    assert any("ended with code" in m and ("-11" in m or "139" in m) for m in caplog.messages), caplog.messages


@pytest.mark.parametrize("mode,words", [
    (SEGV_HALF, ("crashed (signal 11)", "before the image was complete")),
    (TRUNCATED, ("cannot be read",)),
    (SHAPE, ("wrong size",)),
    (NAN, ("invalid values",)),
    (ERROR_EARLY, ("boom",)),
    (OOM, ("ran out of memory",)),
    (OOM_SAID, ("ran out of memory",)),
    (TINY_PNG, ("image is not whole",)),
])
def test_failures(appmod, admin, box, monkeypatch, mode, words):
    if mode == OOM:
        monkeypatch.setenv("CLAD_RENDER_MEM_MB", "256")
    r = run_with_next(appmod, admin, box, mode)
    assert r["status"] == "failed", r
    for w in words:
        assert w in r["error"], r["error"]
    assert not served(admin, box, r["id"]) and files(appmod, box, r["id"]) == []


def test_hang_times_out(appmod, admin, box, monkeypatch):
    monkeypatch.setenv("CLAD_RENDER_TIMEOUT", "6")
    r = run_with_next(appmod, admin, box, HANG)
    assert r["status"] == "failed" and "longer than 6 s" in r["error"], r
    assert files(appmod, box, r["id"]) == []


def test_cancel_after_output(appmod, admin, box):
    def cancel(rid):
        wait_until = time.time() + 60
        while (admin.get(f"/api/projects/{box}/renders/{rid}").json()["progress"] or {}).get("stage") != "written":
            assert time.time() < wait_until
            time.sleep(0.05)
        assert "frame_0000.npy" in files(appmod, box, rid)
        assert admin.post(f"/api/projects/{box}/renders/{rid}/cancel").json()["cancelled"] is True

    r = run_with_next(appmod, admin, box, WAIT, during=cancel)
    assert r["status"] == "cancelled" and not served(admin, box, r["id"])
    assert files(appmod, box, r["id"]) == []
