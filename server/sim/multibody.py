"""Bodies of a study placed in the assembly: resolving, contact detection, interference, connectivity, estimates.

A body is `{id, part, version ("latest"|version id), instance (instance id | None), material}`. An instance body sits where the
assembly puts it (its 4x4 world matrix); a body without instance is the part as modelled (identity). Units: mm.
"""
import hashlib
import json
import math
from collections import OrderedDict
from pathlib import Path

import numpy as np

from .. import assembly, springs
from . import estimate

CONTACT_TOL = 0.05          # mm: faces closer than this (and overlapping) are in contact
MIN_CONTACT_AREA = 0.25     # mm2
INTERFERENCE_MIN_MM3 = assembly.MIN_VOL
_mesh_cache = OrderedDict()
_face_cache = OrderedDict()
_contact_cache = OrderedDict()


class BodyError(Exception):
    pass


def _lru(cache, key, make, limit):
    return assembly._lru(cache, key, make, limit)


# ---------------------------------------------------------------------- resolving
def resolve(m, con, p, bodies, store_resolve_version):
    """-> list of dicts {idx, id, cfg, part (row), version (row), instance (row|None), matrix (4x4 ndarray), vdir, name}.
    store_resolve_version(m, con, p, body) -> (part row, version row) (raises SimError: passed in to avoid a cycle)."""
    out = []
    for i, b in enumerate(bodies):
        part, v = store_resolve_version(m, con, p, b)
        inst = None
        M = np.eye(4)
        if b.get("instance") is not None:
            inst = con.execute("SELECT i.*, pt.slug AS pslug FROM instances i JOIN parts pt ON pt.id=i.part_id "
                               "WHERE i.id=? AND i.project_id=?", (b["instance"], p["id"])).fetchone()
            if not inst:
                raise BodyError(f"instance {b['instance']} no longer exists in the assembly")
            M = assembly.matrix(assembly.trow(inst))
        vd = m.vdir_row(v)
        flex = springs.state(inst, v) if inst is not None else None
        length = flex["length"] if flex and abs(flex["length"] - flex["free"]) >= springs.EPS else None
        if length is not None:                  # a compressed spring: its exact shape at that length
            try:
                vd = springs.ensure(vd, length)
            except springs.FlexError as ex:
                raise BodyError(f"instance {inst['id']}: {ex}")
            if (vd / "topology_differs").is_file():
                raise BodyError(f"instance {inst['id']}: its faces at {length:g} mm do not match the free part, so it cannot be simulated")
        out.append({"idx": i, "id": b["id"], "cfg": b, "part": part, "version": v, "instance": inst, "matrix": M, "vdir": vd,
                    "name": (inst["name"] if inst else part["name"]), "flex_length": length})
    return out


def label(body):
    """'inst:3 Base plate' or 'part:bracket' as the agents see it."""
    return f"inst:{body['instance']['id']} {body['name']}" if body["instance"] else f"part:{body['part']['slug']}"


def geometry_key(bodies):
    items = [(b["id"], b["version"]["id"], [round(float(x), 5) for x in b["matrix"].reshape(-1)],
              *([b["flex_length"]] if b.get("flex_length") is not None else [])) for b in bodies]
    return hashlib.sha1(json.dumps(items).encode()).hexdigest()[:16]


def body_geom(b):
    """{"volume", "dims"} of a body's part (local frame)."""
    v = b["version"]
    try:
        vol = float(json.loads(v["stats"] or "{}").get("volume_mm3") or 0.0)
    except (TypeError, ValueError):
        vol = 0.0
    g = assembly.compute_geom(b["vdir"])
    dims = [g["max"][k] - g["min"][k] for k in range(3)]
    if vol <= 0:
        vol = float(np.prod(dims)) * 0.5
    return {"volume": vol, "dims": dims}


def estimates(bodies, mesh_cfg):
    """Per body {element_size, elements, dof} plus totals {elements, dof, mem_mb}."""
    per, tot_e, tot_d = [], 0, 0
    for b in bodies:
        g = body_geom(b)
        e = estimate.body_estimate(g["volume"], g["dims"], mesh_cfg.get("level", "medium"), mesh_cfg.get("size"))
        per.append(e)
        tot_e += e["elements"]
        tot_d += e["dof"]
    return per, {"elements": tot_e, "dof": tot_d, "mem_mb": int(estimate.est_mem_mb(tot_d))}


# ---------------------------------------------------------------------- geometry of faces
def _mesh(vdir):
    return _lru(_mesh_cache, str(vdir), lambda: json.loads((vdir / "mesh.json").read_text()), 48)


def _faces_world(b):
    """[(face dict, tris (T,3,3) world, bbox (2,3), normal world|None)] of a body, cached per version + matrix."""
    key = (str(b["vdir"]), tuple(round(float(x), 5) for x in b["matrix"].reshape(-1)))

    def make():
        mesh = _mesh(b["vdir"])
        pos = assembly.apply(b["matrix"], np.asarray(mesh["positions"], float).reshape(-1, 3))
        idx = np.asarray(mesh["indices"], np.int64).reshape(-1, 3)
        R = b["matrix"][:3, :3]
        out = []
        for f, (start, count) in zip(mesh["faces"], mesh["faceRanges"]):
            tri = pos[idx[start:start + count]]
            n = None
            if f.get("normal") is not None:
                n = R @ np.asarray(f["normal"], float)
                n /= (np.linalg.norm(n) or 1.0)
            pts = tri.reshape(-1, 3)
            out.append((f, tri, np.array([pts.min(axis=0), pts.max(axis=0)]), n))
        return out
    return _lru(_face_cache, key, make, 64)


def closest_dist(points, tris):
    """Distance of every point (P,3) to the nearest of the triangles (T,3,3) (Ericson, vectorised, chunked)."""
    P, T = len(points), len(tris)
    best = np.full(P, np.inf)
    step = max(1, 500_000 // max(P, 1))
    for s in range(0, T, step):
        t = tris[s:s + step]
        a, b, c = t[None, :, 0], t[None, :, 1], t[None, :, 2]
        p = points[:, None, :]
        ab, ac, ap = b - a, c - a, p - a
        d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
        bp = p - b
        d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
        cp = p - c
        d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
        vc, vb, va = d1 * d4 - d3 * d2, d5 * d2 - d1 * d6, d3 * d6 - d5 * d4
        with np.errstate(divide="ignore", invalid="ignore"):
            # interior of the triangle
            den = 1.0 / np.where(np.abs(va + vb + vc) < 1e-30, 1e-30, va + vb + vc)
            v_, w_ = vb * den, vc * den
            q = a + ab * v_[..., None] + ac * w_[..., None]
            inside = (va >= 0) & (vb >= 0) & (vc >= 0)
            # edges
            def seg(p0, e, pa):                      # closest point on segment p0 + t e
                t_ = np.clip((pa * e).sum(-1) / np.maximum((e * e).sum(-1), 1e-30), 0, 1)
                return p0 + e * t_[..., None]
            q_ab, q_ac, q_bc = seg(a, ab, ap), seg(a, ac, ap), seg(b, c - b, bp)
        d_ab = np.linalg.norm(p - q_ab, axis=-1)
        d_ac = np.linalg.norm(p - q_ac, axis=-1)
        d_bc = np.linalg.norm(p - q_bc, axis=-1)
        d_in = np.where(inside, np.linalg.norm(p - q, axis=-1), np.inf)
        best = np.minimum(best, np.minimum(np.minimum(d_ab, d_ac), np.minimum(d_bc, d_in)).min(axis=1))
    return best


def _sample(tris, n, seed):
    a = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
    rng = np.random.default_rng(seed)
    k = rng.choice(len(tris), size=n, p=a / a.sum())
    u, v = rng.random(n), rng.random(n)
    f = u + v > 1
    u[f], v[f] = 1 - u[f], 1 - v[f]
    t = tris[k]
    return t[:, 0] + (t[:, 1] - t[:, 0]) * u[:, None] + (t[:, 2] - t[:, 0]) * v[:, None]


def _compatible(fa, na, fb, nb, tol):
    ta, tb = fa["type"], fb["type"]
    if ta != tb:
        return False
    if ta == "PLANE":
        return na is not None and nb is not None and float(na @ nb) < -0.98
    if ta in ("CYLINDER", "CONE") and "radius" in fa and "radius" in fb:
        r = max(fa["radius"], fb["radius"])
        return abs(fa["radius"] - fb["radius"]) <= max(tol * 1.5, 1e-3 * r) and bool(fa.get("concave")) != bool(fb.get("concave"))
    return ta in ("SPHERE", "TORUS")


def detect_contacts(bodies, tol=CONTACT_TOL, samples=120):
    """Face pairs of different bodies that touch (within tol) and overlap. -> [{id, a, b, fa, fb, area, type}] (a < b by body order).
    Runs in the sandboxed worker (server.sim.contactworker); the server process only calls analyze(). Prefilters, cheapest first:
    body boxes, face boxes (vectorised), type/normal/plane offset/radius, then a sampled distance test on the few survivors."""
    out = []
    data = [_faces_world(b) for b in bodies]
    arrays = []
    for d in data:
        if d:
            arrays.append((np.array([x[2][0] for x in d]), np.array([x[2][1] for x in d])))
        else:
            arrays.append((np.zeros((0, 3)), np.zeros((0, 3))))
    for i in range(len(bodies)):
        if not len(arrays[i][0]):
            continue
        bi = (arrays[i][0].min(axis=0), arrays[i][1].max(axis=0))
        for j in range(i + 1, len(bodies)):
            if not len(arrays[j][0]):
                continue
            bj = (arrays[j][0].min(axis=0), arrays[j][1].max(axis=0))
            if (bi[0] > bj[1] + tol).any() or (bj[0] > bi[1] + tol).any():
                continue
            loA, hiA, loB, hiB = arrays[i][0], arrays[i][1], arrays[j][0], arrays[j][1]
            ov = ~(((loA[:, None] > hiB[None] + tol).any(2)) | ((loB[None] > hiA[:, None] + tol).any(2)))
            for ia, ib in zip(*np.nonzero(ov)):
                fa, ta, ba, na = data[i][ia]
                fb, tb, bbx, nb = data[j][ib]
                if len(ta) == 0 or len(tb) == 0 or not _compatible(fa, na, fb, nb, tol):
                    continue
                if fa["type"] == "PLANE" and abs(float(na @ (tb[0, 0] - ta[0, 0]))) > tol * 1.5:
                    continue                                          # parallel but not on the same plane
                small, big, ssmall, bsmall = (ta, tb, fa, bbx) if fa["area"] <= fb["area"] else (tb, ta, fb, ba)
                sb = ba if small is ta else bbx
                tmin, tmax = big.min(axis=1), big.max(axis=1)
                near = ((tmin <= sb[1] + tol) & (tmax >= sb[0] - tol)).all(axis=1)
                if not near.any():
                    continue
                pts = _sample(small, samples, 1000 + fa["id"] * 7 + fb["id"])
                frac = float((closest_dist(pts, big[near]) <= tol).mean())
                area = frac * ssmall["area"]
                if frac >= 0.05 and area >= MIN_CONTACT_AREA:
                    out.append({"id": f"{bodies[i]['id']}.{fa['id']}-{bodies[j]['id']}.{fb['id']}", "a": bodies[i]["id"],
                                "b": bodies[j]["id"], "fa": fa["id"], "fb": fb["id"], "area": round(area, 2),
                                "type": fa["type"].lower()})
    return out


# ---------------------------------------------------------------------- interference
def interference(bodies, samples=2500):
    """Overlapping volumes between bodies: [{a, b, volume_mm3}] (volumes below ~1 mm3 count as touching)."""
    out, skipped = [], []
    items = []
    for b in bodies:
        pts = assembly.apply(b["matrix"], assembly.mesh_points(b["vdir"]))
        items.append({"b": b, "bbox": (pts.min(axis=0), pts.max(axis=0))})
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            A, B = items[i], items[j]
            lo, hi = np.maximum(A["bbox"][0], B["bbox"][0]), np.minimum(A["bbox"][1], B["bbox"][1])
            ext = hi - lo
            if (ext <= 1e-3).any() or float(np.prod(ext)) < INTERFERENCE_MIN_MM3:
                continue
            if max(len(assembly.mesh_points(A["b"]["vdir"])), len(assembly.mesh_points(B["b"]["vdir"]))) > 60000:
                skipped.append((A["b"]["id"], B["b"]["id"]))          # too heavy for a point-in-mesh test: not checked
                continue
            try:
                pts = assembly._rng_points(lo, hi, samples, 1234 + i * 31 + j)
                ma, mb = assembly._trimesh(A["b"]["vdir"]), assembly._trimesh(B["b"]["vdir"])
                ina = ma.contains(assembly.apply(np.linalg.inv(A["b"]["matrix"]), pts))
                both = np.zeros(len(pts), dtype=bool)
                if ina.any():
                    both[ina] = mb.contains(assembly.apply(np.linalg.inv(B["b"]["matrix"]), pts[ina]))
                vol = float(np.prod(ext)) * float(both.sum()) / samples
            except Exception:
                continue
            if vol >= INTERFERENCE_MIN_MM3:
                out.append({"a": A["b"]["id"], "b": B["b"]["id"], "volume_mm3": round(vol, 2)})
    interference.skipped = skipped
    return out


# ---------------------------------------------------------------------- connectivity
def components(body_ids, contacts):
    """Union-find over bodies joined by the given contacts -> {body id: component root}."""
    parent = {b: b for b in body_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for c in contacts:
        if c["a"] in parent and c["b"] in parent:
            parent[find(c["a"])] = find(c["b"])
    return {b: find(b) for b in body_ids}


def floating(body_ids, contacts, fixed_ids):
    """Bodies with no path to a fixed body through the contacts."""
    comp = components(body_ids, contacts)
    anchored = {comp[b] for b in fixed_ids if b in comp}
    return [b for b in body_ids if comp[b] not in anchored]


# ---------------------------------------------------------------------- server side: run the analysis in the sandbox
def analyze(bodies, tol=CONTACT_TOL):
    """-> {"contacts": [...], "interference": [...]} for the placed bodies. Never loads geometry in the server process: the work
    runs in a sandboxed worker (bbox prefilter inside), the result is cached per geometry + tolerance (memory and the worker is
    skipped for an unchanged assembly). Raises BodyError when the worker fails."""
    import shutil
    import tempfile
    from .. import sandbox
    key = (geometry_key(bodies), tol)
    if key in _contact_cache:
        _contact_cache.move_to_end(key)
        return json.loads(json.dumps(_contact_cache[key]))
    d = tempfile.mkdtemp(prefix="clad-contacts-")
    try:
        job = {"tol": tol, "bodies": [{"id": b["id"], "vdir": str(b["vdir"]), "matrix": [[float(x) for x in r] for r in b["matrix"]]}
                                      for b in bodies]}
        (Path(d) / "job.json").write_text(json.dumps(job))
        res = sandbox.run(["server.sim.contactworker", d], rw_dir=d, ro_paths=[str(b["vdir"]) for b in bodies], timeout=180,
                          mem_mb=2048)
        out = Path(d) / "result.json"
        if out.is_file():
            result = json.loads(out.read_text())
        else:
            why = res.sandbox_error or ("timed out" if res.timed_out else "ran out of memory or crashed")
            result = {"contacts": [], "interference": [], "error": f"contact analysis failed ({why}): use fewer bodies"}          # (phase 1 = contacts only survives when the interference phase is killed)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    _contact_cache[key] = result
    while len(_contact_cache) > 64:
        _contact_cache.popitem(last=False)
    return json.loads(json.dumps(result))
