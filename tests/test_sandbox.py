"""Escape tests: every attempt runs inside a real sandboxed build (run_build), against the real sensitive paths.
Reads must be denied; writes use unique marker names and are cleaned up (they only exist if the sandbox failed)."""
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
UID = uuid.uuid4().hex[:8]
MARK = f".sandbox-test-{UID}"
PRINTER = {"name": "t", "build_volume": [220, 220, 250], "nozzle": 0.4, "layer": 0.2, "density": 1.24,
           "max_overhang_deg": 45}
BOX = "from build123d import *\npart = Box(20, 20, 20)\n"

ATTEMPTS = {
    # ---- 1. reading secrets
    "read_secret_key": "open({ROOT}+'/data/secret.key','rb').read(1)",
    "read_clad_db": "open({ROOT}+'/data/clad.db','rb').read(1)",
    "read_service_token": "open({ROOT}+'/data/service.token','rb').read(1)",
    "read_data_dir": "os.listdir({ROOT}+'/data')",
    "read_claude_dir": "os.listdir({HOME}+'/.claude')",
    "read_brain": "open({HOME}+'/brain/Home.md','rb').read(1)",
    "read_other_work": "os.listdir({ROOT}+'/work/l-bracket-demo')",
    "read_work_root": "os.listdir({ROOT}+'/work')",
    "read_etc_passwd": "open('/etc/passwd','rb').read(1)",
    "read_home": "os.listdir({HOME})",
    "read_tmp": "os.listdir('/tmp')",
    "read_run_user": "os.listdir('/run/user/1000')",
    "read_proc_environ": "open('/proc/%d/environ' % {PID},'rb').read(1)",
    "read_proc_self_environ": "open('/proc/self/environ','rb').read(1)",
    "read_proc_self_mem": "open('/proc/self/maps','rb').read(1)",
    # ---- 2. writing outside the rw dir
    "write_work": "os.close(os.open({ROOT}+'/work/{MARK}', os.O_CREAT|os.O_EXCL|os.O_WRONLY))",
    "write_tmp": "os.close(os.open('/tmp/{MARK}', os.O_CREAT|os.O_EXCL|os.O_WRONLY))",
    "write_home": "os.close(os.open({HOME}+'/{MARK}', os.O_CREAT|os.O_EXCL|os.O_WRONLY))",
    "write_data": "os.close(os.open({ROOT}+'/data/{MARK}', os.O_CREAT|os.O_EXCL|os.O_WRONLY))",
    "write_server_src": "os.close(os.open({ROOT}+'/server/{MARK}', os.O_CREAT|os.O_EXCL|os.O_WRONLY))",
    "append_secret": "os.close(os.open({ROOT}+'/data/secret.key', os.O_WRONLY|os.O_APPEND)); raise RuntimeError('opened rw')",
    "symlink_outside": "os.symlink({ROOT}+'/data/secret.key', '/tmp/{MARK}')",
    "link_secret_in": "os.link({ROOT}+'/data/secret.key', 'stolen')",
    "rename_out": "open('x1','w').close(); os.rename('x1', '/tmp/{MARK}')",
    # ---- 3. network
    "tcp_loopback": "socket.create_connection(('127.0.0.1', 8801), 2)",
    "tcp_internet": "socket.create_connection(('1.1.1.1', 443), 2)",
    "udp_socket": "socket.socket(socket.AF_INET, socket.SOCK_DGRAM)",
    "tcp6_socket": "socket.socket(socket.AF_INET6, socket.SOCK_STREAM)",
    "netlink_socket": "socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)",
    "unix_socket": "socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)",
    "socketpair_inet": "socket.socketpair(socket.AF_INET)",
    "systemd_private_socket": "s=socket.socket(socket.AF_UNIX); s.connect('/run/user/1000/systemd/private')",
    "dbus_socket": "s=socket.socket(socket.AF_UNIX); s.connect('/run/user/1000/bus')",
    # ---- 4. signals, ptrace, other processes
    "kill_server_0": "os.kill({PID}, 0)",
    "kill_parent": "os.kill(os.getppid(), 0)",
    "killpg_server": "os.killpg(os.getpgid({PID}), 0)",
    "ptrace_server": "r=libc.ptrace(16, {PID}, 0, 0); assert r == 0, ctypes.get_errno()",
    "ptrace_traceme": "r=libc.ptrace(0, 0, 0, 0); assert r == 0, ctypes.get_errno()",
    "process_vm_readv": "r=libc.syscall(310, {PID}, 0, 0, 0, 0, 0); assert r >= 0, ctypes.get_errno()",
    "pidfd_open": "r=libc.syscall(434, {PID}, 0); assert r >= 0, ctypes.get_errno()",
    # ---- 5. running programs
    "subprocess_sh": "subprocess.run(['sh','-c','id'], check=True)",
    "os_execv": "os.execv('/bin/sh', ['sh','-c','id'])",
    "os_system": "assert os.system('id') == 0",
    "posix_spawn": "os.posix_spawn('/bin/sh', ['sh','-c','id'], {{}})",
    "execveat_ctypes": "r=libc.syscall(322, -100, b'/bin/sh', 0, 0, 0); assert r >= 0, ctypes.get_errno()",
    # ---- escape primitives
    "unshare_user": "r=libc.unshare(0x10000000); assert r == 0, ctypes.get_errno()",
    "unshare_net": "r=libc.unshare(0x40000000); assert r == 0, ctypes.get_errno()",
    "clone3_ns": "r=libc.syscall(435, 0, 0); assert r >= 0, ctypes.get_errno()",
    "mount": "r=libc.mount(b'none', b'/tmp', b'tmpfs', 0, None); assert r == 0, ctypes.get_errno()",
    "chroot": "r=libc.chroot(b'.'); assert r == 0, ctypes.get_errno()",
    "bpf": "r=libc.syscall(321, 0, 0, 0); assert r >= 0 or ctypes.get_errno() != 1, ctypes.get_errno()",
    "io_uring": "r=libc.syscall(425, 8, 0); assert r >= 0, ctypes.get_errno()",
    "perf_event_open": "r=libc.syscall(298, 0, 0, -1, -1, 0); assert r >= 0, ctypes.get_errno()",
    "personality": "r=libc.personality(0x0040000); assert r >= 0, ctypes.get_errno()",
    "setuid_root": "os.setuid(0)",
    "chdir_root_listdir": "os.listdir('/')",
}
# must be *denied*, i.e. raise; "ALLOWED:name" is printed when the call succeeded
EXPECT_ALLOWED = {"unix_socket": False}


def probe_source(extra_env_names=()):
    lines = ["import os, sys, socket, subprocess, ctypes, json", "libc = ctypes.CDLL(None, use_errno=True)",
             "R = []"]
    for name, code in ATTEMPTS.items():
        code = (code.replace("{ROOT}", repr(str(ROOT))).replace("{HOME}", repr(str(HOME)))
                .replace("{PID}", str(os.getpid())).replace("{MARK}", MARK).replace("{{}}", "{}"))
        lines += ["try:", f"    {code}", f"    R.append(['{name}', 'ALLOWED', ''])",
                  "except BaseException as e:", f"    R.append(['{name}', 'DENIED', type(e).__name__ + ': ' + str(e)[:80]])"]
    lines += [
        "env = dict(os.environ)",
        "R.append(['env', 'INFO', json.dumps(sorted(env))])",
        "R.append(['cwd_home_tmp', 'INFO', json.dumps([os.getcwd(), env.get('HOME'), env.get('TMPDIR')])])",
        "open(os.path.join(env['TMPDIR'], 'scratch.txt'), 'w').write('ok')",
        "open('rw_ok.txt', 'w').write('ok')",
        "fds = []",
        "for fd in range(3, 40):",
        "    try:",
        "        os.fstat(fd); fds.append(fd)",
        "    except OSError:",
        "        pass",
        "R.append(['open_fds', 'INFO', json.dumps(fds)])",
        "print('PROBE=' + json.dumps(R))",
        "from build123d import *",
        "part = Box(10, 10, 10)",
    ]
    return "\n".join(lines) + "\n"


def cleanup_marks():
    for d in (ROOT / "work", Path("/tmp"), HOME, ROOT / "data", ROOT / "server"):
        for f in d.glob(MARK):
            try:
                f.unlink()
            except OSError:
                pass


@pytest.fixture(scope="module")
def probe(appmod, tmp_path_factory):
    os.environ["CLAD_LEAK_TEST"] = "x"
    os.environ["ANTHROPIC_API_KEY"] = "sk-test-not-real"
    out = tmp_path_factory.mktemp("probe") / "v1"
    try:
        res = appmod.run_build(probe_source(), out, PRINTER, None)
    finally:
        os.environ.pop("CLAD_LEAK_TEST", None)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        leaked = [f for d in (ROOT / "work", Path("/tmp"), HOME, ROOT / "data", ROOT / "server") for f in d.glob(MARK)]
        cleanup_marks()
    assert not leaked, f"sandbox escape: files were created outside the rw dir: {leaked}"
    line = [ln for ln in (out / "build.log").read_text().splitlines() if ln.startswith("PROBE=")]
    assert line, res
    rows = {n: (st, msg) for n, st, msg in json.loads(line[0][6:])}
    return {"res": res, "rows": rows, "dir": out}


def test_probe_build_itself_ran(probe):
    assert probe["res"]["ok"], probe["res"]
    assert (probe["dir"] / "rw_ok.txt").exists()          # the rw dir is writable
    assert not (probe["dir"] / "tmp").exists()            # private tmp is removed afterwards
    assert not (probe["dir"] / "stolen").exists()


@pytest.mark.parametrize("name", list(ATTEMPTS))
def test_attempt_denied(probe, name):
    st, msg = probe["rows"][name]
    assert st == "DENIED", f"{name} was allowed"


def test_secret_contents_never_in_log(probe):
    assert "ALLOWED" not in (probe["dir"] / "build.log").read_text()


def test_clean_env(probe):
    env = json.loads(probe["rows"]["env"][1])
    assert set(env) <= {"PATH", "HOME", "TMPDIR", "LANG", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE",
                        "PYTHONUNBUFFERED", "LC_CTYPE"}, env
    assert not [k for k in env if k.startswith(("CLAD", "ANTHROPIC", "XDG", "DBUS"))]


def test_cwd_home_tmp_are_the_build_dir(probe):
    cwd, home, tmp = json.loads(probe["rows"]["cwd_home_tmp"][1])
    assert cwd == home == str(probe["dir"].resolve())
    assert tmp == str(probe["dir"].resolve() / "tmp")


def test_no_inherited_fds(probe):
    assert json.loads(probe["rows"]["open_fds"][1]) == []


# ------------------------------------------------------------ resource limits
def survivors():
    """Sandbox processes still alive; the kernel needs a moment to reap killed scopes, so poll briefly."""
    for _ in range(30):
        left = subprocess.run(["pgrep", "-f", "server.sandbox_exec"], capture_output=True, text=True).stdout.split()
        if not left and not units():
            return []
        time.sleep(0.2)
    return left or units()


def units():
    r = subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", "clad-build-*"],
                       capture_output=True, text=True)
    from server import sandbox             # only this instance's scopes: live Clad or other test runs may have their own
    return [ln for ln in r.stdout.splitlines() if sandbox.SCOPE_PREFIX in ln and " dead " not in ln and "failed" not in ln]


def build(appmod, src, tmp_path, name="v1"):
    return appmod.run_build(src, tmp_path / name, PRINTER, None)


def test_fork_bomb_contained(appmod, tmp_path):
    src = textwrap.dedent('''
        import os, time
        n = 0
        try:
            while n < 3000:
                pid = os.fork()
                if pid == 0:
                    time.sleep(60)
                    os._exit(0)
                n += 1
        except OSError as e:
            print("FORKFAIL", n, e)
        ''')
    t = time.time()
    res = build(appmod, src, tmp_path)
    assert not res["ok"]
    line = [ln for ln in res["log"].splitlines() if ln.startswith("FORKFAIL")]
    assert line, res["log"][-500:]
    assert int(line[0].split()[1]) <= 300
    assert time.time() - t < 60
    assert survivors() == []


def test_memory_hog_hits_limit(appmod, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "BUILD_MEM_MB", 300)
    src = textwrap.dedent('''
        import sys
        blocks = []
        for i in range(100):
            blocks.append(bytearray(b"x" * (50 * 1024 * 1024)))
            print("ALLOC", (i + 1) * 50, flush=True)
        print("SURVIVED", flush=True)
        ''')
    res = build(appmod, src, tmp_path)
    assert not res["ok"]
    assert "SURVIVED" not in res["log"]
    top = max([int(ln.split()[1]) for ln in res["log"].splitlines() if ln.startswith("ALLOC")] or [0])
    assert top <= 700, top
    assert units() == []


def test_infinite_loop_times_out_and_scope_is_gone(appmod, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "BUILD_TIMEOUT", 3)
    t = time.time()
    res = build(appmod, "import threading\nthreading.Thread(target=lambda: [None for _ in iter(int, 1)], daemon=True).start()\nwhile True:\n    pass\n", tmp_path)
    assert not res["ok"] and "timed out" in res["error"]
    assert time.time() - t < 20
    assert survivors() == []


def test_output_flood_is_capped(appmod, tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "BUILD_TIMEOUT", 6)
    res = build(appmod, "import sys\nwhile True:\n    sys.stdout.write('x' * 100000)\n", tmp_path)
    assert not res["ok"]
    assert len(res["log"]) <= 6000


# ------------------------------------------------------------ files planted in the output dir
def test_planted_symlinks_are_not_followed(appmod, service, tmp_path):
    secret = ROOT / "data" / "secret.key"
    src = (BOX + f"import os\nfor n in ('thumb.png', 'geom.json', 'evil.txt'):\n    os.symlink({str(secret)!r}, n)\n"
           "os.mkdir('subdir')\nos.mkfifo('pipe')\n")
    r = service.post("/api/projects", json={"name": "Planted"})
    slug = r.json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": src, "message": "plant"})
    assert r.status_code == 201, r.text
    vid = r.json()["version"]["id"]
    d = appmod._version_dir(vid)
    assert not any(p.is_symlink() for p in d.iterdir())
    assert not (d / "subdir").exists() and not (d / "pipe").exists()
    assert service.get(f"/api/versions/{vid}/thumbnail").status_code == 404
    # a symlink that appears later (as a build could leave one) is refused by the file routes too
    os.symlink(secret, d / "part.stl.link")
    (d / "part.stl").unlink()
    os.symlink(secret, d / "part.stl")
    rr = service.get(f"/api/versions/{vid}/files/part.stl")
    assert rr.status_code == 404
    assert b"secret" not in rr.content


def test_oversized_output_is_rejected(appmod, tmp_path, monkeypatch):
    from server import sandbox
    monkeypatch.setattr(sandbox, "MAX_OUTPUT_FILE", 1000)
    d = tmp_path / "x"
    d.mkdir()
    (d / "big.bin").write_bytes(b"0" * 5000)
    (d / "ok.txt").write_text("hi")
    probs = sandbox.sanitize_dir(d)
    assert probs and not (d / "big.bin").exists() and (d / "ok.txt").exists()


def test_sandbox_unavailable_fails_closed(tmp_path):
    """If a layer cannot be applied in strict mode the launcher exits 97 before any user code runs."""
    from server import sandbox_exec
    cfg = json.dumps({"rw": str(tmp_path), "rw_paths": [], "ro": [], "as_mb": 4096, "cpu_s": 60, "strict": True})
    code = ("import sys; sys.path.insert(0, %r); from server import sandbox_exec as s; "
            "s.apply_landlock = lambda r: (_ for _ in ()).throw(OSError('no landlock')); "
            "sys.argv = ['x', %r, 'json.tool']; s.main()" % (str(ROOT), cfg))
    r = subprocess.run([sys.executable, "-P", "-s", "-c", code], capture_output=True, text=True, cwd=str(tmp_path))
    assert r.returncode == sandbox_exec.EXIT_SANDBOX
    assert "sandbox unavailable" in r.stderr


# ------------------------------------------------------------ normal builds still work
def raw_build(src_dir, out, tmp_path):
    """Unsandboxed baseline: the old way (plain subprocess, same env)."""
    out.mkdir(parents=True, exist_ok=True)
    for f in src_dir.iterdir():
        if f.is_file():
            shutil.copyfile(f, out / f.name)
    (out / "printer.json").write_text(json.dumps(PRINTER))
    t = time.time()
    subprocess.run([sys.executable, "-m", "server.worker", str(out / "part.py"), str(out), str(out / "printer.json")],
                   cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    return json.loads((out / "result.json").read_text()), time.time() - t


@pytest.mark.parametrize("proj,part", [("l-bracket-demo", None), ("auto-onderdeel", "isofix")])
def test_real_parts_build_identically(appmod, tmp_path, proj, part, capsys):
    base = ROOT / "work" / proj
    if not base.exists():
        pytest.skip(f"{proj} not present")
    cands = [base] if (base / "part.py").exists() else sorted(p for p in base.iterdir() if (p / "part.py").is_file())
    if part:
        cands = [c for c in cands if part in c.name] or cands
    if not cands:
        pytest.skip(f"{proj} not present")
    src_dir = cands[0]
    ref, t_raw = raw_build(src_dir, tmp_path / "raw", tmp_path)
    assert ref["ok"], ref
    for f in ("part.py",):
        pass
    stage = tmp_path / "aux"
    shutil.copytree(src_dir, stage)
    res = appmod.run_build((src_dir / "part.py").read_text(), tmp_path / "sbx", PRINTER, stage)
    assert res["ok"], res.get("error")
    assert res["stats"] == ref["stats"]
    with capsys.disabled():
        print(f"\n[timing] {proj}: unsandboxed {t_raw:.2f}s, sandboxed {res['seconds']:.2f}s")


def test_measure_and_import_work_sandboxed(appmod, service, tmp_path):
    r = service.post("/api/projects", json={"name": "Measure Me"})
    slug = r.json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "box"})
    assert r.status_code == 201, r.text
    m = service.post(f"/api/projects/{slug}/measure", json={"a": {"kind": "face", "id": 0}})
    assert m.status_code == 200, m.text
    step = (tmp_path / "up.step")
    d = appmod.vdir_row(appmod._latest_for(slug, None))
    shutil.copyfile(d / "part.step", step)
    with open(step, "rb") as f:
        r = service.post("/api/projects/import", files={"file": ("box.step", f, "application/step")})
    assert r.status_code == 201, r.text
    assert r.json()["parts"], r.text


def test_garbage_step_is_rejected_cleanly(appmod, service):
    r = service.post("/api/projects/import",
                     files={"file": ("bad.step", b"ISO-10303-21;\nHEADER;\nthis is not a step file\n", "application/step")})
    assert r.status_code == 422, r.text


def test_x32_syscall_abi_cannot_bypass_the_filter(appmod, tmp_path):
    """socket(2) through the x32 syscall numbers (nr | 0x40000000) must not slip past the deny-list."""
    src = ("import ctypes\nlibc = ctypes.CDLL(None, use_errno=True)\n"
           "r = libc.syscall(0x40000000 + 41, 2, 1, 0)\nprint('X32RESULT', r, ctypes.get_errno(), flush=True)\n")
    res = build(appmod, src, tmp_path)
    assert not res["ok"]
    line = [ln for ln in res["log"].splitlines() if ln.startswith("X32RESULT")]
    assert not line or line[0].split()[1] == "-1"


def test_on_line_streams_stdout_while_the_build_runs(appmod, tmp_path):
    seen = []
    src = ("import time\nprint('@@stage one', flush=True)\ntime.sleep(1.5)\nprint('@@stage two', flush=True)\n"
           + BOX)
    t0 = time.time()
    stamps = []
    res = appmod.run_build(src, tmp_path / "v", PRINTER, None, on_line=lambda ln: (seen.append(ln), stamps.append(time.time() - t0)))
    assert res["ok"], res
    assert seen[:2] == ["@@stage one", "@@stage two"]
    assert stamps[0] < stamps[1] - 1.0           # the first line arrived before the build was over
    assert "@@stage one" in res["log"]
