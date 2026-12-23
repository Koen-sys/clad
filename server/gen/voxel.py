"""Generative design, geometry to grid (contract 19, sections 3, 4 step 1 and 12): voxels, regions, pads, face loads to nodal forces.

Units: mm, N, MPa; point masses in kg; torque in N.m in the configuration and N.mm in every moment computed here.
Layout: cell arrays are indexed [x, y, z]; cell (i,j,k) has its centre at origin + (i+0.5, j+0.5, k+0.5) * h; node arrays have one more
entry per axis and node (i,j,k) is at origin + (i,j,k) * h. All geometry is in the design part's own frame.

Loads: a load is turned into a traction on the triangles of its faces (of the design mesh), the traction is moved to nodes, and a linear
correction (`distribute`) makes the force AND moment resultants of the nodal forces exact. For "normal_in"/"normal_out" the magnitude is
spread over the area and each triangle pushes along its own normal (as in server/sim), so on a curved face the resultant is smaller
than the magnitude. Torque is right-handed about the axis; with axis "auto" on a flat face the axis is the outward normal.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import manifold3d as m3
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

G_MS2 = 9.81                 # N per kg
WELD = 1e-4                  # mm, vertices closer than this (per coordinate) are one
PAD_DEFAULT = 1.25           # cells: the automatic solid layer behind support and load faces (thin plates must keep room to optimise)
NOZZLE = 0.4                 # mm, when the job settings carry no "nozzle" (store.py puts the printer profile's there)
NEAR = 0.6                   # support and load nodes: within this many cells of the face
EPS_OUT = 0.01               # mm, keep layers stick out of the face by this much so that the design space trims them exactly
RAY_OFFSET = (1.41421356e-6, 1.73205081e-6)        # in cells: keeps parity rays off mesh edges and vertices


class GenError(Exception):
    """A readable failure message for the user."""


# ---------------------------------------------------------------------------------------------- meshes
def weld(V, T, F=None):
    """Merge coincident vertices and drop collapsed triangles. -> (V, T) or (V, T, F)."""
    V = np.asarray(V, float).reshape(-1, 3)
    T = np.asarray(T, np.int64).reshape(-1, 3)
    _, first, inv = np.unique(np.round(V / WELD).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    V2, T2 = V[first], inv.reshape(-1)[T]
    good = (T2[:, 0] != T2[:, 1]) & (T2[:, 1] != T2[:, 2]) & (T2[:, 2] != T2[:, 0])
    if F is None:
        return V2, T2[good]
    return V2, T2[good], np.asarray(F)[good]


def manifold_of(V, T, what="the design space"):
    V, T = weld(V, T)
    man = m3.Manifold(m3.Mesh64(vert_properties=np.ascontiguousarray(V, np.float64), tri_verts=np.ascontiguousarray(T, np.uint64)))
    if man.status() != m3.Error.NoError or man.is_empty():
        raise GenError(f"{what} is not a closed solid (its surface mesh has holes or overlaps): repair or re-model the part")
    return man


def mesh_of(man):
    me = man.to_mesh64()
    return np.asarray(me.vert_properties, float)[:, :3], np.asarray(me.tri_verts, np.int64).reshape(-1, 3)


def mesh_volume(V, T):
    a, b, c = (np.asarray(V, float)[np.asarray(T)[:, i]] for i in range(3))
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def tri_geometry(V, T):
    """-> centroids, area vectors (outward, length = area)."""
    p = np.asarray(V, float)[np.asarray(T, np.int64)]
    return p.mean(axis=1), 0.5 * np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])


def _expand(counts):
    """For counts [2,3]: owner [0,0,1,1,1] and position within the owner [0,1,0,1,2]."""
    owner = np.repeat(np.arange(len(counts)), counts)
    return owner, np.arange(len(owner)) - np.repeat(np.cumsum(counts) - counts, counts)


def near_triangles(points, V, T, tol, chunk=5000):
    """All pairs (point index, triangle index, distance) closer than tol. Triangles are binned on a regular grid."""
    points = np.asarray(points, float).reshape(-1, 3)
    empty = (np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0))
    if not len(points) or not len(T):
        return empty
    p = np.asarray(V, float)[np.asarray(T, np.int64)]
    lo, hi = p.min(axis=1) - tol, p.max(axis=1) + tol
    base = lo.min(axis=0)
    ext = hi.max(axis=0) - base
    size = max(min(float(np.median((hi - lo).max(axis=1))), float(ext.max()) / 16), float(ext.max()) / 96, 2 * tol, 1e-6)
    dims = np.floor(ext / size).astype(np.int64) + 1
    i0 = np.floor((lo - base) / size).astype(np.int64)
    n = np.floor((hi - base) / size).astype(np.int64) - i0 + 1
    tri, k = _expand(n.prod(axis=1))
    nn = n[tri]
    cell = i0[tri] + np.stack([k // (nn[:, 1] * nn[:, 2]), (k // nn[:, 2]) % nn[:, 1], k % nn[:, 2]], axis=1)
    key = (cell[:, 0] * dims[1] + cell[:, 1]) * dims[2] + cell[:, 2]
    order = np.argsort(key, kind="stable")
    key, tri = key[order], tri[order]
    out = []
    for s in range(0, len(points), chunk):
        q = points[s:s + chunk]
        c = np.floor((q - base) / size).astype(np.int64)
        ok = ((c >= 0) & (c < dims)).all(axis=1)
        qk = (c[:, 0] * dims[1] + c[:, 1]) * dims[2] + c[:, 2]
        a = np.searchsorted(key, qk, "left")
        cnt = np.where(ok, np.searchsorted(key, qk, "right") - a, 0)
        pi, off = _expand(cnt)
        ti = tri[a[pi] + off]
        d = _tri_distance(q[pi], p[ti])
        sel = d <= tol
        out.append((pi[sel] + s, ti[sel], d[sel]))
    return tuple(np.concatenate([o[i] for o in out]) for i in range(3))


def _tri_distance(q, t):
    """Distance from q[k] to triangle t[k] (3,3), vectorised."""
    a, b, c = t[:, 0], t[:, 1], t[:, 2]
    n = np.cross(b - a, c - a)
    nn = np.einsum("ij,ij->i", n, n)
    inside = nn > 1e-20
    best = np.full(len(q), np.inf)
    for u, v in ((a, b), (b, c), (c, a)):
        e, w = v - u, q - u
        s = np.clip(np.einsum("ij,ij->i", w, e) / np.maximum(np.einsum("ij,ij->i", e, e), 1e-30), 0, 1)
        best = np.minimum(best, np.linalg.norm(w - s[:, None] * e, axis=1))
        inside &= np.einsum("ij,ij->i", np.cross(e, w), n) >= 0
    plane = np.abs(np.einsum("ij,ij->i", q - a, n)) / np.sqrt(np.maximum(nn, 1e-20))
    return np.where(inside, plane, best)


# ---------------------------------------------------------------------------------------------- voxels
def voxelize(V, T, origin, h, shape):
    """Cell centres inside the closed mesh -> bool [x,y,z]. Parity of the crossings of rays along Z."""
    nx, ny, nz = (int(s) for s in shape)
    p = (np.asarray(V, float)[np.asarray(T, np.int64)] - np.asarray(origin, float)) / h - 0.5      # index units: centres at integers
    p[:, :, 0] -= RAY_OFFSET[0]
    p[:, :, 1] -= RAY_OFFSET[1]
    a, b, c = p[:, 0], p[:, 1], p[:, 2]
    d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    i0 = np.maximum(np.ceil(p[:, :, 0].min(axis=1)), 0).astype(np.int64)
    i1 = np.minimum(np.floor(p[:, :, 0].max(axis=1)), nx - 1).astype(np.int64)
    j0 = np.maximum(np.ceil(p[:, :, 1].min(axis=1)), 0).astype(np.int64)
    j1 = np.minimum(np.floor(p[:, :, 1].max(axis=1)), ny - 1).astype(np.int64)
    ni, nj = np.maximum(i1 - i0 + 1, 0), np.maximum(j1 - j0 + 1, 0)
    cnt = np.where(np.abs(d) > 1e-12, ni * nj, 0)
    hits = np.zeros(nx * ny * (nz + 1), np.int32)
    total = np.cumsum(cnt)
    start = 0
    while start < len(cnt):                                             # bounded memory: about 2 million candidate pairs at a time
        done = total[start - 1] if start else 0
        stop = max(int(np.searchsorted(total, done + 2_000_000, "right")), start + 1)
        t, k = _expand(cnt[start:stop])
        t += start
        start = stop
        if not len(t):
            continue
        i, j = i0[t] + k // nj[t], j0[t] + k % nj[t]
        ax, ay, bx, by, cx, cy = a[t, 0] - i, a[t, 1] - j, b[t, 0] - i, b[t, 1] - j, c[t, 0] - i, c[t, 1] - j
        w0 = (bx * cy - by * cx) / d[t]
        w1 = (cx * ay - cy * ax) / d[t]
        w2 = (ax * by - ay * bx) / d[t]
        sel = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        t, i, j = t[sel], i[sel], j[sel]
        z = w0[sel] * a[t, 2] + w1[sel] * b[t, 2] + w2[sel] * c[t, 2]
        kz = np.clip(np.ceil(z), 0, nz).astype(np.int64)
        hits += np.bincount((i * ny + j) * (nz + 1) + kz, minlength=len(hits)).astype(np.int32)
    return (np.cumsum(hits.reshape(nx, ny, nz + 1), axis=2)[:, :, :nz] & 1).astype(bool)


def choose_cell(V, T, target_cells, cell=None):
    """-> (h, origin, shape): the given cell size, or one giving about target_cells active cells. One empty cell of margin all round."""
    V = np.asarray(V, float)
    used = V[np.unique(T)]
    lo, hi = used.min(axis=0), used.max(axis=0)

    def grid(h):
        shape = tuple(int(math.ceil((hi[i] - lo[i]) / h - 1e-6)) + 2 for i in range(3))
        return float(h), lo - h, shape

    if cell:
        return grid(float(cell))
    vol = abs(mesh_volume(V, T))
    if vol <= 0:
        raise GenError("the design space has no volume")
    h = (vol / target_cells) ** (1 / 3)
    for _ in range(3):
        g = grid(h)
        if np.prod(g[2]) > 60 * target_cells:                           # a very sparse shape in a huge box: keep the grid bounded
            break
        n = int(voxelize(V, T, g[1], g[0], g[2]).sum())
        if not n or abs(n - target_cells) <= 0.04 * target_cells:
            break
        h *= (n / target_cells) ** (1 / 3)
    return grid(h)


# ---------------------------------------------------------------------------------------------- faces and loads
def _face_tris(F, faces, info, what):
    known = set(np.unique(F).tolist())
    faces = [int(f) for f in faces or []]
    if not faces:
        raise GenError(f"{what}: no faces are selected")
    bad = [f for f in faces if f not in known]
    if bad:
        raise GenError(f"{what}: face {bad[0]} does not exist on the design space: pick the face again")
    return np.nonzero(np.isin(F, faces))[0]


def _unit(v, what="direction"):
    v = np.asarray(v, float).reshape(3)
    n = float(np.linalg.norm(v))
    if not n > 1e-12:
        raise GenError(f"{what}: the vector must not be zero")
    return v / n


def _info(faces_info, fid):
    if faces_info and fid < len(faces_info) and faces_info[fid].get("id", fid) == fid:
        return faces_info[fid]
    return next((f for f in faces_info or [] if f.get("id") == fid), {})


def cylinder_of(V, T, F, fid, faces_info):
    """Axis of a cylindrical face -> (point, unit direction, radius, concave). From mesh.json, else fitted to the triangles."""
    info = _info(faces_info, fid)
    cen, av = tri_geometry(V, T[F == fid])
    area = np.linalg.norm(av, axis=1)
    n = av / np.maximum(area, 1e-20)[:, None]
    if info.get("axis"):
        d = _unit(info["axis"]["dir"], "cylinder axis")
        o = np.asarray(info["axis"]["origin"], float)
    else:
        d = np.linalg.eigh((n * area[:, None]).T @ n)[1][:, 0]
        u = _unit(np.cross(d, [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0]))
        w = np.cross(d, u)
        n2, c2 = np.stack([n @ u, n @ w], axis=1), np.stack([cen @ u, cen @ w], axis=1)
        m = np.stack([-n2[:, 1], n2[:, 0]], axis=1) * np.sqrt(area)[:, None]       # each normal line passes through the axis
        x = np.linalg.lstsq(m, (m * c2).sum(axis=1), rcond=None)[0]
        o = x[0] * u + x[1] * w + d * float((cen @ d * area).sum() / area.sum())
    rel = cen - o
    radial = rel - np.outer(rel @ d, d)
    concave = info.get("concave")
    if concave is None:
        concave = float((np.einsum("ij,ij->i", radial, n) * area).sum()) < 0
    radius = info.get("radius")
    if radius is None:
        used = np.asarray(V, float)[np.unique(T[F == fid])] - o
        radius = float(np.median(np.linalg.norm(used - np.outer(used @ d, d), axis=1)))
    return o, d, float(radius), bool(concave)


def _torque_axis(load, V, T, F, faces, faces_info, what):
    """-> (point on the axis, unit direction)."""
    idx = _face_tris(F, faces, faces_info, what)
    cen, av = tri_geometry(V, T[idx])
    area = np.linalg.norm(av, axis=1)
    centre = (cen * area[:, None]).sum(axis=0) / area.sum()
    spec = load.get("axis") or {}
    if spec.get("mode", "auto") == "vector" or (spec.get("vec") is not None and spec.get("mode") != "auto"):
        point = spec.get("point")
        return (centre if point is None else np.asarray(point, float)), _unit(spec.get("vec"), f"{what}: torque axis")
    for fid in faces:
        info = _info(faces_info, int(fid))
        if info.get("type") == "CYLINDER" or (info.get("axis") and info.get("type") != "PLANE"):
            o, d, _, _ = cylinder_of(V, T, F, int(fid), faces_info)
            return o + d * float((centre - o) @ d), d
    total = av.sum(axis=0)
    if np.linalg.norm(total) < 0.5 * area.sum():
        raise GenError(f"{what}: the faces give no clear torque axis: set the axis as a vector")
    return centre, _unit(total)


def resultant(load, V, T, F, faces_info, mass_g=None):
    """What the load adds up to -> (force N, moment N.mm about `about`, about point)."""
    V, T, F = np.asarray(V, float), np.asarray(T, np.int64), np.asarray(F)
    kind = load.get("kind")
    what = f"load '{load.get('name') or load.get('id') or kind}'"
    zero = np.zeros(3)
    if kind == "weight":
        if mass_g is None:
            raise GenError(f"{what}: the mass of the part is not known")
        a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
        v6 = np.einsum("ij,ij->i", a, np.cross(b, c))
        com = ((a + b + c) * v6[:, None]).sum(axis=0) / (4 * v6.sum())
        return _unit(_dir(load, [0, 0, -1]), what) * float(mass_g) / 1000 * G_MS2 * float(load.get("g", 1.0)), zero, com
    faces = load.get("faces") or []
    idx = _face_tris(F, faces, faces_info, what)
    cen, av = tri_geometry(V, T[idx])
    area = np.linalg.norm(av, axis=1)
    centre = (cen * area[:, None]).sum(axis=0) / area.sum()
    if kind == "torque":
        point, d = _torque_axis(load, V, T, F, faces, faces_info, what)
        return zero, d * float(load["magnitude"]) * 1000.0, point
    if kind == "mass":
        f = _unit(_dir(load, [0, 0, -1]), what) * float(load["kg"]) * G_MS2 * float(load.get("g", 1.0))
        return f, np.cross(np.asarray(load["point"], float) - centre, f), centre
    f = _traction(load, cen, av, None, what)
    return f.sum(axis=0), np.cross(cen - centre, f).sum(axis=0), centre


def _dir(load, default):
    d = load.get("dir")
    if d is None:
        return load.get("vec") or default
    if isinstance(d, dict):
        return d.get("vec") or default
    return d


def _traction(load, cen, av, axis, what):
    """Force on each surface piece (centroid, outward area vector) before the exactness correction."""
    kind = load.get("kind")
    area = np.linalg.norm(av, axis=1)
    share = area / max(float(area.sum()), 1e-20)
    normal = av / np.maximum(area, 1e-20)[:, None]
    if kind == "pressure":
        return -float(load["magnitude"]) * av
    if kind == "force":
        d = load.get("dir") or {"mode": "normal_in"}
        mode = d.get("mode", "normal_in")
        mag = float(load["magnitude"])
        if mode == "vector":
            return mag * share[:, None] * _unit(d.get("vec"), what)
        if mode not in ("normal_in", "normal_out"):
            raise GenError(f"{what}: force direction must be normal_in, normal_out or vector")
        return mag * (1.0 if mode == "normal_out" else -1.0) * share[:, None] * normal
    if kind == "torque":
        point, d = axis
        t = np.cross(d, cen - point) * area[:, None]                    # tangential, growing with the radius
        m = float((np.cross(cen - point, t) @ d).sum())
        return t * (float(load["magnitude"]) * 1000.0 / m) if m > 1e-12 else t * 0
    if kind == "mass":
        return share[:, None] * _unit(_dir(load, [0, 0, -1]), what) * float(load["kg"]) * G_MS2 * float(load.get("g", 1.0))
    raise GenError(f"{what}: unknown load kind {kind!r}")


def distribute(points, weights, force, moment, about):
    """Nodal forces f_i = w_i (a + b x (p_i - c)) with exactly this force and this moment about `about`. -> (n,3)."""
    points = np.asarray(points, float).reshape(-1, 3)
    w = np.asarray(weights, float)
    force, moment, about = (np.asarray(v, float).reshape(3) for v in (force, moment, about))
    if not len(points) or not w.sum() > 0:
        raise GenError("there are no grid nodes to carry the load")
    w = w / w.sum()
    c = w @ points
    r = points - c
    mc = moment - np.cross(c - about, force)
    inertia = np.eye(3) * float(w @ (r * r).sum(axis=1)) - (r * w[:, None]).T @ r
    val, vec = np.linalg.eigh(inertia)
    keep = val > max(val.max(), 1e-30) * 1e-9
    b = (vec[:, keep] / val[keep]) @ (vec[:, keep].T @ mc)
    size = max(float(np.abs(r).max()), 1e-9)
    if np.linalg.norm(inertia @ b - mc) > 1e-8 * max(np.linalg.norm(mc), np.linalg.norm(force) * size, 1e-9):
        raise GenError("the grid nodes under the load lie on a line, so they cannot carry its moment: use a finer quality")
    return w[:, None] * (force + np.cross(b, r))


def _subdivide(p, spacing):
    """Triangles (k,3,3) -> centroids and area vectors of equal sub-triangles no larger than about `spacing`."""
    edge = np.max([np.linalg.norm(p[:, i] - p[:, (i + 1) % 3], axis=1) for i in range(3)], axis=0)
    n = np.clip(np.ceil(edge / spacing), 1, 200).astype(int)
    cens, avs = [], []
    for k in np.unique(n):
        t = p[n == k]
        bary = [((i + s) / k, (j + s) / k) for s, lim in ((1 / 3, k), (2 / 3, k - 1)) for i in range(lim) for j in range(lim - i)]
        u, v = np.array(bary).T
        e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
        cens.append((t[:, None, 0] + u[None, :, None] * e1[:, None] + v[None, :, None] * e2[:, None]).reshape(-1, 3))
        avs.append(np.repeat(0.5 * np.cross(e1, e2) / (k * k), len(u), axis=0))
    return np.concatenate(cens), np.concatenate(avs)


def face_nodal_forces(V, T, F, faces, load, faces_info, points, tris=None):
    """The load as forces on `points` -> (n,3), with the resultants of `resultant()` on the faces of mesh V, T, F.

    tris None: the traction on the design faces goes to the nearest of `points` (grid nodes).
    tris (k,3) or (k,6): the loaded surface triangles of the target mesh as indices into `points` (with 6, a third goes to each
    mid-side node, as in the sim solver)."""
    V, T, F = np.asarray(V, float), np.asarray(T, np.int64), np.asarray(F)
    points = np.asarray(points, float).reshape(-1, 3)
    load = dict(load, faces=list(faces or []))
    what = f"load '{load.get('name') or load.get('id') or load.get('kind')}'"
    if not len(points):
        raise GenError(f"{what}: there are no grid nodes to carry it")
    out = np.zeros_like(points)
    weights = np.zeros(len(points))
    if load.get("kind") == "weight":
        force, moment, about = resultant(load, V, T, F, faces_info, load.get("mass_g"))
        return distribute(points, np.ones(len(points)), force, moment, points.mean(axis=0))
    force, moment, about = resultant(load, V, T, F, faces_info)
    axis = _torque_axis(load, V, T, F, load["faces"], faces_info, what) if load.get("kind") == "torque" else None
    if tris is None:
        idx = _face_tris(F, load["faces"], faces_info, what)
        spacing = 0.0
        if len(points) > 1:
            d = cKDTree(points).query(points[:: max(len(points) // 500, 1)], k=2)[0][:, 1]
            spacing = 0.6 * float(np.median(d))
        cen, av = _subdivide(V[T[idx]], spacing or 1e9)
        node = cKDTree(points).query(cen)[1]
        np.add.at(out, node, _traction(load, cen, av, axis, what))
        np.add.at(weights, node, np.linalg.norm(av, axis=1))
    else:
        tris = np.asarray(tris, np.int64)
        if not len(tris):
            raise GenError(f"{what}: none of its faces is on the mesh")
        cen, av = tri_geometry(points, tris[:, :3])
        f = _traction(load, cen, av, axis, what)
        carry = tris[:, 3:6] if tris.shape[1] >= 6 else tris
        for k in range(3):
            np.add.at(out, carry[:, k], f / 3.0)
            np.add.at(weights, carry[:, k], np.linalg.norm(av, axis=1) / 3.0)
    used = np.nonzero(weights > 0)[0]
    p = points[used]
    missing_f = force - out[used].sum(axis=0)
    missing_m = moment - np.cross(p - about, out[used]).sum(axis=0)
    out[used] += distribute(p, weights[used], missing_f, missing_m, about)
    return out


# ---------------------------------------------------------------------------------------------- regions
def _layer(V, T, F, faces, depth, eps, info, what, widen=0.0):
    """A solid layer behind the faces: from eps outside the surface to `depth` inside (negative depth: -depth outwards).
    Flat faces are extruded exactly, widened by `widen` mm within their plane (rounded corners; the caller clips to the design space):
    a pad that stops at the face edge leaves a thin lip where a fillet starts there. Curved faces are a union of one convex prism per
    triangle along the vertex normals."""
    idx = _face_tris(F, faces, info, what)
    parts = []
    for fid in sorted(set(int(f) for f in faces)):
        tri = T[idx[F[idx] == fid]]
        cen, av = tri_geometry(V, tri)
        area = np.linalg.norm(av, axis=1)
        unit = av / np.maximum(area, 1e-20)[:, None]
        total = av.sum(axis=0)
        n = total / max(float(np.linalg.norm(total)), 1e-20)
        out_to, in_to = (eps, -depth) if depth > 0 else (-depth, -eps)          # offsets along the outward normal
        if (unit[area > 1e-9] @ n > 1 - 1e-6).all():
            u = _unit(np.cross(n, [1, 0, 0] if abs(n[0]) < 0.9 else [0, 1, 0]))
            v = np.cross(n, u)
            origin = n * float((cen @ n * area).sum() / area.sum())
            flat = np.stack([(V - origin) @ u, (V - origin) @ v], axis=1)
            section = m3.CrossSection([flat[t] for t in tri])
            if widen > 0:
                section = section.offset(widen, m3.JoinType.Round, 2.0, 32)
            solid = section.extrude(out_to - in_to)
            parts.append(solid.transform(np.column_stack([u, v, n, origin + n * in_to])))
            continue
        vn = np.zeros_like(V)
        for k in range(3):
            np.add.at(vn, tri[:, k], av)
        vn /= np.maximum(np.linalg.norm(vn, axis=1), 1e-20)[:, None]
        lean = np.ones(len(V))                  # a vertex normal leans against its facets: reach further by that much, so that
        for k in range(3):                      # the layer is nowhere shallower than asked (a pad at the limit must not read thin)
            np.minimum.at(lean, tri[:, k], np.einsum("ij,ij->i", vn[tri[:, k]], unit))
        vn /= np.maximum(lean, 0.9)[:, None]
        for t in tri:
            p, q = V[t], vn[t]
            grow = p + (p - p.mean(axis=0)) * 1e-3                              # neighbours overlap: no slivers between prisms
            hull = m3.Manifold.hull_points(np.concatenate([grow + q * out_to, grow + q * in_to]))
            if not hull.is_empty():
                parts.append(hull)
    if not parts:
        return None
    return m3.Manifold.batch_boolean(parts, m3.OpType.Add)


def _tool_cylinder(origin, d, radius, t0, t1):
    n = int(np.clip(math.ceil(math.pi / math.acos(max(1 - 0.004 / max(radius, 0.01), 0.0))), 48, 360))
    cyl = m3.Manifold.cylinder(t1 - t0, radius / math.cos(math.pi / n), radius / math.cos(math.pi / n), n)       # holds the whole circle
    u = _unit(np.cross(d, [1, 0, 0] if abs(d[0]) < 0.9 else [0, 1, 0]))
    return cyl.transform(np.column_stack([u, np.cross(d, u), d, origin + d * t0]))


def _keepout_faces(region, V, T, F, info):
    what = f"keep-out '{region.get('name') or region['id']}'"
    clear = max(float(region.get("clearance") or 0.0), 0.0)
    length = max(float(region.get("length") or 0.0), 0.0)
    _face_tris(F, region.get("faces"), info, what)
    parts = []
    for fid in region["faces"]:
        fid = int(fid)
        kind = _info(info, fid).get("type")
        if kind == "CYLINDER" or (kind is None and _info(info, fid).get("axis")):
            o, d, r, concave = cylinder_of(V, T, F, fid, info)
            if not concave:
                raise GenError(f"{what}: face {fid} is the outside of a cylinder: a keep-out needs a hole or a flat face")
            t = (V[np.unique(T[F == fid])] - o) @ d
            parts.append(_tool_cylinder(o, d, r + clear, float(t.min()) - length, float(t.max()) + length))
            continue
        cen, av = tri_geometry(V, T[F == fid])
        area = np.linalg.norm(av, axis=1)
        if np.linalg.norm(av.sum(axis=0)) < (1 - 1e-4) * area.sum():
            raise GenError(f"{what}: face {fid} is curved and not a hole: a keep-out needs a hole or a flat face")
        if length <= 0 and clear <= 0:
            raise GenError(f"{what}: set a length (or clearance) above 0 for a flat face")
        parts.append(_layer(V, T, F, [fid], -max(length, 1e-3), clear or 1e-6, info, what))     # outwards, clearance inwards
    return m3.Manifold.batch_boolean(parts, m3.OpType.Add)


def load_design(job, rundir):
    """-> (V, T, F welded, faces info list)."""
    rundir = Path(rundir)
    with np.load(rundir / job["design"]) as z:
        V, T, F = weld(z["V"], z["T"], z["F"])
    info = json.loads((rundir / job["faces"]).read_text()) if job.get("faces") else []
    return V, T, np.asarray(F, np.int64), info


def grid_of(job, V, T):
    """-> (h, origin, shape, min_member, pad) with every null of the settings resolved."""
    s = job.get("settings") or {}
    cell = s.get("cell")
    cell = float(cell) if cell else None
    vol = abs(mesh_volume(V, T))
    max_cells = int(job.get("max_cells") or 300000)
    target = min(int(job.get("target_cells") or 90000), max_cells)
    if cell and vol / cell ** 3 > 1.3 * max_cells:
        raise GenError(f"a cell of {cell:g} mm gives about {int(vol / cell ** 3)} cells, more than the {max_cells} allowed: "
                       f"use a larger cell")
    h, origin, shape = choose_cell(V, T, target, cell)
    if np.prod(shape) > 60 * max_cells:
        raise GenError("the design space is very thin and spread out for its box, so the grid does not fit in memory: "
                       "use a coarser quality or a more compact design space")
    member = s.get("min_member")
    nozzle = float(s.get("nozzle") or NOZZLE)
    member = float(member) if member else max(3 * h, 2 * nozzle)
    pad = s.get("pad")
    pad = min(member, max(PAD_DEFAULT * h, 2 * nozzle)) if pad is None else max(float(pad), 0.0)
    return h, origin, shape, member, pad


def _regions(job, rundir, V, T, F, info, pad):
    """-> design, keep (manifold or None), keepout (or None), keep items [(label, manifold, depth, faces, grow)], keep-outs [(label, manifold)]."""
    rundir = Path(rundir)
    design = manifold_of(V, T)
    keep_items, outs, part_keeps, part_outs = [], [], [], []
    for r in job.get("regions") or []:
        kind, source = r.get("kind"), r.get("source")
        label = f"{'keep region' if kind == 'keep' else 'keep-out'} '{r.get('name') or r['id']}'"
        if kind not in ("keep", "keepout"):
            raise GenError(f"region '{r.get('name') or r['id']}': kind must be keep or keepout")
        if source == "part":
            with np.load(rundir / r["file"]) as z:
                man = manifold_of(z["V"], z["T"], f"the part of {label}")
            if kind == "keep":
                inside = (man ^ design).volume()
                if inside <= 1e-6:
                    raise GenError(f"{label} lies completely outside the design space (model it in the design part's frame)")
                keep_items.append((label, man, None, None, 0.0))
                part_keeps.append((label, man))
            else:
                outs.append((label, man))
                part_outs.append((label, man))
        elif kind == "keep":
            depth = float(r.get("thickness") or 0)
            if not depth > 0:
                raise GenError(f"{label}: the thickness must be above 0 mm")
            keep_items.append((label, _layer(V, T, F, r.get("faces"), depth, EPS_OUT, info, label), depth, r["faces"], 0.0))
        else:
            outs.append((label, _keepout_faces(r, V, T, F, info)))
    for kl, km in part_keeps:
        for ol, om in part_outs:
            if (km ^ om).volume() > 1e-3:
                raise GenError(f"the {kl} and the {ol} overlap: a place cannot be both, change one of the parts")
    if pad > 0:
        pads = [(f"support '{s.get('name') or s['id']}'", s.get("faces")) for s in job.get("supports") or []]
        pads += [(f"load '{ld.get('name') or ld['id']}'", ld.get("faces")) for c in job.get("cases") or [] for ld in c.get("loads") or []
                 if ld.get("kind") != "weight"]
        for label, faces in pads:
            keep_items.append((f"pad behind {label}", _layer(V, T, F, faces, pad, EPS_OUT, info, label, widen=pad), pad, faces, pad))
    keepout = m3.Manifold.batch_boolean([o for _, o in outs], m3.OpType.Add) if outs else None
    keep = None
    solids = [k for _, k, *_ in keep_items if k is not None]
    if solids:
        keep = m3.Manifold.batch_boolean(solids, m3.OpType.Add) ^ design
        if keepout is not None:
            keep = keep - keepout
        if keep.is_empty():
            keep = None
    return design, keep, keepout, keep_items, outs


def region_parts(job, rundir):
    """-> (design, keep, keepout, [(label, solid)]): region_solids plus each keep region and pad on its own, clipped like `keep`."""
    V, T, F, info = load_design(job, rundir)
    pad = (job.get("settings") or {}).get("pad")
    if pad is None:
        pad = grid_of(job, V, T)[4]
    design, keep, keepout, items, _ = _regions(job, rundir, V, T, F, info, float(pad))
    parts = []
    for label, man, *_ in items:
        if man is None:
            continue
        man = man ^ design
        parts.append((label, man if keepout is None else man - keepout))
    return design, keep, keepout, parts


def region_solids(job, rundir):
    """-> (design, keep, keepout) as manifold3d solids (keep, keepout may be None). keep includes the pads, clipped to the design
    space and with the keep-outs removed."""
    return region_parts(job, rundir)[:3]


# ---------------------------------------------------------------------------------------------- the problem
def _node_mask(cells):
    nodes = np.zeros(tuple(n + 1 for n in cells.shape), bool)
    for i in (0, 1):
        for j in (0, 1):
            for k in (0, 1):
                nodes[i:i + cells.shape[0], j:j + cells.shape[1], k:k + cells.shape[2]] |= cells
    return nodes


def _cells_at(nodes, active):
    """Active cells that touch any of the nodes (k,3 indices)."""
    mask = np.zeros(tuple(n + 1 for n in active.shape), bool)
    mask[tuple(nodes.T)] = True
    out = np.zeros(active.shape, bool)
    for i in (0, 1):
        for j in (0, 1):
            for k in (0, 1):
                out |= mask[i:i + active.shape[0], j:j + active.shape[1], k:k + active.shape[2]]
    return out & active


def build_problem(job, rundir):
    """job.json -> (Problem, meta). meta: h, origin, shape, cells, solid_cells, warnings, load_cells {load id: bool cells}, and also
    active, solid (bool cells), volfrac, target_volume (mm3), min_member, pad."""
    from .engines import Case, EngineError, Problem, get_engine

    V, T, F, info = load_design(job, rundir)
    s = job.get("settings") or {}
    mat = job.get("material") or {}
    cases = job.get("cases") or []
    if not job.get("supports"):
        raise GenError("there is no support: fix at least one face of the design space")
    if not any(c.get("loads") for c in cases):
        raise GenError("there is no load: add at least one load to a load case")
    for c in cases:
        if not c.get("loads"):
            raise GenError(f"load case '{c.get('name') or c['id']}' has no load: add one or remove the case")

    h, origin, shape, member, pad = grid_of(job, V, T)
    warnings = []
    if member < 2 * h * (1 - 1e-9):
        raise GenError(f"the smallest member {member:.2f} mm is below 2 cells ({2 * h:.2f} mm): make it larger or use a finer quality")
    if member < 3 * h * (1 - 1e-9):
        warnings.append(f"the smallest member {member:.2f} mm is below 3 cells ({3 * h:.2f} mm): thin members may come out rough")
    design, keep, keepout, keep_items, outs = _regions(job, rundir, V, T, F, info, pad)

    inside = voxelize(V, T, origin, h, shape)
    active = inside.copy()
    out_cells = []
    for label, man in outs:
        cells = voxelize(*mesh_of(man), origin, h, shape) & inside
        if not cells.any() and (man ^ design).volume() < 1e-6:
            warnings.append(f"the {label} does not touch the design space, so it has no effect")
        out_cells.append((label, cells))
        active &= ~cells
    solid = np.zeros(shape, bool)
    for label, man, depth, faces, widen in keep_items:
        if man is None:
            continue
        if depth is not None and depth < 0.75 * h:                      # thinner than the grid: still give it a layer of cells
            man = _layer(V, T, F, faces, 0.75 * h, EPS_OUT, info, label, widen=widen)
        solid |= voxelize(*mesh_of(man), origin, h, shape)
    solid &= active

    n_active = int(active.sum())
    if not n_active:
        raise GenError("no cell of the design space is left to work with (it is thinner than a cell, or keep-outs cover it)")
    max_cells = int(job.get("max_cells") or 300000)
    if n_active > max_cells:
        raise GenError(f"{n_active} cells is more than the {max_cells} allowed: use a coarser quality")

    node_active = _node_mask(active)
    all_nodes = np.argwhere(node_active)
    all_pos = origin + all_nodes * h

    def near_nodes(faces, what, reach):
        idx = _face_tris(F, faces, info, what)
        tri = T[idx]
        used = V[np.unique(tri)]
        box = np.nonzero(((all_pos >= used.min(axis=0) - reach * h) & (all_pos <= used.max(axis=0) + reach * h)).all(axis=1))[0]
        pi = near_triangles(all_pos[box], V, tri, reach * h)[0]
        return box[np.unique(pi)]

    def nodes_of(faces, what):
        for reach in (NEAR, 1.2):
            found = near_nodes(faces, what, reach)
            if len(found):
                return found
        raise GenError(f"{what} has no active cells next to its faces: a keep-out covers them, or the feature is thinner than a cell")

    fixed = np.zeros(node_active.shape, bool)
    support_cells = []
    for sup in job["supports"]:
        what = f"support '{sup.get('name') or sup['id']}'"
        nodes = all_nodes[nodes_of(sup.get("faces"), what)]
        fixed[tuple(nodes.T)] = True
        support_cells.append(_cells_at(nodes, active))

    # connectivity: every load must reach a support through active cells (face neighbours)
    load_faces = {ld["id"]: (f"load '{ld.get('name') or ld['id']}'", ld.get("faces")) for c in cases for ld in c["loads"]
                  if ld.get("kind") != "weight"}
    load_near = {lid: _cells_at(all_nodes[nodes_of(faces, what)], active) for lid, (what, faces) in load_faces.items()}

    def supported(cells):
        labels = ndimage.label(cells)[0]
        good = np.unique(np.concatenate([labels[sc & cells] for sc in support_cells]))
        return np.isin(labels, good[good > 0])

    def cut_off(cells):
        held = supported(cells)
        return [lid for lid, lc in load_near.items() if (lc & held).sum() < 0.98 * (lc & cells).sum()]

    broken = cut_off(active)
    if broken:
        culprits = [label for label, cells in out_cells if cells.any() and broken[0] not in cut_off(active | cells)]
        if not culprits and out_cells and not cut_off(inside):
            culprits = [label for label, cells in out_cells if cells.any()]
        why = f"the {' and the '.join(culprits)} separates them" if culprits else "the design space is in separate pieces"
        raise GenError(f"{load_faces[broken[0]][0]} is not connected to any support through the design space: {why}")
    held = supported(active)
    if (active & ~held).any():                                  # loose cells would float in the solve
        lost = int((active & ~held).sum())
        if lost > 0.005 * n_active:
            warnings.append(f"{lost} cells are not connected to any support and are left out")
        active, solid = active & held, solid & held
        n_active = int(active.sum())
        node_active = _node_mask(active)
        all_nodes = np.argwhere(node_active)
        all_pos = origin + all_nodes * h

    # volume target
    density = float(mat.get("density") or 0)
    target = s.get("target") or {}
    v_exact = float((design if keepout is None else design - keepout).volume())     # what a volume fraction is a fraction of
    if target.get("mode") == "mass":
        if not density > 0:
            raise GenError("a mass target needs a material with a density")
        volfrac = float(target.get("mass_g") or 0) / density * 1000.0 / v_exact
        if volfrac >= 1:
            raise GenError(f"the mass target {target.get('mass_g'):g} g is not less than the full design space "
                           f"({v_exact / 1000 * density:.1f} g)")
    else:
        volfrac = float(target.get("fraction") or 0.3)
    if not 0 < volfrac < 1:
        raise GenError("the volume target must be above 0 and below the full design space")
    n_solid = int(solid.sum())
    if n_solid >= volfrac * n_active:
        names = ", ".join(label for label, man, *_ in keep_items if man is not None)
        raise GenError(f"the solid regions alone ({names}) fill {n_solid / n_active:.0%} of the design space, more than the volume "
                       f"target of {volfrac:.0%}: raise the target, or make the pad or keep regions smaller")

    # loads
    mass_g = volfrac * v_exact / 1000.0 * density
    load_cells, out_cases = {}, []
    for c in cases:
        acc = np.zeros(node_active.shape + (3,))
        for ld in c["loads"]:
            what = f"load '{ld.get('name') or ld['id']}'"
            if ld.get("kind") == "weight":
                if not mass_g > 0:
                    raise GenError(f"{what}: the part's own weight needs a material density")
                count = np.zeros(node_active.shape)
                for i in (0, 1):
                    for j in (0, 1):
                        for k in (0, 1):
                            count[i:i + shape[0], j:j + shape[1], k:k + shape[2]] += active
                force = _unit(_dir(ld, [0, 0, -1]), what) * mass_g / 1000 * G_MS2 * float(ld.get("g", 1.0))
                w = count[tuple(all_nodes.T)]
                about = w @ all_pos / w.sum()
                acc[tuple(all_nodes.T)] += distribute(all_pos, w, force, np.zeros(3), about)
                continue
            found = nodes_of(ld.get("faces"), what)
            try:
                f = face_nodal_forces(V, T, F, ld["faces"], ld, info, all_pos[found])
            except GenError:
                found = near_nodes(ld["faces"], what, 1.5)              # one row of nodes cannot carry every moment: take more
                f = face_nodal_forces(V, T, F, ld["faces"], ld, info, all_pos[found])
            nodes = all_nodes[found]
            np.add.at(acc, tuple(nodes.T), f)
            load_cells[ld["id"]] = _cells_at(nodes[np.abs(f).max(axis=1) > 0] if np.abs(f).max() > 0 else nodes, active)
        nz = np.argwhere(np.abs(acc).max(axis=3) > 1e-12)
        if not len(nz):
            raise GenError(f"load case '{c.get('name') or c['id']}' adds up to nothing: check the load values")
        out_cases.append(Case(name=c.get("name") or c["id"], weight=float(c.get("weight", 1.0)), nodes=nz,
                              forces=acc[tuple(nz.T)]))

    rmin = member / 2.0                                   # the engine keeps members of 2 * rmin and has its own floor
    E, nu = float(mat.get("E") or 0), float(mat.get("nu") if mat.get("nu") is not None else 0.35)
    if not E > 0:
        raise GenError("the material has no Young's modulus")
    build = s.get("print_dir") or None
    problem = Problem(active=active, solid=solid, fixed=fixed, cases=out_cases, h=h, origin=np.asarray(origin, float), E=E, nu=nu,
                      volfrac=volfrac, rmin=rmin, build_dir=build, max_iter=int(s.get("max_iter") or 80), start=None)
    try:
        engine = get_engine()
        engine.check(problem)
        need, have = engine.estimate_mb(n_active), float(job.get("mem_mb") or 2560)
    except EngineError as ex:
        raise GenError(str(ex)) from None
    except (ImportError, NotImplementedError):
        need = have = 0
    if need > have:
        raise GenError(f"{n_active} cells need about {int(need)} MB of memory, more than the {int(have)} MB allowed: "
                       f"use a coarser quality")
    meta = {"h": float(h), "origin": [float(v) for v in origin], "shape": [int(v) for v in shape], "cells": n_active,
            "solid_cells": n_solid, "warnings": warnings, "load_cells": load_cells, "active": active, "solid": solid,
            "volfrac": float(volfrac), "target_volume": float(volfrac * v_exact), "min_member": float(member), "pad": float(pad)}
    return problem, meta
