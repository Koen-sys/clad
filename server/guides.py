"""Assembly guides (contract 50): ordered assembly steps for a few instances, made by the Designer only when asked.

Table assembly_guides(id, project_id, title, steps JSON, created, updated, message_id). `steps` JSON:
  {"instances": [the guide's instance ids], "steps": [step, ...]}
  step = {"text", "add"?: [ids placed in this step], "move"?: {"inst"?, "from"?: [dx,dy,dz] | "along"?: "inst:4 face:6" |
          "mate"?: ID, "distance"?: mm} (no inst: every part of the step), "rotate"?: {"inst"?, "deg", "axis"?: [..], "about"?: [..]},
          "fasteners"?: [{"inst", "tool", "torque"?}], "tools"?: [..], "note"?, "camera"?: "auto" | {"view", "target"?: [ids]}}
Only what the agent said is stored. Where each part comes from is worked out when the guide is read (resolve()), from the
mates and the current geometry, so a guide follows rebuilt parts; an instance that is gone shows as missing on its step.
The guide card is a chat message of kind "guide" (assembly_guides.message_id).
"""
import json
import logging
import math
import re
import time

import numpy as np

from . import activity, assembly, auth, mates, springs

log = logging.getLogger("clad.guides")

MAX_STEPS, MAX_IDS, MAX_TITLE, MAX_TEXT, MAX_NOTE, MAX_RESULT = 60, 200, 120, 400, 300, 1500
VIEWS = ("iso", "front", "back", "left", "right", "top", "bottom")
STEP_KEYS = ("text", "add", "move", "rotate", "fasteners", "tools", "note", "camera")
MIN_DIST, MAX_DIST, SLIDE_MAX = 30.0, 150.0, 400.0
SAMPLES = (1.0, 0.66, 0.33, 0.12)     # fractions of the way out where check() tests the insertion path
TOUCH = 0.2                            # mm: bbox gap below which an unmated instance's neighbour counts as its support
REACH = 80.0                           # mm a straight tool needs free above a fastener
AXIS_R = 1.5                           # mm: radius of that tool


class GuideError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg[:MAX_RESULT])
        self.status = status


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS assembly_guides(
      id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      title TEXT NOT NULL DEFAULT '', steps TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, updated REAL NOT NULL,
      message_id INTEGER)""")
    con.execute("CREATE INDEX IF NOT EXISTS ix_guides_project ON assembly_guides(project_id)")


# ------------------------------------------------------------------ the shape of the stored JSON
def _id(v, where):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, str) and re.fullmatch(r"(?:inst:|#)?\d{1,15}", v):
        v = int(v.rsplit(":", 1)[-1].lstrip("#"))
    if not isinstance(v, int) or isinstance(v, bool):
        raise GuideError(f"{where}: {str(v)[:20]!r} is not an instance id")
    return v


def _ids(v, where):
    if not isinstance(v, list) or len(v) > MAX_IDS:
        raise GuideError(f"{where}: a list of instance ids")
    return list(dict.fromkeys(_id(x, where) for x in v))


def _str(v, where, limit, need=False):
    if not isinstance(v, str) or (need and not v.strip()):
        raise GuideError(f"{where}: text needed")
    v = v.strip()
    if len(v) > limit:
        raise GuideError(f"{where}: too long ({len(v)} characters, max {limit})")
    return v


def _num(v, where):
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or abs(v) > 1e5:
        raise GuideError(f"{where}: a number")
    return float(v)


def _vec(v, where, nonzero=False):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise GuideError(f"{where}: [x, y, z]")
    out = [_num(x, where) for x in v]
    if nonzero and math.hypot(*out) < 1e-9:
        raise GuideError(f"{where}: must not be zero")
    return out


def _keys(d, allowed, where):
    if not isinstance(d, dict):
        raise GuideError(f"{where}: an object")
    extra = [k for k in d if k not in allowed]
    if extra:
        raise GuideError(f"{where}: unknown field {', '.join(map(str, extra[:4]))} (allowed: {', '.join(allowed)})")


def parse_step(s, n):
    w = f"step {n}"
    _keys(s, STEP_KEYS, w)
    out = {"text": _str(s.get("text"), f"{w}.text", MAX_TEXT, need=True)}
    if s.get("add") is not None:
        out["add"] = _ids(s["add"], f"{w}.add")
    mv = s.get("move")
    if mv is not None:
        _keys(mv, ("inst", "from", "along", "mate", "distance"), f"{w}.move")
        if sum(mv.get(k) is not None for k in ("from", "along", "mate")) > 1:
            raise GuideError(f"{w}.move: only one of from, along, mate")
        m = {}
        if mv.get("inst") is not None:
            m["inst"] = _id(mv["inst"], f"{w}.move.inst")
        if mv.get("from") is not None:
            m["from"] = _vec(mv["from"], f"{w}.move.from", nonzero=True)
        if mv.get("along") is not None:
            g = re.fullmatch(r"\s*(?:inst:|#)?(\d{1,15})[ :]+(face|edge):(\d{1,7})\s*", str(mv["along"]))
            if not g:
                raise GuideError(f'{w}.move.along: use "inst:4 face:6" (or edge:N)')
            m["along"] = f"inst:{g[1]} {g[2]}:{g[3]}"
        if mv.get("mate") is not None:
            m["mate"] = _id(mv["mate"], f"{w}.move.mate")
        if mv.get("distance") is not None:
            m["distance"] = _num(mv["distance"], f"{w}.move.distance")
            if not 0 < m["distance"] <= 2000:
                raise GuideError(f"{w}.move.distance: 0 to 2000 mm")
        out["move"] = m
    rt = s.get("rotate")
    if rt is not None:
        _keys(rt, ("inst", "deg", "axis", "about"), f"{w}.rotate")
        r = {"deg": _num(rt.get("deg"), f"{w}.rotate.deg")}
        if rt.get("inst") is not None:
            r["inst"] = _id(rt["inst"], f"{w}.rotate.inst")
        if rt.get("axis") is not None:
            r["axis"] = _vec(rt["axis"], f"{w}.rotate.axis", nonzero=True)
        if rt.get("about") is not None:
            r["about"] = _vec(rt["about"], f"{w}.rotate.about")
        out["rotate"] = r
    fs = s.get("fasteners")
    if fs is not None:
        if not isinstance(fs, list) or len(fs) > MAX_IDS:
            raise GuideError(f"{w}.fasteners: a list")
        out["fasteners"] = []
        for f in fs:
            _keys(f, ("inst", "tool", "torque"), f"{w}.fasteners")
            x = {"inst": _id(f.get("inst"), f"{w}.fasteners.inst")}
            for k in ("tool", "torque"):
                if f.get(k):
                    x[k] = _str(f[k], f"{w}.fasteners.{k}", 60)
            out["fasteners"].append(x)
    if s.get("tools") is not None:
        if not isinstance(s["tools"], list) or len(s["tools"]) > 12:
            raise GuideError(f"{w}.tools: a list of at most 12 tool names")
        out["tools"] = [_str(t, f"{w}.tools", 60) for t in s["tools"]]
    if s.get("note"):
        out["note"] = _str(s["note"], f"{w}.note", MAX_NOTE)
    cam = s.get("camera")
    if cam is not None and cam != "auto":
        _keys(cam, ("view", "target"), f"{w}.camera")
        c = {}
        if cam.get("view") is not None:
            if cam["view"] not in VIEWS:
                raise GuideError(f"{w}.camera.view: one of {', '.join(VIEWS)}")
            c["view"] = cam["view"]
        if cam.get("target") is not None:
            c["target"] = _ids(cam["target"], f"{w}.camera.target")
        out["camera"] = c
    return out


def parse(obj):
    """The stored JSON, checked for shape only (also for an imported file): -> {"instances": [...], "steps": [...]}."""
    if not isinstance(obj, dict):
        raise GuideError("guide data: an object")
    steps = obj.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise GuideError(f"steps: a list of 1 to {MAX_STEPS} steps")
    return {"instances": _ids(obj.get("instances") or [], "instances"), "steps": [parse_step(s, n) for n, s in enumerate(steps, 1)]}


def step_ids(s):
    """Instance ids a step acts on (not the ones it only points at: camera target, move.along)."""
    out = list(s.get("add") or [])
    out += [s[k]["inst"] for k in ("move", "rotate") if s.get(k) and "inst" in s[k]]
    out += [f["inst"] for f in s.get("fasteners") or []]
    return out


def ref_ids(s):
    along = s.get("move", {}).get("along")
    return list(s.get("camera", {}).get("target") or []) + ([int(along.split()[0].split(":")[1])] if along else [])


def adds_of(steps):
    """Per step the instances it places: `add`, then the fasteners no step placed yet."""
    seen, out = set(), []
    listed = {i for s in steps for i in s.get("add") or []}
    for n, s in enumerate(steps, 1):
        mine = []
        for i in s.get("add") or []:
            if i in seen:
                raise GuideError(f"step {n}: instance {i} is added twice (each instance once)")
            seen.add(i)
            mine.append(i)
        for f in s.get("fasteners") or []:
            if f["inst"] not in seen and f["inst"] not in listed:
                seen.add(f["inst"])
                mine.append(f["inst"])
        out.append(mine)
    return out


def validate(con, p, data):
    """Every id belongs to this project and to the guide's instances; mates and along-refs exist."""
    have = {r[0] for r in con.execute("SELECT id FROM instances WHERE project_id=?", (p["id"],))}
    subset = set(data["instances"])
    bad = sorted(subset - have)
    if bad:
        raise GuideError(f"unknown instance id(s) {', '.join(map(str, bad[:12]))}: see `clad asm {p['slug']}` (assembly_list)")
    for n, s in enumerate(data["steps"], 1):
        ids = step_ids(s)
        unknown = sorted({i for i in ids + ref_ids(s) if i not in have})
        if unknown:
            raise GuideError(f"step {n}: unknown instance id(s) {', '.join(map(str, unknown[:12]))}")
        out = sorted({i for i in ids if i not in subset})
        if out:
            raise GuideError(f"step {n}: instance(s) {', '.join(map(str, out[:12]))} are not among the guide's instances")
        mid = s.get("move", {}).get("mate")
        if mid is not None and not con.execute("SELECT 1 FROM mates WHERE id=? AND project_id=?", (mid, p["id"])).fetchone():
            raise GuideError(f"step {n}: no mate #{mid} in this project")
        along = s.get("move", {}).get("along")
        if along:
            try:
                mates.make_connector(con, p, _ref(along))
            except mates.MateError as ex:
                raise GuideError(f"step {n}: move.along: {ex}")
    adds_of(data["steps"])


def _ref(along):
    inst, pick = along.split()
    return f"{inst.split(':')[1]}:{pick}"


def remap(data, maps):
    """The stored JSON with the ids of an imported project (transfer.py); an id the file does not define becomes -1."""
    def new(kind, v):
        return maps[kind].get(v, -1)

    def ids(v):
        return [new("inst", i) for i in v]

    data = parse(data)
    steps = []
    for s in data["steps"]:
        if "add" in s:
            s["add"] = ids(s["add"])
        for key in ("move", "rotate"):
            if "inst" in s.get(key, {}):
                s[key]["inst"] = new("inst", s[key]["inst"])
        mv = s.get("move", {})
        if "mate" in mv:
            mv["mate"] = new("mate", mv["mate"])
        if "along" in mv:
            ref, pick = mv["along"].split()
            j = new("inst", int(ref.split(":")[1]))
            if j < 0:
                del mv["along"]
            else:
                mv["along"] = f"inst:{j} {pick}"
        for f in s.get("fasteners", []):
            f["inst"] = new("inst", f["inst"])
        if "target" in s.get("camera", {}):
            s["camera"]["target"] = ids(s["camera"]["target"])
        steps.append(s)
    out = ids(data["instances"])
    return {"instances": out, "steps": _dedupe(steps)}


def _dedupe(steps):
    """Several unknown ids all became -1: a step must still add each instance once."""
    seen = False
    for s in steps:
        if "add" in s:
            add = [i for i in dict.fromkeys(s["add"]) if not (i == -1 and seen)]
            seen = seen or -1 in add
            s["add"] = add
    return steps


# ------------------------------------------------------------------ create / change
def _message_ids(con, p, mid):
    r = con.execute("SELECT selections FROM messages WHERE id=? AND project_id=?", (mid, p["id"])).fetchone()
    if not r:
        raise GuideError(f"no message #{mid} in this project", 404)
    out = [s["instance"] for s in json.loads(r["selections"]) if isinstance(s.get("instance"), int)]
    if not out:
        raise GuideError(f"message #{mid} has no selection on assembly instances: give --instances")
    return out


def _data(con, p, steps, instances=None, from_message=None):
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError as ex:
            raise GuideError(f"steps: not valid JSON ({ex})")
    if isinstance(steps, dict):
        steps = steps.get("steps")
    ids = _ids(instances, "instances") if instances else []
    if from_message is not None:
        ids += _message_ids(con, p, _id(from_message, "from_message"))
    data = parse({"instances": ids, "steps": steps})
    if not data["instances"]:                      # neither given: the parts the steps talk about
        data["instances"] = list(dict.fromkeys(i for s in data["steps"] for i in step_ids(s)))
    validate(con, p, data)
    return data


def _title(t):
    return _str(t, "title", MAX_TITLE, need=True)


def _publish(pid, gid, message=None, deleted=None):
    try:
        if message:
            activity.publish(pid, "message", {"message": message})
            activity.on_say(pid)
        activity.publish(pid, "guides", {"id": gid, "deleted": bool(deleted), "message_id": deleted})
    except Exception:
        log.exception("guide event")


def create(appmod, ref, title, steps, instances=None, from_message=None):
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        title = _title(title)
        data = _data(con, p, steps, instances, from_message)
        now = time.time()
        mid = con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created, kind)"
                          " VALUES(?,?,?,?,?,?,?,?)", (p["id"], "claude", title, "[]", None, 1, now, "guide")).lastrowid
        gid = con.execute("INSERT INTO assembly_guides(project_id, title, steps, created, updated, message_id) VALUES(?,?,?,?,?,?)",
                          (p["id"], title, json.dumps(data, separators=(",", ":")), now, now, mid)).lastrowid
        msg = appmod.message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())
        out = {"id": gid, "title": title, "steps": len(data["steps"]), "instances": len(data["instances"]), "message_id": mid}
    _publish(p["id"], gid, message=msg)
    return out


def _row(con, p, gid):
    r = con.execute("SELECT * FROM assembly_guides WHERE id=? AND project_id=?", (gid, p["id"])).fetchone()
    if not r:
        raise GuideError(f"no guide #{gid} in this project", 404)
    return r


def update(appmod, ref, gid, title=None, steps=None, instances=None, from_message=None):
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        r = _row(con, p, gid)
        data = json.loads(r["steps"])
        title = r["title"] if title is None else _title(title)
        if steps is not None or instances or from_message is not None:
            new_steps = data["steps"] if steps is None else steps
            if not instances and from_message is None:
                instances = data["instances"] if steps is None else _widen(data["instances"], steps)
            data = _data(con, p, new_steps, instances, from_message)
        con.execute("UPDATE assembly_guides SET title=?, steps=?, updated=? WHERE id=?",
                    (title, json.dumps(data, separators=(",", ":")), time.time(), gid))
        con.execute("UPDATE messages SET text=? WHERE id=? AND project_id=?", (title, r["message_id"], p["id"]))
        out = {"id": gid, "title": title, "steps": len(data["steps"]), "instances": len(data["instances"]),
               "message_id": r["message_id"]}
    _publish(p["id"], gid)
    return out


def _widen(old, steps):
    """New steps without new instances: the guide keeps its instances and gains the ones the steps add."""
    try:
        if isinstance(steps, str):
            steps = json.loads(steps)
        if isinstance(steps, dict):
            steps = steps.get("steps")
        extra = [i for n, s in enumerate(steps, 1) for i in step_ids(parse_step(s, n))]
    except (ValueError, TypeError):
        return old                  # _data reports what is wrong with them
    return list(dict.fromkeys(old + extra))


def delete(appmod, ref, gid):
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        r = _row(con, p, gid)
        con.execute("DELETE FROM assembly_guides WHERE id=?", (gid,))
        con.execute("DELETE FROM messages WHERE id=? AND project_id=? AND kind='guide'", (r["message_id"], p["id"]))
    _publish(p["id"], gid, deleted=r["message_id"])


def listing(con, p):
    out = []
    for r in con.execute("SELECT * FROM assembly_guides WHERE project_id=? ORDER BY id", (p["id"],)):
        data = json.loads(r["steps"])
        out.append({"id": r["id"], "title": r["title"], "steps": len(data["steps"]), "instances": data["instances"],
                    "created": r["created"], "updated": r["updated"], "message_id": r["message_id"]})
    return out


# ------------------------------------------------------------------ geometry
def _unit(v):
    n = float(np.linalg.norm(v))
    return None if n < 1e-9 else np.asarray(v, dtype=float) / n


class Scene:
    """The project's instances as they are now: bbox, transform, mates."""

    def __init__(self, con, p, appmod):
        self.con, self.p = con, p
        rows = appmod.project_rows(con, p["id"])
        self.inst, self.T = {}, {}
        for r in assembly.inst_rows(con, p["id"]):
            self.inst[r["id"]] = assembly.instance_json(con, p, r, rows=rows)
            self.T[r["id"]] = assembly.matrix(assembly.trow(r))
        self.mates = [m for m in mates.load(con, p["id"])[1] if m["status"] == "ok"]
        self.of = {}
        for m in self.mates:
            self.of.setdefault(m["a"], []).append(m)
            self.of.setdefault(m["b"], []).append(m)

    def box(self, i):
        b = self.inst[i]["bbox"]
        return (np.array(b["min"], float), np.array(b["max"], float)) if b else (self.T[i][:3, 3].copy(), self.T[i][:3, 3].copy())

    def center(self, i):
        lo, hi = self.box(i)
        return (lo + hi) / 2

    def union(self, ids):
        boxes = [self.box(i) for i in ids]
        return (np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)) if boxes else None

    def context(self, subset):
        """What the guide's instances are mounted on: the mate partners they were moved to (side A), else any mate partner;
        an instance without mates counts whatever it touches."""
        base, other, loose = [], [], []
        for i in subset:
            ms = self.of.get(i)
            if not ms:
                loose.append(i)
                continue
            for m in ms:
                (base if m["b"] == i else other).append(m["a"] if m["b"] == i else m["b"])
        found = [x for x in base if x not in subset] or [x for x in other if x not in subset]
        for i in loose:
            lo, hi = self.box(i)
            near = []
            for j, info in self.inst.items():
                if j in subset or not info["bbox"]:
                    continue
                a, b = self.box(j)
                if np.linalg.norm(np.maximum(np.maximum(lo - b, a - hi), 0)) <= TOUCH:
                    near.append(j)
            found += near[:8]
        return list(dict.fromkeys(x for x in found if x in self.inst))

    # -- connector of one side of a mate in world coordinates: (kind of surface, direction)
    def _side(self, m, inst):
        c = m["ac"] if m["a"] == inst else m["bc"]
        kind = c["kind"]
        if kind == "face" and self.inst.get(inst):
            try:
                face = mates.mesh_of(self.con, self.inst[inst]["part_id"])["faces"][c["id"]]
                kind = "plane" if face["type"] == "PLANE" else "axis"
            except (mates.MateError, IndexError, KeyError):
                kind = "frame"
        z = self.T[inst][:3, :3] @ np.array(c["frame"]["z"], float)     # the raw frame: a planar face's outward normal
        return kind, _unit(z)

    def _sign(self, axis, i, partner, placed):
        """Which way along `axis` instance i comes from: away from the partner, else away from what is there."""
        for ref in ([self.center(partner)] if partner is not None else []) + \
                ([sum(self.union(placed)) / 2] if placed else []):
            d = float((self.center(i) - ref) @ axis)
            if abs(d) > 0.5:
                return axis if d > 0 else -axis
        for k in (2, 1, 0):
            if abs(axis[k]) > 1e-6:
                return axis if axis[k] > 0 else -axis
        return axis

    def mate_direction(self, i, ms, placed):
        """(unit direction from the final place to where i starts, partner or None, is a slider), from the mates between i and
        the parts in place: the slider axis, else the concentric axis, else the normal of a fastened / coincident mate. A part
        that is fastened to another part than the one it slides or turns on is mounted on that one (a table on its blocks)."""
        rank = {"slider": 0, "cylindrical": 1, "revolute": 2, "fastened": 3, "planar": 4, "ball": 5}
        axis, rigid = None, []                    # (line, partner, is a slider) / [(line, partner, the sign is known)]
        for m in sorted(ms, key=lambda m: (rank[m["type"]], m["id"])):
            partner = m["b"] if m["a"] == i else m["a"]
            if partner not in self.inst:
                continue
            pk, pz = self._side(m, partner)
            ok, oz = self._side(m, i)
            if m["type"] in ("slider", "cylindrical", "revolute"):
                z = pz if pz is not None and pk != "plane" else oz
                z = pz if z is None else z
                if z is not None and axis is None:
                    axis = (z, partner, m["type"] == "slider")
            elif m["type"] != "ball":
                if pk == "plane":                  # a face's outward normal: the part comes from in front of it
                    rigid.append((pz, partner, True))
                elif ok == "plane" and oz is not None:
                    rigid.append((-oz, partner, True))
                else:
                    z = pz if pz is not None else oz
                    if z is not None:
                        rigid.append((z, partner, False))
                if "axis" in (pk, ok) and axis is None:
                    z = pz if pk == "axis" else oz
                    if z is not None:
                        axis = (z, partner, False)
        rigid.sort(key=lambda r: not r[2])
        if axis:
            z, partner, slides = axis
            others = [r for r in rigid if r[1] != partner]
            if not others or len(others) != len(rigid):
                for n, _, known in rigid:
                    if known and abs(float(n @ z)) > 0.99:
                        return n, partner, slides
                return self._sign(z, i, partner, placed), partner, slides
        if rigid:
            z, partner, known = rigid[0]
            return (z if known else self._sign(z, i, partner, placed)), partner, False
        for m in ms:                                     # a ball joint: the connector's Z
            partner = m["b"] if m["a"] == i else m["a"]
            z = self._side(m, partner)[1] if partner in self.inst else None
            if z is not None:
                return self._sign(z, i, partner, placed), partner, False
        return None

    def away(self, i, placed):
        """No mate to go by: out of what is already there, along the axis the part sticks out most."""
        u = self.union(placed)
        if not u:
            return np.array([0.0, 0.0, 1.0])
        d, half = self.center(i) - (u[0] + u[1]) / 2, np.maximum((u[1] - u[0]) / 2, 1.0)
        k = int(np.argmax(np.abs(d) / half))
        out = np.zeros(3)
        out[k] = 1.0 if d[k] >= 0 else -1.0
        if not np.any(np.abs(d) > 0.5):
            out = np.array([0.0, 0.0, 1.0])
        return out

    def distance(self, i, d, partner=None, slides=False):
        lo, hi = self.box(i)
        dist = min(MAX_DIST, max(MIN_DIST, float(np.abs(d) @ (hi - lo)) + 20))
        if slides and partner is not None:                  # far enough to come on from the end of the rail
            a, b = self.box(partner)
            end = float(np.maximum(a * d, b * d).sum())
            start = float(np.minimum(lo * d, hi * d).sum())
            dist = min(SLIDE_MAX, max(dist, end - start + 10))
        return dist

    def auto(self, i, placed, distance=None):
        found = self.mate_direction(i, [m for m in self.of.get(i, []) if (m["b"] if m["a"] == i else m["a"]) in placed], placed)
        d, partner, slides = found or (self.away(i, placed), None, False)
        return d * (distance or self.distance(i, d, partner, slides))

    def offset(self, i, move, placed):
        """Where instance i starts, relative to its place (world mm), for a step's `move` (or {})."""
        dist = move.get("distance")
        if move.get("from"):
            v = np.array(move["from"], float)
            return v if not dist else _unit(v) * dist
        if move.get("mate") is not None:
            m = next((m for m in self.mates if m["id"] == move["mate"] and i in (m["a"], m["b"])), None)
            found = m and self.mate_direction(i, [m], placed)
            if found:
                return found[0] * (dist or self.distance(i, *found))
        if move.get("along"):
            try:
                ref = _ref(move["along"])
                c = mates.make_connector(self.con, self.p, ref)
                j = c["inst"]
                z = _unit(self.T[j][:3, :3] @ np.array(c["frame"]["z"], float))
                flat = c["kind"] == "face" and \
                    mates.mesh_of(self.con, self.inst[j]["part_id"])["faces"][c["id"]]["type"] == "PLANE"
                if not flat:
                    z = self._sign(z, i, None if j == i else j, placed)
                elif j == i:
                    z = -z                                  # the part's own face leads: it comes from behind it
                return z * (dist or self.distance(i, z))
            except (mates.MateError, IndexError, KeyError, TypeError):
                pass
        return self.auto(i, placed, dist)


def resolve(appmod, con, p, row):
    """The guide as the viewer plays it."""
    data = parse(json.loads(row["steps"]))
    sc = Scene(con, p, appmod)
    subset = [i for i in data["instances"] if i in sc.inst]
    adds = adds_of(data["steps"])
    added = {i for a in adds for i in a}
    context = sc.context(set(subset))
    placed = list(dict.fromkeys(context + [i for i in subset if i not in added]))
    out_steps = []
    for n, (s, add) in enumerate(zip(data["steps"], adds)):
        move, rot = s.get("move") or {}, s.get("rotate")
        here = [i for i in add if i in sc.inst]
        target = move.get("inst")                      # none named: `move` applies to every part of the step
        moving = list(here)
        for extra in (target, rot.get("inst") if rot else None):
            if extra in sc.inst and extra not in moving:
                moving.append(extra)
        moves, now = [], [i for i in placed if i not in moving]
        for i in moving:
            off = sc.offset(i, move if target in (None, i) else {}, now)
            mv = {"inst": i, "offset": [round(float(v), 3) for v in off]}
            if rot and i == rot.get("inst", target if target is not None else moving[0]):
                axis = _unit(rot.get("axis") or off)
                about = rot.get("about") or sc.center(i)
                if axis is not None:
                    mv["rotate"] = {"deg": rot["deg"], "axis": [round(float(v), 5) for v in axis],
                                    "about": [round(float(v), 3) for v in about]}
            moves.append(mv)
            now.append(i)
        placed += [i for i in here if i not in placed]
        named = step_ids(s)
        cam = s.get("camera") or {}
        out_steps.append({"text": s["text"], "note": s.get("note"), "tools": s.get("tools") or [],
                          "fasteners": [f for f in s.get("fasteners") or [] if f["inst"] in sc.inst],
                          "add": here, "moves": moves, "missing": sorted({i for i in named if i not in sc.inst}),
                          "camera": {"view": cam.get("view"), "target": [i for i in cam.get("target") or [] if i in sc.inst]}})
    return {"id": row["id"], "title": row["title"], "instances": subset, "context": context,
            "names": {i: sc.inst[i]["name"] for i in subset + context}, "steps": out_steps}


# ------------------------------------------------------------------ check (advisory)
def _rot(axis, deg, about):
    a = math.radians(deg)
    x, y, z = _unit(axis)
    c, s, t = math.cos(a), math.sin(a), 1 - math.cos(a)
    M = np.eye(4)
    M[:3, :3] = [[t * x * x + c, t * x * y - s * z, t * x * z + s * y], [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
                 [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]
    M[:3, 3] = np.array(about) - M[:3, :3] @ np.array(about)
    return M


def pose(M, mv, t):
    """The matrix of a moving instance when it is the fraction t of its way out."""
    out = M
    if mv.get("rotate"):
        r = mv["rotate"]
        out = _rot(r["axis"], -r["deg"] * t, r["about"]) @ out
    T = np.eye(4)
    T[:3, 3] = np.array(mv["offset"]) * t
    return T @ out


def _rays_hit(origins, d, tris):
    """Nearest hit distance of the rays origins + s*d (s > 0) with the triangles (N,3,3), or inf."""
    if not len(tris):
        return math.inf
    e1, e2 = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    keep = np.abs(det) > 1e-9
    e1, e2, h, v0, inv = e1[keep], e2[keep], h[keep], tris[keep, 0], 1.0 / det[keep]
    best = math.inf
    for o in origins:
        s = o - v0
        u = np.einsum("ij,ij->i", s, h) * inv
        q = np.cross(s, e1)
        v = (q @ d) * inv
        dist = np.einsum("ij,ij->i", e2, q) * inv
        ok = (u >= 0) & (v >= 0) & (u + v <= 1) & (dist > 0)
        if ok.any():
            best = min(best, float(dist[ok].min()))
    return best


def _dir_label(d):
    k = int(np.argmax(np.abs(d)))
    if abs(d[k]) > 0.995:
        return ("+" if d[k] > 0 else "-") + "XYZ"[k]
    return "[" + ", ".join(f"{v:.2g}" for v in d) + "]"


def reach(verts, d, blockers):
    """Is a straight tool from direction d blocked above the fastener `verts`? blockers: [(id, triangles (N,3,3))].
    -> the id of the nearest blocker, or None."""
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    c = (lo + hi) / 2
    top = float((verts @ d).max())
    head = verts[(verts @ d) > top - 1.0]
    rel = head - c
    head_r = float(np.linalg.norm(rel - np.outer(rel @ d, d), axis=1).max())
    r = min(AXIS_R, 0.5 * head_r)
    u = mates.perp_x(d)
    v = np.cross(d, u)
    base = c + d * (top - float(c @ d) + 0.05)
    origins = [base] + [base + r * w for w in (u, -u, v, -v)]
    pad = r + 0.1
    best, who = REACH, None
    for bid, tris in blockers:
        near = tris - base
        along = near @ d
        side = np.linalg.norm(near - along[..., None] * d, axis=2)
        # a triangle can only be hit if it is partly above the head and its extent reaches the tool's cylinder
        size = np.linalg.norm(tris.max(axis=1) - tris.min(axis=1), axis=1)
        pick = (along.max(axis=1) > 0) & (along.min(axis=1) < best) & (side.min(axis=1) <= pad + size)
        hit = _rays_hit(origins, d, tris[pick])
        if hit < best:
            best, who = hit, bid
    return who


def check(appmod, ref, gid):
    """Per step: does a part collide on its way in, and can each fastener be reached by a straight tool? -> short text."""
    from . import asmcheck
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        row = _row(con, p, gid)
        g = resolve(appmod, con, p, row)
        rows = {r["id"]: r for r in assembly.inst_rows(con, p["id"])}
        dirs, meshes, unbuilt = {}, {}, []
        need = set(g["instances"] + g["context"])
        for i in need:
            try:
                v, vd = springs.instance_dir(con, rows[i])
            except springs.FlexError:
                vd = None
            if vd is None or not (vd / "mesh.json").exists():
                unbuilt.append(i)
                continue
            dirs[i] = (v["id"], vd)
    name = lambda i: f"#{i} {g['names'].get(i, '')}".strip()    # noqa: E731
    M = {i: assembly.matrix(assembly.trow(rows[i])) for i in dirs}

    def box_of(i, matrix):
        return assembly.world_bbox(dirs[i][1], matrix)

    def tris(i):
        if i not in meshes:
            m = assembly._trimesh(dirs[i][1])
            meshes[i] = assembly.apply(M[i], m.vertices)[np.asarray(m.faces)]
        return meshes[i]

    added = {i for s in g["steps"] for i in s["add"]}
    placed = [i for i in dict.fromkeys(g["context"] + [i for i in g["instances"] if i not in added]) if i in dirs]
    items, index, pairs, wanted = [], {}, [], []

    def item(key, i, matrix):
        if key not in index:
            appmod.ensure_brep(dirs[i][1])
            index[key] = len(items)
            items.append({"id": key, "name": "", "brep": str(dirs[i][1] / "part.brep"), "matrix": matrix.tolist(),
                          "bbox": box_of(i, matrix)})
        return index[key]

    lines, reach_lines = [], []
    for n, s in enumerate(g["steps"], 1):
        moving = [m for m in s["moves"] if m["inst"] in dirs]
        now = [i for i in placed if i not in {m["inst"] for m in moving}]
        screws = {f["inst"]: f for f in s["fasteners"] if f["inst"] in dirs}
        together = {m["inst"]: (tuple(m["offset"]), json.dumps(m.get("rotate"))) for m in moving}
        for mv in moving:
            i = mv["inst"]
            off = np.array(mv["offset"])
            samples = [box_of(i, pose(M[i], mv, t)) for t in SAMPLES]
            for j in now:
                if j in together and together[j] == together[i]:
                    continue                                   # they travel the same way at the same time
                B = box_of(j, M[j])
                near = [k for k, A in enumerate(samples)
                        if all(min(A["max"][a], B["max"][a]) - max(A["min"][a], B["min"][a]) > asmcheck.BBOX_TOL for a in range(3))]
                if not near or not np.any(off):
                    continue
                base = item(j, j, M[j])
                for k in near:
                    pairs.append((base, item(f"{n}:{i}:{k}", i, pose(M[i], mv, SAMPLES[k]))))
                pairs.append((base, item(f"end:{i}", i, M[i])))
                wanted.append((n, i, j, [f"{n}:{i}:{k}" for k in near]))
            now.append(i)
        for i in screws:
            mv = next((m for m in s["moves"] if m["inst"] == i), None)
            d = _unit(mv["offset"]) if mv else None
            if d is None:
                continue
            # everything in place when the screw goes in: earlier steps and this step's other parts
            there = [j for j in dict.fromkeys(placed + [x for x in s["add"] if x in dirs]) if j != i and j not in screws]
            verts = assembly.apply(M[i], assembly._trimesh(dirs[i][1]).vertices)
            who = reach(verts, d, [(j, tris(j)) for j in there])
            if who is not None:
                reach_lines.append((n, f"step {n}: screw {name(i)} not reachable from {_dir_label(d)} (blocked by {name(who)})"))
        placed += [i for i in s["add"] if i in dirs and i not in placed]
        for i in s["missing"]:
            lines.append((n, f"step {n}: instance #{i} is missing from the assembly"))

    pairs = sorted(dict.fromkeys(pairs))
    note = None
    if pairs:
        out = asmcheck.run(items, pairs, scratch_root=appmod._scratch_root())
        vol = {}
        for h in out.hits:
            vol[(h["a"], h["b"])] = math.inf if h.get("volume_mm3") is None else h["volume_mm3"]
        if out.kind != "done":
            note = f"path check incomplete: {out.error}"
        for n, i, j, keys in wanted:
            end = vol.get((j, f"end:{i}"), 0.0)
            worst = max((vol.get((j, k), 0.0) for k in keys), default=0.0)
            if worst > end + assembly.MIN_VOL and math.isfinite(worst):
                lines.append((n, f"step {n}: {name(i)} collides with {name(j)} on the way in (~{worst - end:.3g} mm3)"))
    found = [t for _, t in sorted(lines + reach_lines, key=lambda x: x[0])]
    if unbuilt:
        found.append("not checked (no build): " + ", ".join(map(name, unbuilt)))
    head = f"guide #{gid} '{row['title']}': {len(g['steps'])} steps checked" + ("" if found else ", no problems found")
    text = "\n".join([head] + found + ([note] if note else []))
    if len(text) > MAX_RESULT:
        text = text[:MAX_RESULT - 40].rsplit("\n", 1)[0] + "\n... (more; fix these first)"
    return text


# ------------------------------------------------------------------ Designer tools (server/designer.py, MCP)
def run_tool(appmod, pid, name, inp):
    """guide_create / update / list / get / delete / check -> (text, is_error)."""
    try:
        if name == "guide_create":
            out = create(appmod, pid, inp.get("title"), inp.get("steps"), inp.get("instances"), inp.get("from_message"))
            return (f"Guide #{out['id']} posted in the chat: {out['steps']} steps, {out['instances']} instances. "
                    "Run guide_check."), False
        if name == "guide_update":
            out = update(appmod, pid, int(inp["id"]), inp.get("title"), inp.get("steps"), inp.get("instances"))
            return f"Guide #{out['id']} updated: {out['steps']} steps, {out['instances']} instances.", False
        if name == "guide_delete":
            delete(appmod, pid, int(inp["id"]))
            return "Guide deleted.", False
        if name == "guide_check":
            return check(appmod, pid, int(inp["id"])), False
        with appmod.db() as con:
            p = appmod.project_row(con, pid)
            if name == "guide_list":
                rows = [f"#{g['id']} {g['title']!r}: {g['steps']} steps, instances {','.join(map(str, g['instances']))}"
                        for g in listing(con, p)]
                return "\n".join(rows)[:MAX_RESULT] or "no guides", False
            if name == "guide_get":
                r = _row(con, p, int(inp["id"]))
                return json.dumps({"id": r["id"], "title": r["title"], **json.loads(r["steps"])}, ensure_ascii=False,
                                  separators=(",", ":"))[:8000], False
    except GuideError as ex:
        return str(ex), True
    return f"unknown tool {name!r}", True


# ------------------------------------------------------------------ routes
def register(app, m):
    from fastapi import HTTPException
    from pydantic import BaseModel

    class GuideIn(BaseModel):
        title: str
        steps: list | dict
        instances: list[int] | None = None
        from_message: int | None = None

    class GuidePatch(BaseModel):
        title: str | None = None
        steps: list | dict | None = None
        instances: list[int] | None = None
        from_message: int | None = None

    def guard(fn, *a):
        try:
            return fn(*a)
        except GuideError as ex:
            raise HTTPException(ex.status, str(ex))

    def agent():
        p = auth.current()
        if not (p and p.get("service")):
            raise HTTPException(403, "only the Designer makes guides")

    with m.db() as con:
        migrate(con)

    @app.get("/api/projects/{ref}/guides")
    def list_guides(ref: str):
        with m.db() as con:
            return listing(con, m.project_row(con, ref))

    @app.post("/api/projects/{ref}/guides", status_code=201)
    def add_guide(ref: str, body: GuideIn):
        agent()
        return guard(create, m, ref, body.title, body.steps, body.instances, body.from_message)

    @app.get("/api/projects/{ref}/guides/{gid}")
    def get_guide(ref: str, gid: int, raw: bool = False):
        with m.db() as con:
            p = m.project_row(con, ref)
            r = guard(_row, con, p, gid)
            if raw:
                return {"id": r["id"], "title": r["title"], **json.loads(r["steps"])}
            return guard(resolve, m, con, p, r)

    @app.patch("/api/projects/{ref}/guides/{gid}")
    def patch_guide(ref: str, gid: int, body: GuidePatch):
        agent()
        return guard(update, m, ref, gid, body.title, body.steps, body.instances, body.from_message)

    @app.delete("/api/projects/{ref}/guides/{gid}", status_code=204)
    def delete_guide(ref: str, gid: int):
        guard(delete, m, ref, gid)

    @app.get("/api/projects/{ref}/guides/{gid}/check")
    def check_guide(ref: str, gid: int):
        return {"text": guard(check, m, ref, gid)}
