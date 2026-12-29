"""Spare build worker (contract 38): python -P -s -m server.warm_worker <ready fd>

Started by server.sandbox inside a clean environment and its own cgroup scope. It imports what every part build needs,
then waits for ONE job (a JSON line on stdin), applies the same sandbox as server.sandbox_exec for that job's directory,
reports "ok" on the ready fd, runs the build and exits. Nothing from the user is read or run before the sandbox is on.

Landlock and seccomp bind only the calling thread and its future children, so the process must have exactly one thread
when they are applied: OpenBLAS is loaded with one thread (OPENBLAS_NUM_THREADS=1) and widened again afterwards.
"""
import ctypes
import json
import os
import sys
import tempfile

from server import sandbox_exec


def preload():
    import build123d  # noqa: F401
    import numpy  # noqa: F401
    import trimesh  # noqa: F401
    from server import libruntime, springs_runtime, threads_runtime  # noqa: F401


def blas_setters():
    """set_num_threads of every loaded OpenBLAS (found before Landlock hides /proc)."""
    with open("/proc/self/maps") as f:
        libs = {ln.split(None, 5)[5].strip() for ln in f if "openblas" in ln and ln.rstrip().split(None, 5)[-1][0] == "/"}
    out = []
    for path in sorted(libs):
        lib = ctypes.CDLL(path)
        for name in ("scipy_openblas_set_num_threads64_", "scipy_openblas_set_num_threads",
                     "openblas_set_num_threads64_", "openblas_set_num_threads"):
            fn = getattr(lib, name, None)
            if fn is not None:
                out.append(fn)
                break
    return out


def read_line(fd):
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = os.read(fd, 65536)
        if not chunk:
            sys.exit(0)             # idle limit or the server went away
        buf += chunk
    return buf


def main():
    ready = int(sys.argv[1])
    preload()
    job = json.loads(read_line(0))
    cfg = job["cfg"]
    setters = blas_setters()
    null = os.open("/dev/null", os.O_RDONLY)
    os.dup2(null, 0)                # like the cold path: stdin is /dev/null (the extra fd is closed by confine)
    threads = len(os.listdir("/proc/self/task"))
    if threads != 1:
        sys.exit(f"warm worker has {threads} threads: the sandbox would not cover them")
    os.environ.clear()
    os.environ.update(job["env"])
    tempfile.tempdir = None
    sandbox_exec.confine(cfg, keep_fd=ready)
    for fn in setters:              # new threads inherit the sandbox
        fn(len(os.sched_getaffinity(0)))
    os.write(ready, b"ok")
    os.close(ready)
    sandbox_exec.run_module(job["module"], job["args"])


if __name__ == "__main__":
    main()
