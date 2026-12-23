"""Simulations for the Claude agents (the built-in designer and the resident Claude's CLI): one call sets a whole study up,
one call runs it and waits, one call reads the compact result.

Target strings (`on`), words separated by spaces, commas allowed inside a face list:
    inst:3 face:6          a face of assembly instance 3          part:bracket face:4,5   faces of a part without assembly
    face:6                 the only body of the study             comment:5 / message:7   what the user pointed at
    inst:3                 a whole part (gravity only)
Vibration studies take the extra settings in one object `vibration` (vibspec.py; goal and limits: improve.py).
Everything is resolved against the CURRENT version of the part, so the same text keeps working after a rebuild.
"""
import json
import re
import time

from fastapi import HTTPException

from .. import anchors
from . import estimate, known, materials, multibody, store, summary as summ, vibration, vibspec
from .store import SimError

WAIT_DEFAULT = 240


class AgentError(Exception):
    pass


def wait_limit():
    import os
    try:
        return max(5, int(os.environ.get("CLAD_SIM_WAIT", WAIT_DEFAULT)))
    except ValueError:
        return WAIT_DEFAULT


# ---------------------------------------------------------------------- finding things
def find_study(con, pid, ref):
    rows = con.execute("SELECT * FROM sim_studies WHERE project_id=? ORDER BY id", (pid,)).fetchall()
    ref = str(ref or "").strip()
    if not ref:
        if len(rows) == 1:
            return rows[0]
        raise AgentError("which study? " + (", ".join(f"{r['id']}={r['name']}" for r in rows) or "there are none: create one with sim_setup"))
    hit = [r for r in rows if str(r["id"]) == ref] or [r for r in rows if r["name"].lower() == ref.lower()]
    if len(hit) != 1:
        raise AgentError(f"no unique study {ref!r}. Studies: " + (", ".join(f"{r['id']}={r['name']}" for r in rows) or "none"))
    return hit[0]


def _material_key(spec):
    s = str(spec or "").strip()
    for k, mt in materials.MATERIALS.items():
        if s.lower() in (k.lower(), mt["name"].lower(), mt["name"].split()[0].lower()):
            return k
    raise AgentError(f"unknown material {spec!r}. Known: " + ", ".join(materials.MATERIALS))


class Ctx:
    """Resolves body / selection references of one project."""

    def __init__(self, m, con, p):
        self.m, self.con, self.p = m, con, p
        self.instances = con.execute("SELECT i.id, i.name, i.part_id, pt.slug AS pslug FROM instances i JOIN parts pt ON pt.id=i.part_id "
                                     "WHERE i.project_id=? ORDER BY i.idx, i.id", (p["id"],)).fetchall()
        self.parts = m.part_rows(con, p["id"])

    def body_for(self, token):
        """'inst:3' | 'part:slug' | slug | 'assembly' -> list of body dicts (without id/material)."""
        t = str(token).strip()
        if t.lower() == "assembly":
            if self.instances:
                return [{"part": i["pslug"], "instance": i["id"]} for i in self.instances]
            if len(self.parts) == 1:
                return [{"part": self.parts[0]["slug"], "instance": None}]
            raise AgentError("the project has several parts but no assembly instances: name the parts")
        mm = re.fullmatch(r"(?:inst(?:ance)?[:# ]*)?(\d+)", t, re.I)
        if mm:
            i = next((x for x in self.instances if x["id"] == int(mm.group(1))), None)
            if not i:
                raise AgentError(f"no instance {mm.group(1)}. Instances: " + ", ".join(f"{x['id']}={x['name']}" for x in self.instances))
            return [{"part": i["pslug"], "instance": i["id"]}]
        slug = t[5:] if t.lower().startswith("part:") else t
        part = next((x for x in self.parts if x["slug"] == slug or x["name"].lower() == slug.lower()), None)
        if not part:
            raise AgentError(f"unknown body {token!r}: use inst:<id>, part:<slug> or 'assembly'")
        inst = [x for x in self.instances if x["part_id"] == part["id"]]
        if len(inst) == 1:
            return [{"part": part["slug"], "instance": inst[0]["id"]}]
        if len(inst) > 1:
            raise AgentError(f"part {slug} has {len(inst)} instances ({', '.join('inst:%d' % x['id'] for x in inst)}): name one")
        return [{"part": part["slug"], "instance": None}]

    def latest_mesh(self, part_slug):
        part = self.m.part_row(self.con, self.p, part_slug)
        v = self.m.latest_version(self.con, part["id"])
        if not v:
            raise AgentError(f"part {part_slug} has no successful build yet")
        return v, store.load_mesh(self.m, v)

    def body_of(self, bodies, part_slug, instance):
        """The study body matching (instance or part) or None."""
        if instance is not None:
            return next((b for b in bodies if b["instance"] == instance), None)
        same = [b for b in bodies if b["part"] == part_slug]
        return same[0] if len(same) == 1 else None


def _sel_faces(ctx, bodies, sels, where, default_instance=None, default_part=None, rematch_from=None):
    """Selections of a comment/message -> [(body, [face ids] or None for the whole part)]."""
    out = {}
    for s in sels:
        kind = s.get("kind")
        iid = s.get("instance", default_instance)
        part = s.get("part", default_part)
        if iid is not None and part is None:
            row = next((x for x in ctx.instances if x["id"] == iid), None)
            part = row["pslug"] if row else default_part
        b = ctx.body_of(bodies, part, iid)
        if b is None:
            what = f"inst:{iid}" if iid is not None else f"part:{part}"
            raise AgentError(f"{where} points at {what}, which is not a body of this study (bodies: "
                             + ", ".join(x["label"] for x in bodies) + ")")
        if kind == "part":
            out.setdefault(b["id"], [b, None])[1] = None
        elif kind in ("face", "point"):
            fid = s.get("id")
            if rematch_from is not None:             # a message selection is made on an older version: re-match it
                v, mesh = ctx.latest_mesh(b["part"])
                if v["id"] != rematch_from:
                    ns, st = anchors.rematch(dict(s), mesh)
                    if st in ("weak", "lost"):
                        raise AgentError(f"{where}: its face no longer matches the geometry ({st})")
                    fid = ns["id"]
            slot = out.setdefault(b["id"], [b, []])
            if slot[1] is not None:
                slot[1].append(int(fid))
        elif kind in ("edge", "vertex"):
            raise AgentError(f"{where} selects an {kind}: loads and fixtures need faces. Select a face.")
    return list(out.values())


def resolve_on(ctx, text, bodies, what):
    """Target string -> [(body dict, [face ids] | None)]. bodies: the study's bodies [{id, part, instance, label}]."""
    toks = [t for t in re.split(r"[\s;]+", str(text or "").strip()) if t]
    if not toks:
        raise AgentError(f"{what}: say where it acts (e.g. 'inst:3 face:6' or 'comment:5')")
    out, cur = [], None
    i = 0
    while i < len(toks):
        t = toks[i]
        tl = t.lower()
        mm = re.fullmatch(r"(comment|message)[:#]?(\d*)", tl)
        if mm:
            num = mm.group(2)
            if not num and i + 1 < len(toks) and re.fullmatch(r"#?\d+", toks[i + 1]):
                num = toks[i + 1].lstrip("#")
                i += 1
            if not num:
                raise AgentError(f"{what}: {mm.group(1)} needs a number (comment:5)")
            out += _from_selection(ctx, bodies, mm.group(1), int(num))
        elif tl.startswith("face:") or tl.startswith("faces:"):
            ids = [int(x) for x in re.findall(r"\d+", t.split(":", 1)[1])]
            if cur is None:
                if len(bodies) == 1:
                    cur = bodies[0]
                else:
                    raise AgentError(f"{what}: which body is {t} on? put inst:<id> before it (bodies: "
                                     + ", ".join(b["label"] for b in bodies) + ")")
            out.append([cur, ids])
        else:
            body = _find_body(ctx, bodies, t)
            cur = body
            nxt = toks[i + 1].lower() if i + 1 < len(toks) else ""
            if not (nxt.startswith("face:") or nxt.startswith("faces:")):
                out.append([body, None])
        i += 1
    return out


def _find_body(ctx, bodies, token):
    for ref in ctx.body_for(token) if token.lower() != "all" else []:
        b = ctx.body_of(bodies, ref["part"], ref["instance"])
        if b:
            return b
        raise AgentError(f"{token} is not a body of this study (bodies: " + ", ".join(x["label"] for x in bodies) + ")")
    raise AgentError(f"unknown target word {token!r}")


def _from_selection(ctx, bodies, kind, num):
    m, con, p = ctx.m, ctx.con, ctx.p
    if kind == "comment":
        c = con.execute("SELECT * FROM comments WHERE id=? AND project_id=?", (num, p["id"])).fetchone()
        if not c:
            raise AgentError(f"no comment #{num} in this project")
        v = con.execute("SELECT * FROM versions WHERE id=?", (c["version_id"],)).fetchone()
        pr = con.execute("SELECT * FROM parts WHERE id=?", (v["part_id"],)).fetchone()
        lv = m.latest_version(con, pr["id"])
        cj = m.comment_json(con, c, version_id=lv["id"] if lv else None)
        if cj["match"] == "lost":
            raise AgentError(f"comment #{num}: its geometry no longer exists")
        if not cj["selections"]:
            raise AgentError(f"comment #{num} has no selection (it is a general comment)")
        return _sel_faces(ctx, bodies, cj["selections"], f"comment #{num}", c["instance_id"], pr["slug"])
    r = con.execute("SELECT * FROM messages WHERE id=? AND project_id=?", (num, p["id"])).fetchone()
    if not r:
        raise AgentError(f"no message #{num} in this project")
    sels = json.loads(r["selections"])
    if not sels:
        raise AgentError(f"message #{num} has no selection")
    pr = None
    if r["version_id"]:
        v = con.execute("SELECT * FROM versions WHERE id=?", (r["version_id"],)).fetchone()
        pr = con.execute("SELECT * FROM parts WHERE id=?", (v["part_id"],)).fetchone() if v else None
    pslug = pr["slug"] if pr else None
    return _sel_faces(ctx, bodies, sels, f"message #{num}", None, pslug, rematch_from=r["version_id"])


# ---------------------------------------------------------------------- direction parsing
AXES = {"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}


def parse_direction(text):
    t = str(text or "push").strip().lower()
    if t in ("", "push", "in", "into", "normal_in", "compress"):
        return {"mode": "normal_in"}
    if t in ("pull", "out", "normal_out", "tension"):
        return {"mode": "normal_out"}
    mm = re.fullmatch(r"([+-]?)([xyz])", t)
    if mm:
        v = [c * (-1 if mm.group(1) == "-" else 1) for c in AXES[mm.group(2)]]
        return {"mode": "vector", "vec": v}
    try:
        v = [float(x) for x in re.split(r"[,\s]+", t.strip("[]()"))]
        if len(v) == 3:
            return {"mode": "vector", "vec": v}
    except ValueError:
        pass
    raise AgentError(f"direction {text!r}: use push, pull, +x/-x/+y/-y/+z/-z or 'x,y,z'")


# ---------------------------------------------------------------------- sim_setup
def setup(m, pid, inp):
    """Create or update a whole study. -> (text, is_error). Never raises."""
    try:
        return _setup(m, pid, inp or {})
    except (AgentError, SimError) as ex:
        return str(ex), True
    except HTTPException as ex:
        return str(ex.detail), True


def _setup(m, pid, inp):
    with m.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        ctx = Ctx(m, con, p)
        rows = con.execute("SELECT * FROM sim_studies WHERE project_id=?", (pid,)).fetchall()
        ref = str(inp.get("study") or "").strip()
        name = str(inp.get("name") or "").strip()[:80]
        row = None
        if ref:
            row = find_study(con, pid, ref)
        elif name:
            row = next((r for r in rows if r["name"].lower() == name.lower()), None)
        old = store.load_config(row["config"]) if row else None
        vin = inp.get("vibration")
        vin = {} if vin is None else vin
        if not isinstance(vin, dict) or set(vin) - set(vibspec.KEYS):
            raise AgentError(f"vibration takes an object with: {', '.join(vibspec.KEYS)}")
        stype = inp.get("type") or (row["type"] if row else "vibration" if vin else "static")
        if stype not in store.TYPES:
            raise AgentError("type must be static, modal or vibration")
        if stype != "vibration":
            if vin:
                raise AgentError(f"this is a {stype} study: add type vibration, or leave `vibration` out")
        kinds = ("force", "pressure", "gravity", "unbalance", "torque")
        # bodies
        if inp.get("bodies"):
            refs = []
            for t in inp["bodies"]:
                refs += ctx.body_for(t)
            seen, bodies_in = set(), []
            for r in refs:
                key = (r["instance"], r["part"] if r["instance"] is None else None)
                if key not in seen:
                    seen.add(key)
                    bodies_in.append(dict(r))
        elif old:
            bodies_in = [dict(b) for b in old["bodies"]]
        else:
            if len(ctx.instances) > 1 or len(ctx.parts) > 1:
                raise AgentError("which bodies? pass bodies: ['assembly'] or ['inst:3', 'inst:4'] (instances: "
                                 + ", ".join(f"{i['id']}={i['name']}" for i in ctx.instances[:12]) + ")")
            bodies_in = ctx.body_for("assembly")
        old_by_key = {(b["instance"], b["part"] if b["instance"] is None else None): b for b in (old["bodies"] if old else [])}
        for i, b in enumerate(bodies_in):
            key = (b["instance"], b["part"] if b["instance"] is None else None)
            keep = old_by_key.get(key)
            b["id"] = keep["id"] if keep else f"b{i + 1}"
            b["version"] = keep["version"] if keep else "latest"
            b["material"] = keep["material"] if keep else {"key": "PLA", "knockdown": materials.KNOCKDOWN_DEFAULT}
        # materials
        for spec in inp.get("materials") or []:
            key = _material_key(spec.get("material"))
            mat = {"key": key, **({"knockdown": materials.KNOCKDOWN_DEFAULT} if materials.MATERIALS[key]["printed"] else {})}
            who = str(spec.get("body") or "all")
            targets = bodies_in if who.lower() == "all" else [ctx_body(ctx, bodies_in, who)]
            for b in targets:
                b["material"] = dict(mat)
        # labels for target resolution
        info = []
        for b in bodies_in:
            lab = f"inst:{b['instance']}" if b["instance"] is not None else f"part:{b['part']}"
            info.append({"id": b["id"], "part": b["part"], "instance": b["instance"], "label": lab})
        bcs = None
        if "fixtures" in inp or "loads" in inp or "mass" in vin:
            bcs = [dict(b) for b in (old["bcs"] if old else [])]
            if "fixtures" in inp:
                bcs = [b for b in bcs if b["kind"] != "fixed"]
            if "loads" in inp:
                bcs = [b for b in bcs if b["kind"] in ("fixed", "mass")]
        gravity = None
        n = 0
        for fx in inp.get("fixtures") or []:
            for body, faces in resolve_on(ctx, fx.get("on"), info, "fixture"):
                if faces is None:
                    raise AgentError(f"fixture on {body['label']}: a whole part cannot be a fixture here; pick its faces (face:N)")
                n += 1
                bc = {"id": f"fx{n}", "kind": "fixed", "name": f"Fixture {n}", "body": body["id"], "face_ids": faces}
                if fx.get("stiffness") not in (None, ""):
                    bc.update(stiffness=vibspec.stiffness(fx["stiffness"]), damping=fx.get("damping"), basis=fx.get("basis"))
                bcs.append(bc)
        nl = 0
        for ld in inp.get("loads") or []:
            kind = ld.get("kind")
            if kind not in kinds:
                raise AgentError(f"load kind must be {', '.join(kinds[:-1])} or {kinds[-1]}")
            if kind in vibration.KINDS and stype != "vibration":
                raise AgentError(f"{kind} only works in a vibration study: add type vibration")
            if kind == "pressure" and stype == "vibration":
                raise AgentError("a vibration study has no pressure loads: use kind force (value = amplitude in N)")
            val = ld.get("value")
            if kind == "gravity":
                dirv = parse_direction(ld.get("direction") or "-z")
                vec = dirv["vec"] if dirv["mode"] == "vector" else [0, 0, -1]
                on = str(ld.get("on") or "").strip()
                if not on or on.lower() in ("all", "assembly"):
                    gravity = {"on": True, "dir": vec}
                    continue
                for body, faces in resolve_on(ctx, on, info, "gravity"):
                    nl += 1
                    bcs.append({"id": f"ld{nl}", "kind": "gravity", "name": f"Gravity {body['label']}", "body": body["id"],
                                "dir": {"mode": "vector", "vec": vec}, "magnitude": float(val or 1.0)})
                continue
            unit = {"force": "N", "pressure": "MPa", "unbalance": "g mm", "torque": "N mm"}[kind]
            if val is None:
                raise AgentError(f"{kind} needs a value ({unit})")
            for body, faces in resolve_on(ctx, ld.get("on"), info, kind):
                if faces is None:
                    raise AgentError(f"{kind} on a whole part ({body['label']}): a {kind} acts on faces. Use face:N, or kind "
                                     f"gravity for the weight of the part")
                nl += 1
                bc = {"id": f"ld{nl}", "kind": kind, "name": f"{kind.capitalize()} {nl}", "body": body["id"], "face_ids": faces,
                      "magnitude": float(val)}
                if kind == "force":
                    bc["dir"] = parse_direction(ld.get("direction"))
                elif kind in ("unbalance", "torque") and ld.get("direction"):      # the axis; none = the face's cylinder axis
                    d = parse_direction(ld["direction"])
                    if d["mode"] != "vector":
                        raise AgentError(f"{kind}: its direction is the axis: write x, y, z or 'x,y,z'")
                    bc["axis"] = d["vec"]
                if ld.get("phase"):
                    bc["phase"] = ld["phase"]
                bcs.append(bc)
        if "mass" in vin:
            bcs = [b for b in bcs if b["kind"] != "mass"]
            for i, text in enumerate(vibspec.as_list(vin["mass"]), 1):
                body, faces, kg, cog = vibspec.mass(text, lambda on, what: _faces(ctx, info, on, what))
                bcs.append({"id": f"ms{i}", "kind": "mass", "name": f"Mass {i}", "body": body, "face_ids": faces, "magnitude": kg,
                            "cog": cog})
        cfg_in = {"bodies": bodies_in}
        if bcs is not None:
            cfg_in["bcs"] = bcs
        else:
            cfg_in["bcs"] = [_keep_bc(b) for b in (old["bcs"] if old else []) if b["body"] in {x["id"] for x in bodies_in}]
        if gravity is not None:
            cfg_in["gravity"] = gravity
        elif "loads" in inp and old:
            cfg_in["gravity"] = {"on": False, "dir": old["gravity"]["dir"]}
        mesh = dict((old or {}).get("mesh") or {"level": "medium", "size": None})
        if inp.get("mesh"):
            mesh["level"] = inp["mesh"]
        if inp.get("element_size") is not None:
            mesh["size"] = inp["element_size"] or None
        cfg_in["mesh"] = mesh
        modal = dict((old or {}).get("modal") or store.default_modal())
        for k_in, k in (("modes", "modes"), ("fmin", "fmin"), ("fmax", "fmax")):
            if inp.get(k_in) is not None and stype != "vibration":
                modal[k] = inp[k_in]
        cfg_in["modal"] = modal
        joint_mates = []
        if stype == "vibration":
            cfg_in["vib"], joint_mates = _vib_input(con, p, ctx, info, inp, vin, (old or {}).get("vib") or vibration.default_vib())
        if inp.get("contacts_off") is not None or inp.get("tie") is not None:
            cc = dict((old or {}).get("contacts") or store.default_contacts())
            if inp.get("tie") is not None:
                cc["fragment"] = not inp["tie"]
            cfg_in["contacts"] = cc
        if inp.get("allow_interference") is not None:
            cc = dict(cfg_in.get("contacts") or (old or {}).get("contacts") or store.default_contacts())
            cc["allow_interference"] = bool(inp["allow_interference"])
            cfg_in["contacts"] = cc
        mt = dict((old or {}).get("mates") or {})
        if inp.get("mates") is not None:
            items = inp["mates"].items() if isinstance(inp["mates"], dict) else [str(x).split("=", 1) for x in inp["mates"]]
            for k, v in items:
                k, v = str(k).strip().lstrip("#"), str(v).strip().lower().replace("-", "_").replace(" ", "_")
                if v in ("at_limit", "atlimit", "limit"):
                    v = "at_limit"
                if v not in ("free", "locked", "at_limit", "spring"):
                    raise AgentError(f"mate {k}: say free, locked, at_limit or spring")
                mt[k] = v
        if inp.get("mates") is None:
            for k in joint_mates:                   # a joint given a stiffness now is a spring, whatever it was before
                mt.pop(k, None)
        cfg_in["mates"] = mt
        cfg = store.normalize(m, con, p, cfg_in, old=old)
        if stype == "vibration":                    # the goal, and what it is measured on, pass the improvement loop's gate
            from . import improve
            try:
                gave = known.confirm(con, p["id"], old, cfg, vin.get("user_ok"))
            except ValueError as ex:
                raise AgentError(str(ex)) from None
            if any(k in vin for k in vibspec.GOAL_KEYS if not (k == "user_ok" and gave)):
                if not improve.ENABLED:
                    raise AgentError(improve.OFF)
                goal = improve.parse_goal(con, p, cfg["vib"]["goal"], vin)
                cfg["vib"]["goal"] = goal and improve.check_goal(con, p, cfg, goal)
            try:                                    # words that only give a value are no wish for a fresh count
                improve.authorize(m, con, p, old, cfg, "" if gave else vin.get("user_ok"))
            except SimError:
                if not gave:
                    raise
                improve.authorize(m, con, p, old, cfg, vin.get("user_ok"))
        now = time.time()
        if row:
            con.execute("UPDATE sim_studies SET name=?, type=?, config=?, updated=? WHERE id=?",
                        (name or row["name"], stype, json.dumps(cfg), now, row["id"]))
            sid = row["id"]
        else:
            nm = name or f"{cfg['bodies'][0]['part']} study"
            cur = con.execute("INSERT INTO sim_studies(project_id, name, type, config, created, updated) VALUES(?,?,?,?,?,?)",
                              (pid, nm, stype, json.dumps(cfg), now, now))
            sid = cur.lastrowid
        row = con.execute("SELECT * FROM sim_studies WHERE id=?", (sid,)).fetchone()
        return describe_setup(m, con, p, row, created=old is None), False


def _keep_bc(b):
    """An unchanged stored boundary condition: no face_ids, so normalize keeps its anchors (and the version they were made on)."""
    return {k: v for k, v in b.items() if k != "faces"}


def _faces(ctx, info, on, what):
    """A target that must be faces of one body -> (body id, [face ids])."""
    hits = resolve_on(ctx, on, info, what)
    if len({b["id"] for b, _ in hits}) != 1 or any(f is None for _, f in hits):
        raise AgentError(f"{what}: pick faces on one body, e.g. 'inst:3 face:6' (got {on!r})")
    return hits[0][0]["id"], sorted({x for _, f in hits for x in f})


def _vib_input(con, p, ctx, info, inp, vin, old):
    """The keys of the study's vib block that this call changes -> (vib dict, mate ids that were given a stiffness)."""
    target = lambda on, what: _faces(ctx, info, on, what)                                          # noqa: E731
    out, touched = {}, []
    if "watch" in vin:
        out["outputs"] = vibspec.watch(vin["watch"], target, old["outputs"])
    if "relative" in vin:
        have = out.get("outputs", old["outputs"])
        out["relative"] = vibspec.relative(vin["relative"], have)
    if "speeds" in vin:
        out["speeds"] = [vibspec.speed(x) if isinstance(x, str) else x for x in vibspec.as_list(vin["speeds"])]
    if "base" in vin:
        out["base"] = vibspec.base(vin["base"])
    if "joints" in vin:
        mates = {str(r["id"]): r["type"] for r in con.execute("SELECT id, type FROM mates WHERE project_id=?", (p["id"],))}
        out["joints"], touched = vibspec.joints(vin["joints"], mates, old["joints"])
    if "links" in vin:
        out["links"] = vibspec.links(vin["links"], target)
    if "damping" in vin:
        d = vin["damping"]
        out["damping"] = None if d in (None, "", "auto") else vibspec.number(d, "damping", "damping 0.02")
    if "range" in vin:
        out["fmin"], out["fmax"] = vibspec.freq_range(vin["range"])
    for k in ("fmin", "fmax", "modes"):
        if inp.get(k) is not None:
            out[k] = inp[k]
    if vin.get("modes") is not None:
        out["modes"] = vin["modes"]
    return out, touched


def ctx_body(ctx, bodies_in, who):
    refs = ctx.body_for(who)
    for r in refs:
        for b in bodies_in:
            if (r["instance"] is not None and b["instance"] == r["instance"]) or (r["instance"] is None and b["part"] == r["part"]):
                return b
    raise AgentError(f"{who} is not one of the study's bodies")


def describe_setup(m, con, p, row, created=False):
    """The compact answer of sim_setup: resolved faces, problems, size estimate."""
    s = store.study_json(m, con, p, row)
    cfg = store.load_config(row["config"])
    labels = {b["id"]: b["label"] + " " + b["name"] for b in s["body_info"]}
    lab_short = {b["id"]: b["label"] for b in s["body_info"]}
    out = {"study": row["id"], "name": row["name"], "type": row["type"], "created": created,
           "bodies": [f"{labels[b['id']]} ({(b['material'].get('key') or '?')})" for b in cfg["bodies"]]}
    if row["type"] == "modal":
        out["modal"] = f"{cfg['modal']['modes']} modes" + (f", {cfg['modal']['fmin'] or 0}-{cfg['modal']['fmax'] or 'max'} Hz" if cfg["modal"]["fmin"] or cfg["modal"]["fmax"] else "")
        out["note"] = "loads are ignored in a modal study" if any(b["kind"] != "fixed" for b in cfg["bcs"]) else None
        out["free_free"] = not any(b["kind"] == "fixed" for b in cfg["bcs"])
    bcs = []
    for bc in s["bcs"]:
        if bc["kind"] == "gravity":
            bcs.append(f"gravity on {lab_short.get(bc['body'], '?')}")
            continue
        mesh = None
        part = next((b["part"] for b in s["body_info"] if b["id"] == bc["body"]), None)
        faces = []
        if part:
            v, mesh = Ctx(m, con, p).latest_mesh(part)
            for fid in bc["face_ids_now"]:
                f = mesh["faces"][fid]
                faces.append(f"face:{fid} {f['type'].lower()} {f['area']:.0f}mm2")
        val = "" if bc["kind"] == "fixed" else (f" {bc['magnitude']:g}{BC_UNITS[bc['kind']]}"
                                               + (f" {bc['dir'].get('mode') if bc['dir']['mode'] != 'vector' else bc['dir']['vec']}" if bc.get("dir") else ""))
        if bc.get("stiffness"):
            val = f" stiffness {bc['stiffness']} N/mm"
        if bc.get("phase"):
            val += f" phase {bc['phase']:g}"
        if bc["kind"] in ("unbalance", "torque"):
            val += f" axis {bc['axis'] or 'of the face'}"
        if bc.get("cog"):
            val += f" cog {bc['cog']}"
        bcs.append(f"{bc['kind']}{val} on {lab_short.get(bc['body'], '?')} " + ", ".join(faces) + (f" [{bc['status']}]" if bc.get("status") not in (None, "exact") else ""))
    out["bcs"] = bcs
    if cfg["gravity"]["on"] and row["type"] != "vibration":
        out["bcs"].append(f"gravity {cfg['gravity']['dir']} on all bodies")
    est = s.get("estimate") or {}
    out["size"] = f"~{est.get('elements', '?')} elements, {est.get('dof', '?')} DOF, ~{est.get('mem_mb', '?')} MB ({cfg['mesh']['level']} mesh)"
    ct = s.get("contacts") or []
    if len(s["body_info"]) > 1:
        out["contacts"] = f"{sum(1 for c in ct if c.get('enabled', True))}/{len(ct)} bonded face pairs"
    jl = [f"mate {x['id']} {x['type']} {lab_short.get(x['a'], x['a'])}-{lab_short.get(x['b'], x['b'])}: "
          + ("spring joint (stiffness given in the study)" if x["effect"] == "joint" and x["treatment"] == "spring" else
             "joint, free to " + x["free"] if x["effect"] == "joint" else f"bonded ({x['treatment']})" if x["type"] != "fastened" else "bonded")
          + (f" [{x['note']}]" if x.get("note") else "") for x in (s.get("mates") or [])]
    if jl:
        out["joints"] = jl
    if any(b.get("geom_key") for b in s["body_info"]):
        out["spring_note"] = store.SPRING_NOTE
    if row["type"] == "vibration":
        out["vibration"] = _describe_vib(m, con, p, s)
        out["warnings"] = s.get("warnings")
    glued = row["type"] == "vibration" and any(c.get("enabled", True) and not (c.get("mate") or {}).get("joint") for c in ct)
    out["notes"] = (s.get("notes") or []) + ([summ.GLUED] if glued else [])
    problems = list(s.get("checks") or [])
    for bc in s["bcs"]:
        if bc.get("blocked"):
            problems.append(f"{bc['name']}: pick faces again ({bc.get('status')})" if bc["kind"] != "gravity" else "")
    try:
        store.make_snapshot(m, con, p, row, cfg)
    except SimError as ex:
        problems += [x for x in ex.problems if x not in problems]
    out["problems"] = [x for x in problems if x]
    out["ready"] = not out["problems"]
    return _fit({k: v for k, v in out.items() if v not in (None, [], "")})


BC_UNITS = {"force": "N", "pressure": "MPa", "unbalance": " g mm", "torque": " N mm", "mass": " kg"}


def _describe_vib(m, con, p, s):
    vib = s["vib"]
    part = {b["id"]: (b["label"], b["part"]) for b in s.get("body_info") or []}
    meshes = {}

    def faces(x):
        label, slug = part.get(x["body"], (x["body"], None))
        if slug and slug not in meshes:
            meshes[slug] = Ctx(m, con, p).latest_mesh(slug)[1]
        out = []
        for fid in x["face_ids_now"]:
            f = meshes[slug]["faces"][fid]
            out.append(f"face:{fid} {f['type'].lower()} {f['area']:.0f}mm2")
        return f"{label} " + ", ".join(out) + (f" [{x['status']}]" if x["status"] != "exact" else "")
    given = lambda d, keys: " ".join(f"{k}={d[k]:g}" for k in keys if d.get(k) is not None)        # noqa: E731
    names = {o["id"]: o["name"] for o in vib["outputs"]}
    goal = vib["goal"]
    out = {"range": f"{vib['range'][0]:g}-{vib['range'][1]:g} Hz", "modes": vib["modes"],
           "damping": vib["damping"] if vib["damping"] is not None else "auto (estimates)",
           "speeds": [f"{x['name']} {x['min_rpm']:g}" + (f"-{x['max_rpm']:g}" if x["max_rpm"] != x["min_rpm"] else "") + " rpm"
                      + (f" orders {','.join(f'{o:g}' for o in x['orders'])}" if x["orders"] != [1] else "") for x in vib["speeds"]],
           "watch": [f"{o['name']} = {faces(o)}" for o in vib["outputs"]],
           "relative": [f"{r['name']} = {names[r['a']]} - {names[r['b']]}" for r in vib["relative"]],
           "base": vib["base"] and f"{vib['base']['value']:g}{vib['base']['unit']} along {vib['base']['axis']}",
           "joints": [f"mate {k} {given(j, ('trans', 'rot', 'drive', 'drive_rot', 'damping'))} ({j['basis'] or 'no basis'})"
                      for k, j in vib["joints"].items()],
           "links": [f"{x['name']}: " + (" to ".join(faces(x[side]) for side in ("a", "b") if x[side]) or "")
                     + (f" spring {x['spring']}" if x["spring"] is not None else "") + " "
                     + given(x, ("axial", "lateral", "tilt", "damping")) for x in vib["links"]]}
    rows = known.overview(con, p["id"], store.load_config(con.execute("SELECT config FROM sim_studies WHERE id=?", (s["id"],)).fetchone()["config"]))
    out["stiffness_sources"] = [f"{r['value']} of {', '.join(r['names'])}: {r['source']}" for r in rows]
    if goal:
        from . import improve
        lim = " ".join(f"{k}={v:g}" for k, v in goal["limits"].items() if isinstance(v, (int, float)))
        out["goal"] = (f"{improve.goal_line(goal)}; may change {', '.join(goal.get('parts') or []) or 'nothing'}; "
                       f"limits {lim or 'none'}; static_study {goal['static_study'] or 'none'}; "
                       f"max_rounds {goal['max_rounds']} (design rounds after the baseline), min_gain_pct {goal['min_gain_pct']:g}")
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def _fit(out, limit=2500):
    """The answer as JSON of at most `limit` characters: the longest lists are shortened (never the problems first)."""
    dump = lambda: json.dumps(out, separators=(",", ":"))                                          # noqa: E731
    dicts = [out, out.get("vibration") or {}]
    cut = {}
    while len(dump()) > limit:
        lists = [(len(json.dumps(v)) * (0.25 if k == "problems" else 1), k, i) for i, d in enumerate(dicts)
                 for k, v in d.items() if isinstance(v, list) and len(v) > 1]
        if lists:
            _, key, i = max(lists)
            dicts[i][key].pop()
            cut[key] = out.setdefault("left_out", {}).get(key, 0) + 1
            out["left_out"] = dict(cut)
            continue
        long = [(len(x), k, i, n) for i, d in enumerate(dicts) for k, v in d.items() if isinstance(v, list)
                for n, x in enumerate(v) if len(str(x)) > 120]
        if not long:
            return json.dumps({k: out[k] for k in ("study", "name", "type", "ready") if k in out}
                              | {"note": "too long to list: read the study in the sim window or with `clad sim show`"})
        _, key, i, n = max(long)
        dicts[i][key][n] = str(dicts[i][key][n])[:117] + "..."
    return dump()


# ---------------------------------------------------------------------- results
def results_text(m, pid, ref, run=None, detail=False):
    """The compact summary of the latest finished run (or run N). -> (text, is_error)"""
    try:
        with m.db() as con:
            row = find_study(con, pid, ref)
            q = "SELECT * FROM sim_runs WHERE study_id=? AND n=?" if run else \
                "SELECT * FROM sim_runs WHERE study_id=? ORDER BY n DESC LIMIT 1"
            r = con.execute(q, (row["id"], run) if run else (row["id"],)).fetchone()
            if not r:
                return f"study {row['id']} '{row['name']}' has no runs yet: call sim_run", True
            if r["status"] not in store.FINAL:
                return f"run {r['n']} of study {row['id']} is {r['status']}: call sim_results again in a moment", False
            if r["status"] != "done" and not run:
                done = con.execute("SELECT * FROM sim_runs WHERE study_id=? AND status='done' ORDER BY n DESC LIMIT 1", (row["id"],)).fetchone()
                head = f"run {r['n']} {r['status']}: {r['error']}\n"
                if done:
                    return head + "last good run:\n" + _compact(row, done, detail), True
                return head.strip(), True
            return _compact(row, r, detail), r["status"] != "done"
    except AgentError as ex:
        return str(ex), True


def _compact(row, r, detail):
    brief = store.run_brief(r)
    return summ.compact(row["name"], row["id"], brief, json.loads(r["summary"]) if r["summary"] else None, json.loads(r["snapshot"]),
                        detail=detail)


def user_has_live_run(con, pid):
    """True when the owner of project pid already has a queued or running simulation (any project)."""
    owner = con.execute("SELECT owner_id FROM projects WHERE id=?", (pid,)).fetchone()["owner_id"]
    q = ("SELECT r.n, s.id AS sid, s.name FROM sim_runs r JOIN sim_studies s ON s.id=r.study_id JOIN projects p ON p.id=s.project_id "
         "WHERE r.status NOT IN ('done','failed','cancelled') AND " + ("p.owner_id=?" if owner is not None else "p.owner_id IS NULL"))
    return con.execute(q, (owner,) if owner is not None else ()).fetchone()


def run_and_wait(m, pid, ref, wait_s=None, cancelled=lambda: False, on_wait=None):
    """Start a run and wait for it (queue included) up to wait_s seconds. -> (text, is_error)"""
    from . import routes
    try:
        with m.db() as con:
            row = find_study(con, pid, ref)
            live = user_has_live_run(con, pid)
            if live:
                return (f"You already have a simulation queued or running (study {live['sid']} '{live['name']}', run {live['n']}); "
                        f"only one at a time per user. Call sim_results for that study, then run again."), True
            sid = row["id"]
        try:
            r = routes.start_run(m, sid)
        except HTTPException as ex:
            return str(ex.detail), True
        n = r["n"]
        limit = min(wait_s or wait_limit(), 900)
        end = time.time() + limit
        last = None
        while time.time() < end:
            if cancelled():
                return "cancelled", True
            with m.db() as con:
                cur = con.execute("SELECT status FROM sim_runs WHERE study_id=? AND n=?", (sid, n)).fetchone()
            if cur and cur["status"] in store.FINAL:
                break
            if on_wait and cur and cur["status"] != last:
                on_wait(cur["status"])
            last = cur["status"] if cur else last
            time.sleep(1.0)
        else:
            return f"study {sid} run {n} is still running ({last}); call sim_results in a while", False
        return results_text(m, pid, str(sid), run=n)
    except AgentError as ex:
        return str(ex), True
