"""Flexible parts (springs ...): length geometry, instance lengths and the flex API (contract 18).

A part is flexible when its version's stats have `flex` = {free, min, max, rate} (springs_runtime.flex()).
  geometry   <version dir>/flex/<length %.2f>/ holds part.brep, part.stl, mesh.json, geom.json, view.bin.gz of one length, built by the
             sandboxed worker from the version's own part.py. The free length is the version dir itself.
  instances  instances.flex (JSON) = null (free) | {"mode":"length","length":L} |
             {"mode":"between","a":conn,"b":conn,"gap":g,"off":mm,"tilt":deg} (conn = a mate connector, server/mates.py).
             In "between" mode the transform and the length are derived from the two seats: update() after anything moves.
Lengths are clamped to [min, max] for the geometry only; the reported gap is the real one.
"""
import json
import logging
import math
import os
import queue
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from . import assembly

log = logging.getLogger("clad.springs")
KEEP = 6                  # cached lengths per version, besides the ones in use
OFF_MM, OFF_DEG = 0.5, 3  # seat B further off than this: misaligned
EPS = 0.006               # mm: lengths are stored to 0.01
BAD = ("solid", "misaligned", "broken")


class FlexError(Exception):
    def __init__(self, msg, status=409):
        super().__init__(msg)
        self.status = status


def migrate(con):
    if "flex" not in [r[1] for r in con.execute("PRAGMA table_info(instances)")]:
        con.execute("ALTER TABLE instances ADD COLUMN flex TEXT")


# ---------------------------------------------------------------- state of an instance
def spec_of(v):
    if v is None:
        return None
    try:
        s = json.loads(v["stats"] or "{}").get("flex")
        return {k: (None if s.get(k) is None else float(s[k])) for k in ("free", "min", "max", "rate")} if s else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def data_of(r):
    try:
        return json.loads(r["flex"]) if r["flex"] else None
    except (ValueError, IndexError, KeyError):
        return None


def clamp(spec, L):
    return round(min(max(float(L), spec["min"]), spec["max"]), 2)


def evaluate(spec, gap):
    """(status, note) for a flexible part installed into `gap` mm."""
    mn, mx = spec["min"], spec["max"]
    if gap < mn - EPS:
        return "solid", f"does NOT fit: the gap of {gap:.2f} mm is {mn - gap:.2f} mm shorter than the minimum length {mn:g} mm"
    if gap > mx + EPS:
        return "loose", f"rattles: the gap of {gap:.2f} mm is {gap - mx:.2f} mm longer than the maximum length {mx:g} mm"
    if mx > mn and gap <= mn + 0.1 * (mx - mn) and gap < spec["free"] - EPS:
        return "tight", f"only {gap - mn:.2f} mm of travel left above the minimum length {mn:g} mm"
    return "ok", ""


def at_length(spec, gap):
    """length / compression / force for a flexible part installed into `gap` mm."""
    L = clamp(spec, gap)
    comp = spec["free"] - L
    travel = spec["free"] - spec["min"] if comp >= 0 else spec["max"] - spec["free"]
    status, note = evaluate(spec, gap)
    return {"free": spec["free"], "min": spec["min"], "max": spec["max"], "rate": spec["rate"], "length": L,
            "gap": round(gap, 2), "compression_mm": round(comp, 2) + 0, "compression_pct": round(100 * comp / travel, 1) + 0 if travel > 1e-9 else 0,
            "force_n": None if spec["rate"] is None else round(spec["rate"] * comp, 3) + 0, "status": status, "note": note}


def state(r, v):
    """The flex block of instance row r at version row v, or None when the part is not flexible."""
    spec = spec_of(v)
    if spec is None:
        return None
    d = data_of(r) or {}
    mode = d.get("mode", "none")
    gap = d.get("length", spec["free"]) if mode == "length" else d.get("gap", spec["free"]) if mode == "between" else spec["free"]
    out = {**at_length(spec, gap), "mode": mode}
    if mode == "between":
        from . import mates
        out["between"] = [mates.conn_text(d["a"]), mates.conn_text(d["b"])]
        if d.get("broken"):
            out.update(status="broken", note=d["broken"])
        elif d.get("off", 0) > OFF_MM or d.get("tilt", 0) > OFF_DEG:
            note = f"seat B is {d.get('off', 0):.2f} mm off the spring axis and {d.get('tilt', 0):.1f} deg from parallel"
            out.update(status="misaligned", note=note + (f"; {out['note']}" if out["note"] else ""))
    return out


def is_between(r):
    return (data_of(r) or {}).get("mode") == "between"


def length_of(r, v):
    """Length whose geometry instance row r shows, or None for the version dir itself (rigid part or free length)."""
    s = state(r, v)
    return None if s is None or abs(s["length"] - s["free"]) < EPS else s["length"]


# ---------------------------------------------------------------- length geometry
_locks, _failed, _pending = {}, {}, {}      # _pending: (version dir, length) -> epoch it was scheduled in
_epochs = {}                                 # deleted dir -> how often (forget_cache): older builds are dropped
_guard = threading.Lock()
_GONE = "the project or part was deleted"


def _epoch(d):
    """Changes when d or a directory above it is deleted."""
    return sum(_epochs.get(str(x), 0) for x in (d, *d.parents))


def _remember(d, epoch, msg, on_disk=False):
    """Note a failed length, unless the directory was deleted since `epoch` (the path may be someone else's now)."""
    with _guard:
        if _epoch(d) != epoch:
            return
        if on_disk:
            d.with_name(d.name + ".failed").write_text(msg)
        else:
            _failed[str(d)] = msg


def _dir(vd, L):
    return Path(vd) / "flex" / f"{L:.2f}"


def ready(vd, L):
    """The built geometry dir for length L (None = free), or None."""
    if L is None:
        return Path(vd)
    d = _dir(vd, L)
    return d if (d / "mesh.json").is_file() and (d / "part.brep").is_file() else None


def failure(vd, L):
    d = _dir(vd, L)
    msg = _failed.get(str(d))
    if msg is None:
        f = d.with_name(d.name + ".failed")
        msg = f.read_text() if f.is_file() else None
    return msg


def ensure(vd, L, version=None, epoch=None):
    """Build (once) and return the geometry dir of length L of version dir vd. Raises FlexError."""
    if L is None:
        return Path(vd)
    vd, d = Path(vd), _dir(vd, L)
    with _guard:
        epoch = _epoch(d) if epoch is None else epoch
        if _epoch(d) != epoch:
            raise FlexError(_GONE)
        lock = _locks.setdefault(str(d), threading.Lock())
    with lock:
        if _epoch(d) != epoch:
            raise FlexError(_GONE)
        if ready(vd, L):
            os.utime(d)
            return d
        msg = failure(vd, L)
        if msg is None:
            try:
                msg = _build(vd, L, d, epoch)
            except OSError as ex:
                msg = str(ex)
                _remember(d, epoch, msg)
            if _epoch(d) != epoch:
                raise FlexError(_GONE)
        if msg is not None:
            raise FlexError(f"length build at {L:.2f} mm failed: {msg}")
    try:
        prune(vd, keep=d)
    except Exception:
        log.exception("pruning cached lengths failed (%s)", vd)
    return d


def _build(vd, L, d, epoch):
    """-> None, or the error text (remembered, so a failing length is built only once)."""
    from . import app, library, libruntime, sandbox, viewmesh
    from .springs_runtime import LENGTH_FILE
    if not (vd / "part.py").is_file():
        return "the version no longer exists"
    d.parent.mkdir(exist_ok=True)                  # no parents=True: never bring a deleted version back
    tmp = Path(tempfile.mkdtemp(prefix=".build-", dir=d.parent))
    try:
        for f in vd.iterdir():                     # part.py, printer.json and aux files such as source.step
            if f.is_file() and not f.is_symlink() and not f.name.startswith(".") and (f.name in ("part.py", "printer.json")
                                                                                      or f.name not in app.RESERVED):
                shutil.copyfile(f, tmp / f.name)
        try:
            if library.prepare_build((tmp / "part.py").read_text(), tmp):
                for item, rev, slug in _used_library(vd):          # the revisions the version was built with
                    src = library.rev_dir(item, rev) / "part.brep"
                    if src.is_file():
                        shutil.copyfile(src, tmp / libruntime.brep_name(slug))
        except library.LibraryError as ex:
            _remember(d, epoch, str(ex), on_disk=True)
            return str(ex)
        (tmp / LENGTH_FILE).write_text(f"{L:.2f}")
        r = sandbox.run(["server.worker", str(tmp / "part.py"), str(tmp), str(tmp / "printer.json")], rw_dir=tmp,
                        timeout=app.BUILD_TIMEOUT, mem_mb=app.BUILD_MEM_MB)
        sandbox.sanitize_dir(tmp)
        if r.sandbox_error or r.timed_out:         # not the part's fault: remembered until the server restarts only
            msg = r.sandbox_error or f"timed out after {app.BUILD_TIMEOUT} s"
            _remember(d, epoch, msg)
            return msg
        try:
            res = sandbox.read_json(tmp / "result.json", 1024 * 1024)
            ok, err = bool(res.get("ok")), str(res.get("error") or "")
        except Exception:
            ok, err = False, "the worker crashed: " + (r.stderr or "")[-300:]
        if not (ok and (tmp / "mesh.json").is_file() and (tmp / "part.brep").is_file()):
            msg = (err.strip().splitlines() or ["no geometry was written"])[-1][:300]
            _remember(d, epoch, msg, on_disk=True)
            log.warning("length build %s failed: %s", d, msg)
            return msg
        for f in tmp.iterdir():
            if f.name not in ("part.brep", "part.stl", "mesh.json"):
                shutil.rmtree(f) if f.is_dir() else f.unlink()
        assembly.compute_geom(tmp)
        if _counts(tmp) != _counts(vd):
            log.warning("length build %s: face/edge/vertex counts %s differ from the free build %s", d, _counts(tmp), _counts(vd))
            (tmp / "topology_differs").write_text(json.dumps([_counts(vd), _counts(tmp)]))
        try:
            viewmesh.build(tmp, app._scratch_root())
        except Exception:                          # made on the first request then
            log.exception("view mesh of length build %s failed", d)
        with _guard:                               # no deletion between the check and the rename
            if _epoch(d) == epoch:
                shutil.rmtree(d, ignore_errors=True)
                tmp.rename(d)
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _used_library(vd):
    """[(item id, rev, slug)] the version recorded in stats.library."""
    from . import app
    with app.db() as con:
        parts = vd.parts
        v = con.execute("SELECT stats FROM versions WHERE project_id=? AND part_id=? AND num=?",
                        (int(parts[-4]), int(parts[-2]), int(vd.name[1:]))).fetchone()
        out = []
        for u in (json.loads(v["stats"] or "{}").get("library") or []) if v else []:
            it = con.execute("SELECT id FROM library_items WHERE slug=?", (u["slug"],)).fetchone()
            if it:
                out.append((it["id"], u["rev"], u["slug"]))
        return out


def _counts(d):
    m = json.loads((Path(d) / "mesh.json").read_text())
    return [len(m["faces"]), len(m["edges"]), len(m["vertices"])]


def prune(vd, keep=None):
    """Keep the KEEP newest cached lengths of a version plus every length an instance uses."""
    from . import app
    vd = Path(vd)
    used = {str(keep)} if keep else set()
    with app.db() as con:
        part_id = int(vd.parts[-2])
        v = con.execute("SELECT * FROM versions WHERE part_id=? AND num=?", (part_id, int(vd.name[1:]))).fetchone()
        for r in con.execute("SELECT flex FROM instances WHERE part_id=? AND flex IS NOT NULL", (part_id,)):
            L = length_of(r, v)
            if L is not None:
                used.add(str(_dir(vd, L)))
    dirs = sorted((x for x in (vd / "flex").iterdir() if x.is_dir() and not x.name.startswith(".") and str(x) not in used),
                  key=lambda x: x.stat().st_mtime, reverse=True)
    for x in dirs[KEEP:]:
        shutil.rmtree(x, ignore_errors=True)


def forget_cache(prefix):
    """A project or part was deleted: ids and paths may be reused. Never waits for a build."""
    root = str(Path(prefix))

    def under(k):
        return k == root or k.startswith(root + os.sep)
    with _guard:
        _epochs[root] = _epochs.get(root, 0) + 1
        for c in (_locks, _failed):
            for k in [k for k in list(c) if under(k)]:
                c.pop(k, None)
        for k in [k for k in _pending if under(k[0])]:
            del _pending[k]


# ---------------------------------------------------------------- background builds (the viewer never waits)
_queue = queue.Queue()
_thread = None


def _worker():
    while True:
        vd, L, pid, epoch = _queue.get()
        try:
            ensure(vd, L, epoch=epoch)
        except FlexError as ex:
            log.warning("%s", ex)
        except Exception as ex:
            _remember(_dir(vd, L), epoch, str(ex)[:300])
            log.exception("background length build failed")
        finally:
            with _guard:
                if _pending.get((str(vd), L)) == epoch:     # not the entry of a newer build at the same path
                    del _pending[(str(vd), L)]
            try:
                from . import activity
                activity.publish(pid, "assembly", {})       # open viewers pick up the exact shape
            except Exception:
                log.exception("publish failed")
            _queue.task_done()


def schedule(vd, L, pid):
    global _thread
    if L is None or ready(vd, L) or failure(vd, L):
        return
    with _guard:
        if (str(vd), L) in _pending:
            return
        epoch = _pending[(str(vd), L)] = _epoch(_dir(vd, L))
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="flex-build", daemon=True)
            _thread.start()
    _queue.put((Path(vd), L, pid, epoch))


# ---------------------------------------------------------------- what per-instance consumers use
def instance_dir(con, r):
    """(version row, EXACT geometry dir) of an instance row; builds the length when needed. Raises FlexError."""
    v, vd = assembly.version_dir(con, r["part_id"])
    if vd is None:
        return v, vd
    return v, ensure(vd, length_of(r, v))


def built_dir(v, vd, length):
    """Geometry dir of a length that is already built. Raises FlexError (404 when it is not; never builds)."""
    spec = spec_of(v)
    if spec is None or not math.isfinite(length):
        raise FlexError("this part is not flexible", 400)
    L = clamp(spec, length)
    d = ready(vd, None if abs(L - spec["free"]) < EPS else L)
    if d is None:
        raise FlexError("this length is not built yet", 404)
    return d


def scaled_points(vd, s):
    """Free-length vertices squeezed to the length of flex state s: the stand-in until the exact build exists."""
    pts = assembly.mesh_points(vd)
    return pts * np.array([1.0, 1.0, s["length"] / s["free"]])


def thumb_dir(vd, length):
    """Dir for the project thumbnail; `length` is the tail of geom_key ("" rigid, "12.00~" not built yet)."""
    return (ready(vd, float(length)) if length and not length.endswith("~") else None) or Path(vd)


def shown(vd, s, M):
    """For the viewer (never builds): (world bbox, exact?, failure) of a flexed instance."""
    L = None if abs(s["length"] - s["free"]) < EPS else s["length"]
    d = ready(vd, L)
    if d is not None:
        return assembly.world_bbox(d, M), True, None
    p = assembly.apply(M, scaled_points(vd, s))
    return ({"min": [round(float(x), 4) for x in p.min(axis=0)], "max": [round(float(x), 4) for x in p.max(axis=0)]},
            False, failure(vd, L))


def instance_fields(r, v, vd, M):
    """The extra instance_json keys of a flexible part ({} otherwise), with its bbox."""
    s = state(r, v)
    if s is None or vd is None:
        return {}
    bbox, exact, failed = shown(vd, s, M)
    from . import viewmesh
    at_free = abs(s["length"] - s["free"]) < EPS
    built = ready(vd, None if at_free else s["length"]) if exact else None
    if not exact:
        if failed:
            s["note"] = (s["note"] + "; " if s["note"] else "") + f"shape is approximate, the length build failed: {failed}"
        else:
            schedule(vd, s["length"], v["project_id"])
    return {"flex": s, "bbox": bbox, "geom_key": f"{v['id']}:{s['length']:.2f}" + ("" if exact else "~"),
            "mesh_key": viewmesh.mesh_key(built) if built else None,
            "mesh": f"/api/versions/{v['id']}/mesh" + ("" if at_free else f"?length={s['length']:.2f}")}


def mesh_response(con, v, vd, length):
    """GET /api/versions/{vid}/mesh?length=L: the exact mesh, else the scaled free one. Only lengths in use get built."""
    from fastapi.responses import FileResponse, JSONResponse
    spec = spec_of(v)
    head = {"Cache-Control": "no-store"}
    if spec is None or not math.isfinite(length):
        raise FlexError("this part is not flexible", 400)
    L = clamp(spec, length)
    d = ready(vd, None if abs(L - spec["free"]) < EPS else L)
    if d is not None:
        return FileResponse(d / "mesh.json", media_type="application/json", headers=head)
    rows = con.execute("SELECT flex FROM instances WHERE part_id=? AND flex IS NOT NULL", (v["part_id"],)).fetchall()
    if any(length_of(r, v) == L for r in rows):
        schedule(vd, L, v["project_id"])
    m = json.loads((Path(vd) / "mesh.json").read_text())
    k = L / spec["free"]

    def sz(p):
        return [p[0], p[1], round(p[2] * k, 5)]
    m["positions"] = [round(x * k, 5) if i % 3 == 2 else x for i, x in enumerate(m["positions"])]
    for f in m["faces"]:
        f["center"], f["bbox"] = sz(f["center"]), [sz(p) for p in f["bbox"]]
    for e in m["edges"]:
        e.update(points=[sz(p) for p in e["points"]], start=sz(e["start"]), end=sz(e["end"]))
        if "center" in e:
            e["center"] = sz(e["center"])
    for x in m["vertices"]:
        x["pos"] = sz(x["pos"])
    return JSONResponse(m, headers=head)


def safe_selections(con, p, sels, instance_id):
    """A compressed instance whose topology differs from the free build: face/edge/vertex ids cannot be mapped to the
    version mesh, so keep the whole part and the clicked point."""
    out = []
    for s in sels:
        iid = s.get("instance", instance_id)
        if s.get("kind") in ("face", "edge", "vertex", "point") and isinstance(iid, int) and 0 < iid < 2 ** 62:
            r = con.execute("SELECT * FROM instances WHERE id=? AND project_id=?", (iid, p["id"])).fetchone()
            v, vd = assembly.version_dir(con, r["part_id"]) if r else (None, None)
            L = length_of(r, v) if r and vd is not None else None
            if L is not None and (_dir(vd, L) / "topology_differs").is_file():
                s = {"kind": "part", "instance": iid, **({"point": s["point"]} if s.get("point") else {})}
        out.append(s)
    return out


# ---------------------------------------------------------------- seats: derived transform and length
def _seat_pose(Ta, ca, Tb, cb):
    """Seat instance transforms and connectors -> (spring transform, gap, off-axis mm, tilt deg)."""
    from . import mates
    Fa, Fb = Ta @ mates.conn_matrix(ca), Tb @ mates.conn_matrix(cb)
    z, x, o = Fa[:3, 2], Fa[:3, 0], Fa[:3, 3]
    delta = Fb[:3, 3] - o
    if float(delta @ z) < 0:
        z = -z
    gap = float(delta @ z)
    off = float(np.linalg.norm(delta - gap * z))
    tilt = math.degrees(math.acos(min(1.0, abs(float(Fa[:3, 2] @ Fb[:3, 2])))))
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = x, np.cross(z, x), z, o
    return M, round(gap, 3), round(off, 3), round(tilt, 2)


def update(con, pid):
    """Recompute every spring that sits between seats. -> ids of the instances that changed."""
    from . import mates
    rows = con.execute("SELECT * FROM instances WHERE project_id=?", (pid,)).fetchall()
    by_id = {r["id"]: r for r in rows}
    changed = []
    for r in rows:
        d = data_of(r)
        if not d or d.get("mode") != "between":
            continue
        new, M = dict(d), None
        new.pop("broken", None)
        seats = []
        for side in ("a", "b"):
            c = d[side]
            seat = None if c.get("gone") else by_id.get(c["inst"])
            if seat is None or seat["id"] == r["id"]:
                new[side] = dict(c, gone=True)
                new["broken"] = f"seat {side.upper()} (instance #{c['inst']}) no longer exists"
            elif c.get("lost"):
                new["broken"] = c["lost"]
            seats.append(seat)
        if "broken" not in new:
            M, new["gap"], new["off"], new["tilt"] = _seat_pose(assembly.matrix(assembly.trow(seats[0])), new["a"],
                                                              assembly.matrix(assembly.trow(seats[1])), new["b"])
        moved = M is not None and np.abs(M - assembly.matrix(assembly.trow(r))).max() > 1e-6
        if moved:
            e = mates.euler_of(M)
            con.execute("UPDATE instances SET tx=?,ty=?,tz=?,rx=?,ry=?,rz=? WHERE id=?", (*[e[k] for k in assembly.FIELDS], r["id"]))
        if new != d:
            con.execute("UPDATE instances SET flex=? WHERE id=?", (json.dumps(new), r["id"]))
        if moved or new != d:
            changed.append(r["id"])
    return changed


def forget_seats(con, pid, ids):
    """Instances `ids` were removed: springs seated on them are broken (ids can be reused, so note it now)."""
    for r in con.execute("SELECT id, flex FROM instances WHERE project_id=? AND flex IS NOT NULL", (pid,)).fetchall():
        d = data_of(r)
        if d and d.get("mode") == "between":
            gone = [s for s in ("a", "b") if d[s]["inst"] in ids]
            if gone:
                for s in gone:
                    d[s]["gone"] = True
                con.execute("UPDATE instances SET flex=? WHERE id=?", (json.dumps(d), r["id"]))
    update(con, pid)


def after_build(con, p, part_id, mesh):
    """A part got a new version: re-find the seats on its instances (like mate connectors) and move the springs."""
    from . import mates
    ids = {r["id"] for r in con.execute("SELECT id FROM instances WHERE project_id=? AND part_id=?", (p["id"], part_id))}
    for r in con.execute("SELECT id, flex FROM instances WHERE project_id=? AND flex IS NOT NULL", (p["id"],)).fetchall():
        d = data_of(r)
        if not d or d.get("mode") != "between":
            continue
        new = dict(d)
        for side in ("a", "b"):
            c = d[side]
            if c["inst"] in ids and not c.get("gone") and c["kind"] != "frame" and c.get("sel"):
                nc, broken, _ = mates.refind(c, mesh, side.upper())
                new[side] = dict(c, lost=broken) if broken else {k: x for k, x in nc.items() if k != "lost"}
        if new != d:
            con.execute("UPDATE instances SET flex=? WHERE id=?", (json.dumps(new), r["id"]))
    update(con, p["id"])


def safe_after_build(con, p, part, mesh):
    try:
        after_build(con, p, part["id"], mesh)
    except Exception:
        log.exception("spring seat re-anchoring failed (part %s)", part["id"])


# ---------------------------------------------------------------- setting an instance
def _row(con, p, iid):
    r = None
    if isinstance(iid, int) and not isinstance(iid, bool) and 0 < iid < 2 ** 62:
        r = con.execute("SELECT * FROM instances WHERE id=? AND project_id=?", (iid, p["id"])).fetchone()
    if not r:
        raise FlexError("no such instance in this project", 404)
    return r


def set_flex(con, p, iid, length=None, between=None, force=None, free=False, fit=None):
    """Exactly one of length (mm), between ([A-REF, B-REF]), force (N), free, fit (gap in mm, changes nothing).
    Every instance id (the spring's and both refs') must belong to project p. -> flex state."""
    from . import mates
    r = _row(con, p, iid)
    if sum((length is not None, between is not None, force is not None, bool(free), fit is not None)) != 1:
        raise FlexError("give exactly one of length, between (A and B), force or free", 400)
    refs = None
    if between is not None:
        if len(between) != 2 or not all(between):
            raise FlexError("between needs two references: A and B", 400)
        try:
            refs = [mates.parse_ref(x) for x in between]
        except (mates.MateError, TypeError, ValueError):
            raise FlexError("bad reference (use INSTANCE:face:6, INSTANCE:edge:3, INSTANCE:vertex:2 or "
                            "INSTANCE:frame:x,y,z[:dx,dy,dz])", 400)
        seats = [_row(con, p, x["inst"]) for x in refs]         # project check before anything else is looked at
    v, vd = assembly.version_dir(con, r["part_id"])
    spec = spec_of(v)
    if spec is None:
        raise FlexError(f"instance {iid} is not a flexible part (its part.py must call flex() or compression_spring())", 400)
    for name, x in (("length", length), ("force", force), ("fit", fit)):
        if x is not None and not (math.isfinite(x) and abs(x) < 1e6 and (name == "force" or x > 0)):
            raise FlexError(f"bad value for {name}", 400)
    if fit is not None:
        return {**at_length(spec, fit), "mode": "fit"}
    if force is not None:
        if not spec["rate"]:
            raise FlexError("this part has no rate (N/mm): give a length instead, or pass rate= to flex()", 400)
        d = abs(force) / spec["rate"]
        length = spec["free"] + d if spec["max"] > spec["free"] and spec["min"] >= spec["free"] - EPS else spec["free"] - force / spec["rate"]
        if length <= 0:
            raise FlexError(f"{force:g} N is more than the part can take: {spec['rate']:g} N/mm over {spec['free']:g} mm", 400)
    data = None
    if length is not None:
        data = {"mode": "length", "length": round(float(length), 3)}
    elif refs is not None:
        if any(s["id"] == r["id"] for s in seats):
            raise FlexError("a spring cannot be its own seat", 400)
        for s in seats:
            if spec_of(assembly.version_dir(con, s["part_id"])[0]) is not None:
                raise FlexError(f"instance {s['id']} is flexible itself: a seat must be a rigid part", 400)
        _, ms = mates.load(con, p["id"])
        used = [m["id"] for m in ms if r["id"] in (m["a"], m["b"])]
        if used:
            raise FlexError(f"instance {iid} takes part in mate(s) {', '.join(f'#{m}' for m in used)}: remove them first "
                            "(a spring between two seats follows the seats, not mates)")
        try:
            conns = [mates.make_connector(con, p, x) for x in refs]
        except mates.MateError as ex:
            raise FlexError(str(ex), ex.status)
        except (KeyError, TypeError, ValueError, IndexError):
            raise FlexError("bad reference", 400)
        data = {"mode": "between", "a": conns[0], "b": conns[1]}
    con.execute("UPDATE instances SET flex=? WHERE id=?", (json.dumps(data) if data else None, r["id"]))
    update(con, p["id"])
    return state(_row(con, p, iid), v)


# ---------------------------------------------------------------- listing
def rows_with_state(con, pid):
    out = []
    for r in assembly.inst_rows(con, pid):
        v, _ = assembly.version_dir(con, r["part_id"])
        s = state(r, v)
        if s is not None:
            out.append((r, s))
    return out


def line(r, s):
    f = "" if s["force_n"] is None else f", force {s['force_n']:g} N"
    b = f" between {s['between'][0]} and {s['between'][1]}" if s.get("between") else ""
    return (f"#{r['id']} {r['name']}: range {s['min']:g}..{s['max']:g} (free {s['free']:g}) mm, {s['mode']}{b}, gap {s['gap']:g}, "
            f"length {s['length']:g} mm, compression {s['compression_mm']:g} mm ({s['compression_pct']:g}% of travel){f} "
            f"[{s['status']}]" + (f" {s['note']}" if s["note"] else ""))


def tool_lines(con, pid):
    """For the designer's mate/build results."""
    return "\n".join("spring " + line(r, s) for r, s in rows_with_state(con, pid))[:900]


def run_tool(appmod, pid, inp):
    """Designer tool spring_set -> (text, is_error). Flat arguments; every id is checked against project pid."""
    try:
        with appmod.db() as con:
            p = appmod.project_row(con, pid)
            a, b = inp.get("between_a"), inp.get("between_b")
            num = lambda k: None if inp.get(k) is None else float(inp[k])
            iid = int(inp["instance"])
            set_flex(con, p, iid, length=num("length"), between=None if a is None and b is None else [a, b],
                     force=num("force"), free=bool(inp.get("free")))
            r = _row(con, p, iid)
            return "spring " + line(r, state(r, assembly.version_dir(con, r["part_id"])[0])), False
    except FlexError as ex:
        return f"Spring error: {ex}", True
    except (KeyError, TypeError, ValueError, OverflowError) as ex:
        return f"Bad input: {ex}", True


# ---------------------------------------------------------------- routes
def register(app, m):
    from fastapi import HTTPException
    from pydantic import BaseModel

    class FlexIn(BaseModel):
        length: float | None = None
        between: list[str] | None = None
        force: float | None = None
        free: bool = False
        fit: float | None = None

    @app.patch("/api/projects/{ref}/assembly/instances/{iid}/flex")
    def patch_flex(ref: str, iid: int, body: FlexIn, quiet: bool = False):
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                s = set_flex(con, p, iid, **body.model_dump())
            except FlexError as ex:
                raise HTTPException(ex.status, str(ex))
            r = [x for x in assembly.inst_rows(con, p["id"]) if x["id"] == iid][0]
            if body.fit is None and not quiet:
                con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                            " VALUES(?,?,?,?,?,?,?)",
                            (p["id"], "system", f"Assembly updated: {r['name']} is {s['length']:g} mm long", "[]", None, 0, time.time()))
            return {"flex": s, "instance": assembly.instance_json(con, p, r)}
