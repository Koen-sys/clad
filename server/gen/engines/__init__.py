"""Topology optimisation engine: interface and data (contract 19, section 5). Units: mm, N, MPa. Arrays are indexed [x, y, z]."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np


class EngineError(Exception):
    """A readable failure message for the user."""


@dataclass
class Case:
    name: str
    weight: float
    nodes: np.ndarray            # (K,3) int grid node indices
    forces: np.ndarray           # (K,3) N


@dataclass
class Problem:
    active: np.ndarray           # bool [x,y,z]: cells that may hold material (solid cells included)
    solid: np.ndarray            # bool [x,y,z]: always material, subset of active
    fixed: np.ndarray            # bool [x+1,y+1,z+1]: clamped nodes
    cases: list
    h: float                     # cell size, mm
    origin: np.ndarray           # corner of cell 0,0,0
    E: float
    nu: float
    volfrac: float               # material volume / volume of the active cells (solid counted)
    rmin: float                  # filter radius, mm
    build_dir: str | None = None
    max_iter: int = 80
    start: np.ndarray | None = None


@dataclass
class Outcome:
    density: np.ndarray          # float32 [x,y,z], 0..1, physical (projected) density
    iterations: int
    converged: bool
    compliance: list
    info: dict = field(default_factory=dict)


class Engine:
    name = label = ""
    caps = {"multi_load": False, "overhang": False, "max_cells": 0}

    def available(self) -> tuple[bool, str]:
        raise NotImplementedError

    def estimate_mb(self, cells: int) -> int:
        raise NotImplementedError

    def optimize(self, p: Problem, progress: Callable[[dict], None]) -> Outcome:
        raise NotImplementedError

    def check(self, p: Problem):
        """Refuse what this engine cannot do, before the run starts."""
        if len(p.cases) > 1 and not self.caps["multi_load"]:
            raise EngineError(f"the {self.label} engine takes one load case")
        if p.build_dir and not self.caps["overhang"]:
            raise EngineError(f"the {self.label} engine has no overhang control")
        if int(p.active.sum()) > self.caps["max_cells"]:
            raise EngineError(f"{int(p.active.sum())} cells is too many for the {self.label} engine "
                              f"(at most {self.caps['max_cells']}): use a coarser quality")


def get_engine() -> Engine:
    """The solver of generative runs (one implementation: Clad's own SIMP engine)."""
    from .simp import SimpEngine
    return SimpEngine()
