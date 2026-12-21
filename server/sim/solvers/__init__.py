"""Solver interface for simulations.

A solver offers `static(...)` now and `modal(...)` later (step 3). The only implementation is CalculiX (`ccx.py`), started
through the build sandbox (no network, rw only in the run directory). Select with CLAD_SOLVER (default `ccx`).
Arrays follow the layout written by server.sim.mesher (mm, N, MPa).
"""
import os


class SolverError(Exception):
    """A readable failure message for the user."""


class Cancelled(Exception):
    pass


def get_solver():
    name = os.environ.get("CLAD_SOLVER", "ccx").strip().lower()
    if name == "ccx":
        from . import ccx
        return ccx.CcxSolver()
    raise SolverError(f"unknown solver {name!r} (CLAD_SOLVER)")


def available():
    """-> (ok, message) without raising."""
    try:
        return get_solver().available()
    except SolverError as ex:
        return False, str(ex)
