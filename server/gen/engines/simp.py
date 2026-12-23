"""Engine `simp`: density-based topology optimisation (SIMP) on the regular grid, several load cases, optional overhang control
(contract 19, sections 4.2 and 5). Units: mm, N, MPa; arrays are indexed [x, y, z].

Minimises the weighted mean of the compliances at a given material volume, with the robust formulation of Wang, Lazarov and Sigmund
(2011) so that members have a minimum size. Design variables x are on the active cells that are not solid:
    x -> conic density filter (radius R) -> Heaviside projection (sharpness beta raised in steps) at two thresholds:
           intermediate (eta 0.5):  the design that is returned; the volume target is set on it
           eroded      (eta 0.75):  a thinner version of it; the compliance that is minimised is computed on this one (it is always the
                                    stiffness-wise worst, so there is still one solve per case and iteration)
      -> overhang filter (only with build_dir), on each of the two projected fields -> physical density (solid cells 1, inactive 0)
A member that is too thin disappears in the eroded design, so it carries nothing there and is not built. With eta 0.75 the thinnest
member that survives has the size 2 * p.rmin when R = 2 * p.rmin / 0.882 (from the 1D analysis of the conic filter: a plate, the
least demanding shape; bars come out thicker).

Filter boundary: outside the design space counts as void, so a member lying against the surface needs its full size too. Otherwise the
optimiser puts skins of half a member on the surfaces. Three places are averaged over active cells only (the design mirrored at its
surface), because nothing could be built there with void outside: where the design space itself is thinner than a member; next to
clamped or loaded nodes that no solid cell touches; and, if a completely filled design space would still be cut off from a load after
erosion (a small pad on an edge), next to all loaded (then also all clamped) nodes.
If no connected design comes out this way (small or slender design spaces), the run is repeated with every cell mirrored and a warning
says that skins on the surface may be thinner than the member size. If that fails too the run is refused, naming a volume that works.

Runs of fewer than SHORT_RUN iterations are trial runs: there is no room for the continuation, so they are plain SIMP (filter radius
p.rmin, one threshold, mirrored filter) and warn that the member size is not enforced; their connectivity is checked by the surface
step only.

Cell stiffness is E * (Emin + density^3 (1 - Emin)). Sensitivities are exact (adjoint through every step) and the update is the
optimality-criteria rule with the volume measured on the intermediate physical density.

Overhang filter (Langelaar 2016): layer by layer along build_dir, a cell can be at most as dense as the densest of the five cells below
it (the one straight below and its four face neighbours), which gives 45 degrees. The lowest layer of the design space is the print bed.
It acts after the projection, separately on the eroded and the intermediate field (the eroded result never exceeds the intermediate).
Smooth max/min are used while optimising; the returned density uses exact max/min, so at any threshold no cell is left unsupported.
"""
from __future__ import annotations

import os
from dataclasses import replace

import numpy as np
from scipy import fft, ndimage

from . import Engine, EngineError, Outcome, Problem
from .fea import Grid

PENAL = 3.0
EMIN = 1e-6
ETA = 0.5                          # threshold of the returned (intermediate) design
ETA_ERODED = 0.75                  # threshold of the eroded design the compliance is computed on
SIZE_PER_RADIUS = 0.882            # minimum member size of the intermediate design / filter radius, for ETA_ERODED
# Continuation parameter t = 0..1: beta = 2^(5 t), eroded threshold 0.5 + (ETA_ERODED - 0.5) t (0.5 is plain SIMP, so that the layout
# forms before thin members are punished), and the move limit of the update shrinks. It advances in steps of STEP; a step after which
# the eroded design no longer joins the supports to the loads is taken back and halved (the gradient vanishes in a broken design).
BETA_MAX = 32.0
STEP = 0.2
MIN_STEP = 0.025
SHORT_RUN = 40                     # below this many iterations the member size cannot be promised
MOVES = (0.2, 0.2, 0.15, 0.1, 0.07, 0.05)
# (t, minimum member size reached / requested), from the 1D analysis of the filter: what an unfinished continuation still guarantees
REACHED = ((0.0, 0.0), (0.4, 0.62), (0.6, 0.76), (0.8, 0.91), (1.0, 1.0))
XMIN = 1e-3
TOL_ITER, TOL_FINAL = 1e-3, 1e-5
DENSITY_EVERY = 5


def thin_cells(active: np.ndarray, size: float) -> np.ndarray:
    """Active cells in parts of the design space thinner than `size` cells: not near any ball of that diameter lying inside it (the
    reach of sqrt(3) radii keeps the corners and edges of thick parts out)."""
    r = max(size / 2, 1.0)
    core = ndimage.distance_transform_edt(np.pad(active, 1))[1:-1, 1:-1, 1:-1] >= r
    if not core.any():
        return active.copy()
    return active & (ndimage.distance_transform_edt(~core) > np.sqrt(3) * r)


def near_nodes(active: np.ndarray, solid: np.ndarray, nodes: np.ndarray, radius: float) -> np.ndarray:
    """Active cells within `radius` (cells) of a marked node that no solid cell touches."""
    corners = [(slice(i, i + active.shape[0]), slice(j, j + active.shape[1]), slice(k, k + active.shape[2]))
               for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    held = np.zeros_like(nodes)
    for c in corners:
        held[c] |= solid
    bare = nodes & ~held
    seed = np.zeros_like(active)
    for c in corners:
        seed |= bare[c]
    if not seed.any():
        return seed
    return active & (ndimage.distance_transform_edt(~seed) < radius)


class DensityFilter:
    """Conic weights max(0, radius - distance in cells). The outside of the design space counts as void, except for the `mirror`
    cells, which are averaged over the active cells only."""

    def __init__(self, active: np.ndarray, radius: float, mirror: np.ndarray, workers: int = 4):
        self.active, self.workers = active, workers
        r = int(np.ceil(radius)) - 1
        g = np.mgrid[-r:r + 1, -r:r + 1, -r:r + 1]
        kernel = np.maximum(0.0, radius - np.sqrt((g ** 2).sum(0)))
        self.r = r
        self.size = tuple(fft.next_fast_len(n + 2 * r, True) for n in active.shape)
        self.K = fft.rfftn(kernel, self.size, workers=workers)
        self.norm = np.full(active.shape, kernel.sum())
        if mirror.any():
            self.norm = np.where(mirror, self._convolve(active.astype(float)), self.norm)

    def _convolve(self, v: np.ndarray) -> np.ndarray:
        out = fft.irfftn(fft.rfftn(v, self.size, workers=self.workers) * self.K, self.size, workers=self.workers)
        r = self.r
        return out[tuple(slice(r, r + n) for n in v.shape)].copy()

    def forward(self, x: np.ndarray) -> np.ndarray:
        if not self.r:
            return np.where(self.active, x, 0.0)
        return np.where(self.active, np.clip(self._convolve(np.where(self.active, x, 0.0)) / self.norm, 0.0, 1.0), 0.0)

    def adjoint(self, g: np.ndarray) -> np.ndarray:
        if not self.r:
            return np.where(self.active, g, 0.0)
        return np.where(self.active, self._convolve(np.where(self.active, g, 0.0) / self.norm), 0.0)


def project(v: np.ndarray, beta: float, eta: float = ETA) -> np.ndarray:
    a = np.tanh(beta * eta)
    return (a + np.tanh(beta * (v - eta))) / (a + np.tanh(beta * (1 - eta)))


def project_slope(v: np.ndarray, beta: float, eta: float = ETA) -> np.ndarray:
    return beta / np.cosh(beta * (v - eta)) ** 2 / (np.tanh(beta * eta) + np.tanh(beta * (1 - eta)))


class OverhangFilter:
    """Langelaar's additive-manufacturing filter for one of the six build directions."""

    P = 40.0
    XI0 = 0.5
    EPS = 1e-4
    FLOOR = 1e-6                       # keeps the P-norm and its slope finite

    def __init__(self, active: np.ndarray, solid: np.ndarray, build_dir: str):
        d = str(build_dir).upper()
        if len(d) != 2 or d[0] not in "+-" or d[1] not in "XYZ":
            raise EngineError(f"unknown print direction {build_dir!r} (one of +X -X +Y -Y +Z -Z)")
        self.axis, self.flip = "XYZ".index(d[1]), d[0] == "-"
        self.Q = self.P + np.log(5) / np.log(self.XI0)
        self.active, self.solid = self._turn(active), self._turn(solid)
        self.bed = int(np.argmax(self.active.any((1, 2))))

    def _turn(self, a: np.ndarray) -> np.ndarray:
        a = np.moveaxis(a, self.axis, 0)
        return a[::-1] if self.flip else a

    def _back(self, a: np.ndarray) -> np.ndarray:
        return np.moveaxis(a[::-1] if self.flip else a, 0, self.axis)

    @staticmethod
    def _below(layer: np.ndarray) -> np.ndarray:
        """(5, m, n): for each cell, the values of the five supporting cells in the layer below (0 outside the grid)."""
        p = np.pad(layer, 1)
        return np.stack([p[1:-1, 1:-1], p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])

    def _smax(self, below: np.ndarray):
        s = np.maximum(below, self.FLOOR)
        total = (s ** self.P).sum(0)
        return s, total, total ** (1 / self.Q)

    def forward(self, x: np.ndarray, hard: bool = False) -> np.ndarray:
        """Printed density of x (solid cells 1, inactive 0). hard: exact min/max instead of the smooth ones."""
        x = self._turn(x)
        out = np.zeros_like(x)
        for i in range(self.bed, len(x)):
            if i == self.bed:
                v = x[i]
            else:
                below = self._below(out[i - 1])
                if hard:
                    v = np.minimum(x[i], below.max(0))
                else:
                    top = self._smax(below)[2]
                    d = x[i] - top
                    v = 0.5 * (x[i] + top - np.sqrt(d * d + self.EPS) + np.sqrt(self.EPS))
                    v = np.clip(v, 0.0, 1.0)
            out[i] = np.where(self.solid[i], 1.0, np.where(self.active[i], v, 0.0))
        self.x, self.out = x, out
        return self._back(out)

    def adjoint(self, g: np.ndarray) -> np.ndarray:
        """Turn d/d(printed) into d/dx at the point of the last (smooth) forward call."""
        lam = np.where(self.active & ~self.solid, self._turn(g), 0.0)
        res = np.zeros_like(lam)
        for i in range(len(lam) - 1, self.bed, -1):
            below = self._below(self.out[i - 1])
            s, total, top = self._smax(below)
            d = self.x[i] - top
            slope = d / np.sqrt(d * d + self.EPS)
            res[i] = lam[i] * 0.5 * (1 - slope)
            t = lam[i] * 0.5 * (1 + slope) * (self.P / self.Q) * top / total
            parts = t[None] * s ** (self.P - 1) * (below > self.FLOOR)
            a = np.zeros((lam.shape[1] + 2, lam.shape[2] + 2))
            a[1:-1, 1:-1] += parts[0]
            a[:-2, 1:-1] += parts[1]
            a[2:, 1:-1] += parts[2]
            a[1:-1, :-2] += parts[3]
            a[1:-1, 2:] += parts[4]
            lam[i - 1] += np.where(self.active[i - 1] & ~self.solid[i - 1], a[1:-1, 1:-1], 0.0)
        res[self.bed] = lam[self.bed]
        return self._back(res)

    def unprintable(self) -> int:
        """Active cells that no path of supports reaches (they can never hold material)."""
        reach = np.zeros_like(self.active)
        reach[self.bed] = self.active[self.bed]
        for i in range(self.bed + 1, len(reach)):
            reach[i] = self.solid[i] | (self.active[i] & self._below(reach[i - 1].astype(np.int8)).any(0))
        return int((self.active & ~reach).sum())


class Model:
    """The chain design variables -> physical density -> compliance, with its sensitivities."""

    def __init__(self, p: Problem, mirrored: bool = False):
        self.p = p
        self.active = np.asarray(p.active, bool)
        self.solid = np.asarray(p.solid, bool) & self.active
        self.design = self.active & ~self.solid
        threads = int(os.environ.get("CLAD_GEN_THREADS", 4))
        member = 2 * float(p.rmin) / p.h                                  # cells
        self.short = int(p.max_iter) < SHORT_RUN
        self.radius = max(member / 2, 1.2) if self.short else max(member / SIZE_PER_RADIUS, 1.0)
        fixed = np.array(p.fixed, bool)
        loaded = np.zeros_like(fixed)
        for c in p.cases:
            loaded[tuple(np.asarray(c.nodes, int).reshape(-1, 3).T)] = True
        self.grid = Grid(self.active, p.fixed, p.nu)
        thin = thin_cells(self.active, member)
        none = np.zeros_like(self.solid)
        # mirror next to bare nodes; then next to all loads, then supports too, until a full design space stays attached when eroded
        for solid_loads, solid_fixed in ((self.solid, self.solid), (none, self.solid), (none, none)):
            mirror = self.active if mirrored or self.short else (thin | near_nodes(self.active, solid_loads, loaded, self.radius)
                      | near_nodes(self.active, solid_fixed, fixed, self.radius))
            self.filter = DensityFilter(self.active, self.radius, mirror, threads)
            full = project(self.filter.forward(self.active.astype(float)), BETA_MAX, ETA_ERODED)
            if self.connected(np.where(self.solid, 1.0, full)):
                break
        # one overhang filter per projected field (each remembers its own forward pass)
        self.overhang = OverhangFilter(self.active, self.solid, p.build_dir) if p.build_dir else None
        self.overhang_eroded = OverhangFilter(self.active, self.solid, p.build_dir) if p.build_dir else None
        self.loads = [self.grid.load_vector(c) for c in p.cases]
        w = np.array([c.weight for c in p.cases], float)
        if np.any(w < 0) or not w.sum() > 0:
            raise EngineError("load case weights must be zero or more, with at least one above zero")
        self.weights = w / w.sum()
        self.u = [None] * len(p.cases)
        self.stats = {"cg_iterations_max": 0, "cg_iterations": 0, "unconverged_solves": 0, "fallback_solves": 0, "worst_residual": 0.0}

    def _field(self, x, beta, eta, overhang, hard):
        self.filtered = self.filter.forward(np.where(self.solid, 1.0, x))
        v = project(self.filtered, beta, eta)
        if overhang:
            return overhang.forward(np.where(self.active, v, 0.0), hard)
        return np.where(self.solid, 1.0, np.where(self.active, v, 0.0))

    def physical(self, x: np.ndarray, beta: float, hard: bool = False) -> np.ndarray:
        """The intermediate design: what is returned and what the volume is measured on."""
        return self._field(x, beta, ETA, self.overhang, hard)

    def eroded(self, x: np.ndarray, beta: float, eta: float = ETA_ERODED) -> np.ndarray:
        """The thinned design the compliance is computed on."""
        self.eta = eta
        return self._field(x, beta, eta, self.overhang_eroded, False)

    def chain_back(self, g: np.ndarray, beta: float, eroded: bool = False) -> np.ndarray:
        """d/d(physical) -> d/dx for the intermediate (or eroded) field, at the x of the last physical()/eroded() calls."""
        overhang = self.overhang_eroded if eroded else self.overhang
        g = overhang.adjoint(g) if overhang else np.where(self.design, g, 0.0)
        g = self.filter.adjoint(g * project_slope(self.filtered, beta, self.eta if eroded else ETA))
        return np.where(self.design, g, 0.0)

    def connected(self, rho: np.ndarray) -> bool:
        """Does material above half density (face neighbours) lead from the supports to every load case?"""
        labels = ndimage.label(rho > 0.5)[0][self.active]                 # per active cell
        nodes = self.grid.fine.n                                          # their 8 node ids
        held = np.zeros(labels.max() + 1, bool)
        held[labels[(~self.grid.node_free)[nodes].any(1)]] = True
        held[0] = False
        for c in self.p.cases:
            ids = self.grid.node_index[tuple(np.asarray(c.nodes, int).reshape(-1, 3).T)]
            loaded = np.zeros(self.grid.nn, bool)
            loaded[ids[ids >= 0]] = True
            if not held[labels[loaded[nodes].any(1)]].any():
                return False
        return True

    def compliance(self, rho: np.ndarray, tol: float, strict: bool = True):
        """(compliance per case, d(weighted compliance)/d(rho) on the full grid)."""
        p, grid = self.p, self.grid
        r = rho[self.active]
        grid.update(p.E * p.h * (EMIN + r ** PENAL * (1 - EMIN)))
        energy = np.zeros(grid.ne)
        comp = []
        for j, F in enumerate(self.loads):
            u, info = grid.solve(F, self.u[j], tol=tol, maxit=300, strict=strict)
            self.u[j] = u
            s = self.stats
            s["cg_iterations"] += info["iterations"]
            s["cg_iterations_max"] = max(s["cg_iterations_max"], info["iterations"])
            s["unconverged_solves"] += not info["converged"]
            s["fallback_solves"] += info["fallback"]
            s["worst_residual"] = max(s["worst_residual"], info["residual"])
            comp.append(float(np.vdot(F, u)))
            energy += self.weights[j] * grid.element_energy(u)
        dc = np.zeros(self.active.shape)
        dc[self.active] = -PENAL * r ** (PENAL - 1) * (1 - EMIN) * p.E * p.h * energy
        return comp, dc


def oc_update(model: Model, x, dc, dv, beta, move, target):
    """Optimality-criteria step; the multiplier is searched so that the physical volume meets the target."""
    design = model.design
    xd = x[design]
    g, v = np.maximum(-dc[design], 0.0), np.maximum(dv[design], 0.0)
    ok = v > 1e-30
    ratio = np.where(ok, g / np.where(ok, v, 1.0), 0.0)
    top = float(ratio.max(initial=0))
    bottom = float(ratio[ratio > 0].min(initial=top))
    if not top > 0:
        ratio, top, bottom = np.ones_like(ratio), 1.0, 1.0
    lower, upper = np.maximum(xd - move, XMIN), np.minimum(xd + move, 1.0)
    out = x.copy()

    def excess(loglam):
        step = np.where(ok, np.sqrt(np.minimum(ratio * np.exp(-loglam), 1e12)), 1.0)
        out[design] = np.clip(xd * step, lower, upper)
        return float(model.physical(out, beta)[model.active].sum()) - target

    # The two thresholds make dc / dv span hundreds of decades, so the bracket covers every ratio (small multiplier: much material)
    a, b = max(np.log(max(bottom, 1e-300)) - 1.0, -690.0), min(np.log(top) + 12.0, 690.0)
    fa, fb = excess(a), excess(b)
    if fa <= 0:
        excess(a)
        return out
    if fb >= 0:
        return out
    side = 0
    for _ in range(80):
        c = (a * fb - b * fa) / (fb - fa)                  # regula falsi (Illinois)
        if not a < c < b or _ % 4 == 3:                    # plain bisection now and then: the range is wide
            c = (a + b) / 2
        fc = excess(c)
        if abs(fc) <= 2e-4 * target or b - a < 1e-6:
            break
        if fc > 0:
            a, fa = c, fc
            if side > 0:
                fb /= 2
            side = 1
        else:
            b, fb = c, fc
            if side < 0:
                fa /= 2
            side = -1
    return out


def schedule(t: float, short: bool = False):
    """(beta, eroded threshold, move limit) at continuation parameter t."""
    if short:                                                             # beta 1, 2, 4, 8, 16 in steps of 0.25
        return 16.0 ** t, ETA, float(np.interp(4 * t, range(len(MOVES)), MOVES))
    return BETA_MAX ** t, ETA + (ETA_ERODED - ETA) * t, float(np.interp(t / STEP, range(len(MOVES)), MOVES))


class Unbuildable(EngineError):
    """No connected design with the requested member size at this volume."""


class SimpEngine(Engine):
    name = "simp"
    label = "Clad SIMP"
    caps = {"multi_load": True, "overhang": True, "max_cells": int(os.environ.get("CLAD_GEN_MAX_CELLS", 300000))}

    def available(self) -> tuple[bool, str]:
        return True, ""

    def estimate_mb(self, cells) -> int:
        """Peak resident memory of a run, MB. Upper fit of measurements with 2 load cases: 293 MB at 25k cells, 339 MB (368 with
        overhang control) at 93k, 726 MB at 221k."""
        if isinstance(cells, Problem):
            cells = int(np.asarray(cells.active).sum())
        return int(240 + 2.5e-3 * cells)

    def check(self, p: Problem):
        super().check(p)
        n, ns = int(p.active.sum()), int((p.solid & p.active).sum())
        if not n:
            raise EngineError("the design space has no cells")
        if not p.cases:
            raise EngineError("there is no load case")
        if not np.any(p.fixed):
            raise EngineError("there is no support")
        if not 0 < p.volfrac <= 1:
            raise EngineError(f"the volume fraction {p.volfrac} must be between 0 and 1")
        if ns > p.volfrac * n * 1.001:
            raise EngineError(f"the solid (keep and pad) cells alone are {ns / n:.0%} of the design space, above the volume "
                              f"target of {p.volfrac:.0%}: raise the target or make the keep regions smaller")

    def optimize(self, p: Problem, progress) -> Outcome:
        try:
            return self._either(p, progress)
        except Unbuildable as ex:
            works = self._workable(p, progress)
            advice = (f"a volume fraction of {works:.0%} works, or use a smaller minimum member size" if works else
                      "no higher volume fraction that was tried works either: use a smaller minimum member size or a finer quality")
            raise EngineError(f"{ex}: {advice}") from None

    def _either(self, p: Problem, progress) -> Outcome:
        """With the outside of the design space as void; if that does not join up, with the surface mirrored."""
        try:
            return self._optimize(p, progress)
        except Unbuildable:                                # only full runs raise this
            out = self._optimize(p, progress, mirrored=True)
            out.info["warnings"].append(f"the design space is tight for {2 * p.rmin:.2g} mm members: skins lying on its surface may be "
                                        f"thinner than that (down to about half)")
            out.info["mirrored"] = True
            return out

    def _workable(self, p: Problem, progress) -> float | None:
        """A higher volume fraction that does give a connected design (tried with a short run), or None."""
        tried = p.volfrac
        for f in (1.4 * p.volfrac, 2.0 * p.volfrac, 4.0 * p.volfrac, 0.8):
            f = min(np.ceil(f * 20) / 20, 0.9)
            if f <= tried + 1e-9:
                continue
            tried = f
            try:
                self._either(replace(p, volfrac=float(f), max_iter=min(int(p.max_iter), 60), start=None),
                             lambda d: progress({**d, "density": None}))
                return float(f)
            except EngineError:
                pass
        return None

    def _optimize(self, p: Problem, progress, mirrored: bool = False) -> Outcome:
        self.check(p)
        m = Model(p, mirrored)
        active, design = m.active, m.design
        n, ns = int(active.sum()), int(m.solid.sum())
        target = p.volfrac * n
        max_iter = max(1, int(p.max_iter))
        warnings = []
        if m.overhang:
            lost = m.overhang.unprintable()
            if lost:
                warnings.append(f"{lost} cells of the design space cannot be printed without support in direction {p.build_dir}")
        nd = int(design.sum())
        level = float(np.clip((target - ns) / max(nd, 1), XMIN, 1.0))
        x = np.where(m.solid, 1.0, np.where(active, level, 0.0))
        t = 0.0
        if p.start is not None:
            start = np.asarray(p.start, float)
            if start.shape != active.shape:
                raise EngineError("the starting density does not match the grid")
            x = np.where(design, np.clip(0.9 * start + 0.1 * level, XMIN, 1.0), x)
            t = 2 * STEP
        first_step = 0.25 if m.short else STEP
        period = max(1 if m.short else 5, int(max_iter * 0.65 * first_step))
        since, history, change, converged, it = 0, [], 1.0, False, 0
        step, reverts, good = first_step, 0, None                               # good: last (x, t) whose eroded design held together
        for it in range(1, max_iter + 1):
            beta, eta, move = schedule(t, m.short)
            rho, thinned = m.physical(x, beta), m.eroded(x, beta, eta)
            comp, dc = m.compliance(thinned, TOL_ITER, strict=False)       # a passing disconnection must not stop the run
            obj = float(np.dot(m.weights, comp))
            history.append(obj)
            volume = float(rho[active].sum()) / n
            progress({"iteration": it, "max_iter": max_iter, "compliance": obj, "volume": volume, "change": float(change),
                      "density": rho.astype(np.float32) if it == 1 or it % DENSITY_EVERY == 0 else None})
            if not nd:
                converged = True
                break
            last = t >= 1.0
            if last and since >= 5 and abs(volume - p.volfrac) < 0.01 * p.volfrac and m.connected(thinned):
                tail = history[-5:]
                if change < 0.01 or (max(tail) - min(tail) < (2e-3 if m.short else 5e-3) * obj and change <= move * 1.001):
                    converged = True
                    break
            if not m.short and (since >= period or (not last and change < 0.01 and since >= 3)):
                if m.connected(thinned):
                    if not last:
                        good = (x.copy(), t)
                        t, since = min(t + step, 1.0), 0
                        beta, eta, move = schedule(t)
                        rho, thinned = m.physical(x, beta), m.eroded(x, beta, eta)
                        _, dc = m.compliance(thinned, TOL_ITER, strict=False)
                elif good is not None and step / 2 >= MIN_STEP:
                    x, t = good[0].copy(), good[1]
                    step, since, reverts = step / 2, 0, reverts + 1
                    continue
                elif not last and good is None:
                    t, since = min(t + step, 1.0), 0                      # nothing has held yet: go on, the check at the end decides
                    continue
            dc_x = m.chain_back(dc, beta, eroded=True)
            dv_x = m.chain_back(active.astype(float), beta)
            new = oc_update(m, x, dc_x, dv_x, beta, move, target)
            change = float(np.abs(new - x)[design].max(initial=0))
            x = new
            since += 1
            if m.short and not last and (since >= period or (change < 0.01 and since >= 3)):
                t, since = min(t + first_step, 1.0), 0
        beta, eta, _ = schedule(t, m.short)
        holds = not nd or m.connected(m.eroded(x, beta, eta))
        if not holds and good is not None and not m.short:
            x, t = good[0], good[1]
            beta, eta, _ = schedule(t, m.short)
            holds = True
        reached = float(np.interp(t, *zip(*REACHED)))
        too_thin = reverts > 0 and reached < 0.9 and not m.short
        # trial runs are left to the surface step, which closes gaps of a cell and refuses a result that does not reach a load
        if not m.short and (not holds or too_thin or not m.connected(m.physical(x, beta, hard=True))):
            raise Unbuildable(f"members of at least {2 * p.rmin:.2g} mm cannot join the supports to the loads with {p.volfrac:.0%} of "
                              f"the design space")
        if m.short:
            reached = 0.0
            warnings.append(f"the smallest member size is not enforced with fewer than {SHORT_RUN} iterations")
        elif nd and t < 1.0:
            warnings.append(f"the smallest member size is only partly enforced (about {reached * 2 * p.rmin:.2g} of {2 * p.rmin:.2g} mm): "
                            + ("raise the volume fraction or use a smaller minimum member size" if reverts else "allow more iterations"))
        rho = m.physical(x, beta, hard=True)
        comp, _ = m.compliance(rho, TOL_FINAL)
        obj = float(np.dot(m.weights, comp))
        values = rho[active]
        volume = float(values.sum()) / n
        grey = float(((values > 0.1) & (values < 0.9)).mean())
        if abs(volume - p.volfrac) > 0.01 * p.volfrac:
            warnings.append(f"the volume fraction is {volume:.3f} instead of {p.volfrac:.3f}")
        if m.stats["unconverged_solves"]:
            warnings.append(f"{m.stats['unconverged_solves']} linear solves did not reach their tolerance "
                            f"(worst relative residual {m.stats['worst_residual']:.2g})")
        out = rho.astype(np.float32)
        progress({"iteration": it, "max_iter": max_iter, "compliance": history[-1], "volume": volume, "change": float(change), "density": out})
        info = {"objective": obj, "eroded_objective": history[-1], "history": history, "filter_radius_cells": m.radius, "volume_fraction": volume, "grey_fraction": grey, "beta": beta,
                "member_reached": reached * 2 * p.rmin,
                "cells": n, "solid_cells": ns, "warnings": warnings, **m.stats}
        return Outcome(out, it, converged, comp, info)
