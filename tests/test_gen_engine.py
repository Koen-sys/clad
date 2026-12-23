"""Solver of generative design (contract 19, sections 11 and 12): the FEA against theory and a direct solve, and the optimiser.

Run with -s to see the error figures (each test prints them). Units: mm, N, MPa."""
from __future__ import annotations

import numpy as np
import pytest
import scipy.sparse as sp
from scipy import ndimage
from scipy.sparse.linalg import spsolve

from server.gen.engines import Case, EngineError, Problem, get_engine
from server.gen.engines import fea, simp

E0, NU = 2000.0, 0.3
OFFSETS = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])


# ---------------------------------------------------------------- an independent finite element code (reference for the solver)
def reference_ke(nu: float, h: float) -> np.ndarray:
    """H8 stiffness of a cube of edge h for E = 1, written independently of fea.py (tensor form, Lame constants)."""
    lam, mu = nu / ((1 + nu) * (1 - 2 * nu)), 1 / (2 * (1 + nu))
    signs = 2 * OFFSETS - 1
    K = np.zeros((8, 3, 8, 3))
    for q in np.array(np.meshgrid(*[[-1, 1]] * 3, indexing="ij")).reshape(3, -1).T / np.sqrt(3):
        dN = np.array([[s[i] / 8 * np.prod([1 + s[j] * q[j] for j in range(3) if j != i]) for i in range(3)] for s in signs]) * 2 / h
        for a in range(8):
            for b in range(8):
                K[a, :, b, :] += (lam * np.outer(dN[a], dN[b]) + mu * np.outer(dN[b], dN[a]) + mu * np.eye(3) * (dN[a] @ dN[b])) * (h / 2) ** 3
    return K.reshape(24, 24)


def assemble(active, E_cells, nu, h):
    """Global matrix over all nodes of the box, and the 3-DOF numbering used."""
    nshape = tuple(s + 1 for s in active.shape)
    ids = np.arange(np.prod(nshape)).reshape(nshape)
    cells = np.argwhere(active)
    nodes = np.stack([ids[tuple((cells + o).T)] for o in OFFSETS], 1)
    dof = (3 * nodes[:, :, None] + np.arange(3)).reshape(-1, 24)
    K = reference_ke(nu, h)[None] * np.asarray(E_cells)[active][:, None, None]
    n = 3 * ids.size
    return sp.csr_matrix((K.ravel(), (np.repeat(dof, 24, 1).ravel(), np.tile(dof, (1, 24)).ravel())), shape=(n, n))


def direct_solve(active, E_cells, fixed, case, nu, h):
    """(all box nodes, 3) displacement by a sparse direct solve."""
    K = assemble(active, E_cells, nu, h)
    nshape = fixed.shape
    F = np.zeros(nshape + (3,))
    np.add.at(F, tuple(np.asarray(case.nodes).T), case.forces)
    free = np.flatnonzero((K.diagonal() > 0) & ~np.repeat(fixed.ravel(), 3))
    u = np.zeros(F.size)
    u[free] = spsolve(K[free][:, free].tocsc(), F.ravel()[free])
    return u.reshape(F.shape)


def full_field(node_index, u):
    out = np.zeros(node_index.shape + (3,))
    out[node_index >= 0] = u[node_index[node_index >= 0]]
    return out


# ---------------------------------------------------------------- helpers
def clamp_x0(nx, ny, nz):
    fx = np.zeros((nx + 1, ny + 1, nz + 1), bool)
    fx[0] = True
    return fx


def end_face(nx, ny, nz):
    """Nodes of the face x = max with their area weights (sum 1)."""
    j, k = np.meshgrid(np.arange(ny + 1), np.arange(nz + 1), indexing="ij")
    w = np.ones(j.shape)
    w[[0, -1], :] /= 2
    w[:, [0, -1]] /= 2
    nodes = np.stack([np.full(j.size, nx), j.ravel(), k.ravel()], 1)
    return nodes, w.ravel() / w.sum()


def end_shear(nx, ny, nz, total, axis=2, name="tip"):
    nodes, w = end_face(nx, ny, nz)
    F = np.zeros((len(nodes), 3))
    F[:, axis] = total * w
    return Case(name, 1.0, nodes, F)


def beam(L, b, H, h, case_of, nu=NU, tol=1e-8):
    """Clamped beam along x, section b (y) x H (z). Returns (grid, u field on all box nodes, cell stresses on the box, info)."""
    nx, ny, nz = round(L / h), round(b / h), round(H / h)
    act = np.ones((nx, ny, nz), bool)
    grid = fea.Grid(act, clamp_x0(nx, ny, nz), nu)
    grid.update(E0 * h)
    u, info = grid.solve(grid.load_vector(case_of(nx, ny, nz)), tol=tol, maxit=500)
    stress = fea.cell_stress(grid, u, E0, nu, h).reshape(nx, ny, nz, 6)
    return grid, full_field(grid.node_index, u), stress, info


# ---------------------------------------------------------------- FEA against theory
def test_element_rigid_modes_and_reference():
    KE = fea.element_stiffness(NU)
    x = OFFSETS - 0.5
    modes = [np.tile(e, (8, 1)) for e in np.eye(3)] + [np.cross(e, x) for e in np.eye(3)]
    energy = max(abs(m.ravel() @ KE @ m.ravel()) for m in modes)
    assert np.sum(np.linalg.eigvalsh(KE) < 1e-9) == 6
    diff = np.abs(KE - reference_ke(NU, 1.0)).max() / np.abs(KE).max()
    size = np.abs(2.5 * KE - reference_ke(NU, 2.5)).max() / np.abs(KE).max()
    print(f"\n[element] rigid mode energy {energy:.1e}, difference from the independent element {diff:.1e} (edge 2.5: {size:.1e})")
    assert energy < 1e-12 and diff < 1e-12 and size < 1e-12


def test_patch_uniaxial():
    """(a) solver: tension with nu = 0 is exact with a clamped face. (b) nu = 0.3: a linear field is reproduced, stresses exact."""
    h, sig = 0.7, 5.0
    n = (24, 12, 10)                                                      # large enough for the multigrid
    grid, u, stress, info = beam(n[0] * h, n[1] * h, n[2] * h, h, lambda *s: end_shear(*s, total=sig * s[1] * s[2] * h * h, axis=0),
                                 nu=0.0, tol=1e-10)
    exact = np.zeros_like(u)
    exact[..., 0] = sig / E0 * h * np.arange(n[0] + 1)[:, None, None]
    err_u = np.abs(u - exact).max() / exact.max()
    err_s = max(np.abs(stress[..., 0] - sig).max(), np.abs(stress[..., 1:]).max()) / sig
    print(f"\n[patch, solver nu=0] {grid.ndof} DOF: displacement error {err_u:.1e}, stress error {err_s:.1e}")
    assert len(grid.levels) > 1 and err_u < 1e-7 and err_s < 1e-7

    act = np.ones((5, 4, 3), bool)
    K = assemble(act, np.full(act.shape, E0), NU, h)
    xyz = np.stack(np.meshgrid(*[np.arange(s + 1) * h for s in act.shape], indexing="ij"), -1)
    lin = xyz * (sig / E0) * np.array([1, -NU, -NU])
    boundary = np.zeros(xyz.shape[:3], bool)
    for a in range(3):
        side = np.moveaxis(boundary, a, 0)
        side[0] = side[-1] = True
    bd = np.repeat(boundary.ravel(), 3)
    v = lin.ravel().copy()
    v[~bd] = spsolve(K[~bd][:, ~bd].tocsc(), -K[~bd][:, bd] @ v[bd])
    err_i = np.abs(v - lin.ravel()).max() / np.abs(lin).max()
    grid = fea.Grid(act, clamp_x0(*act.shape), NU)
    stress = fea.cell_stress(grid, lin[grid.node_index >= 0], E0, NU, h)
    err_s = max(np.abs(stress[:, 0] - sig).max(), np.abs(stress[:, 1:]).max()) / sig
    print(f"[patch, nu=0.3] interior displacement error {err_i:.1e}, stress error {err_s:.1e}")
    assert err_i < 1e-10 and err_s < 1e-10


def test_cantilever_against_timoshenko():
    L, b, H, P = 40.0, 4.0, 8.0, 10.0
    I = b * H ** 3 / 12
    kappa = 10 * (1 + NU) / (12 + 11 * NU)
    theory = P * L ** 3 / (3 * E0 * I) + P * L / (kappa * E0 / (2 * (1 + NU)) * b * H)
    errors = []
    for h in (2.0, 1.0, 0.5):
        _, u, _, info = beam(L, b, H, h, lambda *s: end_shear(*s, total=-P))
        tip = -u[-1, :, :, 2].mean()
        errors.append(tip / theory - 1)
        print(f"\n[timoshenko] {round(H / h)} cells of height: tip {tip:.5f} mm, theory {theory:.5f} mm, error {errors[-1]:+.2%}, "
              f"{info['iterations']} iterations", end="")
    print()
    assert abs(errors[1]) < 0.05 and abs(errors[2]) < 0.05
    assert abs(errors[2]) < abs(errors[1]) < abs(errors[0])


def test_bending_stress():
    L, b, H, P = 40.0, 4.0, 8.0, 10.0
    I = b * H ** 3 / 12
    for h in (1.0, 0.5):
        _, _, stress, _ = beam(L, b, H, h, lambda *s: end_shear(*s, total=-P))
        nx, nz = stress.shape[0], stress.shape[2]
        x = (np.arange(nx) + 0.5) * h
        z = (np.arange(nz) + 0.5) * h - H / 2
        sel = (x > 0.25 * L) & (x < 0.75 * L)
        theory = P * (L - x[sel])[:, None, None] * z[None, None, :] / I          # downward load: tension on top
        got = stress[sel, :, :, 0]
        outer = np.abs(got[:, :, [0, -1]] - theory[:, :, [0, -1]]).max() / np.abs(theory).max()
        worst = np.abs(got - theory).max() / np.abs(theory).max()
        print(f"\n[bending stress] {nz} cells of height: outer fibre error {outer:.2%}, worst cell {worst:.2%} of the peak "
              f"{np.abs(theory).max():.3f} MPa", end="")
        assert outer < 0.05
    print()


def test_torsion_square_bar():
    a, L, T = 8.0, 40.0, 100.0                                            # N mm
    G = E0 / (2 * (1 + NU))
    theory = T / (G * 0.1406 * a ** 4)                                    # twist per mm
    errors = []

    def torque(nx, ny, nz):
        nodes, w = end_face(nx, ny, nz)
        r = nodes[:, 1:] * (a / ny) - a / 2
        F = np.zeros((len(nodes), 3))
        F[:, 1], F[:, 2] = -r[:, 1] * w, r[:, 0] * w
        F *= T / np.sum(r[:, 0] * F[:, 2] - r[:, 1] * F[:, 1])
        return Case("t", 1.0, nodes, F)

    for h in (2.0, 1.0, 0.5):
        _, u, _, info = beam(L, a, a, h, torque)
        r = np.arange(u.shape[1]) * h - a / 2
        y, z = np.meshgrid(r, r, indexing="ij")

        def angle(x):
            s = u[round(x / h)]
            return np.sum(y * s[..., 2] - z * s[..., 1]) / np.sum(y * y + z * z)

        rate = (angle(0.75 * L) - angle(0.25 * L)) / (0.5 * L)
        errors.append(rate / theory - 1)
        print(f"\n[torsion] {round(a / h)} cells across: twist {rate:.4e} rad/mm, theory {theory:.4e}, error {errors[-1]:+.2%}", end="")
    print()
    assert abs(errors[1]) < 0.06 and abs(errors[2]) < 0.03
    assert abs(errors[2]) < abs(errors[1]) < abs(errors[0])


@pytest.mark.parametrize("field", ["uniform", "random", "structure"])
def test_pcg_against_direct(field):
    nx, ny, nz = 25, 11, 9                                                # odd sizes
    act = np.ones((nx, ny, nz), bool)
    act[10:15, :, 6:] = False
    rng = np.random.default_rng(3)
    if field == "uniform":
        rho = np.ones(act.shape)
    elif field == "random":
        rho = np.where(rng.random(act.shape) < 0.5, 1.0, rng.random(act.shape) * 0.3)
    else:                                                                 # two skins and a few ribs in void, like a finished design
        rho = np.zeros(act.shape)
        rho[:, :, :2] = rho[:, :, 4:6] = 1
        rho[::6] = 1
        rho[-1] = 1
    E = E0 * (simp.EMIN + rho ** 3 * (1 - simp.EMIN))
    h = 0.8
    fixed = clamp_x0(nx, ny, nz)
    case = end_shear(nx, ny, 1, total=-20.0)
    us, info = fea.solve(act, E, fixed, [case], h, NU, tol=1e-8)
    ref = direct_solve(act, E, fixed, case, NU, h)
    u = full_field(info["node_index"], us[0])
    used = info["node_index"] >= 0
    err = np.linalg.norm((u - ref)[used]) / np.linalg.norm(ref[used])
    F = np.zeros(ref.shape)
    np.add.at(F, tuple(case.nodes.T), case.forces)
    err_c = abs(np.vdot(F, u) / np.vdot(F, ref) - 1)
    loose = fea.solve(act, E, fixed, [case], h, NU, tol=simp.TOL_ITER)[0][0]
    err_loose = abs(np.vdot(F, full_field(info["node_index"], loose)) / np.vdot(F, ref) - 1)
    print(f"\n[pcg vs spsolve, {field}] levels {info['levels']}, {info['iterations'][0]} iterations: displacement error {err:.1e}, "
          f"compliance error {err_c:.1e} (at the optimiser's tolerance {simp.TOL_ITER}: {err_loose:.1e})")
    assert len(info["levels"]) > 1 and info["converged"]
    assert err < 1e-3 and err_c < 1e-3


# ---------------------------------------------------------------- FEA robustness
def test_small_grid_one_level_and_void_nodes():
    act = np.zeros((5, 3, 3), bool)
    act[:, 0] = True                                                      # most box nodes belong to no active cell
    fixed = clamp_x0(5, 3, 3)
    case = Case("c", 1.0, np.array([[5, 0, 0], [5, 1, 3]]), np.array([[0, 0, -1.0], [0, 0, -1.0]]))
    us, info = fea.solve(act, np.full(act.shape, E0), fixed, [case], 1.0, NU)
    ref = direct_solve(act, np.full(act.shape, E0), fixed, case, NU, 1.0)
    assert len(info["levels"]) == 1 and info["converged"]
    assert (info["node_index"] < 0).sum() > 0 and len(us[0]) == (info["node_index"] >= 0).sum()
    assert np.abs(full_field(info["node_index"], us[0]) - ref).max() < 1e-6 * np.abs(ref).max()


def test_loose_parts_and_hinges():
    act = np.zeros((12, 4, 4), bool)
    act[:5] = True
    act[7:] = True                                                        # a piece that touches nothing
    fixed = clamp_x0(12, 4, 4)
    held = Case("held", 1.0, np.array([[5, 2, 2]]), np.array([[0, 0, -1.0]]))
    us, info = fea.solve(act, np.full(act.shape, E0), fixed, [held], 1.0, NU)
    u = full_field(info["node_index"], us[0])
    assert info["converged"] and info["floating_nodes"] > 0 and np.all(u[7:] == 0) and u[5, 2, 2, 2] < 0
    with pytest.raises(EngineError, match="not held"):
        fea.solve(act, np.full(act.shape, E0), fixed, [Case("x", 1.0, np.array([[12, 2, 2]]), np.array([[0, 0, -1.0]]))], 1.0, NU)
    with pytest.raises(EngineError, match="no material"):
        fea.solve(act, np.full(act.shape, E0), fixed, [Case("x", 1.0, np.array([[6, 2, 2]]), np.array([[0, 0, -1.0]]))], 1.0, NU)

    act = np.zeros((2, 2, 1), bool)                                       # two cubes sharing one edge: a hinge
    act[0, 0, 0] = act[1, 1, 0] = True
    case = Case("x", 1.0, np.array([[2, 2, 0]]), np.array([[1.0, -1.0, 0.0]]))
    with pytest.raises(EngineError, match="barely connected"):
        fea.solve(act, np.full(act.shape, E0), clamp_x0(2, 2, 1), [case], 1.0, NU)


def test_solver_reports_missed_tolerance():
    act = np.ones((24, 10, 10), bool)
    grid = fea.Grid(act, clamp_x0(24, 10, 10), NU)
    grid.update(E0)
    F = grid.load_vector(end_shear(24, 10, 10, total=-1.0))
    _, info = grid.solve(F, tol=1e-9, maxit=2)
    assert not info["converged"] and info["fallback"] and info["residual"] > 1e-9
    with pytest.raises(EngineError, match="could not be solved"):
        grid.solve(F, tol=1e-9, maxit=0)


# ---------------------------------------------------------------- optimiser
def problem(shape, cases, volfrac, rmin=1.5, max_iter=60, build=None, solid=None, active=None, fixed=None):
    active = np.ones(shape, bool) if active is None else active
    solid = np.zeros(shape, bool) if solid is None else solid
    fixed = clamp_x0(*shape) if fixed is None else fixed
    return Problem(active, solid, fixed, cases, 1.0, np.zeros(3), E0, NU, volfrac, rmin, build, max_iter)


def line_load(nx, ys, k, force, name="c"):
    nodes = np.array([[nx, j, k] for j in ys])
    return Case(name, 1.0, nodes, np.tile(np.asarray(force, float) / len(nodes), (len(nodes), 1)))


def run(p):
    seen = []
    out = get_engine().optimize(p, seen.append)
    return out, seen


def compliance_of(p, density, case):
    E = E0 * (simp.EMIN + np.asarray(density, float) ** 3 * (1 - simp.EMIN))
    us, info = fea.solve(p.active, E, p.fixed, [case], p.h, p.nu)
    F = np.zeros((info["node_index"] >= 0).sum() * 3).reshape(-1, 3)
    np.add.at(F, info["node_index"][tuple(case.nodes.T)], case.forces)
    return float(np.vdot(F, us[0]))


@pytest.mark.parametrize("build", [None, "+Z", "-Y"])
def test_sensitivities_against_finite_differences(build):
    shape = (7, 5, 6)
    act = np.ones(shape, bool)
    act[5:, :, 4:] = False
    solid = np.zeros(shape, bool)
    solid[6, :, 0] = True
    cases = [line_load(7, range(6), 1, (0, 0, -5), "a"), line_load(7, range(6), 0, (0, 3, 0), "b")]
    cases[1].weight = 0.5
    m = simp.Model(problem(shape, cases, 0.4, build=build, active=act, solid=solid))
    x = np.where(m.design, np.random.default_rng(5).uniform(0.2, 0.9, shape), np.where(m.solid, 1.0, 0.0))
    beta = 4.0

    def values(x):
        comp, _ = m.compliance(m.eroded(x, beta), 1e-11)
        return np.dot(m.weights, comp), m.physical(x, beta)[m.active].sum()

    m.physical(x, beta)
    _, dc = m.compliance(m.eroded(x, beta), 1e-11)
    dc_x, dv_x = m.chain_back(dc, beta, eroded=True), m.chain_back(m.active.astype(float), beta)
    assert np.all(dc_x[~m.design] == 0)
    cells = np.argwhere(m.design)
    rng = np.random.default_rng(6)
    order = np.argsort(-np.abs(dc_x[m.design]))
    picks = np.concatenate([order[:6], rng.choice(order[6:], 10, replace=False)])
    worst_c = worst_v = 0.0
    for c in cells[picks]:
        d = np.zeros(shape)
        d[tuple(c)] = 1e-5
        (cp, vp), (cm, vm) = values(x + d), values(x - d)
        worst_c = max(worst_c, abs((cp - cm) / 2e-5 - dc_x[tuple(c)]) / np.abs(dc_x).max())
        worst_v = max(worst_v, abs((vp - vm) / 2e-5 - dv_x[tuple(c)]) / np.abs(dv_x).max())
    print(f"\n[finite differences, build {build}] worst error: compliance {worst_c:.1e}, volume {worst_v:.1e} (of the largest slope)")
    assert worst_c < 1e-4 and worst_v < 1e-4


def test_volume_solid_inactive_and_binary():
    shape = (30, 7, 15)                                                   # odd
    act = np.ones(shape, bool)
    act[14:, :, 9:] = False                                               # an L shape
    solid = np.zeros(shape, bool)
    solid[-2:, :, :2] = True
    p = problem(shape, [line_load(30, range(8), 1, (0, 0, -50))], 0.3, active=act, solid=solid)
    out, seen = run(p)
    rho = out.density
    assert rho.dtype == np.float32 and rho.shape == shape
    assert np.all(rho[solid] == 1) and np.all(rho[~act] == 0) and rho.min() >= 0 and rho.max() <= 1
    vol = rho[act].mean()
    print(f"\n[volume] {vol:.4f} for 0.3000, grey {out.info['grey_fraction']:.2%}, {out.iterations} iterations, converged {out.converged}")
    assert abs(vol / 0.3 - 1) < 0.01 and out.info["grey_fraction"] < 0.08 and not out.info["warnings"]
    assert {"iteration", "max_iter", "compliance", "volume", "change", "density"} <= set(seen[0])
    assert seen[0]["density"] is not None and seen[1]["density"] is None and seen[-1]["density"] is not None

    lap = problem(shape, p.cases, 0.4, active=act, solid=solid, max_iter=30)    # warm start with more material
    lap.start = out.density
    out2, _ = run(lap)
    print(f"[warm start] volume {out2.density[act].mean():.4f} for 0.4, compliance {out2.compliance[0]:.2f} after {out.compliance[0]:.2f}")
    assert abs(out2.density[act].mean() / 0.4 - 1) < 0.01 and out2.compliance[0] < out.compliance[0]


def test_refusals():
    case = line_load(8, range(5), 0, (0, 0, -1))
    solid = np.zeros((8, 4, 4), bool)
    solid[:5] = True
    with pytest.raises(EngineError, match="above the volume"):
        run(problem((8, 4, 4), [case], 0.3, solid=solid))
    with pytest.raises(EngineError, match="no support"):
        run(problem((8, 4, 4), [case], 0.3, fixed=np.zeros((9, 5, 5), bool)))
    with pytest.raises(EngineError, match="print direction"):
        run(problem((8, 4, 4), [case], 0.3, build="up"))
    assert get_engine().available()[0] and get_engine().estimate_mb(90000) > get_engine().estimate_mb(25000)


def test_mirrored_problem_gives_mirrored_result():
    shape = (24, 8, 12)
    a, _ = run(problem(shape, [line_load(24, range(0, 4), 0, (0, 2, -10))], 0.3, max_iter=40))
    b, _ = run(problem(shape, [line_load(24, range(5, 9), 0, (0, -2, -10))], 0.3, max_iter=40))
    diff = np.abs(a.density - b.density[:, ::-1]).mean()
    print(f"\n[mirror] mean difference {diff:.1e}, compliance {a.compliance[0]:.4f} / {b.compliance[0]:.4f}")
    assert diff < 0.01 and abs(a.compliance[0] / b.compliance[0] - 1) < 0.01


def test_two_cases_beat_one_on_the_second():
    shape = (24, 8, 12)
    down = line_load(24, range(9), 0, (0, 0, -10), "down")
    side = line_load(24, range(9), 12, (0, 10, 0), "side")
    one, _ = run(problem(shape, [down], 0.25, max_iter=50))
    two, _ = run(problem(shape, [down, side], 0.25, max_iter=50))
    p = problem(shape, [down, side], 0.25)
    c1, c2 = compliance_of(p, one.density, side), compliance_of(p, two.density, side)
    print(f"\n[two cases] second case compliance: designed for one case {c1:.2f}, for both {c2:.2f}")
    assert len(two.compliance) == 2 and c2 < 0.8 * c1


def unsupported(rho, axis, flip, t):
    a = np.moveaxis(rho > t, axis, 0)
    a = a[::-1] if flip else a
    below = np.pad(a[:-1], ((0, 0), (1, 1), (1, 1)))
    sup = below[:, 1:-1, 1:-1] | below[:, :-2, 1:-1] | below[:, 2:, 1:-1] | below[:, 1:-1, :-2] | below[:, 1:-1, 2:]
    return int((a[1:] & ~sup).sum())


def test_overhang():
    shape = (24, 8, 16)
    case = [line_load(24, range(9), 16, (0, 0, -20))]                     # load along the top: a free design overhangs
    free, _ = run(problem(shape, case, 0.25, max_iter=50))
    before = unsupported(free.density, 2, False, 0.5)
    out, _ = run(problem(shape, case, 0.25, max_iter=50, build="+Z"))
    after = [unsupported(out.density, 2, False, t) for t in (0.1, 0.3, 0.5, 0.7, 0.9)]
    vol = out.density.mean()
    print(f"\n[overhang +Z] unsupported cells: free design {before}, with the filter {after}; volume {vol:.4f} for 0.25, "
          f"compliance {out.compliance[0]:.2f} (free {free.compliance[0]:.2f}), grey {out.info['grey_fraction']:.2%}")
    assert before > 0 and after == [0] * 5
    assert abs(vol / 0.25 - 1) < 0.01
    down, _ = run(problem(shape, case, 0.25, max_iter=40, build="-X"))
    assert unsupported(down.density, 0, True, 0.5) == 0


def test_two_bar_truss():
    """A force at distance L from a wall of height 2L: the optimum is two bars at 45 degrees with compliance 4 P^2 L^2 / (E V).
    The volumes allow bars of at least the member size (3 cells): two bars of width w fill about 6 w percent of this box."""
    L, P = 24, 10.0
    shape = (L, 2, 2 * L)
    load = line_load(L, range(3), L, (0, 0, -P))
    for vf in (0.2, 0.3):
        out, _ = run(problem(shape, [load], vf, max_iter=80))
        rho = out.density.astype(float)
        V = vf * np.prod(shape)
        theory = 4 * P ** 2 * L ** 2 / (E0 * V)
        z = np.abs(np.arange(shape[2]) + 0.5 - L)
        x = np.arange(shape[0]) + 0.5
        solid = rho > 0.5
        mean_z = (solid * z).sum((1, 2)) / np.maximum(solid.sum((1, 2)), 1)
        mid = (x > 0.2 * L) & (x < 0.8 * L)
        slope = np.polyfit(x[mid], mean_z[mid], 1)[0]
        angle = np.degrees(np.arctan(-slope))
        ratio = out.compliance[0] / theory
        print(f"\n[two-bar, volume {vf}] bar angle {angle:.1f} deg (45), compliance {out.compliance[0]:.3f}, "
              f"truss theory {theory:.3f}, ratio {ratio:.2f}", end="")
        assert solid.any((1, 2)).all() and 40 < angle < 50 and 0.8 < ratio < 1.35
    print()


def thickness(mat):
    """Diameter (voxels) of the largest ball inside the material that covers each voxel (distance transform and opening)."""
    d = ndimage.distance_transform_edt(np.pad(mat, 1))[1:-1, 1:-1, 1:-1]
    out = np.zeros(mat.shape)
    for r in np.arange(1.0, d.max() + 0.25, 0.5):
        out[mat & (ndimage.distance_transform_edt(~(d >= r)) < r - 1e-6)] = 2 * r - 1
    return out


def neck(mat, ends):
    """Diameter (voxels) of the largest ball that can travel inside the material from the first end region to all the others."""
    d = ndimage.distance_transform_edt(np.pad(mat, 1))[1:-1, 1:-1, 1:-1]
    best = 0.0
    for r in np.arange(1.0, d.max() + 0.25, 0.5):
        lab = ndimage.label(d >= r)[0]
        first = np.unique(lab[ends[0] & (lab > 0)])
        if not all(np.isin(lab[e & (lab > 0)], first).any() for e in ends[1:]):
            break
        best = 2 * r - 1
    return best


@pytest.mark.parametrize("rmin,volfrac", [(2.0, 0.2), (2.5, 0.3)])
def test_minimum_member_size(rmin, volfrac):
    shape = (40, 16, 24)
    solid = np.zeros(shape, bool)
    solid[:2] = True                                                       # pads at the wall and under the load
    solid[-2:, :, :3] = True
    p = problem(shape, [line_load(40, range(17), 0, (0, 0, -20))], volfrac, rmin=rmin, max_iter=80, solid=solid)
    out, _ = run(p)
    member = 2 * rmin                                                      # cells
    fine = ndimage.zoom(out.density.astype(float), 2, order=1, mode="nearest", grid_mode=True) >= 0.5
    pads = np.repeat(np.repeat(np.repeat(solid, 2, 0), 2, 1), 2, 2)
    size = thickness(fine)[fine & ~pads] / 2 / member
    ends = [np.zeros_like(fine), np.zeros_like(fine)]
    reach = int(2 * member)                                                # end regions deep enough for a member-size ball
    ends[0][:reach] = True
    ends[1][-reach:, :, :reach] = True
    assert neck(np.ones_like(fine), ends) >= 2 * member - 1                 # the measure itself does not limit the result
    narrowest = neck(fine, ends) / 2 / member
    thin, very_thin = float((size < 0.8).mean()), float((size < 0.5).mean())
    print(f"\n[member {member:g} cells, volume {volfrac}] narrowest passage {narrowest:.2f}, free material: 1st percentile "
          f"{np.percentile(size, 1):.2f}, minimum {size.min():.2f}, below 0.8: {thin:.1%}, below 0.5: {very_thin:.1%} "
          f"(all in members); compliance {out.compliance[0]:.2f}, grey {out.info['grey_fraction']:.1%}")
    assert narrowest >= 0.85 and very_thin < 0.05


def test_unbuildable_member_size_is_refused():
    shape = (48, 6, 24)
    with pytest.raises(EngineError, match="cannot join.*volume fraction of [0-9]+% works"):
        run(problem(shape, [line_load(48, range(7), 12, (0, 0, -10))], 0.04, rmin=3.0, max_iter=60))
