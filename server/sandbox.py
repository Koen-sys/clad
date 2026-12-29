"""Sandbox for every subprocess that runs user code or parses user files with OpenCascade.

sandbox.run(["server.worker", part.py, outdir, printer.json], rw_dir=outdir, ...) starts
    systemd-run --user --scope -p MemoryMax/TasksMax/CPUQuota/RuntimeMaxSec
        /usr/bin/env -i <clean env>  python -P -s -m server.sandbox_exec <cfg> <module> <args>
and kills the whole cgroup scope on timeout. server/sandbox_exec.py applies rlimits, no_new_privs, Landlock and seccomp
before the module starts. CLAD_SANDBOX=strict (default) fails the build when a layer cannot be applied;
CLAD_SANDBOX=off keeps only rlimits and the clean environment (development only).

Warm worker (contract 38): one spare process (server/warm_worker.py) has build123d imported already and waits for one
part build. It gets the same scope limits at spawn and applies the same layers (sandbox_exec.confine) for the job's dir
before any user code, runs that one build and exits. CLAD_WARM=0 disables it; CLAD_WARM_IDLE (600 s) stops an unused one.
"""
import atexit
import json
import logging
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import sandbox_exec

log = logging.getLogger("clad.sandbox")
ROOT = Path(__file__).resolve().parent.parent
# Scope names carry this instance's tag (a hash of its data dir), so a test server or a second Clad on the same user
# manager never kills the scopes of another instance when it sweeps its own leftovers at startup.
INSTANCE = __import__("hashlib").sha1(str(Path(os.environ.get("CLAD_DATA", ROOT / "data")).resolve()).encode()).hexdigest()[:8]
SCOPE_PREFIX = f"clad-build-{INSTANCE}-"
WARM_PREFIX = f"clad-warm-{INSTANCE}-"       # its own prefix: an idle spare is not a build that is still running
WARM = os.environ.get("CLAD_WARM", "1").strip().lower() not in ("0", "off", "false", "no")
WARM_IDLE = float(os.environ.get("CLAD_WARM_IDLE", "600"))
MODE = os.environ.get("CLAD_SANDBOX", "strict").strip().lower()
CPU_PCT = int(os.environ.get("CLAD_BUILD_CPU_PCT", "400"))
TASKS = int(os.environ.get("CLAD_BUILD_TASKS", "256"))
MAX_OUTPUT_FILE = int(os.environ.get("CLAD_MAX_OUTPUT_MB", "200")) * 1024 * 1024
MAX_STREAM = 4 * 1024 * 1024
FAIL_CODE = sandbox_exec.EXIT_SANDBOX

_state = {"cgroup": None, "abi": None, "seccomp": None, "logged": False}
_live = {}                  # pid -> (proc, unit) of every sandboxed job that is running
_live_lock = threading.Lock()
_closing = False            # set by shutdown(): nothing new starts


class Result:
    def __init__(self, returncode, stdout, stderr, timed_out=False, sandbox_error=None):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        self.timed_out, self.sandbox_error = timed_out, sandbox_error


def have_cgroup():
    """systemd-run --user --scope works here (user manager with delegated cpu/memory/pids controllers)."""
    if _state["cgroup"] is None:
        ok = False
        if shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR"):
            try:
                r = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "TasksMax=50",
                                    "-p", "MemoryMax=200M", "--", "/bin/true"], capture_output=True, timeout=10)
                ok = r.returncode == 0
            except Exception:
                ok = False
        _state["cgroup"] = ok
    return _state["cgroup"]


def probe():
    """One status line for the startup log; also warms the caches."""
    if _state["abi"] is None:
        _state["abi"] = sandbox_exec.landlock_abi() if sys.platform == "linux" else 0
        try:
            sandbox_exec.ctypes.CDLL(sandbox_exec.ctypes.util.find_library("seccomp") or "libseccomp.so.2")
            _state["seccomp"] = True
        except OSError:
            _state["seccomp"] = False
    return {"mode": MODE, "landlock_abi": _state["abi"], "seccomp": _state["seccomp"], "cgroup": have_cgroup()}


def startup_log():
    if _state["logged"]:
        return
    _state["logged"] = True
    s = probe()
    line = (f"sandbox: mode={s['mode']} landlock_abi={s['landlock_abi']} seccomp={'ok' if s['seccomp'] else 'MISSING'} "
            f"cgroup={'ok' if s['cgroup'] else 'off (rlimits + process-group kill only)'}")
    if MODE == "off":
        log.warning("CLAD_SANDBOX=off: BUILDS RUN WITHOUT LANDLOCK/SECCOMP. %s", line)
        print("WARNING CLAD_SANDBOX=off: builds run WITHOUT Landlock/seccomp.", flush=True)
    elif s["landlock_abi"] < 1 or not s["seccomp"]:
        log.error("%s -> builds will FAIL (CLAD_SANDBOX=strict)", line)
    else:
        log.info(line)
    print(line, flush=True)


def _existing(paths):
    out = []
    for p in paths:
        if p and os.path.exists(p):
            rp = os.path.realpath(p)
            if rp not in out:
                out.append(rp)
    return out


def _base_ro():
    """Read+execute grants every worker needs (see docs: each one documented in CLAUDE.md)."""
    ld = [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if p]
    paths = [sys.prefix, "/usr/lib", "/usr/lib64", "/lib", "/lib64", "/usr/share", "/etc/ld.so.cache",
             "/etc/localtime", str(ROOT / "server")] + ld
    if sys.base_prefix not in ("/usr", "/"):
        paths.append(sys.base_prefix)
    if os.environ.get("CLAD_PACKS"):            # local mode (contract 41): the downloaded packs
        paths.append(os.environ["CLAD_PACKS"])
    if (ROOT / "syslibs").exists():
        paths.append(str(ROOT / "syslibs"))
    return _existing(paths)


def clean_env(rw, extra=None):
    ld = os.environ.get("LD_LIBRARY_PATH", "")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(rw), "TMPDIR": str(Path(rw) / "tmp"), "LANG": "C.UTF-8",
           "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    if ld:
        env["LD_LIBRARY_PATH"] = ld
    env.update(extra or {})
    return env


def _pump(stream, buf, on_line=None):
    total = 0
    pending = b""
    while True:
        chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
        if not chunk:
            break
        if total < MAX_STREAM:
            buf.append(chunk[:MAX_STREAM - total])
        total += len(chunk)
        if on_line:
            pending += chunk
            *lines, pending = pending.split(b"\n")
            pending = pending[-65536:]          # a line without newline never grows without bound
            for ln in lines:
                try:
                    on_line(ln.decode("utf-8", "replace").rstrip("\r"))
                except Exception:
                    log.exception("on_line callback failed")
    if on_line and pending:
        try:
            on_line(pending.decode("utf-8", "replace"))
        except Exception:
            log.exception("on_line callback failed")


class Control:
    """Handle for cancelling a running sandbox.run() from another thread: ctl.cancel() kills the whole scope."""

    def __init__(self):
        self.proc = self.unit = None
        self.cancelled = False
        self._lock = threading.Lock()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            if self.proc is not None:
                _kill_all(self.proc, self.unit)


def _spawn(inner, cwd, cenv, unit, limits, runtime_max, **popen):
    """Start the launcher in its own session and, when possible, its own cgroup scope with the job's limits."""
    mem_mb, cpu_pct, tasks = limits
    if _closing:
        raise RuntimeError("the server is stopping")
    if have_cgroup():
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
               "-p", f"MemoryMax={mem_mb}M", "-p", "MemorySwapMax=0", "-p", f"TasksMax={tasks}",
               "-p", f"CPUQuota={cpu_pct}%", "-p", f"RuntimeMaxSec={runtime_max}", "--",
               "/usr/bin/env", "-i", *[f"{k}={v}" for k, v in cenv.items()], *inner]
        # systemd-run itself needs to reach the user manager; the child gets the clean env via env -i
        penv = {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"]}
        if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            penv["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    else:
        if not _state.get("warned_nocg"):
            _state["warned_nocg"] = True
            log.warning("cgroup limits are off (no systemd --user scope): using rlimits and process-group kill only")
        cmd, penv = inner, cenv
    popen.setdefault("stdin", subprocess.DEVNULL)
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=penv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            close_fds=True, start_new_session=True, **popen)
    with _live_lock:
        _live[proc.pid] = (proc, unit if have_cgroup() else None)
    return proc


def _start_pumps(proc, on_line):
    out, err = [], []
    threads = [threading.Thread(target=_pump, args=(proc.stdout, out, on_line), daemon=True),
               threading.Thread(target=_pump, args=(proc.stderr, err), daemon=True)]
    for t in threads:
        t.start()
    return out, err, threads


# ---------------------------------------------------------------- warm worker (contract 38)
_warm_lock = threading.Lock()
_spare = None          # at most one


class _Spare:
    def __init__(self, cenv, limits, timeout):
        self.limits, self.born, self.timeout = limits, time.time(), timeout
        self.home = Path(tempfile.mkdtemp(prefix="clad-warm-"))
        (self.home / "tmp").mkdir()
        self.unit = f"{WARM_PREFIX}{uuid.uuid4().hex[:12]}"
        self.ready, w = os.pipe()
        try:
            env = {**cenv, "HOME": str(self.home), "TMPDIR": str(self.home / "tmp"), "OPENBLAS_NUM_THREADS": "1"}
            self.proc = _spawn([sys.executable, "-P", "-s", "-m", "server.warm_worker", str(w)], self.home, env,
                               self.unit, limits, int(WARM_IDLE + timeout) + 5, stdin=subprocess.PIPE, pass_fds=(w,))
        except BaseException:
            os.close(self.ready)
            shutil.rmtree(self.home, ignore_errors=True)
            raise
        finally:
            os.close(w)
        if not have_cgroup():
            self.unit = None
        self.timer = threading.Timer(WARM_IDLE, _warm_expire, (self,))
        self.timer.daemon = True
        self.timer.start()

    def usable(self, limits, timeout):
        return (self.proc.poll() is None and self.limits == limits and timeout <= self.timeout
                and time.time() - self.born < WARM_IDLE)

    def close_files(self):
        self.timer.cancel()
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        os.close(self.ready)
        shutil.rmtree(self.home, ignore_errors=True)

    def discard(self):
        _kill_all(self.proc, self.unit)
        self.proc.stdout.close()
        self.proc.stderr.close()
        self.close_files()


def _warm_spawn(cenv, limits, timeout):
    """Make sure one spare with these limits is waiting. Never raises."""
    global _spare
    with _warm_lock:
        if _closing:
            return
        try:
            if _spare is not None:
                if _spare.usable(limits, timeout):
                    return
                old, _spare = _spare, None
                old.discard()
            _spare = _Spare(cenv, limits, timeout)
        except Exception:
            log.exception("could not start a warm worker")


def _warm_expire(spare):
    global _spare
    with _warm_lock:
        if _spare is not spare:
            return
        _spare = None
    spare.discard()


def stop_warm():
    """Kill the waiting spare, if any."""
    global _spare
    with _warm_lock:
        spare, _spare = _spare, None
    if spare is not None:
        spare.discard()


atexit.register(stop_warm)


def shutdown():
    """The server is stopping (local mode): kill every running job and the spare; start nothing new."""
    global _closing
    _closing = True
    with _live_lock:
        jobs = list(_live.values())
    for proc, unit in jobs:
        _kill_all(proc, unit)
    stop_warm()


def _warm_start(cfg, module_args, cenv, limits, timeout, on_line, ctl):
    """Hand the job to the spare. Returns (proc, unit, out, err, threads, deadline), or None to use the cold path.
    No user code has run when this returns None or raises: the spare reports on its own pipe, closed before the build,
    that the sandbox is on."""
    global _spare
    with _warm_lock:
        spare, _spare = _spare, None
    if spare is None:
        return None
    if not spare.usable(limits, timeout):
        spare.discard()
        return None
    spare.timer.cancel()
    deadline = time.time() + timeout
    try:
        if ctl is not None:
            with ctl._lock:
                ctl.proc, ctl.unit = spare.proc, spare.unit
                if ctl.cancelled:
                    _kill_all(spare.proc, spare.unit)
        job = {"cfg": cfg, "module": str(module_args[0]), "args": [str(a) for a in module_args[1:]], "env": cenv}
        spare.proc.stdin.write((json.dumps(job) + "\n").encode())
        spare.proc.stdin.close()
        out, err, threads = _start_pumps(spare.proc, on_line)
        waiter = select.poll()                       # select() cannot take descriptors above 1023
        waiter.register(spare.ready, select.POLLIN)
        ok = bool(waiter.poll(timeout * 1000)) and os.read(spare.ready, 2) == b"ok"
    except BaseException:
        spare.discard()
        raise
    # the next one, while this one builds
    _warm_spawn(cenv, limits, spare.timeout)
    if not ok and time.time() < deadline and not (ctl is not None and ctl.cancelled):
        _kill_all(spare.proc, spare.unit)
        for t in threads:
            t.join(timeout=5)
        log.warning("warm worker did not take the job (building the usual way): %s",
                    b"".join(err).decode("utf-8", "replace")[-500:].strip())
        spare.close_files()
        return None
    spare.close_files()
    return spare.proc, spare.unit, out, err, threads, deadline


def run(module_args, *, rw_dir, ro_paths=(), timeout=120, mem_mb=4096, cpu_pct=None, tasks=None, env=None,
        on_line=None, exec_cmd=None, exec_paths=(), exec_env=None, ctl=None, cpu_s=None):
    """Run `python -m <module_args[0]> <rest>` sandboxed. rw_dir is the only writable place (also HOME, cwd, TMPDIR/tmp).
    ro_paths: extra files/dirs the module may read (inputs). exec_cmd (contract 11, simulation solvers): instead of
    the python module, replace the sandboxed process by this trusted binary (argv list) once Landlock and seccomp are
    applied; its directory tree (exec_paths) is readable and executable, execve is the only syscall let through, and the
    binary runs with exec_env (default: clean env without LD_LIBRARY_PATH). cpu_s: CPU-seconds rlimit (default timeout+30;
    multithreaded jobs need more). ctl: a Control to cancel from another thread. on_line(line: str) is called from a reader thread for every
    stdout line as it arrives (stderr stays buffered; the complete log is still returned). Returns Result."""
    rw = Path(rw_dir).resolve()
    rw.mkdir(parents=True, exist_ok=True)
    (rw / "tmp").mkdir(exist_ok=True)
    if not _state["logged"]:
        startup_log()
    cg = have_cgroup()
    cfg = {"rw": str(rw), "rw_paths": [str(rw)], "ro": _base_ro(), "ro_data": _existing(ro_paths),
           "dev": _existing(["/dev/null", "/dev/urandom", "/dev/zero"]),
           "as_mb": mem_mb * 2 if cg else mem_mb, "cpu_s": int(cpu_s or int(timeout) + 30), "strict": MODE != "permissive",
           "enforce": MODE != "off"}
    if exec_cmd:
        cfg["exec"] = [str(a) for a in exec_cmd]
        cfg["ro"] = cfg["ro"] + _existing(exec_paths)
        cfg["exec_env"] = {"PATH": "/usr/bin:/bin", "HOME": str(rw), "TMPDIR": str(rw / "tmp"), "LANG": "C.UTF-8",
                           **(exec_env or {})}
    cenv = clean_env(rw, env)
    limits = (mem_mb, cpu_pct or CPU_PCT, tasks or TASKS)
    # only plain part builds: server.worker <part.py> <outdir> <printer.json>, nothing extra granted
    warmable = (WARM and not (exec_cmd or ro_paths or env) and len(module_args) == 4
                and str(module_args[0]) == "server.worker")
    started = None
    if warmable:
        try:
            started = _warm_start(cfg, module_args, cenv, limits, timeout, on_line, ctl)
        except Exception:
            log.exception("warm worker failed: building the usual way")
    if started:
        proc, unit, out, err, threads, deadline = started
        timeout = max(0.0, deadline - time.time())
    else:
        unit = f"{SCOPE_PREFIX}{uuid.uuid4().hex[:12]}"
        inner = [sys.executable, "-P", "-s", "-m", "server.sandbox_exec", json.dumps(cfg), *map(str, module_args)]
        proc = _spawn(inner, rw, cenv, unit, limits, int(timeout) + 5)
    if ctl is not None:
        with ctl._lock:
            ctl.proc, ctl.unit = proc, (unit if cg else None)
            if ctl.cancelled:
                _kill_all(proc, ctl.unit)
    if not started:
        out, err, threads = _start_pumps(proc, on_line)
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        # always make sure nothing from this build survives (threads, children), also after a normal exit
        _kill_all(proc, unit if cg else None)
    for t in threads:
        t.join(timeout=5)
    shutil.rmtree(rw / "tmp", ignore_errors=True)
    if warmable and not started:
        _warm_spawn(cenv, limits, timeout)
    so = b"".join(out).decode("utf-8", "replace")
    se = b"".join(err).decode("utf-8", "replace")
    sbx = None
    if proc.returncode == FAIL_CODE and "sandbox unavailable" in se:
        sbx = se.strip().splitlines()[-1]
    return Result(proc.returncode, so, se, timed_out, sbx)


def _scopes():
    env = {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", "")}
    try:
        r = subprocess.run(["systemctl", "--user", "list-units", "clad-build-*", "clad-warm-*", "--no-legend", "--plain", "--all"],
                           capture_output=True, text=True, timeout=10, env=env)
    except Exception:
        return []
    return [ln.split()[0] for ln in r.stdout.splitlines() if ln.strip().startswith((SCOPE_PREFIX, WARM_PREFIX))]   # only our own


def stop_leftover_scopes(wait=8.0):
    """Build scopes outlive the service (they are not in its cgroup). Kill any left over from a previous process and
    return the ones still alive afterwards (normally none)."""
    env = {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", "")}
    end = time.time() + wait
    left = _scopes()
    while left:
        for u in left:
            try:
                subprocess.run(["systemctl", "--user", "kill", "--signal=KILL", u], capture_output=True, timeout=10, env=env)
            except Exception:
                pass
        time.sleep(0.5)
        left = _scopes()
        if time.time() > end:
            break
    return left


def _kill_all(proc, unit):
    if unit:
        try:
            subprocess.run(["systemctl", "--user", "kill", "--signal=KILL", f"{unit}.scope"],
                           capture_output=True, timeout=10,
                           env={"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", "")})
        except Exception:
            pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
        with _live_lock:
            _live.pop(proc.pid, None)
    except Exception:
        pass


def sanitize_dir(d, keep_dirs=False):
    """After a build the output dir is untrusted: drop symlinks, special files, subdirectories and oversized files so
    nothing the server later opens by name can point outside it. Returns a list of problems."""
    problems = []
    d = Path(d)
    for f in list(d.iterdir()):
        try:
            st = os.lstat(f)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            if st.st_size > MAX_OUTPUT_FILE:
                f.unlink()
                problems.append(f"{f.name} is larger than {MAX_OUTPUT_FILE // 2**20} MB")
            elif st.st_nlink > 1:
                # hard link planted from elsewhere: replace by a private copy of the bytes
                data = f.read_bytes()
                f.unlink()
                f.write_bytes(data)
        elif stat.S_ISDIR(st.st_mode) and not f.name == "tmp":
            shutil.rmtree(f, ignore_errors=True)
            problems.append(f"removed directory {f.name}")
        else:
            try:
                if stat.S_ISDIR(st.st_mode):
                    shutil.rmtree(f, ignore_errors=True)
                else:
                    f.unlink()
            except OSError:
                pass
            problems.append(f"removed non-regular entry {f.name}")
    return problems


def read_json(path, limit=MAX_OUTPUT_FILE):
    """Read an untrusted JSON file written by a build: no symlinks, regular files only, size capped."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise ValueError(f"{Path(path).name}: not a regular file or too large")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return json.loads(f.read().decode("utf-8", "replace"))
    finally:
        os.close(fd)
