"""Studies and runs: tables, validation of a study's config, anchoring of boundary conditions, run snapshots.

A study's `config` JSON (all geometry anchored like comments, see server/anchors.py):
  bodies:   [{id, part (slug), version ("latest" or a version id), instance (assembly instance id or null), material {...}}]
  bcs:      [{id, name, kind: fixed|force|pressure|gravity, body (body id), version_id, faces: [selection...], magnitude,
              dir {mode, vec}}]   (gravity = a body load of one whole part: no faces, dir = vector, default -Z)
  gravity:  {on, dir [x,y,z]}   (all bodies)
  mesh:     {level: coarse|medium|fine, size: mm or null}
  contacts: {tol: mm, fragment: bool (one conforming mesh; false = separate meshes tied), off: [contact ids],
             allow_interference: bool}
  modal:    {modes: 1..20, fmin: Hz|null, fmax: Hz|null}   (type "modal" only; loads are ignored then)
  mates:    {<mate id>: "free"|"locked"|"at_limit"|"spring"}   treatment of the moving mates between study bodies (missing = free): free keeps
            the mate's free directions free (a joint), locked / at_limit bond the contacts like a fastened mate (see server/sim/joints.py).
            Vibration studies: missing = locked (spring when vib.joints names the mate), spring = stiffness from vib.joints.
  vib:      vibration studies only, see server/sim/vibration.py
Older studies (one body, no contacts/modal keys) load unchanged: the missing keys get these defaults.
"""
import json
import math
import shutil
import time
from pathlib import Path

from fastapi import HTTPException

from .. import anchors
from . import estimate, joints, known, materials, multibody, vibration

SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_studies(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'static', config TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sim_runs(
  id INTEGER PRIMARY KEY, study_id INTEGER NOT NULL REFERENCES sim_studies(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL, n INTEGER NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL, log TEXT NOT NULL DEFAULT '',
  timings TEXT, summary TEXT, error TEXT, created REAL NOT NULL, started REAL, finished REAL, UNIQUE(study_id, n));
CREATE INDEX IF NOT EXISTS ix_sim_studies_project ON sim_studies(project_id);
"""
TYPES = ("static", "modal", "vibration")
LEVELS = ("coarse", "medium", "fine")
KINDS = ("fixed", "force", "pressure", "gravity", *vibration.KINDS)
FINAL = ("done", "failed", "cancelled")
MAX_BCS = 40
MAX_BODIES = 60
MAX_RUNS_KEPT = 20
MAX_MODES = 20


class SimError(Exception):
    def __init__(self, msg, problems=None):
        super().__init__(msg)
        self.problems = problems or []


def migrate(con):
    con.executescript(SCHEMA)


def default_contacts():
    return {"tol": multibody.CONTACT_TOL, "fragment": True, "off": [], "allow_interference": False}


def default_modal():
    return {"modes": 6, "fmin": None, "fmax": None}


def default_config(part_slug):
    return {"bodies": [{"id": "b1", "part": part_slug, "version": "latest", "instance": None,
                        "material": {"key": "PLA", "knockdown": materials.KNOCKDOWN_DEFAULT}}],
            "bcs": [], "gravity": {"on": False, "dir": [0, 0, -1]}, "mesh": {"level": "medium", "size": None},
            "contacts": default_contacts(), "modal": default_modal(), "mates": {}, "vib": vibration.default_vib()}


def load_config(raw):
    """Stored config -> config with every key present (older studies lack contacts/modal and bc.body)."""
    cfg = json.loads(raw) if isinstance(raw, str) else raw
    cfg.setdefault("contacts", default_contacts())
    for k, v in default_contacts().items():
        cfg["contacts"].setdefault(k, v)
    cfg.setdefault("modal", default_modal())
    cfg.setdefault("mates", {})
    cfg["vib"] = {**vibration.default_vib(), **(cfg.get("vib") or {})}
    first = cfg["bodies"][0]["id"] if cfg.get("bodies") else None
    for b in cfg["bodies"]:
        b.setdefault("instance", None)
    for bc in cfg.get("bcs", []):
        bc.setdefault("body", first)
    return cfg


def sims_dir(m, pid, sid=None):
    d = m.DATA / "projects" / str(pid) / "sims"
    return d / str(sid) if sid is not None else d


def run_dir(m, pid, sid, n):
    return sims_dir(m, pid, sid) / "runs" / str(n)


def cache_dir(m, pid, sid):
    return sims_dir(m, pid, sid) / "meshcache"


def remove_study_files(m, pid, sid):
    d = sims_dir(m, pid, sid)
    if d.is_dir():
        shutil.rmtree(d, ignore_errors=True)


def _num(v, name, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise SimError(f"{name} must be a number") from None
    if not math.isfinite(x) or not lo <= x <= hi:
        raise SimError(f"{name} must be between {lo:g} and {hi:g}")
    return x


def _vec(v, name):
    try:
        x = [float(c) for c in v]
    except (TypeError, ValueError):
        raise SimError(f"{name} must be three numbers") from None
    if len(x) != 3 or not all(math.isfinite(c) for c in x) or math.sqrt(sum(c * c for c in x)) < 1e-9:
        raise SimError(f"{name} must be a non-zero vector of three numbers")
    return [round(c, 6) for c in x]


# ---------------------------------------------------------------------- versions and meshes
def resolve_body_version(m, con, p, body):
    """-> (part row, version row) for a body spec; SimError when the part or version is gone."""
    try:
        part = m.part_row(con, p, body.get("part"))
    except HTTPException:
        raise SimError(f"part {body.get('part')!r} no longer exists") from None
    ver = body.get("version", "latest")
    if ver in (None, "latest"):
        v = m.latest_version(con, part["id"])
        if not v:
            raise SimError(f"part {part['name']!r} has no successful build yet")
        return part, v
    v = con.execute("SELECT * FROM versions WHERE id=? AND part_id=?", (int(ver), part["id"])).fetchone()
    if not v or v["pruned"]:
        raise SimError(f"version {ver} of {part['name']!r} no longer exists. Pick another version or 'latest'.")
    return part, v


def resolve_bodies(m, con, p, cfg):
    try:
        return multibody.resolve(m, con, p, cfg["bodies"], resolve_body_version)
    except multibody.BodyError as ex:
        raise SimError(str(ex)) from None


SPRING_NOTE = "A compressed spring is simulated at its installed length; its preload force is not modelled."


def load_mesh(m, v):
    return json.loads((m.vdir_row(v) / "mesh.json").read_text())


def _fp(mesh, fid):
    if not isinstance(fid, int) or not 0 <= fid < len(mesh["faces"]):
        raise SimError(f"face {fid} does not exist on this version")
    return anchors.fingerprint({"kind": "face", "id": fid}, mesh)


# ---------------------------------------------------------------------- normalise
def normalize(m, con, p, cfg, old=None):
    """Validate a client config (replacing the stored one) and return the canonical stored form.
    Faces come as `face_ids` + `version_id`; the server fingerprints them from that version's mesh.json."""
    if not isinstance(cfg, dict):
        raise SimError("config must be an object")
    old = load_config(old) if old else default_config(None)
    bodies_in = cfg.get("bodies", old["bodies"])
    if not isinstance(bodies_in, list) or not 1 <= len(bodies_in) <= MAX_BODIES:
        raise SimError(f"a study needs 1 to {MAX_BODIES} bodies")
    bodies, seen_inst, used_ids = [], set(), set()
    for i, b in enumerate(bodies_in):
        if not isinstance(b, dict) or not (b.get("part") or b.get("instance") is not None):
            raise SimError("a body needs a part or an assembly instance")
        inst = b.get("instance")
        part = b.get("part")
        if inst is not None:
            try:
                inst = int(inst)
            except (TypeError, ValueError):
                raise SimError("body instance must be an instance id") from None
            row = con.execute("SELECT pt.slug FROM instances i JOIN parts pt ON pt.id=i.part_id WHERE i.id=? AND i.project_id=?",
                              (inst, p["id"])).fetchone()
            if not row:
                raise SimError(f"instance {inst} does not exist in this project's assembly")
            if inst in seen_inst:
                raise SimError(f"instance {inst} is listed twice")
            seen_inst.add(inst)
            part = row["slug"]
        ver = b.get("version", "latest")
        if ver not in (None, "latest"):
            try:
                ver = int(ver)
            except (TypeError, ValueError):
                raise SimError("body version must be 'latest' or a version id") from None
        try:
            mat_in = b.get("material") or {}
            materials.resolve(mat_in)
        except ValueError as ex:
            raise SimError(str(ex)) from None
        keep = {k: mat_in[k] for k in ("key", "name", "E", "nu", "density", "strength", "printed", "knockdown") if k in mat_in}
        bid = str(b.get("id") or f"b{i + 1}")[:20]
        while bid in used_ids:
            bid += "x"
        used_ids.add(bid)
        bodies.append({"id": bid, "part": str(part), "version": ver or "latest", "instance": inst, "material": keep})
    if len(bodies) > 1 and any(b["instance"] is None for b in bodies):
        raise SimError("several bodies must be instances of the assembly (use the instance ids)")
    resolved = []
    for b in bodies:
        resolved.append(resolve_body_version(m, con, p, b))
        b["part"] = resolved[-1][0]["slug"]
    ver_of = {b["id"]: resolved[i] for i, b in enumerate(bodies)}
    mesh_cache = {}
    old_bcs = {b["id"]: b for b in old.get("bcs", [])}

    def pick_faces(body_id, b, before):
        """(version id, fingerprinted faces) of a client item with `face_ids` (+ `version_id`); without them the old ones."""
        part, ver_row = ver_of[body_id]
        if "face_ids" in b:
            ids = sorted({int(x) for x in b.get("face_ids") or []})
            vid = int(b.get("version_id") or ver_row["id"])
            if before and before.get("body") == body_id and [f["id"] for f in before["faces"]] == ids and before.get("version_id") == vid:
                return vid, before["faces"]
            vrow = con.execute("SELECT * FROM versions WHERE id=? AND part_id=?", (vid, part["id"])).fetchone()
            if not vrow or vrow["pruned"]:
                raise SimError("faces were picked on a version that no longer exists")
            mesh = mesh_cache.get(vid) or mesh_cache.setdefault(vid, load_mesh(m, vrow))
            return vid, [_fp(mesh, fid) for fid in ids]
        if before and before.get("body", body_id) == body_id:
            return before.get("version_id"), before["faces"]
        return ver_row["id"], []
    bcs_in = cfg.get("bcs", old.get("bcs", []))
    if not isinstance(bcs_in, list) or len(bcs_in) > MAX_BCS:
        raise SimError(f"at most {MAX_BCS} boundary conditions")
    bcs, used = [], set()
    for i, b in enumerate(bcs_in):
        if not isinstance(b, dict) or b.get("kind") not in KINDS:
            raise SimError(f"boundary condition kind must be {', '.join(KINDS[:-1])} or {KINDS[-1]}")
        bid = str(b.get("id") or "")[:20]
        while not bid or bid in used:
            bid = f"bc{int(time.time() * 1000) % 100000000}{i}"
        used.add(bid)
        body_id = b.get("body") or (old_bcs.get(bid) or {}).get("body") or bodies[0]["id"]
        if body_id not in ver_of:
            raise SimError(f"{b.get('name') or b['kind']}: body {body_id!r} is not part of the study")
        part, ver_row = ver_of[body_id]
        bc = {"id": bid, "kind": b["kind"], "name": str(b.get("name") or b["kind"].capitalize())[:60], "body": body_id}
        before = old_bcs.get(bid)
        if b["kind"] == "gravity":                  # a body load: the weight of one whole part, no faces
            bc["version_id"], bc["faces"] = ver_row["id"], []
            bc["dir"] = {"mode": "vector", "vec": _vec((b.get("dir") or {}).get("vec") or [0, 0, -1], "gravity direction")}
            bc["magnitude"] = _num(b.get("magnitude", 1.0), "gravity factor (x g)", 1e-6, 1e4)
            bcs.append(bc)
            continue
        bc["version_id"], bc["faces"] = pick_faces(body_id, b, before)
        if bc["kind"] == "force":
            bc["magnitude"] = _num(b.get("magnitude", 10), "force", 1e-9, 1e9)
            d = b.get("dir") or {"mode": "normal_in"}
            mode = d.get("mode", "normal_in")
            if mode not in ("normal_in", "normal_out", "vector"):
                raise SimError("force direction must be normal_in, normal_out or vector")
            bc["dir"] = {"mode": mode}
            if mode == "vector":
                bc["dir"]["vec"] = _vec(d.get("vec"), "force direction")
        elif bc["kind"] == "pressure":
            bc["magnitude"] = _num(b.get("magnitude", 1), "pressure", 1e-9, 1e5)
        vibration.bc_fields(b, bc)
        bcs.append(bc)
    g_in = cfg.get("gravity", old.get("gravity") or {})
    gravity = {"on": bool(g_in.get("on")), "dir": _vec(g_in.get("dir") or [0, 0, -1], "gravity direction")}
    ms = cfg.get("mesh", old.get("mesh") or {})
    level = ms.get("level", "medium")
    if level not in LEVELS:
        raise SimError("mesh level must be coarse, medium or fine")
    size = ms.get("size")
    size = None if size in (None, "", 0) else _num(size, "element size", 0.01, 1000)
    c_in = {**old["contacts"], **(cfg.get("contacts") or {})}
    contacts = {"tol": _num(c_in.get("tol", multibody.CONTACT_TOL), "contact tolerance", 0.001, 5),
                "fragment": bool(c_in.get("fragment", True)),
                "off": sorted({str(x) for x in c_in.get("off") or []})[:500],
                "allow_interference": bool(c_in.get("allow_interference", False))}
    mo_in = {**old["modal"], **(cfg.get("modal") or {})}
    modal = {"modes": int(_num(mo_in.get("modes", 6), "number of modes", 1, MAX_MODES))}
    for k in ("fmin", "fmax"):
        v = mo_in.get(k)
        modal[k] = None if v in (None, "", 0) else _num(v, k, 0, 1e7)
    if modal["fmin"] is not None and modal["fmax"] is not None and modal["fmax"] <= modal["fmin"]:
        raise SimError("the upper frequency limit must be above the lower one")
    mates_in = cfg.get("mates", old.get("mates") or {})
    if not isinstance(mates_in, dict):
        raise SimError("mates must be an object {mate id: free|locked|at_limit}")
    known = {str(r["id"]) for r in con.execute("SELECT id FROM mates WHERE project_id=?", (p["id"],))}
    mates_cfg = {}
    for k, v in mates_in.items():
        if v not in joints.TREATMENTS:
            raise SimError(f"mate {k}: treatment must be free, locked, at_limit or spring")
        if str(k) in known:                                 # "free" is kept: a vibration study's default is locked
            mates_cfg[str(k)] = v
    return {"bodies": bodies, "bcs": bcs, "gravity": gravity, "mesh": {"level": level, "size": size},
            "contacts": contacts, "modal": modal, "mates": mates_cfg,
            "vib": vibration.normalize(con, p, cfg.get("vib") or {}, old.get("vib"), ver_of, pick_faces)}


# ---------------------------------------------------------------------- anchoring
def anchor_status(m, con, p, cfg):
    """Re-match every BC (and vibration output / link side) to its body's current version.
    -> (resolved bodies, {bc id | face set id: (status, new faces or None)})."""
    bodies = resolve_bodies(m, con, p, cfg)
    by_id = {b["id"]: b for b in bodies}
    meshes, out = {}, {}
    for bc in cfg["bcs"] + vibration.face_sets(cfg):
        b = by_id.get(bc.get("body"))
        if b is None:
            out[bc["id"]] = ("lost", None)
            continue
        if bc["kind"] == "gravity":
            out[bc["id"]] = ("exact", None)
            continue
        if not bc["faces"]:
            out[bc["id"]] = ("empty", None)
            continue
        v = b["version"]
        if bc.get("version_id") == v["id"]:
            out[bc["id"]] = ("exact", None)
            continue
        mesh = meshes.get(v["id"]) or meshes.setdefault(v["id"], load_mesh(m, v))
        new, order, worst = [], ["exact", "moved", "weak", "lost"], "exact"
        for s in bc["faces"]:
            ns, st = anchors.rematch(dict(s), mesh)
            new.append(ns)
            if order.index(st) > order.index(worst):
                worst = st
        ids = [x["id"] for x in new]
        if len(set(ids)) < len(ids) and worst in ("exact", "moved"):
            worst = "weak"               # two faces collapsed onto one: the geometry changed
        out[bc["id"]] = (worst, new)
    return bodies, out


def diagnose(m, con, p, study_type, cfg, bodies=None, with_contacts=True):
    """Everything that stands between the study and a run, without running anything.
    -> {problems: [str], estimate: {...}, per_body: [...], contacts: [...], floating: [ids], interference: [...]}"""
    problems = []
    bodies = bodies or resolve_bodies(m, con, p, cfg)
    per, tot = multibody.estimates(bodies, cfg["mesh"])
    out = {"estimate": tot, "per_body": per, "contacts": [], "floating": [], "interference": [], "problems": problems,
           "mates": [], "joints": [], "groups": [], "jcontacts": {}}
    cc = cfg["contacts"]
    ids = [b["id"] for b in bodies]
    label = {b["id"]: multibody.label(b) for b in bodies}
    contacts = []
    if len(bodies) > 1 and with_contacts:
        analysis = {"contacts": [], "interference": []}
        try:
            analysis = multibody.analyze(bodies, cc["tol"])
        except Exception as ex:                                   # a broken part must not take the study view down
            problems.append(f"contact detection failed: {str(ex)[:120]}")
        if analysis.get("error"):
            problems.append(analysis["error"])
        if analysis.get("interference_checked") is False:
            out["note"] = "interference was not checked (the check ran out of memory)"
        contacts = analysis["contacts"]
        off = set(cc["off"])
        for c in contacts:
            c["enabled"] = c["id"] not in off
        out["contacts"] = contacts
        out["interference"] = analysis["interference"]
        try:
            from .. import mates as matesmod
            ml = matesmod.listing(con, p)["mates"]
        except Exception:
            ml = []
        extra = [(x["a"], x["b"]) for x in out["interference"]] if cc["allow_interference"] else []
        vib, links = None, []
        if study_type == "vibration":
            links = [x["ab"] for x in vibration.resolve_links(m, con, p, cfg, bodies) if x["ab"] and x["ab"][0] != x["ab"][1]]
            vib = {"springs": cfg["vib"]["joints"], "linked": {frozenset(x) for x in links}}
        cls = joints.classify(bodies, contacts, ml, cfg.get("mates"), extra, vib)
        out["mates"], out["joints"], out["groups"], out["jcontacts"] = cls["mates"], cls["joints"], cls["groups"], cls["jcontacts"]
        if out["interference"] and not cc["allow_interference"]:
            worst = sorted(out["interference"], key=lambda x: -x["volume_mm3"])[:3]
            problems.append("Bodies overlap (interference): " + "; ".join(
                f"{label[x['a']]} and {label[x['b']]} by {x['volume_mm3']:g} mm3" for x in worst)
                + ". Overlapping volumes would carry double stiffness. Move or resize the parts, or allow the overlap "
                  "(it is then treated as bonded and belongs to the first body).")
        fixed = {bc["body"] for bc in cfg["bcs"] if bc["kind"] == "fixed" and bc["faces"]}
        enabled = [c for c in contacts if c["enabled"]]
        if cc["allow_interference"]:                      # an allowed overlap is a bond too (the overlap belongs to the first body)
            enabled += [{"a": x["a"], "b": x["b"]} for x in out["interference"]]
        enabled += [{"a": a, "b": b} for a, b in links]
        out["links"] = [{"a": c["a"], "b": c["b"]} for c in enabled]
        if fixed or study_type == "static":
            fl = multibody.floating(ids, enabled, fixed)
            out["floating"] = fl
            if fl and fixed:
                problems.append("These bodies have no connection to a fixture through enabled contacts (rigid-body motion): "
                                + ", ".join(label[b] for b in fl) + ". Switch their contacts on, fix them, or drop them.")
        elif study_type in ("modal", "vibration") and len(set(multibody.components(ids, enabled).values())) > 1:
            fl = multibody.floating(ids, enabled, ids[:1])
            out["floating"] = fl
            problems.append("Without a fixture the bodies must form one connected group (otherwise each group adds 6 rigid-body "
                            "modes): disconnected: " + ", ".join(label[b] for b in fl) + ".")
    mem_mb, max_dof = estimate.limits()
    if tot["mem_mb"] > mem_mb * 0.9 or tot["dof"] > max_dof * 1.5:
        big = sorted(zip(bodies, per), key=lambda x: -x[1]["elements"])
        small = [multibody.label(b) for b, e in sorted(zip(bodies, per), key=lambda x: x[1]["elements"])[:3]] if len(bodies) > 3 else []
        problems.append(f"Too big: about {tot['elements']} elements, {tot['dof']} DOF, {tot['mem_mb']} MB (limit {mem_mb} MB). "
                        "Use a coarser mesh or a larger element size"
                        + (f", or drop bodies, e.g. the smallest ({', '.join(small)}) are cheap but the largest "
                           f"({', '.join(multibody.label(b) for b, _ in big[:2])}) cost the most" if small else "") + ".")
    return out


def mech_snapshot(m, con, p, stype, cfg, bodies, dg, bcs):
    """Joints of the study for the solver + mechanism analysis. -> {"joints": [...], "groups": [[idx]], "mech": {...}, "problems": [str]}.
    Without free joints: one group with every body, nothing to check."""
    import numpy as np
    from .. import assembly
    idx = {b["id"]: i for i, b in enumerate(bodies)}
    out = {"joints": [], "groups": [list(range(len(bodies)))], "mech": None, "problems": []}
    js = dg.get("joints") or []
    if not js:
        return out
    ids = [b["id"] for b in bodies]
    labels = {b["id"]: multibody.label(b) for b in bodies}
    static = stype == "static"
    body_info, corners = [], []
    for b in bodies:
        mesh = load_mesh(m, b["version"]) if b.get("flex_length") is None else json.loads((b["vdir"] / "mesh.json").read_text())
        M = b["matrix"]
        g = assembly.compute_geom(b["vdir"])
        for x in (g["min"][0], g["max"][0]):
            for y in (g["min"][1], g["max"][1]):
                for z in (g["min"][2], g["max"][2]):
                    corners.append((M @ np.array([x, y, z, 1.0]))[:3])
        info = {"mesh": mesh, "matrix": M}
        if static:
            try:
                dens = materials.resolve(b["cfg"].get("material"))["density"]
            except ValueError:
                dens = 0.0
            info["mass"] = multibody.body_geom(b)["volume"] * dens * 1e-9
            info["com"] = joints.centroid_of(mesh, M)
        body_info.append(info)
    L = float(np.linalg.norm(np.max(corners, axis=0) - np.min(corners, axis=0))) or 1000.0
    fixed = [ids[bc["body"]] for bc in bcs if bc["kind"] == "fixed"]
    loads = None
    if static:
        res = joints.resultants(len(bodies), [dict(b) for b in bcs], cfg["gravity"], body_info, stype)
        loads = {ids[i]: v for i, v in res.items()}
    groups = [list(g) for g in dg["groups"]]
    mech = joints.analyze(ids, groups, js, fixed, loads, L, labels, static)
    out["problems"] = mech["problems"]
    lock = {}
    for key, r6 in mech["locks"]:
        lock.setdefault(key, []).append(r6)
    for j in js:
        rows = joints.rref(j["rows"] + lock.get(j["key"], []))
        out["joints"].append({"key": j["key"], "a": idx[j["a"]], "b": idx[j["b"]], "mates": j["mates"], "point": j["point"],
                              "rows": [[float(x) for x in r] for r in rows], "contacts": j["contacts"],
                              "pinned": len(lock.get(j["key"], []))})
    out["groups"] = [[idx[b] for b in g] for g in groups]
    out["mech"] = {"nullity": mech["nullity"], "rigid": mech["rigid"], "mech": mech["mech"], "pinned": len(mech["locks"])}
    return out


def study_notes(stype, cfg):
    """What a study of this type ignores or simplifies although the config asks for it."""
    out = []
    if stype != "vibration":
        out += [f"{b['name']}: its stiffness is ignored, a {stype} study treats this fixture as rigid."
                for b in cfg["bcs"] if b["kind"] == "fixed" and b.get("stiffness")]
    elif cfg["gravity"]["on"] or any(b["kind"] == "gravity" for b in cfg["bcs"]):
        out.append("gravity has no influence on a vibration study (the response is measured about the rest position).")
    return out


def make_snapshot(m, con, p, study, cfg):
    """The immutable description of one run. Raises SimError(problems) when the study is not ready to run."""
    problems = []
    try:
        bodies, st = anchor_status(m, con, p, cfg)
    except SimError as ex:
        raise SimError(str(ex), [str(ex)]) from None
    stype = study["type"]
    body_idx = {b["id"]: i for i, b in enumerate(bodies)}
    has_fix = any(b["kind"] == "fixed" for b in cfg["bcs"])
    if stype == "static":
        if not has_fix:
            problems.append("Add a fixture: without a support the part would fly away.")
        if not any(b["kind"] != "fixed" for b in cfg["bcs"]) and not cfg["gravity"]["on"]:
            problems.append("Add a load (force, pressure) or turn on gravity.")
    for bc in cfg["bcs"]:
        if stype == "static" and bc["kind"] in vibration.KINDS or stype == "modal" and bc["kind"] == "mass":
            problems.append(f"{bc['name']}: a {bc['kind']} only works in a vibration study: remove it or change the study type.")
        if stype == "vibration" and bc["kind"] == "pressure":
            problems.append(f"{bc['name']}: a vibration study has no pressure loads: use a force.")
    bcs, remapped = [], []
    for bc in cfg["bcs"]:
        status, new = st[bc["id"]]
        if status == "empty":
            if stype != "modal" or bc["kind"] == "fixed":
                problems.append(f"{bc['name']}: pick its faces first.")
            continue
        if status in ("weak", "lost"):
            problems.append(f"{bc['name']}: its geometry {'is gone' if status == 'lost' else 'changed too much'} since it was "
                            f"picked. Pick the faces again.")
            continue
        if stype == "modal" and bc["kind"] != "fixed":
            continue                                              # loads are ignored in a modal study
        faces = new if new is not None else bc["faces"]
        if new is not None:
            remapped.append((bc["id"], new))
        item = {"id": bc["id"], "name": bc["name"], "kind": bc["kind"], "body": body_idx[bc["body"]],
                "faces": [f["id"] for f in faces], "anchor": status}
        for k in ("magnitude", "dir", *(("phase", "stiffness", "damping", "basis", "cog", "axis") if stype == "vibration" else ())):
            if k in bc:
                item[k] = bc[k]
        bcs.append(item)
    fixed_faces = {(b["body"], f) for b in bcs if b["kind"] == "fixed" and not b.get("stiffness") for f in b["faces"]}
    for b in bcs:
        if b["kind"] in ("force", "pressure", "unbalance", "torque") and any((b["body"], f) in fixed_faces for f in b["faces"]):
            problems.append(f"{b['name']}: acts on a face that is also fixed.")
    dg = diagnose(m, con, p, stype, cfg, bodies)
    problems += dg["problems"]
    mech = {"joints": [], "groups": [list(range(len(bodies)))], "mech": None, "problems": []}
    vib = None
    if stype == "vibration":
        vib, js, groups, mech_v, vib_remapped = vibration.snapshot(m, con, p, cfg, bodies, st, dg, bcs, problems)
        mech.update(joints=js, groups=groups, mech=mech_v)
        remapped += vib_remapped
    elif not problems:
        try:
            mech = mech_snapshot(m, con, p, stype, cfg, bodies, dg, bcs)
        except Exception as ex:                                   # the analysis must never take a study down
            problems.append(f"the joint analysis failed: {str(ex)[:150]}")
        problems += mech["problems"]
    if problems:
        raise SimError("The study is not ready to run:\n- " + "\n- ".join(problems), problems)
    snap_bodies = []
    try:
        for b, est in zip(bodies, dg["per_body"]):
            mat = materials.resolve(b["cfg"].get("material"))
            snap_bodies.append({"id": b["id"], "part_id": b["part"]["id"], "part": b["part"]["slug"], "part_name": b["part"]["name"],
                                "version_id": b["version"]["id"], "version_num": b["version"]["num"],
                                "pinned": b["cfg"]["version"] != "latest", "instance": b["instance"]["id"] if b["instance"] else None,
                                "instance_name": b["instance"]["name"] if b["instance"] else None,
                                "matrix": [[round(float(x), 6) for x in row] for row in b["matrix"]],
                                "material": mat, "geom": multibody.body_geom(b), "est": est,
                                **({"flex_length": b["flex_length"]} if b.get("flex_length") is not None else {})})
    except ValueError as ex:
        raise SimError(str(ex), [str(ex)]) from None
    cc = cfg["contacts"]
    enabled = []
    for c in dg["contacts"]:
        if c.get("enabled", True):
            enabled.append({"id": c["id"], "a": body_idx[c["a"]], "b": body_idx[c["b"]], "fa": c["fa"], "fb": c["fb"],
                            "area": c["area"], "joint": dg.get("jcontacts", {}).get(c["id"])})
    snap = {"study": {"id": study["id"], "name": study["name"], "type": stype}, "bodies": snap_bodies,
            "bcs": bcs, "gravity": cfg["gravity"], "mesh": cfg["mesh"], "contacts": enabled,
            "contact_cfg": {"tol": cc["tol"], "fragment": cc["fragment"], "allow_interference": cc["allow_interference"]},
            "links": [{"a": body_idx[c["a"]], "b": body_idx[c["b"]]} for c in dg.get("links", [])] if len(bodies) > 1 else [],
            "modal": cfg["modal"], "joints": mech["joints"], "groups": mech["groups"], "mech": mech["mech"],
            "mate_cfg": cfg.get("mates") or {},
            "mate_report": [{k: x[k] for k in ("id", "name", "type", "treatment", "effect", "free", "note")} for x in dg.get("mates", [])],
            "estimate": dg["estimate"], "geometry_key": multibody.geometry_key(bodies),
            "solver": "ccx", "created": time.time()}
    if vib:
        snap["vib"] = vib
    notes = study_notes(stype, cfg)
    if notes:
        snap["notes"] = notes
    if any(b.get("flex_length") is not None for b in bodies):
        snap["spring_note"] = SPRING_NOTE
    return snap, remapped


# ---------------------------------------------------------------------- json
def bc_json(bc, status=None, new=None):
    """face_ids are the stored ones (on bc.version_id); face_ids_now are the faces on the body's current version."""
    out = {k: v for k, v in bc.items() if k != "faces"}
    out["face_ids"] = [f["id"] for f in bc["faces"]]
    out["face_ids_now"] = [] if status == "lost" else [f["id"] for f in (new or bc["faces"])]
    out["area"] = round(sum(f.get("geom", {}).get("area", 0) for f in bc["faces"]), 3)
    if status:
        out["status"] = status
        out["blocked"] = status in ("weak", "lost", "empty") and bc["kind"] != "gravity"
    return out


def run_brief(r):
    summ = json.loads(r["summary"]) if r["summary"] else None
    snap = json.loads(r["snapshot"])
    b = snap["bodies"][0]
    mat = b["material"]
    out = {"n": r["n"], "status": r["status"], "created": r["created"], "started": r["started"], "finished": r["finished"],
           "error": r["error"], "timings": json.loads(r["timings"]) if r["timings"] else None,
           "type": (snap.get("study") or {}).get("type", "static"), "bodies": len(snap["bodies"]),
           "version_id": b["version_id"], "version_num": b["version_num"],
           "material": mat["name"] if "name" in mat else mat["key"],
           "safety_factor": summ and summ.get("safety_factor"), "max_vm": summ and (summ.get("max_vm") or {}).get("value"),
           "max_disp": summ and (summ.get("max_disp") or {}).get("value")}
    if summ and summ.get("type") == "vibration":
        w = summ.get("worst") or {}
        out["amp_um"], out["peak_um"] = w.get("amp_um"), summ.get("peak_um")
    if summ and summ.get("modes"):
        out["freq1"] = summ["modes"][0]["freq"]
        out["modes"] = len(summ["modes"])
    return out


def study_json(m, con, p, row, full=True):
    cfg = load_config(row["config"])
    runs = con.execute("SELECT * FROM sim_runs WHERE study_id=? ORDER BY n DESC", (row["id"],)).fetchall()
    out = {"id": row["id"], "project": p["slug"], "project_id": p["id"], "name": row["name"], "type": row["type"],
           "created": row["created"], "updated": row["updated"], "gravity": cfg["gravity"], "mesh": cfg["mesh"],
           "contacts_cfg": cfg["contacts"], "modal": cfg["modal"], "mates_cfg": cfg.get("mates") or {},
           "bodies": cfg["bodies"], "vib": vibration.json_vib(cfg, {}), "runs": [run_brief(r) for r in runs[:MAX_RUNS_KEPT]],
           "notes": study_notes(row["type"], cfg)}
    last = next((r for r in runs if r["status"] == "done"), None)
    out["last_run"] = run_brief(runs[0]) if runs else None
    out["last_done"] = run_brief(last) if last else None
    try:
        bodies, st = anchor_status(m, con, p, cfg)
        b0 = bodies[0]
        out["part"] = {"slug": b0["part"]["slug"], "name": b0["part"]["name"]}
        out["version"] = {"id": b0["version"]["id"], "num": b0["version"]["num"]}
        out["bcs"] = [bc_json(b, *st[b["id"]]) for b in cfg["bcs"]]
        out["vib"] = vibration.json_vib(cfg, st)
        out["body_info"] = [{"id": b["id"], "label": multibody.label(b), "name": b["name"], "part": b["part"]["slug"],
                             "part_name": b["part"]["name"], "version_id": b["version"]["id"], "version_num": b["version"]["num"],
                             "instance": b["instance"]["id"] if b["instance"] else None,
                             "matrix": [[round(float(x), 6) for x in r] for r in b["matrix"]],
                             **({"geom_key": f"{b['version']['id']}:{b['flex_length']:.2f}",
                                 "mesh": f"/api/versions/{b['version']['id']}/mesh?length={b['flex_length']:.2f}"}
                                if b.get("flex_length") is not None else {})} for b in bodies]
        snap_last = json.loads(last["snapshot"]) if last else None
        out["part_changed"] = bool(last) and any(
            b["cfg"]["version"] == "latest" and sb["version_id"] != b["version"]["id"]
            for b, sb in zip(bodies, snap_last["bodies"])) if snap_last and len(snap_last["bodies"]) == len(bodies) else bool(last) and bool(snap_last)
        if full:
            dg = diagnose(m, con, p, row["type"], cfg, bodies)
            for bi, e in zip(out["body_info"], dg["per_body"]):
                bi["est"] = e
            out["estimate"], out["contacts"], out["floating"] = dg["estimate"], dg["contacts"], dg["floating"]
            out["interference"], out["checks"] = dg["interference"], list(dg["problems"])
            out["mates"] = dg.get("mates", [])
            if row["type"] == "vibration":
                vp = []
                st_bcs = [{**bc, "body": [x["id"] for x in bodies].index(bc["body"]), "faces": [f["id"] for f in (st[bc["id"]][1] or bc["faces"])]}
                          for bc in cfg["bcs"] if bc["faces"] and st[bc["id"]][0] not in ("weak", "lost")]     # old ids mean nothing
                try:
                    vibration.snapshot(m, con, p, cfg, bodies, st, dg, st_bcs, vp)
                except Exception as ex:
                    vp = [f"the vibration settings could not be checked: {str(ex)[:150]}"]
                out["checks"] += vp
                out["warnings"] = vibration.locked_warnings(dg.get("mates"))
                from .improve import ENABLED
                out["improve"] = ENABLED
                out["stiffness_sources"] = known.overview(con, p["id"], cfg)
            elif dg.get("joints") and not dg["problems"]:
                try:
                    st_bcs = [{**bc, "body": [x["id"] for x in bodies].index(bc["body"]), "faces": [f["id"] for f in (st[bc["id"]][1] or bc["faces"])]}
                              for bc in cfg["bcs"] if (bc["faces"] or bc["kind"] == "gravity") and bc["kind"] not in vibration.KINDS
                              and st[bc["id"]][0] not in ("weak", "lost")]
                    if row["type"] == "modal":
                        st_bcs = [b for b in st_bcs if b["kind"] == "fixed"]
                    out["checks"] += mech_snapshot(m, con, p, row["type"], cfg, bodies, dg, st_bcs)["problems"]
                except Exception:
                    pass
        out["problem"] = None
    except SimError as ex:
        b0 = cfg["bodies"][0]
        out["part"], out["version"] = {"slug": b0["part"], "name": b0["part"]}, None
        out["bcs"] = [bc_json(b, "lost") for b in cfg["bcs"]]
        out["part_changed"], out["problem"] = False, str(ex)
        out["body_info"], out["contacts"], out["floating"], out["interference"], out["checks"] = [], [], [], [], []
        out["mates"] = []
    return out


def study_row(con, p, sid):
    row = con.execute("SELECT * FROM sim_studies WHERE id=? AND project_id=?", (sid, p["id"])).fetchone()
    if not row:
        raise HTTPException(404, "simulation not found")
    return row
