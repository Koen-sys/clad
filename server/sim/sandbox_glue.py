"""Thin wrappers over server.sandbox for the simulation pipeline."""
from .. import sandbox


def run_python(module_args, rundir, **kw):
    return sandbox.run(module_args, rw_dir=rundir, **kw)


def run_binary(argv, rundir, *, exec_paths, timeout, mem_mb, ctl=None, on_line=None, env=None):
    """Run a trusted solver binary inside the sandbox (no network, writes only in rundir)."""
    return sandbox.run(["solver"], rw_dir=rundir, exec_cmd=argv, exec_paths=exec_paths, timeout=timeout, mem_mb=mem_mb, ctl=ctl,
                       on_line=on_line, exec_env=env)
