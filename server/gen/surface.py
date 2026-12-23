"""Generative design, grid to shape (contract 19, section 4 step 3 and section 12): the density field becomes one watertight body.

Units mm. Density arrays are indexed [x, y, z], cell (i,j,k) centred at origin + (i+0.5, j+0.5, k+0.5) * h. The density is extended a few
cells past the design space, smoothed lightly, turned into a level set with manifold3d, joined with the exact keep solids and pads,
intersected with the exact design space, and the keep-outs are subtracted: faces and holes at the interfaces are the design's own.

Files: STL is binary. preview.bin is little-endian u32 V, u32 T, f32[3V], u32[3T].
"""
from __future__ import annotations

import os
import struct
from pathlib import Path

import manifold3d as m3
import numpy as np
from scipy import ndimage

from .voxel import (WELD, GenError, load_design, mesh_of, mesh_volume, near_triangles, region_parts, tri_geometry, voxelize, weld)

PAD_CELLS = 3                # layers added around the grid for the extension
EXTEND = 3.0                 # cells: how far the density is carried past the design space
SIGMA = 0.45                 # smoothing, cells (light: members of 3 cells keep their size)
FACE_TOL = 0.03              # mm: a result triangle this close to a design triangle (and parallel) lies on that face
THR_MAX = 0.7                # never cut leaner than this: the optimiser's surface is at 0.5 and its members have their full size
                             # there; near 1 the cut eats half a cell off every free face and leaves skins and hairline necks
GREY = 0.25                  # a density with less than this share of in-between values is an optimised two-phase design
VOLUME_TOL = 0.02            # relative, final volume against the target
PREVIEW_MAX = 60000          # triangles


# ---------------------------------------------------------------------------------------------- field
def _field(density, active):
    """Density padded by PAD_CELLS, carried from the nearest active cell past the design space, smoothed."""
    d = np.pad(np.clip(np.asarray(density, np.float32), 0, 1), PAD_CELLS)
    a = np.pad(np.asarray(active, bool), PAD_CELLS)
    dist, idx = ndimage.distance_transform_edt(~a, return_indices=True)
    d = np.where(dist <= EXTEND, d[tuple(idx)], 0.0).astype(np.float32)
    return ndimage.gaussian_filter(d, SIGMA, mode="constant")


def _level_set(field, thr, origin, h):
    """The body where the trilinear field (samples at cell centres) is above thr."""
    used = np.argwhere(field > thr)
    if not len(used):
        return m3.Manifold()
    lo = np.maximum(used.min(axis=0) - 1, 0)
    hi = np.minimum(used.max(axis=0) + 2, field.shape)
    sub = np.pad(field[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]] - np.float32(thr), 1, constant_values=-float(thr))
    nx, ny, nz = sub.shape
    x0, y0, z0 = (np.asarray(origin, float) + (lo - PAD_CELLS - 1 + 0.5) * h).tolist()
    values, inv = sub.ravel().tolist(), 1.0 / h
    sy, sx = nz, ny * nz
    mx, my, mz = nx - 1.000001, ny - 1.000001, nz - 1.000001

    def sdf(x, y, z):                              # called about once per grid point: plain Python, no numpy
        u, v, w = (x - x0) * inv, (y - y0) * inv, (z - z0) * inv
        u = 0.0 if u < 0.0 else (mx if u > mx else u)
        v = 0.0 if v < 0.0 else (my if v > my else v)
        w = 0.0 if w < 0.0 else (mz if w > mz else w)
        i, j, k = int(u), int(v), int(w)
        u -= i
        v -= j
        w -= k
        p = i * sx + j * sy + k
        a = values[p] + (values[p + 1] - values[p]) * w
        b = values[p + sy] + (values[p + sy + 1] - values[p + sy]) * w
        c = values[p + sx] + (values[p + sx + 1] - values[p + sx]) * w
        d = values[p + sx + sy] + (values[p + sx + sy + 1] - values[p + sx + sy]) * w
        a += (b - a) * v
        c += (d - c) * v
        return a + (c - a) * u

    bounds = [x0, y0, z0, x0 + (nx - 1) * h, y0 + (ny - 1) * h, z0 + (nz - 1) * h]
    return m3.Manifold.level_set(sdf, bounds, h, 0.0)


def _estimator(field, origin, h, shape, design, keep, keepout):
    """-> volume(thr) without building the surface: the field sampled at 8 points per cell, inside the exact solids."""
    fine = tuple(2 * n for n in shape)
    hf = h / 2

    def vox(man):
        return voxelize(*mesh_of(man), origin, hf, fine) if man is not None else np.zeros(fine, bool)

    inside = vox(design) & ~vox(keepout)
    solid = vox(keep) & inside
    ijk = np.nonzero(inside & ~solid)
    at = np.stack([(i + 0.5) / 2 - 0.5 + PAD_CELLS for i in ijk])
    values = np.sort(ndimage.map_coordinates(field, at, order=1, mode="nearest"))
    n_solid = int(solid.sum())

    def volume(thr):
        return (n_solid + len(values) - int(np.searchsorted(values, thr, "right"))) * hf ** 3

    return volume


def _threshold(volume, target):
    lo, hi = 0.02, 0.98                          # volume falls as the threshold rises
    for _ in range(30):
        mid = (lo + hi) / 2
        if volume(mid) > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------------------------------------------------------------------------------------------- faces
def map_faces(V, T, dV, dT, dF, tol=FACE_TOL):
    """For each triangle of (V, T): the design face it lies on (close to it and facing the same way), else -1."""
    out = np.full(len(T), -1, np.int32)
    if not len(T):
        return out
    cen, av = tri_geometry(V, T)
    _, dav = tri_geometry(dV, dT)
    n = av / np.maximum(np.linalg.norm(av, axis=1), 1e-20)[:, None]
    dn = dav / np.maximum(np.linalg.norm(dav, axis=1), 1e-20)[:, None]
    pi, ti, dist = near_triangles(cen, dV, dT, tol)
    ok = np.einsum("ij,ij->i", n[pi], dn[ti]) > 0.9
    pi, ti, dist = pi[ok], ti[ok], dist[ok]
    order = np.lexsort((dist, pi))
    pi, ti = pi[order], ti[order]
    first = np.r_[True, pi[1:] != pi[:-1]] if len(pi) else np.zeros(0, bool)
    out[pi[first]] = np.asarray(dF)[ti[first]]
    return out


def _separate(V, T, move=3e-4):
    """Where two sheets of the body touch along an edge, their vertices share a position: a file without connectivity (STL) would
    then not be watertight. Only those vertices are moved, a hair (moving more, or other vertices, would make tiny triangles cross
    each other)."""
    V = V.copy()
    for _ in range(4):
        _, group = np.unique(np.round(V / WELD).astype(np.int64), axis=0, return_inverse=True)
        group = group.reshape(-1)
        W = group[T]
        W = W[(W[:, 0] != W[:, 1]) & (W[:, 1] != W[:, 2]) & (W[:, 2] != W[:, 0])]
        e = np.sort(np.concatenate([W[:, [0, 1]], W[:, [1, 2]], W[:, [2, 0]]]), axis=1)
        keys, count = np.unique(e, axis=0, return_counts=True)
        bad = np.unique(keys[count != 2])
        if not len(bad):
            break
        total, n = np.zeros_like(V), np.zeros(len(V))
        for k in range(3):                              # towards the middle of its own neighbours: each sheet pulls back into its
            np.add.at(total, T[:, k], V[T[:, (k + 1) % 3]])      # own wedge, whether the wedges are material or void
            np.add.at(n, T[:, k], 1)
        way = total / np.maximum(n, 1)[:, None] - V
        way /= np.maximum(np.linalg.norm(way, axis=1), 1e-20)[:, None]
        at = np.nonzero(np.isin(group, bad))[0]
        V[at] += move * way[at]
    return V


# ---------------------------------------------------------------------------------------------- the body
def extract(density, meta, job, rundir, target_volume):
    """-> {manifold, V, T, F, volume, warnings}; F is the design face id of each triangle, or -1."""
    dV, dT, dF, _ = load_design(job, rundir)
    design, keep, keepout, keep_parts = region_parts(job, rundir)
    h, origin = float(meta["h"]), np.asarray(meta["origin"], float)
    shape = tuple(np.asarray(density).shape)
    active = meta.get("active")
    if active is None:
        active = voxelize(dV, dT, origin, h, shape)
        if keepout is not None:
            active &= ~voxelize(*mesh_of(keepout), origin, h, shape)
    field = _field(density, active)
    estimate = _estimator(field, origin, h, shape, design, keep, keepout)

    supports = [(s.get("name") or s["id"], [int(f) for f in s.get("faces") or []]) for s in job.get("supports") or []]
    loads = [(ld.get("name") or ld["id"], [int(f) for f in ld.get("faces") or []])
             for c in job.get("cases") or [] for ld in c.get("loads") or [] if ld.get("kind") != "weight" and ld.get("faces")]

    def build(thr):
        body = _level_set(field, thr, origin, h)
        if not body.is_empty():
            body = body.simplify(0.06 * h)
        if keep is not None:
            body = body + keep
        body = body ^ design
        if keepout is not None:
            body = body - keepout
        body = body.simplify(0.004)                          # only removes slivers
        lo, hi = np.split(np.array(design.bounding_box()), 2)
        at = np.array(body.bounding_box()) if not body.is_empty() else np.r_[lo, hi]
        if (at[:3] < lo - 1e-3).any() or (at[3:] > hi + 1e-3).any():    # it moved a vertex past a design face: clip again
            body = body ^ design
        return _connected(body, supports, loads, dV, dT, dF, h, keep_parts)

    d = np.asarray(density)
    grey = np.count_nonzero((d > 0.1) & (d < 0.9)) / max(np.count_nonzero(d > 0.1), 1)
    top = THR_MAX if grey < GREY else 0.98           # a graded field has no surface of its own: cut wherever the volume says
    aim, best = float(target_volume), None
    for _ in range(4):                                       # correct the estimate by what the real surface gives
        thr = min(_threshold(estimate, aim), top)
        result = build(thr)
        error = result["volume"] - target_volume
        if best is None or (not result["problem"], -abs(error)) > (not best[0]["problem"], -abs(best[1])):
            best = (result, error, thr)
        if result["problem"]:
            aim += 0.15 * target_volume                      # too thin to hold together: try a fuller body
            continue
        if abs(error) <= VOLUME_TOL * target_volume:
            break
        aim = max(aim - error, 0.05 * target_volume)
    result, error, thr = best
    if result["problem"]:
        raise GenError(result["problem"])
    warnings = result["warnings"]
    if abs(error) > 0.05 * target_volume:
        warnings.append(f"the shape has {result['volume'] / 1000:.2f} cm3 instead of the {target_volume / 1000:.2f} cm3 aimed for"
                        + (" (solid regions, pads and the smallest member set a minimum)" if error > 0 else ""))
    man = result["manifold"]
    V, T = mesh_of(man)
    V = _separate(V, T)
    return {"manifold": man, "V": V, "T": T, "F": map_faces(V, T, dV, dT, dF), "volume": float(man.volume()),
            "warnings": warnings, "threshold": float(thr)}


def _connected(body, supports, loads, dV, dT, dF, h, keep_parts=()):
    """Keep the pieces held by a support (and carrying a load). -> {manifold, volume, warnings, problem}."""
    out = {"manifold": body, "volume": 0.0, "warnings": [], "problem": None}
    pieces = [p for p in body.decompose() if p.volume() > 1e-9] if not body.is_empty() else []
    if not pieces:
        out["problem"] = "nothing is left of the body: raise the volume target or use a finer quality"
        return out
    support_faces = {f for _, faces in supports for f in faces}
    load_faces = {f for _, faces in loads for f in faces}
    need = np.array(sorted(support_faces | load_faces))
    sel = np.isin(dF, need)
    face_area = np.linalg.norm(tri_geometry(dV, dT)[1], axis=1)
    areas = []
    for p in pieces:
        V, T = mesh_of(p)
        ids = map_faces(V, T, dV, dT[sel], dF[sel])
        a = np.linalg.norm(tri_geometry(V, T)[1], axis=1)
        areas.append({int(f): float(a[ids == f].sum()) for f in np.unique(ids) if f >= 0})

    def share(piece, faces):
        return sum(areas[piece].get(f, 0.0) for f in faces) / max(float(face_area[np.isin(dF, list(faces))].sum()), 1e-12)

    def on(piece, faces):
        return share(piece, faces) > 0.01

    held = [i for i in range(len(pieces)) if any(on(i, faces) for _, faces in supports)]
    if not held:
        out["problem"] = f"no part of the result touches the support '{supports[0][0] if supports else '?'}'"
        return out
    chosen = [i for i in held if any(on(i, faces) for _, faces in loads)] if loads else [max(held, key=lambda i: pieces[i].volume())]
    for name, faces in loads:
        if not any(on(i, faces) for i in chosen):
            out["problem"] = (f"the load '{name}' is not on the body that is held by the supports: raise the volume target, "
                              f"make the pad larger or use a finer quality")
            return out
    for name, faces in loads:
        part = sum(share(i, faces) for i in chosen)
        if part < 0.5:
            out["warnings"].append(f"only {part:.0%} of the faces of the load '{name}' are on the result: use a larger pad")
    for name, faces in supports:                  # face by face: a support with two holes must not lose one quietly
        missed = [f for f in faces if not any(on(i, [f]) for i in chosen)]
        if missed:
            what, where = (("not held", "it") if len(missed) == len(faces) else
                           ("only partly held", ", ".join(f"face:{f}" for f in missed)))
            out["warnings"].append(f"the support '{name}' is {what}: the finished shape does not reach {where}, so the part hangs "
                                   f"on fewer points than you marked")
    dropped = [p.volume() for i, p in enumerate(pieces) if i not in chosen]
    if sum(dropped) > h ** 3:
        out["warnings"].append(f"{len(dropped)} loose island{'s' if len(dropped) > 1 else ''} of {sum(dropped):.0f} mm3 dropped")
    if len(chosen) > 1:
        out["warnings"].append(f"the result is in {len(chosen)} separate pieces, each with its own support and load")
    man = pieces[chosen[0]] if len(chosen) == 1 else m3.Manifold.batch_boolean([pieces[i] for i in chosen], m3.OpType.Add)
    for label, solid in keep_parts:
        asked = float(solid.volume())
        lost = asked - float((solid ^ man).volume())
        if lost > max(h ** 3, 0.05 * asked):
            some = "" if lost > 0.95 * asked else "part of "
            out["warnings"].append(f"{some}the {label} was dropped as a loose island: it is not in the finished shape")
    out.update(manifold=man, volume=float(man.volume()))
    return out


# ---------------------------------------------------------------------------------------------- files
def _atomic(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_stl(path, V, T):
    """Binary STL."""
    V, T = np.asarray(V, float), np.asarray(T, np.int64)
    p = V[T]
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-20)[:, None]
    rec = np.zeros(len(T), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = n, p
    _atomic(path, b"Clad generative design".ljust(80, b" ") + struct.pack("<I", len(T)) + rec.tobytes())


def _surface_nets(d, thr):
    """A smooth closed shell around the samples above thr -> vertices in sample index units, triangles."""
    d = np.pad(d, 1)
    inside = d > thr
    cubes = tuple(n - 1 for n in d.shape)
    total, count = np.zeros(cubes + (3,), np.float32), np.zeros(cubes, np.int32)
    quads = []
    for axis in range(3):
        a = [slice(None)] * 3
        b = [slice(None)] * 3
        a[axis], b[axis] = slice(None, -1), slice(1, None)
        cross = np.argwhere(inside[tuple(a)] != inside[tuple(b)])
        if not len(cross):
            continue
        nxt = cross.copy()
        nxt[:, axis] += 1
        va, vb = d[tuple(cross.T)], d[tuple(nxt.T)]
        point = cross.astype(np.float32)
        point[:, axis] += (thr - va) / (vb - va)
        u, v = (axis + 1) % 3, (axis + 2) % 3
        ring = []
        for du, dv in ((1, 1), (0, 1), (0, 0), (1, 0)):              # the four cubes around the edge, counter-clockwise about axis
            c = cross.copy()
            c[:, u] -= du
            c[:, v] -= dv
            np.add.at(total, tuple(c.T), point)
            np.add.at(count, tuple(c.T), 1)
            ring.append(np.ravel_multi_index(tuple(c.T), cubes))
        q = np.stack(ring, axis=1)
        flip = ~inside[tuple(cross.T)]
        q[flip] = q[flip][:, ::-1]
        quads.append(q)
    if not quads:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.int64)
    q = np.concatenate(quads)
    used, inv = np.unique(q, return_inverse=True)
    q = inv.reshape(q.shape)
    at = np.unravel_index(used, cubes)
    V = total[at] / count[at][:, None] - 1.0                          # undo the padding
    return V, np.concatenate([q[:, [0, 1, 2]], q[:, [0, 2, 3]]])


def write_preview(path, density, meta):
    """The live shape: a smooth shell at density 0.5, coarsened until it has fewer than PREVIEW_MAX triangles."""
    h, origin = float(meta["h"]), np.asarray(meta["origin"], float)
    d = np.asarray(density, np.float32)
    step = 1
    while True:
        V, T = _surface_nets(d, 0.5)
        if len(T) < PREVIEW_MAX:
            break
        d = np.pad(d, [(0, n % 2) for n in d.shape])
        d = d.reshape(d.shape[0] // 2, 2, d.shape[1] // 2, 2, d.shape[2] // 2, 2).mean(axis=(1, 3, 5))
        step *= 2
    pos = origin + (V * step + step / 2) * h
    _atomic(path, struct.pack("<II", len(V), len(T)) + pos.astype("<f4").tobytes() + T.astype("<u4").tobytes())


# ---------------------------------------------------------------------------------------------- sections
def sections(V, T, axis, at, tol=0.2):
    """Cuts across `axis` ("x", "y" or "z") at the positions `at`. Outline points are [u, v] = the two other axes in x,y,z order:
    z -> [x, y], y -> [x, z], x -> [y, z]. -> [{at, area, outlines: [{hole, area, centroid: [u, v], points: [[u, v], ...]}]}]."""
    k = {"x": 0, "y": 1, "z": 2}.get(str(axis).lower())
    if k is None:
        raise GenError("the section axis must be x, y or z")
    V, T = weld(V, T)
    order = [i for i in range(3) if i != k] + [k]
    if k == 1:                                   # x,z,y is a mirror image: turn the triangles round
        T = T[:, ::-1]
    man = m3.Manifold(m3.Mesh64(vert_properties=np.ascontiguousarray(V[:, order]), tri_verts=np.ascontiguousarray(T, np.uint64)))
    if man.status() != m3.Error.NoError:
        raise GenError("the mesh is not closed, so it cannot be cut")
    out = []
    for z in at:
        cut = man.slice(float(z))
        if tol and not cut.is_empty():
            cut = cut.simplify(float(tol))
        outlines = []
        for poly in cut.to_polygons():
            p = np.asarray(poly, float)
            if len(p) < 3:
                continue
            q = p - p[0]
            r = np.roll(q, -1, axis=0)
            cr = q[:, 0] * r[:, 1] - q[:, 1] * r[:, 0]
            a = float(cr.sum() / 2)
            if abs(a) < 1e-6:
                continue
            centroid = p[0] + ((q + r) * cr[:, None]).sum(axis=0) / (6 * a)
            outlines.append({"hole": a < 0, "area": round(abs(a), 3), "centroid": [round(float(c), 3) for c in centroid],
                             "points": [[round(float(u), 3), round(float(v), 3)] for u, v in p]})
        outlines.sort(key=lambda o: (o["hole"], -o["area"]))
        out.append({"at": float(z), "area": round(sum(-o["area"] if o["hole"] else o["area"] for o in outlines), 3),
                    "outlines": outlines})
    return out


__all__ = ["extract", "map_faces", "write_stl", "write_preview", "sections", "mesh_volume"]
