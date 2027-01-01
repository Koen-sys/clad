"""Assemblies: per-project instances of parts (translation + XYZ Euler rotation), their API routes,
interference check and exports.

Transform convention: rotate about X, then Y, then Z (degrees), then translate (mm). A part is modelled on its
own on the bed (min Z = 0, centred in XY); an instance places it in the assembly.
Library part (no FastAPI) at the top, the routes are added by register(app, m) at the bottom, where `m` is the
server.app module (db, project_row, ...). Every route lives under /api/projects/{ref}/assembly.
"""
import ctypes
import gc
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from pathlib import Path

import numpy as np

from . import springs, viewmesh

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLAD_DATA", ROOT / "data")).resolve()
FIELDS = ("tx", "ty", "tz", "rx", "ry", "rz")
GAP_FLOAT = 0.2          # mm: bbox gap below which two instances count as touching
MIN_VOL = 1.0            # mm3: smaller interferences are treated as touching
GAP_NEW = 10.0           # mm between the assembly and a newly added instance


# ---------------------------------------------------------------- transforms
def matrix(t):
    """4x4 numpy matrix of a transform dict/tuple (tx, ty, tz, rx, ry, rz)."""
    tx, ty, tz, rx, ry, rz = [float(t[k]) for k in FIELDS] if isinstance(t, dict) else [float(v) for v in t]
    a, b, c = map(math.radians, (rx, ry, rz))
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    Rx = np.array([[1, 0, 0], [0, ca, -sa], [0, sa, ca]])
    Ry = np.array([[cb, 0, sb], [0, 1, 0], [-sb, 0, cb]])
    Rz = np.array([[cc, -sc, 0], [sc, cc, 0], [0, 0, 1]])
    M = np.eye(4)
    M[:3, :3] = Rz @ Ry @ Rx
    M[:3, 3] = [tx, ty, tz]
    return M


def apply(M, pts):
    P = np.asarray(pts, dtype=float).reshape(-1, 3)
    return P @ M[:3, :3].T + M[:3, 3]


# ---------------------------------------------------------------- geometry of built versions (cached)
_mesh_cache = OrderedDict()
_trimesh_cache = OrderedDict()
_bbox_cache = OrderedDict()       # (vdir, exact matrix) -> (mesh.json stamp, min, max)
BBOX_CACHE = 16384
MESH_CACHE_BYTES = 64 << 20       # vertex arrays kept; a count limit thrashed on assemblies with many different parts
_cache_lock = threading.Lock()    # guards get/put of the LRUs (request threads share them), never held while computing


def _put(cache, key, val, limit):
    with _cache_lock:
        cache[key] = val
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)


def _get(cache, key):
    with _cache_lock:
        val = cache.get(key)
        if val is not None:
            cache.move_to_end(key)
        return val


def _lru(cache, key, make, limit):
    val = _get(cache, key)
    if val is None:
        val = make()
        _put(cache, key, val, limit)
    return val


def _stamp(path):
    """Changes whenever the file is rewritten or replaced (ctime cannot be preserved by a copy)."""
    st = os.stat(path)
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


def mesh_points(vdir):
    """(N,3) vertex array of a version's mesh.json."""
    vdir = Path(vdir)
    stamp = _stamp(vdir / "mesh.json")
    hit = _get(_mesh_cache, str(vdir))
    if hit and hit[0] == stamp:
        return hit[1]
    m = json.loads((vdir / "mesh.json").read_text())
    pts = np.asarray(m["positions"], dtype=float).reshape(-1, 3)
    with _cache_lock:
        _mesh_cache[str(vdir)] = (stamp, pts)
        _mesh_cache.move_to_end(str(vdir))
        size = sum(v[1].nbytes for v in _mesh_cache.values())
        while size > MESH_CACHE_BYTES and len(_mesh_cache) > 1:
            size -= _mesh_cache.popitem(last=False)[1][1].nbytes
    return pts


def compute_geom(vdir):
    """{"min": [x,y,z], "max": [x,y,z]} of a version dir, cached in geom.json."""
    vdir = Path(vdir)
    cache = vdir / "geom.json"
    if cache.exists():
        try:
            g = json.loads(cache.read_text())
            if "min" in g and "max" in g:
                return g
        except Exception:
            pass
    pts = mesh_points(vdir)
    g = {"min": [round(float(v), 4) for v in pts.min(axis=0)], "max": [round(float(v), 4) for v in pts.max(axis=0)]}
    try:
        cache.write_text(json.dumps(g, separators=(",", ":")))
    except OSError:
        pass
    return g


def world_bbox(vdir, M):
    """World bbox of a version's mesh under M. Cached until mesh.json changes; every call returns new lists."""
    key = (str(vdir), np.asarray(M, dtype=float).tobytes())
    stamp = _stamp(os.path.join(key[0], "mesh.json"))
    hit = _get(_bbox_cache, key)
    if not hit or hit[0] != stamp:
        p = apply(M, mesh_points(vdir))
        hit = (stamp, tuple(round(float(v), 4) for v in p.min(axis=0)), tuple(round(float(v), 4) for v in p.max(axis=0)))
        _put(_bbox_cache, key, hit, BBOX_CACHE)
    return {"min": list(hit[1]), "max": list(hit[2])}


def _trimesh(vdir):
    import trimesh

    def make():
        return trimesh.load(Path(vdir) / "part.stl", force="mesh")
    return _lru(_trimesh_cache, str(vdir), make, 24)


# ---------------------------------------------------------------- database helpers
def version_dir(con, part_id):
    v = con.execute("SELECT * FROM versions WHERE part_id=? ORDER BY num DESC LIMIT 1", (part_id,)).fetchone()
    if not v:
        return None, None
    return v, DATA / "projects" / str(v["project_id"]) / "parts" / str(v["part_id"]) / f"v{v['num']}"


def trow(r):
    return {k: float(r[k]) for k in FIELDS}


def inst_rows(con, pid):
    return con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname, pt.kind AS pkind, pt.print_override FROM instances i "
                       "JOIN parts pt ON pt.id=i.part_id WHERE i.project_id=? ORDER BY i.idx, i.id", (pid,)).fetchall()


def instance_json(con, p, r, fail_dir=None, rows=None):
    """rows: app.project_rows() when many instances are built at once; without it they are looked up here."""
    if rows is None:
        v, vd = version_dir(con, r["part_id"])
    else:
        vs = rows["versions"].get(r["part_id"])
        v = vs[-1] if vs else None
        vd = None if v is None else DATA / "projects" / str(v["project_id"]) / "parts" / str(v["part_id"]) / f"v{v['num']}"
    M = matrix(trow(r))
    bbox = None
    if vd is not None:
        try:
            bbox = world_bbox(vd, M)
        except Exception:
            bbox = None
    from . import app as _app
    failed = _app.build_failed(p["id"], r["part_id"], v)
    out = {"id": r["id"], "name": r["name"], "part_id": r["part_id"], "part": r["pslug"], "part_name": r["pname"],
            "kind": r["pkind"], **trow(r), "at": [r["tx"], r["ty"], r["tz"]], "rot": [r["rx"], r["ry"], r["rz"]],
            "matrix": [[round(float(x), 6) for x in row] for row in M], "visible": bool(r["visible"]), "idx": r["idx"], "ground": bool(r["ground"]),
            "version": v["num"] if v else None, "version_id": v["id"] if v else None,
            "mesh": f"/api/versions/{v['id']}/mesh" if v else None,
            "mesh_key": viewmesh.mesh_key(vd) if vd is not None else None,
            "status": "empty" if not v else ("failed" if failed else "ok"), "bbox": bbox}
    if v is not None:
        out.update(springs.instance_fields(r, v, vd, M))     # flexible parts only: flex, geom_key, the shown mesh and bbox
    from . import printlist
    override = r["print_override"] if "print_override" in r.keys() else \
        con.execute("SELECT print_override FROM parts WHERE id=?", (r["part_id"],)).fetchone()[0]
    out["printed"] = r["printed"] is not None
    out["not_printed"] = printlist.not_printed(r["pkind"], r["pslug"], override, v)
    return out


def union_bbox(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return {"min": [min(b["min"][k] for b in boxes) for k in range(3)], "max": [max(b["max"][k] for b in boxes) for k in range(3)]}


def assembly_json(con, p, rows=None):
    from . import app as _app
    rows = _app.project_rows(con, p["id"]) if rows is None else rows
    inst = [instance_json(con, p, r, rows=rows) for r in inst_rows(con, p["id"])]
    return {"instances": inst, "bbox": union_bbox([i["bbox"] for i in inst])}


def has_instances(con, pid):
    return bool(con.execute("SELECT 1 FROM instances WHERE project_id=?", (pid,)).fetchone())


def unique_name(con, pid, base, exclude=None):
    names = {r[0] for r in con.execute("SELECT name FROM instances WHERE project_id=? AND id IS NOT ?", (pid, exclude))}
    name, n = base, 2
    while name in names:
        name, n = f"{base} {n}", n + 1
    return name


def insert_instance(con, p, part, name=None, t=None, visible=True):
    """Add an instance. t = dict with any of tx..rz; without x/y/z it goes next to the assembly (origin if empty)."""
    t = dict(t or {})
    explicit = any(k in t and t[k] is not None for k in ("tx", "ty", "tz"))
    vals = {k: float(t.get(k) or 0) for k in FIELDS}
    if not explicit:
        boxes = [instance_json(con, p, r)["bbox"] for r in inst_rows(con, p["id"])]
        ab = union_bbox(boxes)
        if ab:
            v, vd = version_dir(con, part["id"])
            g = compute_geom(vd) if vd is not None and (vd / "mesh.json").exists() else None
            M = matrix(vals)
            if g:
                wb = world_bbox(vd, M)
                vals["tx"] += ab["max"][0] + GAP_NEW - wb["min"][0]
                vals["ty"] += ab["min"][1] - wb["min"][1]
                vals["tz"] += ab["min"][2] - wb["min"][2]
            else:                                      # not built yet: guess a 20 mm part
                vals["tx"] += ab["max"][0] + GAP_NEW + 10
                vals["ty"] += (ab["min"][1] + ab["max"][1]) / 2
                vals["tz"] += ab["min"][2]
    idx = (con.execute("SELECT MAX(idx) FROM instances WHERE project_id=?", (p["id"],)).fetchone()[0] or 0) + 1
    cur = con.execute("INSERT INTO instances(project_id, part_id, name, tx, ty, tz, rx, ry, rz, visible, idx) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (p["id"], part["id"], unique_name(con, p["id"], (name or part["name"])[:80]),
                       *[vals[k] for k in FIELDS], 1 if visible else 0, idx))
    return cur.lastrowid


# ---------------------------------------------------------------- interference check
_check_cache = {}


def _rng_points(lo, hi, n, seed):
    rng = np.random.default_rng(seed)
    return lo + rng.random((n, 3)) * (hi - lo)


class CheckBusy(Exception):
    """A check for this project is already running."""


class CheckError(Exception):
    """The sandboxed check worker ran out of memory/time or failed; .partial holds the results so far."""
    def __init__(self, msg, partial):
        super().__init__(msg)
        self.partial = partial


_check_locks = {}
_check_locks_guard = threading.Lock()


def _check_lock(pid):
    with _check_locks_guard:
        return _check_locks.setdefault(pid, threading.Lock())


_pair_cache = OrderedDict()      # (geometry dir, version, matrix, brep stamp) of both sides -> {} (clean) | {volume_mm3, bbox}
PAIR_CACHE = 20000


def _pair_key(a, b):
    try:
        return tuple((str(i["vd"]), i["vid"], i["M"].tobytes(), _stamp(i["vd"] / "part.brep")) for i in (a, b))
    except OSError:
        return None


def _check_pairs(usable, specs, pairs, **kw):
    """asmcheck.run() for the pairs not known yet, merged with the cached ones in pair order. Only a run that finished
    is remembered, and never a pair that errored. .done counts cached pairs too."""
    from . import asmcheck
    keys = [_pair_key(usable[a], usable[b]) for a, b in pairs]
    known = [_get(_pair_cache, k) if k else None for k in keys]
    todo = [pairs[n] for n, hit in enumerate(known) if hit is None]
    if todo:
        out = asmcheck.run(specs, todo, **kw)
    else:
        out = asmcheck.Outcome()
        out.kind = "done"
    found = {(h["a"], h["b"]): h for h in out.hits}
    hits = []
    for (a, b), key, old in zip(pairs, keys, known):
        A, B = specs[a], specs[b]
        if old is None:
            h = found.get((A["id"], B["id"]))
            if out.kind == "done" and key and not (h and "error" in h):
                _put(_pair_cache, key, {"volume_mm3": h["volume_mm3"], "bbox": h["bbox"]} if h else {}, PAIR_CACHE)
            if h:
                hits.append(h)
        elif old:
            hits.append({"a": A["id"], "b": B["id"], "a_name": A["name"], "b_name": B["name"], "volume_mm3": old["volume_mm3"],
                         "bbox": {k: list(v) for k, v in old["bbox"].items()}})
    out.hits, out.done, out.total = hits, len(pairs) - len(todo) + out.done, len(pairs)
    return out


def _floating(items):
    out = []
    if len(items) > 1:
        for a, A in enumerate(items):
            near = False
            for b, B in enumerate(items):
                if a == b:
                    continue
                gap = np.maximum(np.maximum(np.array(A["bbox"]["min"]) - B["bbox"]["max"],
                                            np.array(B["bbox"]["min"]) - A["bbox"]["max"]), 0)
                if np.linalg.norm(gap) <= GAP_FLOAT:
                    near = True
                    break
            if not near:
                out.append({"instance": A["row"]["id"], "name": A["row"]["name"]})
    return out


def run_check(con, p, samples=8000, mem_mb=None, timeout=None):
    """Interference check. The OpenCascade booleans run in a sandboxed worker (server/asmcheck.py), never here.
    Raises CheckBusy (one check per project at a time) or CheckError (memory cap / timeout; .partial = results so far).
    `samples` is kept for old callers and ignored."""
    from . import asmcheck
    data_dir = DATA / "projects" / str(p["id"])
    epoch, lock = springs._epoch(data_dir), _check_lock(p["id"])     # both of this project, not of a later one with its id
    rows = inst_rows(con, p["id"])
    items, failed, flexed = [], [], []
    for r in rows:
        v, vd = version_dir(con, r["part_id"])
        s = springs.state(r, v) if vd is not None else None
        if s is not None:
            flexed.append((r, s))
            try:
                vd = springs.instance_dir(con, r)[1]      # the exact compressed shape, never the scaled stand-in
            except springs.FlexError as ex:
                failed.append({"instance": r["id"], "name": r["name"], "part": r["pslug"], "problem": str(ex)})
                continue
        ij = instance_json(con, p, r)
        if vd is None or ij["status"] == "failed":
            failed.append({"instance": r["id"], "name": r["name"], "part": r["pslug"],
                           "problem": "part has no successful build" if vd is None else "last build of the part failed"})
        if vd is None:
            continue
        items.append({"row": r, "vd": vd, "vid": v["id"], "M": matrix(trow(r)), "bbox": ij["bbox"]})
    key = tuple((i["row"]["id"], i["vid"], tuple(trow(i["row"]).values()), str(i["vd"]), springs._epoch(i["vd"])) for i in items)
    hit = _check_cache.get(p["id"])
    if hit and hit[0] == key:
        return _verdict(hit[1], failed, flexed)
    if not lock.acquire(blocking=False):
        raise CheckBusy("an interference check for this project is already running")
    try:
        usable = [i for i in items if i["bbox"]]       # no bbox = mesh unreadable: cannot overlap anything
        for i in usable:
            if not (i["vd"] / "part.brep").exists():
                from . import app as _app
                _app.ensure_brep(i["vd"])
        pairs = asmcheck.candidate_pairs([{"bbox": i["bbox"]} for i in usable])
        specs = [{"id": i["row"]["id"], "name": i["row"]["name"], "brep": str(i["vd"] / "part.brep"),
                  "matrix": i["M"].tolist(), "bbox": i["bbox"]} for i in usable]
        scratch = None
        try:
            from . import app as _app
            scratch = _app._scratch_root()
        except Exception:
            pass
        out = _check_pairs(usable, specs, pairs, scratch_root=scratch, mem_mb=mem_mb, timeout=timeout)
        res = {"interferences": out.hits, "floating": _floating(usable), "instances": len(items),
               "pairs_total": len(pairs), "pairs_checked": out.done, "samples": samples}
        if out.kind != "done":
            res["failed"] = failed
            res["ok"] = False
            res["error"] = out.error
            res["error_kind"] = out.kind
            raise CheckError(out.error, res)
        with springs._guard:                        # no deletion between the check and the store
            if springs._epoch(data_dir) == epoch:
                _check_cache[p["id"]] = (key, res)
    finally:
        lock.release()
    return _verdict(res, failed, flexed)


def _verdict(res, failed, flexed):
    """The check result: the (cached) geometry part plus the failed builds and the springs that are not ok."""
    res = {**res, "failed": failed}
    res["ok"] = not (res["interferences"] or failed)
    if flexed:                       # only for projects with flexible parts
        res["springs"] = [{"instance": r["id"], "name": r["name"], **{k: s[k] for k in ("status", "note", "gap", "length", "min", "max")}}
                          for r, s in flexed if s["status"] != "ok"]
        res["ok"] = res["ok"] and not any(s["status"] in springs.BAD for _, s in flexed)
    return res


# ---------------------------------------------------------------- exports
def bodies(con, p, only_visible=False):
    """[(name, vertices (N,3), faces (M,3))] of the instances' latest versions, transformed."""
    import trimesh
    out = []
    for r in inst_rows(con, p["id"]):
        if only_visible and not r["visible"]:
            continue
        v, vd = version_dir(con, r["part_id"])
        if vd is None or not (vd / "part.stl").exists():
            continue
        m = _trimesh(springs.instance_dir(con, r)[1])
        out.append((f"{r['name']}", apply(matrix(trow(r)), m.vertices), np.asarray(m.faces)))
    return out


def write_3mf(bodies_):
    res, items = [], []
    for i, (nm, v, f) in enumerate(bodies_, 1):
        nm = str(nm).replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
        vs = "".join(f'<vertex x="{a:.5f}" y="{b:.5f}" z="{c:.5f}"/>' for a, b, c in v)
        ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in f)
        res.append(f'<object id="{i}" type="model" name="{nm}"><mesh><vertices>{vs}</vertices>'
                   f'<triangles>{ts}</triangles></mesh></object>')
        items.append(f'<item objectid="{i}"/>')
    model = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             f'<resources>{"".join(res)}</resources><build>{"".join(items)}</build></model>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            '</Relationships>')
    ctypes = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ctypes)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
    return buf.getvalue()


def write_stl(bodies_):
    import struct
    tris = [np.asarray(v, dtype=np.float32)[np.asarray(f)] for _, v, f in bodies_]
    t = np.concatenate(tris) if tris else np.zeros((0, 3, 3), dtype=np.float32)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(ln > 0, n / np.where(ln > 0, ln, 1), 0).astype(np.float32)
    rec = np.zeros(len(t), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = n, t
    return b"\0" * 80 + struct.pack("<I", len(t)) + rec.tobytes()


def release_memory():
    """Give freed heap back to the system: glibc keeps hundreds of MB after writing a large export."""
    gc.collect()                               # meshes dropped from the caches sit in reference cycles
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (AttributeError, OSError):          # not glibc
        pass


def step_spec(con, p):
    spec = []
    for r in inst_rows(con, p["id"]):
        v, vd = springs.instance_dir(con, r)
        if vd is None:
            continue
        f = vd / "part.brep" if (vd / "part.brep").exists() else vd / "part.step"
        if f.exists():
            spec.append({"file": str(f), "matrix": matrix(trow(r)).tolist(), "label": r["name"]})
    return spec


def export_step(spec, limits=None, timeout=300):
    """Run the STEP writer in a subprocess; returns the bytes."""
    with tempfile.TemporaryDirectory(prefix="clad-asm-") as td:
        sp, out = Path(td) / "spec.json", Path(td) / "assembly.step"
        sp.write_text(json.dumps(spec))
        from . import sandbox
        proc = sandbox.run(["server.assembly", "--step", str(sp), str(out)], rw_dir=td, timeout=timeout,
                           ro_paths=[x["file"] for x in spec])
        if proc.sandbox_error:
            raise RuntimeError(proc.sandbox_error)
        if not out.exists():
            raise RuntimeError("STEP export failed: " + (proc.stderr or proc.stdout)[-500:])
        return out.read_bytes()


def _step_main(spec_path, out):
    from build123d import Compound, Matrix, export_step as ex, import_brep, import_step
    children = []
    for s in json.loads(Path(spec_path).read_text()):
        shape = import_brep(s["file"]) if s["file"].endswith(".brep") else import_step(s["file"])
        shape = shape.transform_shape(Matrix(s["matrix"]))
        shape.label = s["label"]
        children.append(shape)
    comp = Compound(children=children, label="assembly")
    ex(comp, out)


if __name__ == "__main__" and len(sys.argv) > 3 and sys.argv[1] == "--step":
    _step_main(sys.argv[2], sys.argv[3])


def forget_geometry(folder):
    """A part or project was deleted: drop its cached lengths, meshes and checks (SQLite may reuse ids and paths)."""
    springs.forget_cache(folder)                    # first: a running check no longer stores its result
    with _cache_lock:
        for cache in (_mesh_cache, _trimesh_cache, _bbox_cache):
            for k in list(cache):
                d = Path(k[0] if isinstance(k, tuple) else k)
                if Path(folder) in (d, *d.parents):
                    cache.pop(k, None)


def forget_project(pid, data_prefix):
    """A project was deleted."""
    forget_geometry(data_prefix)
    _check_cache.pop(pid, None)
    with _check_locks_guard:
        _check_locks.pop(pid, None)                 # a check still running must not block a new project with this id


# ---------------------------------------------------------------- routes
def register(app, m):
    """Add the /api/projects/{ref}/assembly... routes. m = the server.app module."""
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse, Response
    from pydantic import BaseModel

    class InstIn(BaseModel):
        part: str | int
        name: str | None = None
        tx: float | None = None
        ty: float | None = None
        tz: float | None = None
        rx: float | None = None
        ry: float | None = None
        rz: float | None = None
        at: list[float] | None = None
        rot: list[float] | None = None
        visible: bool | None = None

    class InstPatch(BaseModel):
        name: str | None = None
        tx: float | None = None
        ty: float | None = None
        tz: float | None = None
        rx: float | None = None
        ry: float | None = None
        rz: float | None = None
        at: list[float] | None = None
        rot: list[float] | None = None
        visible: bool | None = None

    class MeasureAsm(BaseModel):
        a: dict
        b: dict | None = None

    def tdict(body):
        t = {k: getattr(body, k) for k in FIELDS if getattr(body, k) is not None}
        if body.at is not None:
            if len(body.at) != 3:
                raise HTTPException(400, "at must be [x, y, z]")
            t.update(zip(("tx", "ty", "tz"), body.at))
        if body.rot is not None:
            if len(body.rot) != 3:
                raise HTTPException(400, "rot must be [rx, ry, rz]")
            t.update(zip(("rx", "ry", "rz"), body.rot))
        for k, v in t.items():
            if not math.isfinite(v) or abs(v) > 1e6:
                raise HTTPException(400, f"bad value for {k}")
        return t

    def say(con, p, text):
        con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                    " VALUES(?,?,?,?,?,?,?)", (p["id"], "system", text, "[]", None, 0, time.time()))

    def inst_row(con, p, iid):
        r = con.execute("SELECT * FROM instances WHERE id=? AND project_id=?", (iid, p["id"])).fetchone()
        if not r:
            raise HTTPException(404, f"instance {iid} not found in project {p['slug']!r}")
        return r

    def count(con, p):
        return con.execute("SELECT COUNT(*) FROM instances WHERE project_id=?", (p["id"],)).fetchone()[0]

    def mark_unplaced(con, part_ids):
        """Instances of these parts were removed: flag those left without any (library_add does not bring them back)."""
        con.executemany("UPDATE parts SET unplaced=1 WHERE id=? AND id NOT IN (SELECT part_id FROM instances)",
                        [(i,) for i in part_ids])

    @app.get("/api/projects/{ref}/assembly")
    def get_assembly(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            out = assembly_json(con, p)
            from . import mates
            blk = mates.instance_block(con, p)
            for i in out["instances"]:
                if i["id"] in blk:
                    i["mate"] = blk[i["id"]]
            return out

    @app.post("/api/projects/{ref}/assembly/instances", status_code=201)
    def add_instance(ref: str, body: InstIn, quiet: bool = False):
        with m.db() as con:
            p = m.project_row(con, ref)
            pt = m.part_row(con, p, body.part)
            iid = insert_instance(con, p, pt, body.name, tdict(body), True if body.visible is None else body.visible)
            if not quiet:
                say(con, p, f"Assembly updated: added {pt['name']} ({count(con, p)} instances)")
            return instance_json(con, p, con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname, pt.kind AS pkind "
                                                     "FROM instances i JOIN parts pt ON pt.id=i.part_id WHERE i.id=?", (iid,)).fetchone())

    def one(con, p, iid):
        return instance_json(con, p, [r for r in inst_rows(con, p["id"]) if r["id"] == iid][0])

    @app.patch("/api/projects/{ref}/assembly/instances/{iid}")
    def patch_instance(ref: str, iid: int, body: InstPatch, quiet: bool = False, place: bool = False):
        with m.db() as con:
            p = m.project_row(con, ref)
            r = inst_row(con, p, iid)
            t = tdict(body)
            if t and springs.is_between(r):
                raise HTTPException(409, f"instance {iid} is a spring between two seats and follows them: move the parts it "
                                         f"sits between, or release it with `clad spring <project> {iid} --free`.")
            if t:
                from . import mates
                ms = mates.mated_by(con, p, iid)
                if ms:
                    lst = "; ".join(f"#{x['id']} {x['type']} (instances {x['a']}-{x['b']})" for x in ms[:8])
                    raise HTTPException(409, f"instance {iid} is positioned by mates: {lst}. Use `clad mate set <id> --value ...` "
                                             "to move it along its free directions, `clad mate rm <id>` to unmate it, or `clad ground "
                                             "<inst>` / move the grounded root instead.")
                if r["ground"] and not place and mates.group_size(con, p, iid) > 1:
                    raise HTTPException(409, "Grounded: this part holds the assembly in place (the Designer can move it)")
            for k, v in t.items():
                con.execute(f"UPDATE instances SET {k}=? WHERE id=?", (v, iid))
            if body.name is not None and body.name.strip():
                con.execute("UPDATE instances SET name=? WHERE id=?", (unique_name(con, p["id"], body.name.strip()[:80], iid), iid))
            if body.visible is not None:
                con.execute("UPDATE instances SET visible=? WHERE id=?", (1 if body.visible else 0, iid))
            if t:
                from . import mates
                try:
                    mates.resolve(con, p)            # the grounded root of a mated group moved: the group follows
                except mates.MateError as ex:
                    raise HTTPException(409, str(ex))
            if t and not quiet:
                say(con, p, f"Assembly updated: moved {r['name']}")
            return one(con, p, iid)

    @app.delete("/api/projects/{ref}/assembly/instances/{iid}", status_code=204)
    def delete_instance(ref: str, iid: int, quiet: bool = False):
        with m.db() as con:
            p = m.project_row(con, ref)
            r = inst_row(con, p, iid)
            con.execute("DELETE FROM instances WHERE id=?", (iid,))
            mark_unplaced(con, [r["part_id"]])
            springs.forget_seats(con, p["id"], {iid})
            if not quiet:
                say(con, p, f"Assembly updated: removed {r['name']} ({count(con, p)} instances)")

    @app.put("/api/projects/{ref}/assembly")
    def put_assembly(ref: str, body: list[dict], quiet: bool = False):
        """Replace the whole instance list: [{"part": slug, "name"?, "at"?: [x,y,z], "rot"?: [..], "visible"?, "id"?}]."""
        with m.db() as con:
            p = m.project_row(con, ref)
            old = {r["id"]: r for r in con.execute("SELECT * FROM instances WHERE project_id=?", (p["id"],))}
            used, plan = set(), []
            for n, e in enumerate(body):
                if not isinstance(e, dict) or "part" not in e:
                    raise HTTPException(400, f"entry {n}: needs a 'part'")
                pt = m.part_row(con, p, e["part"])
                try:
                    vals = {k: float(e.get(k, 0) or 0) for k in FIELDS}
                    if e.get("at") is not None:
                        vals.update(zip(("tx", "ty", "tz"), map(float, e["at"][:3])))
                    if e.get("rot") is not None:
                        vals.update(zip(("rx", "ry", "rz"), map(float, e["rot"][:3])))
                except (TypeError, ValueError):
                    raise HTTPException(400, f"entry {n}: bad at/rot")
                if not all(math.isfinite(v) and abs(v) <= 1e6 for v in vals.values()):
                    raise HTTPException(400, f"entry {n}: bad number")
                name = (e.get("name") or pt["name"])[:80]
                iid = e.get("id")
                if iid not in old or iid in used:       # keep ids (and so comments) when the same part + name is set again
                    iid = next((i for i, r in old.items() if i not in used and r["part_id"] == pt["id"] and r["name"] == name), None)
                if iid is not None:
                    used.add(iid)
                plan.append((iid, pt, name, vals, e.get("visible", True)))
            grounds = {i for i, r in old.items() if r["ground"]}
            con.execute("DELETE FROM instances WHERE project_id=?", (p["id"],))
            names = set()
            for idx, (iid, pt, name, vals, vis) in enumerate(plan):
                base, k = name, 2
                while name in names:
                    name, k = f"{base} {k}", k + 1
                names.add(name)
                con.execute("INSERT INTO instances(id, project_id, part_id, name, tx, ty, tz, rx, ry, rz, visible, idx) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (iid, p["id"], pt["id"], name, *[vals[k2] for k2 in FIELDS], 1 if vis else 0, idx))
            for g in grounds:
                con.execute("UPDATE instances SET ground=1 WHERE id=? AND project_id=?", (g, p["id"]))
            for iid, pt, *_ in plan:            # springs keep their setting, printed instances their mark (same id, same part)
                if iid is not None and old[iid]["part_id"] == pt["id"]:
                    con.execute("UPDATE instances SET flex=?, printed=? WHERE id=? AND project_id=?",
                                (old[iid]["flex"], old[iid]["printed"], iid, p["id"]))
            mark_unplaced(con, {r["part_id"] for r in old.values()})
            springs.forget_seats(con, p["id"], set(old) - used)
            from . import mates
            try:
                mates.resolve(con, p, strict=False)      # mates win over the transforms of the instances they position
            except mates.MateError:
                pass
            springs.update(con, p["id"])
            if not quiet:
                say(con, p, f"Assembly updated ({len(plan)} instances)")
            return assembly_json(con, p)

    @app.get("/api/projects/{ref}/assembly/check")
    def check(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                res = run_check(con, p)
                from . import mates
                ml = mates.problems(mates.load(con, p["id"])[1])
                res = {**res, "mates": ml, "ok": res["ok"] and not any(x["status"] != "ok" for x in ml)}
                return res
            except CheckBusy as ex:
                raise HTTPException(409, str(ex))
            except CheckError as ex:
                return JSONResponse(status_code=507, content={"detail": str(ex), "error": str(ex), "partial": ex.partial})

    def export(ref, kind):
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                spec = step_spec(con, p) if kind == "step" else bodies(con, p)
            except springs.FlexError as ex:
                raise HTTPException(ex.status, str(ex))
            data = None
            if not spec:
                raise HTTPException(404, "the assembly has no built instances")
        if kind == "step":
            try:
                data = export_step(spec, m._limits, m.BUILD_TIMEOUT)
            except Exception as ex:
                raise HTTPException(500, str(ex))
            mt = "application/step"
        elif kind == "3mf":
            data, mt = write_3mf(spec), "model/3mf"
        else:
            data, mt = write_stl(spec), "model/stl"
        del spec                                    # the meshes; `data` is mapped on its own and goes with the response
        release_memory()
        return Response(data, media_type=mt, headers={"Content-Disposition": f'attachment; filename="{p["slug"]}-assembly.{kind}"'})

    @app.get("/api/projects/{ref}/assembly/export.step")
    def export_step_route(ref: str):
        return export(ref, "step")

    @app.get("/api/projects/{ref}/assembly/export.3mf")
    def export_3mf_route(ref: str):
        return export(ref, "3mf")

    @app.get("/api/projects/{ref}/assembly/export.stl")
    def export_stl_route(ref: str):
        return export(ref, "stl")

    @app.post("/api/projects/{ref}/assembly/measure")
    def measure(ref: str, body: MeasureAsm):
        with m.db() as con:
            p = m.project_row(con, ref)
            req = {}
            for key in ("a", "b"):
                sel = body.__getattribute__(key)
                if sel is None:
                    req[key] = None
                    continue
                sel = dict(sel)
                iid = sel.pop("instance", None)
                if iid is None:
                    raise HTTPException(400, f"pick {key!r} needs an 'instance'")
                r = inst_row(con, p, int(iid))
                v, vd = version_dir(con, r["part_id"])
                if vd is None:
                    raise HTTPException(400, f"instance {iid} has no built version")
                try:
                    vd = springs.instance_dir(con, r)[1]
                except springs.FlexError as ex:
                    raise HTTPException(ex.status, str(ex))
                m.ensure_brep(vd)
                sel["vdir"] = str(vd)
                sel["matrix"] = matrix(trow(r)).tolist()
                req[key] = sel
        try:
            from . import sandbox
            scratch = Path(tempfile.mkdtemp(prefix="clad-measure-", dir=m._scratch_root()))
            try:
                proc = sandbox.run(["server.measure", "--world", json.dumps(req)], rw_dir=scratch, timeout=60,
                                   ro_paths=[x["vdir"] for x in req.values() if x])
            finally:
                import shutil
                shutil.rmtree(scratch, ignore_errors=True)
            if proc.timed_out:
                raise HTTPException(504, "measurement timed out")
        except OSError as ex:
            raise HTTPException(500, f"measurement failed: {ex}")
        try:
            res = json.loads(proc.stdout.strip().splitlines()[-1])
        except Exception:
            raise HTTPException(500, "measure failed: " + (proc.stderr or proc.stdout)[-1000:])
        if "error" in res:
            raise HTTPException(400, res["error"])
        return res
