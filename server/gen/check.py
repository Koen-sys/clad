"""Stress check of the final body, every load case (contract 19, section 4 step 4).

run_check() is the server side: it writes the body to the run dir and lets a sandboxed worker compute. Methods are listed in
METHODS: "ccx" (tetcheck.py, preferred) and "voxel" (the fallback, and the only one for the full-design check). The voxel method cuts the final body into
cubes no coarser than the optimisation grid, puts the supports and loads on the grid nodes next to the design faces (voxel.py,
as the optimiser does) and solves with the simp engine's FEA. It is labelled approximate: stair-stepped surfaces make single
peaks unreliable.

What the voxel method does against that: a cube cut by the surface gets its share of the stiffness, the elements carry Wilson's
incompatible modes (no shear locking on members a few cubes thick), stresses are taken at the cube corners and averaged over the
cubes that share the node, and the safety factor is divided by VOXEL_MARGIN.

Units mm, N, MPa, g. Files written into the run dir:
  case_<i>.bin  little-endian, the layout of sim's surface.bin: positions f32[3V] | displacement f32[3V] | von Mises f32[V] |
                |u| f32[V] | indices u32[3T] | design face i32[T] (-1 = new surface) | body i32[T] (all 0)
  results.json  {"check": summary, "layout": {vertices, triangles, has_body, bodies, bbox}}
"""
import json
from pathlib import Path

import numpy as np

CHECK_CELLS = 150000            # the check grid may be finer than the optimisation grid up to about this many cells
FINEST = 0.7                    # ... but never finer than this fraction of its cell size
VOXEL_MARGIN = 1.25             # the voxel safety factor is divided by this: its peak read up to 1.2 times low against CalculiX
                                # on real results, and 1.2 to 1.3 times low on inclined beams 4 to 8 cubes thick (tests/test_gen_tetcheck)
WALL_FACING = 0.9               # two faces make a wall when their normals are this opposed (within 26 degrees of parallel)
NO_WALL = 0.005                 # mm: faces closer than this are a seam of the surface, not a wall
WALL_PATCH = 1.0                # mm2 of surface that must agree on a thickness, or be thin and loaded, to count
THIN_CUBES = 2.0                # walls and necks thinner than this many cubes are beyond the voxel check ...
THIN_STRESS = 0.25              # ... and spoil it when they carry this share of the peak stress (it reads them up to 4 times low)
REFINE_CELLS = 250000           # cubes that may be used to resolve thin walls (at the default 2560 MB)
UNRELIABLE = "Parts of the shape are too thin for this check: no safety factor."
MIN_MATERIAL = 0.99             # cubes' worth of material a grid node needs around it to have a say in the stress (slivers do not)
MIN_FILL = 0.1                  # a cube with less material than this is left out
CAVEAT = ("Voxel check: stresses are approximate (the body is cut into cubes, so curved and inclined surfaces are only met "
          "on average), and peaks at supports and load faces can be numerical.")


# ---------------------------------------------------------------------- server side
def run_check(rundir, job, V, T, F, prefer="ccx", ctl=None, log=print):
    """Check the body (V, T, F: design face id per triangle or -1) under every load case of `job`. -> summary dict
    {method, approximate, cases: [{id, name, max_vm, max_disp, safety_factor, reaction, hotspots}], safety_factor, worst_case,
     mass_g, volume_mm3, notes}. prefer "ccx": CalculiX on tetrahedra, else (not there, or it fails) the voxel method.
    Heavy parts run sandboxed; raises runner.RunError / runner.Cancelled."""
    from .runner import RunError
    from .voxel import GenError

    rundir = Path(rundir)
    if prefer not in METHODS:
        raise ValueError(f"no check method {prefer!r}")
    notes = []
    if prefer != "voxel":
        try:
            summary = METHODS[prefer](rundir, job, V, T, F, ctl, log)
        except Unavailable as ex:
            log(f"CalculiX check not available: {ex}")
            notes.append("The CalculiX check is not available on this server: checked with the voxel method.")
        except (GenError, RunError) as ex:                  # Cancelled passes through
            log(f"CalculiX check failed: {ex}"[:500])
            notes.append("The CalculiX check did not work for this shape: checked with the voxel method instead.")
            for f in [rundir / "results.json", *rundir.glob("case_*.bin")]:      # nothing of the failed attempt stays
                f.unlink(missing_ok=True)
        else:
            summary["notes"] = list(summary.get("notes") or [])
            return summary
    summary = METHODS["voxel"](rundir, job, V, T, F, ctl, log)
    summary["notes"] = notes + [n for n in summary.get("notes", []) if n not in notes]
    return summary


class Unavailable(Exception):
    """The CalculiX check cannot be used at all here."""


def _ccx(rundir, job, V, T, F, ctl, log):
    from ..sim.solvers import available
    try:
        from .tetcheck import ccx_check
    except ImportError:
        raise Unavailable("server/gen/tetcheck.py has no ccx_check") from None
    ok, msg = available()
    if not ok:
        raise Unavailable(msg)
    return ccx_check(rundir, job, V, T, F, ctl, log)


def _voxel(rundir, job, V, T, F, ctl, log):
    from .. import sandbox
    from . import runner
    (rundir / "job.json").write_text(json.dumps(job))
    np.savez(rundir / "check_in.npz", V=np.asarray(V, np.float64), T=np.asarray(T, np.int32), F=np.asarray(F, np.int32))
    (rundir / "results.json").unlink(missing_ok=True)

    def line(ln):
        if ln.strip() and not ln.startswith(("P ", "ERROR: ")):
            log(ln[:500])

    runner.run_worker("voxelcheck", rundir, ctl=ctl, on_line=line)
    try:
        return sandbox.read_json(rundir / "results.json")["check"]
    except (OSError, ValueError, KeyError):
        raise runner.RunError("the stress check left no results") from None


METHODS = {"ccx": _ccx, "voxel": _voxel}


def cavities(V, T):
    """Closed voids inside the body (shells that face inwards) -> (count, total volume mm3)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    V, T = np.asarray(V, float), np.asarray(T, np.int64)
    i, j = T[:, [0, 1, 2]].ravel(), T[:, [1, 2, 0]].ravel()
    n, label = connected_components(coo_matrix((np.ones(len(i), np.int8), (i, j)), shape=(len(V), len(V))), directed=False)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    vol = np.bincount(label[T[:, 0]], np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0, minlength=n)
    inner = vol[vol < -1e-6]
    return len(inner), float(-inner.sum()) if len(inner) else 0.0        # never -0.0


def wall_report(V, T):
    """-> (samples, thickness, {"min_wall_mm", "min_wall_point"} for the summary)"""
    points, thick = wall_samples(V, T)
    wall, at = thinnest_wall(points, thick, patch_count(V, T, points))
    return points, thick, {"min_wall_mm": None if wall is None else round(wall, 3),
                           "min_wall_point": None if at is None else [round(float(x), 2) for x in at]}


def sound_stress(stress, cell_nodes, material):
    """A node with less than MIN_MATERIAL cubes' worth of material around it (the tip of a sliver that the surface leaves of a
    cube) takes the mean of its sound neighbours: its own value is an artefact that grows as the grid gets finer. -> (n,6)"""
    have = material >= MIN_MATERIAL
    if not have.any():
        return stress
    for _ in range(3):
        rest = cell_nodes[~have[cell_nodes].all(axis=1)]
        known = have[rest]
        use = known.any(axis=1)
        if not use.any():
            break
        mean = (stress[rest] * known[:, :, None]).sum(axis=1)[use] / known[use].sum(axis=1)[:, None]
        total, times = np.zeros_like(stress), np.zeros(len(stress))
        np.add.at(total, rest[use].ravel(), np.repeat(mean, 8, axis=0))
        np.add.at(times, rest[use].ravel(), 1)
        new = ~have & (times > 0)
        stress[new] = total[new] / times[new][:, None]
        have = have | new
    return stress


def pin_peaks(V, values, points, peaks):
    """Make the picture show what the summary says: a mesh or grid node that governs need not be a vertex of the drawn surface, so
    the vertex nearest to it takes its value (never a lower one). Changes `values` in place."""
    for point, peak in zip(points, peaks):
        i = int(np.argmin(((V - np.asarray(point, float)) ** 2).sum(axis=1)))
        values[i] = max(values[i], peak)


# ---------------------------------------------------------------------- wall thickness (inside the sandbox)
def wall_samples(V, T, count=60000):
    """Thickness of the body seen from points spread over its surface: the largest ball that touches the surface there from inside
    and reaches no face running the other way. Faces at an angle are not counted, so the wedge at a sharp edge or corner is no
    wall. -> (points (n,3), thickness (n,), inf where there is none)"""
    from scipy.spatial import cKDTree

    tri = V[T]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    double = np.linalg.norm(cross, axis=1)
    area = double.sum() / 2
    normal = cross / np.maximum(double, 1e-30)[:, None]
    rng = np.random.default_rng(1)                                  # the same body gives the same answer
    pick = np.repeat(np.arange(len(T)), rng.poisson(double / 2 / area * count))
    a, b = rng.random(len(pick)), rng.random(len(pick))
    flip = a + b > 1
    a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
    points = tri[pick, 0] + a[:, None] * (tri[pick, 1] - tri[pick, 0]) + b[:, None] * (tri[pick, 2] - tri[pick, 0])
    normals = normal[pick]
    diag = float(np.linalg.norm(np.ptp(points, axis=0)))
    radius = np.full(len(points), diag)
    contact = np.full(len(points), -1)
    # by direction: a ball tangent at p only has to reach faces that run roughly the other way (side faces make no wall)
    keys, group = np.unique(np.rint(normals * 3).astype(np.int8), axis=0, return_inverse=True)
    for g, key in enumerate(keys):
        d = key / np.linalg.norm(key)
        other = np.nonzero(normals @ d < -WALL_FACING + 0.05)[0]
        if not len(other):
            continue
        tree = cKDTree(points[other])
        todo = np.nonzero(group.ravel() == g)[0]
        for _ in range(30):                                         # shrinking ball
            dist, near = tree.query(points[todo] - normals[todo] * radius[todo, None])
            q = other[near]
            step = points[q] - points[todo]
            along = -(step * normals[todo]).sum(axis=1)
            inside = (dist < radius[todo] * (1 - 1e-4)) & (along > 1e-9)
            new = (step[inside] ** 2).sum(axis=1) / (2 * along[inside])
            todo = todo[inside]
            radius[todo] = new
            contact[todo] = q[inside]
            if not len(todo):
                break
    thick = np.full(len(points), np.inf)
    has = np.nonzero(contact >= 0)[0]
    q = contact[has]
    facing = (normals[has] * normals[q]).sum(axis=1)
    has, q, facing = has[facing < -WALL_FACING], q[facing < -WALL_FACING], facing[facing < -WALL_FACING]
    step = points[has] - points[q]
    mean = normals[has] - normals[q]                                # across the wall: the mean of the two faces' directions
    gap = (step * mean).sum(axis=1) / np.linalg.norm(mean, axis=1)  # (a plane of one face would cut a curved wall short)
    # the other face must be across from the point, not far off to the side (where its plane passes anywhere)
    aside = np.sqrt(np.maximum((step ** 2).sum(axis=1) - gap ** 2, 0))
    tri_area = np.linalg.norm(cross, axis=1).sum() / 2
    wall = (gap > NO_WALL) & (aside <= np.maximum(2 * np.sqrt(tri_area / len(points)), 0.6 * gap))
    thick[has[wall]] = np.minimum(gap[wall], 2 * radius[has[wall]])
    return points, thick


def patch_count(V, T, points, share=WALL_PATCH):
    """How many of the samples stand for `share` mm2 of surface (at least 5)."""
    tri = V[T]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum() / 2
    return max(5, int(round(share * len(points) / area)))


def thinnest_wall(points, thick, need=5):
    """(mm, point) of the thinnest place: the smallest thickness that `need` neighbouring samples are all at or below, so that a
    patch of surface of that size is at least as thin (a single low sample is noise); (None, None) when nothing is a wall."""
    from scipy.spatial import cKDTree

    finite = np.nonzero(np.isfinite(thick))[0]
    if len(finite) < need:
        return None, None
    tree = cKDTree(points[finite])
    best, at = np.inf, None
    for i in finite[np.argsort(thick[finite])]:
        if thick[i] >= best:                        # no patch that starts here or later can be thinner
            break
        near = finite[tree.query_ball_point(points[i], 1.5)]
        if len(near) >= need:
            value = float(np.partition(thick[near], need - 1)[need - 1])
            if value < best:
                best, at = value, points[i]
    return (None, None) if at is None else (best, at)


# ---------------------------------------------------------------------- voxel method (inside the sandbox)
def fill_fractions(V, T, origin, h, shape):
    """Share of every grid cube that lies inside the body, sampled at 4 x 4 x 4 points (fewer on huge grids) -> float [x,y,z].
    A cube cut by the surface gets that share of the stiffness, so an inclined or curved wall does not turn into a staircase."""
    from . import voxel

    n = next((n for n in (4, 3, 2) if np.prod(shape, dtype=float) * n ** 3 <= 4e7), 1)
    fine = voxel.voxelize(V, T, origin, h / n, tuple(s * n for s in shape))
    return fine.reshape(shape[0], n, shape[1], n, shape[2], n).mean(axis=(1, 3, 5))


def brick(nu):
    """The cube element of the check: 8 nodes plus Wilson's incompatible modes (condensed), so that a member only a few cubes
    thick bends like a beam instead of locking. -> (KE 24x24 for E = 1 and edge 1, S (8,6,24): stress at each corner from the
    24 nodal displacements, times E / h)."""
    from .engines import fea

    D = fea.elasticity(nu)

    def modes(x):                                    # strains of the modes 1 - xi^2, one per axis and displacement component
        d = -4 * (2 * np.asarray(x, float) - 1)
        G = np.zeros((6, 9))
        for m in range(3):                           # the mode varying along axis m
            for c in range(3):                       # ... of displacement component c
                k = 3 * m + c
                if c == m:
                    G[c, k] = d[m]
                for row, (a, b) in ((3, (0, 1)), (4, (1, 2)), (5, (2, 0))):
                    if (c, m) in ((a, b), (b, a)):
                        G[row, k] = d[m]
        return G

    g = np.array([-1, 1]) / np.sqrt(3) / 2 + 0.5
    points = [(a, b, c) for a in g for b in g for c in g]
    Kaa = sum(modes(x).T @ D @ modes(x) for x in points) / 8
    Kau = sum(modes(x).T @ D @ fea.strain_matrix(x) for x in points) / 8
    Kuu = fea.element_stiffness(nu)
    A = -np.linalg.solve(Kaa, Kau)                   # mode amplitudes from the nodal displacements
    KE = Kuu + Kau.T @ A
    S = np.array([D @ (fea.strain_matrix(c) + modes(c) @ A) for c in fea.CORNERS])
    return (KE + KE.T) / 2, S


def voxel_check(rundir, job):
    from scipy import ndimage
    from scipy.spatial import cKDTree

    from ..sim.post import von_mises
    from . import voxel
    from .engines import fea

    rundir = Path(rundir)
    with np.load(rundir / "check_in.npz") as z:
        V, T, F = np.asarray(z["V"], float), np.asarray(z["T"], np.int64), np.asarray(z["F"], np.int64)
    Vd, Td, Fd, info = voxel.load_design(job, rundir)
    mat = job["material"]
    E, nu, density = float(mat["E"]), float(mat["nu"]), float(mat["density"])
    strength = float(mat["strength"]) * (float(mat.get("knockdown") or 1.0) if mat.get("printed") else 1.0)
    volume = abs(voxel.mesh_volume(V, T))

    # the grid: no coarser than the optimiser's, finer while that stays cheap
    try:
        h_opt = float(json.loads((rundir / "prep.json").read_text())["cell_mm"])
    except (OSError, ValueError, KeyError):
        h_opt = voxel.grid_of(job, Vd, Td)[0]
    factor = min(1.0, max(FINEST, (volume / h_opt ** 3 / CHECK_CELLS) ** (1 / 3)))
    h = h_opt * factor
    # walls thinner than two cubes: finer cubes, as far as the memory allows
    wall_points, wall_thick, wall_info = wall_report(V, T)
    if wall_info["min_wall_mm"] is not None:
        cells = REFINE_CELLS * float(job.get("mem_mb") or 2560) / 2560
        nozzle = float((job.get("settings") or {}).get("nozzle") or voxel.NOZZLE)   # no finer than a printable wall needs
        h = min(h, max(wall_info["min_wall_mm"] / THIN_CUBES, nozzle, (volume / cells) ** (1 / 3)))
    for _ in range(4):
        h, origin, shape = voxel.choose_cell(V, T, 0, cell=h)
        fraction = fill_fractions(V, T, origin, h, shape)
        active = fraction >= MIN_FILL
        sizes = np.bincount(ndimage.label(active)[0].ravel())[1:]
        # the body is one piece: when the cubes fall apart, a neck is thinner than a cell, so cut finer
        if len(sizes) and sizes.sum() - sizes.max() <= 0.01 * sizes.sum() or volume / (0.75 * h) ** 3 > 2 * CHECK_CELLS:
            break
        h *= 0.75
    origin = np.asarray(origin, float)
    if not active.any():
        raise voxel.GenError("the result is thinner than a cell of the check grid: use a finer quality")

    def node_index():
        nodes = np.argwhere(voxel._node_mask(active))
        return nodes, origin + nodes * h

    def near(all_pos, faces, what, reaches=(voxel.NEAR, 1.2, 1.8)):
        tri = Td[np.isin(Fd, faces)]
        if not len(tri):
            raise voxel.GenError(f"{what}: its faces are not on the design space")
        used = Vd[np.unique(tri)]
        for reach in reaches:
            box = np.nonzero(((all_pos >= used.min(axis=0) - reach * h) & (all_pos <= used.max(axis=0) + reach * h)).all(axis=1))[0]
            if len(box):
                found = box[np.unique(voxel.near_triangles(all_pos[box], Vd, tri, reach * h)[0])]
                if len(found):
                    return found
        raise voxel.GenError(f"{what}: the result has no material at its faces (use a pad, or a finer quality)")

    # drop cells that hang in the air (not connected to a support through cell faces)
    all_nodes, all_pos = node_index()
    held = np.zeros(active.shape, bool)
    supports, missed = [], []                   # a shape may leave a support unused: that must not fail the check
    for s in job["supports"]:
        try:
            held |= voxel._cells_at(all_nodes[near(all_pos, s["faces"], f"support '{s['name']}'")], active)
            supports.append(s)
        except voxel.GenError as ex:
            missed.append((s, ex))
    if not supports:
        raise missed[0][1]
    labels = ndimage.label(active)[0]
    good = np.unique(labels[held])
    keep = np.isin(labels, good[good > 0])
    loose = int((active & ~keep).sum())
    active &= keep
    notes = [CAVEAT] + [f"Support '{s['name']}' holds nothing: the shape does not reach it." for s, _ in missed]
    if loose:
        print(f"check: {loose} cells not connected to a support are left out")

    all_nodes, all_pos = node_index()
    fixed = np.zeros(tuple(n + 1 for n in shape), bool)
    support_pts = []
    for s in supports:
        found = near(all_pos, s["faces"], f"support '{s['name']}'")
        fixed[tuple(all_nodes[found].T)] = True
        support_pts.append(all_pos[found])

    grid = fea.Grid(active, fixed, nu)
    KE, corner_stress = brick(nu)
    grid.KE, grid.KEs = KE, KE.astype(grid.dtype)
    fill = fraction[active]
    grid.update(E * h * fill)
    nid = grid.node_index[tuple(all_nodes.T)]                       # compact number of all_nodes[i]
    node_pos = np.zeros((grid.nn, 3))
    node_pos[nid] = all_pos
    fixed_ids = grid.node_index[fixed & (grid.node_index >= 0)]
    print(f"check grid: cell {h:.2f} mm, {grid.ne} cells")

    def sit(points):                                 # the 8 grid nodes around each point and their trilinear weights
        g = (points - origin) / h
        base = np.clip(np.floor(g).astype(int), 0, np.asarray(shape) - 1)
        frac = np.clip(g - base, 0, 1)
        corner_ids, weights = [], []
        for c in fea.CORNERS:
            ids = grid.node_index[tuple((base + c).T)]
            corner_ids.append(ids)
            weights.append(np.prod(np.where(c, frac, 1 - frac), axis=1) * (ids >= 0))
        corner_ids, weights = np.stack(corner_ids, 1), np.stack(weights, 1)
        lost = weights.sum(axis=1) < 1e-6
        if lost.any():
            nearest = cKDTree(node_pos).query(points[lost])[1]
            corner_ids[lost], weights[lost] = nearest[:, None], 0.125
        weights /= weights.sum(axis=1, keepdims=True)
        return np.where(corner_ids >= 0, corner_ids, 0), weights             # weight 0 there

    corner_ids, weights = sit(V)
    thin = wall_thick < THIN_CUBES * h * 0.95
    thin_ids, thin_weights = sit(wall_points[thin])
    need = patch_count(V, T, wall_points)

    cells_of_node = np.zeros(grid.nn)                      # material around every node, in cubes
    cell_nodes = grid.dof[:, ::3] // 3
    np.add.at(cells_of_node, cell_nodes.ravel(), np.repeat(fill, 8))

    face_of_vertex = np.full(len(V), -1)
    for k in range(3):
        m = F >= 0
        face_of_vertex[T[m, k]] = F[m]
    diag = float(np.linalg.norm(V.max(axis=0) - V.min(axis=0))) or 1.0
    support_tree = cKDTree(np.concatenate(support_pts))

    cases_out = []
    for i, c in enumerate(job["cases"]):
        force = np.zeros((grid.nn, 3))
        load_pts = []
        for ld in c["loads"]:
            what = f"load '{ld.get('name') or ld['id']}'"
            if ld["kind"] == "weight":
                d = np.asarray(ld.get("dir") or [0, 0, -1], float)
                total = d / np.linalg.norm(d) * volume * density / 1e6 * voxel.G_MS2 * float(ld.get("g", 1.0))     # g -> kg -> N
                force += total * (cells_of_node / cells_of_node.sum())[:, None]
                continue
            found = near(all_pos, ld["faces"], what)
            try:
                f = voxel.face_nodal_forces(Vd, Td, Fd, ld["faces"], ld, info, all_pos[found])
            except voxel.GenError:
                found = near(all_pos, ld["faces"], what, reaches=(1.8,))     # one row of nodes cannot carry every moment
                f = voxel.face_nodal_forces(Vd, Td, Fd, ld["faces"], ld, info, all_pos[found])
            np.add.at(force, nid[found], f)
            load_pts.append(all_pos[found])
        u, stats = grid.solve(force, tol=1e-6, maxit=600)
        if not stats["converged"]:
            notes.append(f"{c['name']}: the solver stopped at a residual of {stats['residual']:.1g}.")
        # stress at the cube corners (where a surface is), averaged over the cubes that share the node
        ue = u.reshape(-1)[grid.dof]
        node_s, raw_peak = np.zeros((grid.nn, 6)), 0.0
        for k in range(8):
            corner = ue @ corner_stress[k].T * (E / h)
            np.add.at(node_s, cell_nodes[:, k], corner * fill[:, None])
            raw_peak = max(raw_peak, float(von_mises(corner[fill >= 0.5]).max(initial=0)))
        node_vm = von_mises(sound_stress(node_s / np.maximum(cells_of_node, 1e-9)[:, None], cell_nodes, cells_of_node))
        vm = (node_vm[corner_ids] * weights).sum(axis=1)
        disp = (u[corner_ids] * weights[:, :, None]).sum(axis=1)
        um = np.linalg.norm(disp, axis=1)
        nodal_um = np.linalg.norm(u, axis=1)
        top_vm, top_u = int(np.argmax(node_vm)), int(np.argmax(nodal_um))        # the grid governs, not its samples on V
        pin_peaks(V, vm, [node_pos[top_vm]], [node_vm[top_vm]])
        pin_peaks(V, um, [node_pos[top_u]], [nodal_um[top_u]])
        if raw_peak > 1.3 * node_vm[top_vm]:
            notes.append(f"{c['name']}: single cube corners reach {raw_peak:.3g} MPa; averaged over neighbouring cubes, as "
                         f"reported, the peak is {node_vm[top_vm]:.3g} MPa (sharp steps of the cube grid, or a sharp corner).")

        # reaction: the internal forces at the clamped nodes against what was applied
        fe = (u.reshape(-1)[grid.dof] @ KE) * (E * h * fill)[:, None]
        internal = np.zeros(grid.ndof)
        np.add.at(internal, grid.dof.ravel(), fe.ravel())
        react = (internal.reshape(-1, 3) - force)[fixed_ids].sum(axis=0)
        applied = force.sum(axis=0)
        moment = np.cross(node_pos, force).sum(axis=0)                  # N.mm about the part's origin
        react_moment = np.cross(node_pos[fixed_ids], (internal.reshape(-1, 3) - force)[fixed_ids]).sum(axis=0)
        about_c = moment - np.cross(node_pos.mean(axis=0), applied)
        scale = max(np.linalg.norm(applied), np.linalg.norm(about_c) / diag, 1e-12)
        reaction = {"sum": [float(f"{x:.6g}") for x in react], "applied": [float(f"{x:.6g}") for x in applied],
                    "applied_moment": [float(f"{x:.6g}") for x in moment],
                    "moment_sum": [float(f"{x:.6g}") for x in react_moment],
                    "error_pct": round(float(np.linalg.norm(react + applied) / scale * 100), 3),
                    "moment_error_pct": round(float(np.linalg.norm(react_moment + moment) / (scale * diag) * 100), 3)}

        load_tree = cKDTree(np.concatenate(load_pts)) if load_pts else None
        spots = []
        for n in np.argsort(-node_vm)[:6000]:
            if len(spots) >= 3:
                break
            x = node_pos[n]
            if any(np.linalg.norm(x - np.asarray(s["point"])) < max(3 * h, 0.04 * diag) for s in spots):
                continue
            where = "surface"
            if support_tree.query(x)[0] < 2 * h:
                where = "support"
            elif load_tree is not None and load_tree.query(x)[0] < 2 * h:
                where = "load"
            near_v = int(np.argmin(((V - x) ** 2).sum(axis=1)))
            spots.append({"value": float(f"{node_vm[n]:.5g}"), "point": [round(float(v), 2) for v in x],
                          "face": int(face_of_vertex[near_v]) if face_of_vertex[near_v] >= 0 else None, "where": where,
                          "singular": where != "surface"})
        pin_peaks(V, vm, [s["point"] for s in spots], [s["value"] for s in spots])
        loaded = int(((node_vm[thin_ids] * thin_weights).sum(axis=1) >= THIN_STRESS * node_vm[top_vm]).sum())
        reliable = loaded < need or node_vm[top_vm] <= 1e-12
        sf = strength / float(node_vm[top_vm]) / VOXEL_MARGIN if reliable and node_vm[top_vm] > 1e-12 else None
        cases_out.append({"id": c["id"], "name": c["name"],
                          "max_vm": {"value": float(f"{node_vm[top_vm]:.6g}"), "point": [round(float(x), 3) for x in node_pos[top_vm]]},
                          "max_disp": {"value": float(f"{nodal_um[top_u]:.6g}"), "point": [round(float(x), 3) for x in node_pos[top_u]]},
                          "safety_factor": None if sf is None else round(sf, 3), "reliable": bool(reliable),
                          "reaction": reaction, "hotspots": spots})
        blob = b"".join(np.asarray(a, "<f4").tobytes() for a in (V, disp, vm, um)) + T.astype("<u4").tobytes() + \
            F.astype("<i4").tobytes() + np.zeros(len(T), "<i4").tobytes()
        (rundir / f"case_{i}.bin").write_bytes(blob)

    with_sf = [(c["safety_factor"], k) for k, c in enumerate(cases_out) if c["safety_factor"] is not None]
    reliable = all(c["reliable"] for c in cases_out)
    worst = min(with_sf)[1] if with_sf else 0
    if not reliable:
        worst = int(np.argmax([c["max_vm"]["value"] for c in cases_out]))
        notes.insert(0, UNRELIABLE)
    else:
        notes.append(f"The safety factor of this voxel check includes a margin: it is {VOXEL_MARGIN:g} times lower than strength / peak "
                 f"stress. It cannot see walls or necks thinner than about two cubes ({2 * h:.2g} mm): a shape with such "
                 "hair-thin places can be far weaker than it says.")
    n_void, v_void = cavities(V, T)
    if n_void:
        notes.append(f"The shape has {n_void} closed cavit{'y' if n_void == 1 else 'ies'} ({v_void:.3g} mm3 in total): they trap "
                     "powder or resin and support inside them cannot be removed.")
    summary = {"cavities": {"count": n_void, "volume_mm3": round(v_void, 2)}, "method": "voxel", "approximate": True, "cases": cases_out, "reliable": reliable, **wall_info,
               "safety_factor": cases_out[worst]["safety_factor"] if reliable else None,
               "worst_case": cases_out[worst]["id"], "mass_g": round(volume * density / 1000.0, 3), "volume_mm3": round(volume, 2),
               "safety_margin": VOXEL_MARGIN, "check_cells": int(grid.ne), "check_cell_mm": round(float(h), 5), "notes": notes}
    layout = {"vertices": int(len(V)), "triangles": int(len(T)), "has_body": True, "bodies": 1,
              "bbox": [V.min(axis=0).round(4).tolist(), V.max(axis=0).round(4).tolist()]}
    (rundir / "results.json").write_text(json.dumps({"check": summary, "layout": layout}))
    return summary
