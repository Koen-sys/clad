"""Vibration studies (contract 20): the `vib` part of a study's config, the new boundary condition kinds, joints and links as
springs, and the snapshot of a run. The solver input is vibdeck.py, the response vibpost.py.

vib: {fmin, fmax (null = automatic), modes, damping (ratio | null), base: {axis, value, unit: g|mm/s2|um} | null,
      speeds: [{name, min_rpm, max_rpm, orders}], outputs: [{id, name, body, faces}], relative: [{name, a, b (output ids)}],
      joints: {mate id: {trans, rot, drive, drive_rot (N/mm, N mm/rad; null = rigid / free), damping, basis}},
      links: [{id, name, a: {body, faces}, b: {body, faces}, axis, axial, lateral, tilt, damping, basis, spring}], goal}
Faces are stored like those of boundary conditions (fingerprints + version_id); clients send `face_ids`."""
import json
import math

import numpy as np

from .. import springs as springmod
from . import joints, known

KINDS = ("mass", "unbalance", "torque")                  # boundary conditions that only a vibration study has
LOADS = ("force", "unbalance", "torque")
# damping ratios (loss per material and per connection): estimates, one explicit `damping` overrides them all
DAMPING = {"PLA": 0.02, "PETG": 0.02, "ABS": 0.02, "ASA": 0.02, "PA": 0.02, "PA-CF": 0.02, "AL6061": 0.003, "S235": 0.003,
           "SS304": 0.003}
CONN_DAMPING = 0.03
FLOOR = 0.005
MAX_MODES, DEFAULT_MODES = 40, 20
AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}


def body_damping(mat):
    return DAMPING.get(mat.get("key"), 0.02 if mat.get("printed") else 0.003)


def default_vib():
    return {"fmin": None, "fmax": None, "modes": DEFAULT_MODES, "damping": None, "base": None, "speeds": [], "outputs": [],
            "relative": [], "joints": {}, "links": [], "goal": None}


def freq_range(vib):
    """(fmin, fmax) in Hz: given, else 0.3 x the lowest to 2 x the highest running frequency, else 5 to 500 Hz."""
    f = [o * rpm / 60.0 for s in vib.get("speeds") or [] for o in s["orders"] for rpm in (s["min_rpm"], s["max_rpm"])]
    lo, hi = (0.3 * min(f), 2.0 * max(f)) if f else (5.0, 500.0)
    lo = vib.get("fmin") if vib.get("fmin") is not None else lo
    hi = vib.get("fmax") if vib.get("fmax") is not None else hi
    return float(lo), float(max(hi, lo * 1.01))


def base_axis(axis):
    """Unit vector of the base shaking direction: "x", "-z" or [x, y, z]."""
    if isinstance(axis, str):
        v = np.array(AXES[axis.lstrip("+-")], float)
        return -v if axis.startswith("-") else v
    v = np.array(axis, float)
    return v / np.linalg.norm(v)


def face_sets(cfg):
    """Anchored face sets of the vib block, shaped like boundary conditions: id "out:<id>" / "link:<id>:a|b"."""
    vib = cfg.get("vib") or {}
    out = [{**o, "id": f"out:{o['id']}", "kind": "output", "ref": o} for o in vib.get("outputs") or []]
    for ln in vib.get("links") or []:
        for side in ("a", "b"):
            if ln.get(side):
                out.append({**ln[side], "id": f"link:{ln['id']}:{side}", "kind": "link", "ref": ln[side],
                            "name": f"link {ln['name']} side {side}"})
    return out


def remap(cfg, new, body_ver):
    """Keep the re-matched anchors of outputs and links ({face set id: faces}) in the stored config."""
    for fs in face_sets(cfg):
        if fs["id"] in new:
            fs["ref"]["faces"] = new[fs["id"]]
            fs["ref"]["version_id"] = body_ver.get(fs["body"], fs.get("version_id"))


# ---------------------------------------------------------------------- normalise
def _err(msg):
    from .store import SimError
    return SimError(msg)


def _opt(v, name, lo, hi):
    from .store import _num
    return None if v in (None, "") else _num(v, name, lo, hi)


def bc_fields(b, bc):
    """The kind specific fields of a boundary condition (b: client input, bc: the stored one, filled in here)."""
    from .store import _num, _vec
    kind = bc["kind"]
    if kind == "fixed" and b.get("stiffness") not in (None, "", 0):
        s = b["stiffness"]
        if isinstance(s, (list, tuple)):
            if len(s) != 3:
                raise _err("fixture stiffness must be a number or [x, y, z] in N/mm")
            bc["stiffness"] = [_num(x, "fixture stiffness (N/mm)", 1e-3, 1e10) for x in s]
        else:
            bc["stiffness"] = _num(s, "fixture stiffness (N/mm)", 1e-3, 1e10)
        bc["damping"] = _opt(b.get("damping"), "damping ratio", 0, 0.5)
        bc["basis"] = str(b.get("basis") or "")[:80]
    elif kind == "force" and b.get("phase") not in (None, "", 0):
        bc["phase"] = _num(b["phase"], "phase (degrees)", -360, 360)
    elif kind == "mass":
        bc["magnitude"] = _num(b.get("magnitude"), "mass (kg)", 1e-6, 1e5)
        cog = b.get("cog")
        if cog is not None:
            if not isinstance(cog, (list, tuple)) or len(cog) != 3:
                raise _err("centre of gravity must be [x, y, z] in mm")
            cog = [round(_num(x, "centre of gravity (mm)", -1e6, 1e6), 6) for x in cog]
        bc["cog"] = cog
    elif kind in ("unbalance", "torque"):
        bc["magnitude"] = _num(b.get("magnitude"), "unbalance (g mm)" if kind == "unbalance" else "torque (N mm)", 1e-9, 1e12)
        bc["axis"] = None if b.get("axis") is None else _vec(b["axis"], f"{kind} axis")
        if b.get("phase"):
            bc["phase"] = _num(b["phase"], "phase (degrees)", -360, 360)


def normalize(con, p, vib_in, old, bodies, faces):
    """Validate the vib block. vib_in replaces the keys it has; bodies: {body id: (part row, version row)};
    faces(body id, input dict, old item) -> (version_id, stored faces)."""
    from .store import _num, _vec
    if not isinstance(vib_in, dict):
        raise _err("vib must be an object")
    unknown = set(vib_in) - set(default_vib()) - {"range"}
    if unknown:
        raise _err(f"unknown vibration setting: {', '.join(sorted(unknown))}")
    v = {**default_vib(), **(old or {}), **vib_in}
    v.pop("range", None)
    out = {"fmin": _opt(v["fmin"], "fmin (Hz)", 0.01, 1e5), "fmax": _opt(v["fmax"], "fmax (Hz)", 0.02, 1e5),
           "modes": int(_num(v["modes"], "number of modes", 1, MAX_MODES)), "damping": _opt(v["damping"], "damping ratio", 1e-4, 0.5)}
    if out["fmin"] is not None and out["fmax"] is not None and out["fmax"] <= out["fmin"]:
        raise _err("the upper frequency limit must be above the lower one")
    base = v["base"]
    if base:
        axis = base.get("axis", "z")
        if isinstance(axis, str):
            axis = axis.lower()
            if axis.lstrip("+-") not in AXES:
                raise _err("base axis must be x, y, z or a vector")
        else:
            axis = _vec(axis, "base axis")
        unit = base.get("unit", "g")
        if unit not in ("g", "mm/s2", "um"):
            raise _err("base shaking unit must be g, mm/s2 or um")
        base = {"axis": axis, "value": _num(base.get("value"), "base shaking value", 1e-9, 1e7), "unit": unit}
    out["base"] = base or None
    speeds = []
    for i, s in enumerate(list(v["speeds"] or [])[:8]):
        lo = _num(s.get("min_rpm", s.get("rpm")), "running speed (rpm)", 1, 1e6)
        hi = _num(s.get("max_rpm") or lo, "running speed (rpm)", 1, 1e6)
        orders = [_num(o, "order", 0.1, 100) for o in (s.get("orders") or [1])][:6]
        if hi < lo:
            raise _err("running speed: max_rpm is below min_rpm")
        speeds.append({"name": str(s.get("name") or f"speed {i + 1}")[:40], "min_rpm": lo, "max_rpm": hi, "orders": orders})
    out["speeds"] = speeds

    def face_item(src, before, what):
        body = src.get("body") or (before or {}).get("body")
        if body not in bodies:
            raise _err(f"{what}: body {body!r} is not part of the study")
        vid, fs = faces(body, src, before)
        return {"body": body, "version_id": vid, "faces": fs}

    before = {o["id"]: o for o in (old or {}).get("outputs") or []}
    outputs, used = [], set()
    for i, o in enumerate(list(v["outputs"] or [])[:12]):
        oid = str(o.get("id") or f"o{i + 1}")[:20]
        while oid in used:
            oid += "x"
        used.add(oid)
        name = str(o.get("name") or oid)[:40]
        outputs.append({"id": oid, "name": name, **face_item(o, before.get(oid), f"output {name}")})
    out["outputs"] = outputs
    ids = {o["name"]: o["id"] for o in outputs}
    ids.update({o["id"]: o["id"] for o in outputs})
    rel = []
    for r in list(v["relative"] or [])[:6]:
        a, b = ids.get(str(r.get("a"))), ids.get(str(r.get("b")))
        if a is None or b is None or a == b:
            if "relative" not in vib_in:            # its output was removed: drop the pair with it
                continue
            raise _err("a relative pair needs two different outputs (a, b)")
        rel.append({"name": str(r.get("name") or f"{a}-{b}")[:40], "a": a, "b": b})
    out["relative"] = rel
    if not isinstance(v["joints"] or {}, dict):
        raise _err("vib joints must be an object {mate id: {trans, rot, drive, drive_rot}}")
    known = {str(r["id"]) for r in con.execute("SELECT id FROM mates WHERE project_id=?", (p["id"],))}
    js = {}
    for k, j in (v["joints"] or {}).items():
        if str(k) not in known or j is None:
            continue
        e = {key: _opt(j.get(key), f"mate {k} {key}", 1e-6, 1e12) for key in ("trans", "rot", "drive", "drive_rot")}
        if all(x is None for x in e.values()):
            raise _err(f"mate {k}: give at least one stiffness (trans, rot, drive or drive_rot)")
        e["damping"] = _opt(j.get("damping"), "damping ratio", 0, 0.5)
        e["basis"] = str(j.get("basis") or "")[:80]
        js[str(k)] = e
    out["joints"] = js
    before = {ln["id"]: ln for ln in (old or {}).get("links") or []}
    links, used = [], set()
    for i, ln in enumerate(list(v["links"] or [])[:20]):
        lid = str(ln.get("id") or f"l{i + 1}")[:20]
        while lid in used:
            lid += "x"
        used.add(lid)
        name = str(ln.get("name") or lid)[:40]
        item = {"id": lid, "name": name}
        spring = ln.get("spring")
        if spring is not None:
            spring = int(_num(spring, "spring instance", 1, 1e12))
            if not con.execute("SELECT 1 FROM instances WHERE id=? AND project_id=?", (spring, p["id"])).fetchone():
                raise _err(f"link {name}: instance {spring} does not exist in this project's assembly")
        item["spring"] = spring
        for side in ("a", "b"):
            src = ln.get(side)
            if src:
                item[side] = face_item(src, (before.get(lid) or {}).get(side), f"link {name}")
            elif spring is None:
                raise _err(f"link {name}: give both sides (a and b: body and faces) or a spring instance")
            else:
                item[side] = None
        item["axis"] = None if ln.get("axis") is None else _vec(ln["axis"], f"link {name} axis")
        item["axial"] = _opt(ln.get("axial"), f"link {name} axial stiffness (N/mm)", 1e-6, 1e12)
        item["lateral"] = _opt(ln.get("lateral"), f"link {name} lateral stiffness (N/mm)", 0, 1e12)
        item["tilt"] = _opt(ln.get("tilt"), f"link {name} tilt stiffness (N mm/rad)", 0, 1e15)
        item["damping"] = _opt(ln.get("damping"), "damping ratio", 0, 0.5)
        item["basis"] = str(ln.get("basis") or "")[:80]
        links.append(item)
    out["links"] = links
    goal = v["goal"]
    if goal is not None and (not isinstance(goal, dict) or len(json.dumps(goal)) > 4000):
        raise _err("goal must be a small object")
    out["goal"] = goal
    return out


# ---------------------------------------------------------------------- joints and links as springs
def mate_springs(mate, p0, k):
    """One mate as springs, on (dT, dTheta) measured at p0. k = vib joint entry. -> (rigid rows, [(row, stiffness, dof kind)])."""
    free = mate.get("free") or []
    pm = np.array(free[0]["point"], float) if free else np.array(p0, float)
    s = pm - np.asarray(p0, float)
    unit = joints._unit
    tf = np.array([unit(f["axis"]) for f in free if f["kind"] == "trans"]).reshape(-1, 3)
    rf = np.array([unit(f["axis"]) for f in free if f["kind"] == "rot"]).reshape(-1, 3)
    trans = lambda d: np.concatenate([d, np.cross(s, d)])                  # noqa: E731
    rot = lambda d: np.concatenate([np.zeros(3), d])                       # noqa: E731
    rigid, spr = [], []
    for dirs, key, make in ((joints.null_basis(tf, 3), "trans", trans), (joints.null_basis(rf, 3), "rot", rot)):
        for d in dirs:
            if k.get(key) is None:
                rigid.append(make(d))
            else:
                spr.append((make(d), k[key], key))
    for dirs, key, make in ((tf, "drive", trans), (rf, "drive_rot", rot)):
        if k.get(key) is not None:
            spr += [(make(d), k[key], key) for d in dirs]
    return rigid, spr


def resolve_links(m, con, p, cfg, bodies):
    """The links with their two bodies, face ids from a spring's seats where not given, rate and axis.
    -> [{.. link, "ab": (body id, body id) | None, "seat_faces": {side: [ids]}, "rate", "spring_axis", "problem"}]"""
    by_inst = {b["instance"]["id"]: b for b in bodies if b["instance"]}
    out = []
    for ln in (cfg.get("vib") or {}).get("links") or []:
        r = {**ln, "ab": None, "seat_faces": {}, "rate": None, "spring_axis": None, "problem": None}
        out.append(r)
        sides = {s: (ln[s] or {}).get("body") for s in ("a", "b")}
        if ln.get("spring") is not None:
            row = con.execute("SELECT * FROM instances WHERE id=? AND project_id=?", (ln["spring"], p["id"])).fetchone()
            d = springmod.data_of(row) if row else None
            if not d or d.get("mode") != "between":
                r["problem"] = f"link {ln['name']}: instance {ln['spring']} is not a spring between two seats (set them with clad spring)."
                continue
            from .. import assembly, mates
            v, _ = assembly.version_dir(con, row["part_id"])
            r["rate"] = (springmod.spec_of(v) or {}).get("rate")
            r["spring_axis"] = [float(x) for x in assembly.matrix(assembly.trow(row))[:3, 2]]
            for s in ("a", "b"):
                if ln[s]:
                    continue
                c = d[s]
                b = by_inst.get(c["inst"])
                if b is None or c.get("gone"):
                    r["problem"] = f"link {ln['name']}: the spring's seat instance {c['inst']} is not a body of this study."
                    break
                sides[s] = b["id"]
                if c.get("kind") != "face" or not c.get("sel"):
                    r["problem"] = f"link {ln['name']}: seat {s.upper()} of the spring is not a face: pick the faces of side {s}."
                    break
                from .. import anchors
                mesh = json.loads((b["vdir"] / "mesh.json").read_text())
                new, st = anchors.rematch(dict(c["sel"]), mesh)
                if st == "lost":
                    r["problem"] = f"link {ln['name']}: the face of seat {s.upper()} is gone: pick the faces again."
                    break
                r["seat_faces"][s] = [new["id"]]
        if r["problem"]:
            continue
        if ln.get("axial") is None and not r["rate"]:
            r["problem"] = f"link {ln['name']}: give it a stiffness (axial, N/mm)."
        if sides["a"] == sides["b"]:
            r["problem"] = f"link {ln['name']}: both sides are on the same body."
        r["ab"] = (sides["a"], sides["b"])
    return out


def linked_pairs(links):
    return {frozenset(x["ab"]) for x in links if x["ab"] and x["ab"][0] != x["ab"][1]}


def locked_warnings(mate_report):
    """One sentence per moving mate that counts as locked."""
    return [f"mate {m['id']} {m['type']} counts as locked, which is stiffer than a real axis: real vibration may be worse than shown. "
            "Give it a stiffness." for m in mate_report or []
            if m["type"] != "fastened" and m["effect"] == "bonded" and m["treatment"] in ("locked", "at_limit")]


def locked_line(mate_report, limit=320):
    """All of them in one line (compact text)."""
    ms = [f"{m['id']} {m['type']}" for m in mate_report or []
          if m["type"] != "fastened" and m["effect"] == "bonded" and m["treatment"] in ("locked", "at_limit")]
    if not ms:
        return None
    one = len(ms) == 1
    n = len(ms)
    while True:
        names = ", ".join(ms[:n]) + (f" and {len(ms) - n} more" if n < len(ms) else "")
        line = (f"warning: mate{'' if one else 's'} {names} count{'s' if one else ''} as locked, which is stiffer than a real axis: "
                f"real vibration may be worse than shown. Give {'it' if one else 'them'} a stiffness.")
        if len(line) <= limit or n == 1:
            return line
        n -= 1


# ---------------------------------------------------------------------- snapshot
def _axis(bc, mesh, matrix, problems):
    """World unit axis of an unbalance / torque: given, or the cylinder axis of one of its faces."""
    if bc.get("axis"):
        v = np.array(bc["axis"], float)
        return (v / np.linalg.norm(v)).tolist()
    for fid in bc["faces"]:
        ax = mesh["faces"][fid].get("axis")
        if ax:
            v = matrix[:3, :3] @ np.array(ax["dir"], float)
            return (v / np.linalg.norm(v)).tolist()
    problems.append(f"{bc['name']}: its faces have no cylinder axis: give the axis.")
    return [0, 0, 1]


def _centre(mesh, matrix, fids):
    """(area centroid, mean normal) of faces, world."""
    t = np.concatenate([joints.tri_world(mesh, matrix, f) for f in fids])
    av = 0.5 * np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    a = np.linalg.norm(av, axis=1)
    return (a[:, None] * t.mean(axis=1)).sum(axis=0) / a.sum(), joints._unit(av.sum(axis=0))


def snapshot(m, con, p, cfg, bodies, status, dg, bcs, problems):
    """The vib part of a run snapshot: -> (vib dict, joints list, groups, mech). Adds readiness problems; bcs gets the axes.
    status: anchor_status result, dg: diagnose result."""
    vib = cfg["vib"]
    idx = {b["id"]: i for i, b in enumerate(bodies)}
    meshes = [json.loads((b["vdir"] / "mesh.json").read_text()) for b in bodies]
    fixed = [b for b in bcs if b["kind"] == "fixed"]
    for b in bcs:
        if b["kind"] in ("unbalance", "torque"):
            b["axis"] = _axis(b, meshes[b["body"]], bodies[b["body"]]["matrix"], problems)
    if vib["base"] and not any(b["kind"] == "fixed" for b in cfg["bcs"]):
        problems.append("Add a fixture: base shaking moves the fixtures, so there must be one.")
    if not vib["base"] and not any(b["kind"] in LOADS for b in cfg["bcs"]):
        problems.append("Add a load (force, unbalance, torque) or base shaking.")
    if not vib["outputs"]:
        problems.append("Add a point to watch (an output on faces).")
    arms = [b for b in bcs if b["kind"] == "mass" and b.get("cog") is not None]
    for i, b in enumerate(arms):                                 # a mass with an offset centre holds its faces rigidly
        for c in arms[:i]:
            if b["body"] == c["body"] and set(b["faces"]) & set(c["faces"]):
                problems.append(f"{c['name']} and {b['name']} are on the same face with their own centre of gravity: give one mass with the "
                                "total weight and the common centre.")

    def faces_of(key, name):
        st, new = status.get(key, ("lost", None))
        if st == "empty":
            problems.append(f"{name}: pick its faces first.")
        elif st in ("weak", "lost"):
            problems.append(f"{name}: its geometry {'is gone' if st == 'lost' else 'changed too much'} since it was picked. "
                            "Pick the faces again.")
        else:
            fs = next(x for x in face_sets(cfg) if x["id"] == key)
            return [f["id"] for f in (new or fs["faces"])], new
        return None, None

    remapped, outputs = [], []
    for o in vib["outputs"]:
        ids, new = faces_of(f"out:{o['id']}", f"output {o['name']}")
        if new is not None:
            remapped.append((f"out:{o['id']}", new))
        if ids:
            outputs.append({"id": o["id"], "name": o["name"], "body": idx[o["body"]], "faces": ids})
    links = []
    for ln in resolve_links(m, con, p, cfg, bodies):
        if ln["problem"]:
            problems.append(ln["problem"])
            continue
        side = {}
        for s in ("a", "b"):
            if ln[s]:
                ids, new = faces_of(f"link:{ln['id']}:{s}", f"link {ln['name']} side {s}")
                if new is not None:
                    remapped.append((f"link:{ln['id']}:{s}", new))
            else:
                ids = ln["seat_faces"].get(s)
            side[s] = ids
        if not side["a"] or not side["b"]:
            continue
        ia, ib = idx[ln["ab"][0]], idx[ln["ab"][1]]
        ca, na = _centre(meshes[ia], bodies[ia]["matrix"], side["a"])
        cb, _ = _centre(meshes[ib], bodies[ib]["matrix"], side["b"])
        axis = ln["axis"] or ln["spring_axis"]
        if axis is None:
            axis = cb - ca if np.linalg.norm(cb - ca) > 0.05 else na
        axial = ln["axial"] if ln["axial"] is not None else ln["rate"]
        links.append({"id": ln["id"], "name": ln["name"], "a": ia, "b": ib, "fa": side["a"], "fb": side["b"],
                      "point": [float(x) for x in (ca + cb) / 2], "axis": [float(x) for x in joints._unit(axis)],
                      "axial": axial, "lateral": ln["lateral"] if ln["lateral"] is not None else axial,
                      "lateral_given": ln["lateral"] is not None, "tilt": ln["tilt"] or 0.0,
                      "damping": ln["damping"], "basis": ln["basis"] or ("spring rate" if ln["axial"] is None else "")})
    js = []
    for j in dg.get("joints") or []:
        js.append({"key": j["key"], "a": idx[j["a"]], "b": idx[j["b"]], "mates": j["mates"], "point": j["point"],
                   "rows": j["rows"], "contacts": j["contacts"], "springs": j.get("springs") or [], "pinned": 0})
    for x in dg.get("mates") or []:
        if x["treatment"] == "spring" and str(x["id"]) not in vib["joints"]:
            problems.append(f"mate {x['id']} {x['type']}: give the joint a stiffness (vib joints).")
    # free motion left over (kinematic): each connection resists its rigid rows and its springs
    ids = [b["id"] for b in bodies]
    conn = [{"a": ids[j["a"]], "b": ids[j["b"]], "point": j["point"], "mates": j["mates"],
             "rows": joints.rref(j["rows"] + [s["row"] for s in j["springs"]]).tolist()} for j in js]
    for ln in links:
        e = np.array(ln["axis"])
        q = joints.null_basis(e[None], 3)
        rows = [np.r_[e, 0, 0, 0]] + ([np.r_[d, 0, 0, 0] for d in q] if ln["lateral"] > 0 else []) \
            + ([np.r_[0, 0, 0, d] for d in np.eye(3)] if ln["tilt"] > 0 else [])
        conn.append({"a": ids[ln["a"]], "b": ids[ln["b"]], "point": ln["point"], "mates": [], "rows": [list(r) for r in rows]})
    pts = np.concatenate([np.asarray(x["positions"], float).reshape(-1, 3) @ b["matrix"][:3, :3].T + b["matrix"][:3, 3]
                          for x, b in zip(meshes, bodies)])
    size = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1000.0
    groups = [list(g) for g in dg.get("groups") or [ids]]
    mech = joints.analyze(ids, groups, conn, [ids[b["body"]] for b in fixed], None, size, {}, False)
    for j in js:
        j["rows"] = [[float(x) for x in r] for r in j["rows"]]
    groups = [[idx[b] for b in g] for g in groups]
    known.annotate(con, p["id"], cfg, bcs, js, links)                    # where each stiffness comes from: given by the user, or a guess
    out = {**{k: vib[k] for k in ("modes", "damping", "base", "speeds", "relative", "goal")}, "range": list(freq_range(vib)),
           "outputs": outputs, "links": links, "joints": vib["joints"]}
    return out, js, groups, {"nullity": mech["nullity"], "rigid": mech["rigid"], "mech": mech["mech"], "pinned": 0}, remapped


def face_items(snap):
    """The face sets of outputs and links in a snapshot, shaped like bcs (for the mesh checks of the runner)."""
    v = snap.get("vib") or {}
    out = [{"name": f"output {o['name']}", "kind": "output", "body": o["body"], "faces": o["faces"]} for o in v.get("outputs") or []]
    for ln in v.get("links") or []:
        out += [{"name": f"link {ln['name']}", "kind": "link", "body": ln[s], "faces": ln["f" + s]} for s in ("a", "b")]
    return out


def json_vib(cfg, status):
    """The vib block for study_json: face_ids / face_ids_now / status instead of fingerprints, plus the range in use."""
    vib = cfg["vib"]

    def item(x, key):
        st, new = status.get(key, ("lost", None))
        o = {k: v for k, v in x.items() if k != "faces"}
        o["face_ids"] = [f["id"] for f in x["faces"]]
        o["face_ids_now"] = [] if st == "lost" else [f["id"] for f in (new or x["faces"])]
        o["status"] = st
        return o
    out = dict(vib, range=[round(x, 3) for x in freq_range(vib)])
    out["outputs"] = [item(o, f"out:{o['id']}") for o in vib["outputs"]]
    out["links"] = [{**ln, **{s: item(ln[s], f"link:{ln['id']}:{s}") if ln[s] else None for s in ("a", "b")}} for ln in vib["links"]]
    return out
