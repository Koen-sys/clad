"""Generative design studies and runs (contract 19): tables, validation of a study's config, anchoring of faces, run snapshots.

Units: mm, N, MPa, kg for point masses, N·m for torque. Everything is in the design part's own coordinate frame.

A study's `config` JSON (faces are anchored like comments, see server/anchors.py; `face_ids` + `version_id` on input):
  design:   {part (slug), version ("latest" or a version id)}
  regions:  [{id, name, kind: keep|keepout, source: part|faces,
              part, version                      (source part: the whole solid)
              version_id, faces, thickness       (source faces, keep: depth of the solid layer)
              version_id, faces, clearance, length (source faces, keepout)}]
  supports: [{id, name, version_id, faces}]                                    fixed, shared by all load cases
  cases:    [{id, name, weight, loads: [{id, name, kind: force|pressure|torque|mass|weight, version_id, faces, ...}]}]
  settings: see default_settings()
Region, support and load ids are unique across the whole study (engine results and messages refer to them).
"""
import json
import math
import os
import shutil
import time

import numpy as np

from .. import anchors
from ..sim import materials
from ..sim.store import SimError, _fp, _num, _vec, load_mesh, resolve_body_version

# AUTOINCREMENT: ids are never given out again after a delete, so an old run (its cancel flag, late writes, clean-up) cannot hit a new one
SCHEMA = """
CREATE TABLE IF NOT EXISTS gen_studies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL, config TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS gen_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, study_id INTEGER NOT NULL REFERENCES gen_studies(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL, n INTEGER NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL, log TEXT NOT NULL DEFAULT '',
  progress TEXT, timings TEXT, summary TEXT, error TEXT, created REAL NOT NULL, started REAL, finished REAL, UNIQUE(study_id, n));
CREATE INDEX IF NOT EXISTS ix_gen_studies_project ON gen_studies(project_id);
"""
FINAL = ("done", "failed", "cancelled")
LOAD_KINDS = ("force", "pressure", "torque", "mass", "weight")
QUALITY = {"draft": 25000, "normal": 90000, "fine": 220000}
PRINT_DIRS = ("+X", "-X", "+Y", "-Y", "+Z", "-Z")
MAX_REGIONS = 20
MAX_SUPPORTS = 20
MAX_CASES = 8
MAX_LOADS = 40                 # over all cases
MAX_RUNS_KEPT = 10
DEFAULT_THICKNESS = 3.0        # keep region on faces, mm
DEFAULT_LENGTH = 10.0          # keep-out reach on faces, mm


class GenStudyError(SimError):
    """A readable message about a study (a SimError, so the helpers imported from server.sim.store fit in)."""


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def limits():
    return {"mem_mb": env_int("CLAD_GEN_MEM_MB", 2560), "timeout_s": env_int("CLAD_GEN_TIMEOUT", 1800),
            "max_cells": env_int("CLAD_GEN_MAX_CELLS", 300000), "threads": env_int("CLAD_GEN_THREADS", 4),
            "runs_kept": MAX_RUNS_KEPT}


def migrate(con):
    con.executescript(SCHEMA)
    if "kind" not in {r[1] for r in con.execute("PRAGMA table_info(gen_runs)")}:       # additive: design | verify
        con.execute("ALTER TABLE gen_runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'design'")


def default_settings():
    return {"material": {"key": "PLA", "knockdown": materials.KNOCKDOWN_DEFAULT},
            "target": {"mode": "fraction", "fraction": 0.3, "mass_g": None}, "safety_factor": 2.0, "auto_adjust": True,
            "min_member": None, "pad": None, "print_dir": None, "quality": "normal", "cell": None, "max_iter": 80}


def default_config(part_slug):
    return {"design": {"part": part_slug, "version": "latest"}, "regions": [], "supports": [],
            "cases": [{"id": "c1", "name": "Load case 1", "weight": 1.0, "loads": []}], "settings": default_settings()}


def load_config(raw):
    cfg = json.loads(raw) if isinstance(raw, str) else raw
    for k, v in default_config(None).items():
        cfg.setdefault(k, v)
    cfg["settings"] = {**default_settings(), **cfg["settings"]}
    return cfg


# ---------------------------------------------------------------------- files
def gens_dir(m, pid, sid=None):
    d = m.DATA / "projects" / str(pid) / "gens"
    return d / str(sid) if sid is not None else d


def run_dir(m, pid, sid, n):
    return gens_dir(m, pid, sid) / "runs" / str(n)


def remove_study_files(m, pid, sid):
    d = gens_dir(m, pid, sid)
    if d.is_dir():
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------- normalise
def _list(v, name, most):
    if not isinstance(v, list) or len(v) > most or not all(isinstance(x, dict) for x in v):
        raise GenStudyError(f"{name} must be a list of at most {most} objects")
    return v


def _version(v, what):
    if v in (None, "latest"):
        return "latest"
    try:
        return int(v)
    except (TypeError, ValueError):
        raise GenStudyError(f"{what}: version must be 'latest' or a version id") from None


def _flag(v, name):
    if not isinstance(v, bool):
        raise GenStudyError(f"{name} must be true or false")
    return v


def _opt(v, name, lo, hi):
    return None if v in (None, "") else _num(v, name, lo, hi)


def _nonzero(v, name, hi):
    x = _num(v, name, -hi, hi)
    if abs(x) < 1e-9:
        raise GenStudyError(f"{name} must not be zero")
    return x


def _point(v, name):
    try:
        x = [float(c) for c in v]
    except (TypeError, ValueError):
        raise GenStudyError(f"{name} must be three numbers") from None
    if len(x) != 3 or not all(math.isfinite(c) and abs(c) < 1e6 for c in x):
        raise GenStudyError(f"{name} must be three numbers")
    return [round(c, 6) for c in x]


def _settings(s):
    if not isinstance(s, dict):
        raise GenStudyError("settings must be an object")
    unknown = sorted(set(s) - set(default_settings()))
    if unknown:
        raise GenStudyError(f"unknown setting {', '.join(unknown)} (known: {', '.join(default_settings())})")
    out = {**default_settings(), **s}
    mat = out["material"] or {}
    if not isinstance(mat, dict):
        raise GenStudyError("material must be an object like {\"key\": \"PLA\"}")
    if mat.get("key") not in (None, "custom") and mat.get("key") not in materials.MATERIALS:
        raise GenStudyError(f"unknown material {mat.get('key')!r}. Known: " + ", ".join(materials.MATERIALS))
    try:
        materials.resolve(mat)
    except ValueError as ex:
        raise GenStudyError(str(ex)) from None
    out["material"] = {k: mat[k] for k in ("key", "name", "E", "nu", "density", "strength", "printed", "knockdown") if k in mat}
    t = out["target"]
    if not isinstance(t, dict) or t.get("mode", "fraction") not in ("fraction", "mass"):
        raise GenStudyError("target must be {mode: fraction|mass, fraction, mass_g}")
    mode = t.get("mode", "fraction")
    out["target"] = {"mode": mode, "fraction": _num(t.get("fraction") or 0.3, "target fraction", 0.05, 0.9),
                     "mass_g": _opt(t.get("mass_g"), "target mass (g)", 0.01, 1e6)}
    if mode == "mass" and out["target"]["mass_g"] is None:
        raise GenStudyError("a mass target needs mass_g")
    out["safety_factor"] = _num(out["safety_factor"], "safety factor", 0.1, 100)
    out["auto_adjust"] = _flag(out["auto_adjust"], "auto_adjust")
    out["min_member"] = _opt(out["min_member"], "smallest member (mm)", 0.1, 500)
    out["pad"] = _opt(out["pad"], "pad (mm)", 0, 500)
    pd = out["print_dir"]
    if pd in ("", "none"):
        pd = None
    if pd is not None and str(pd).upper() not in PRINT_DIRS:
        raise GenStudyError("print direction must be one of " + ", ".join(PRINT_DIRS) + " or null")
    out["print_dir"] = None if pd is None else str(pd).upper()
    if out["quality"] not in QUALITY:
        raise GenStudyError("quality must be draft, normal or fine")
    out["cell"] = _opt(out["cell"], "cell size (mm)", 0.05, 100)
    out["max_iter"] = int(_num(out["max_iter"], "max_iter", 10, 300))
    return out


def normalize(m, con, p, cfg, old=None):
    """Validate a client config (replacing the stored one) and return the canonical stored form. Top-level keys that are
    missing keep their old value; settings merge key by key. Faces come as `face_ids` + `version_id` (the server
    fingerprints them from that version's mesh.json); an item sent back without new faces keeps its anchors."""
    if not isinstance(cfg, dict):
        raise GenStudyError("config must be an object")
    unknown = sorted(set(cfg) - set(default_config(None)))
    if unknown:
        raise GenStudyError(f"unknown config key {', '.join(unknown)} (known: {', '.join(default_config(None))})")
    old = load_config(old) if old else default_config(None)
    d = cfg.get("design", old["design"])
    if not isinstance(d, dict) or not d.get("part"):
        raise GenStudyError("design needs a part: {part, version}")
    design = {"part": str(d["part"]), "version": _version(d.get("version"), "design")}
    part, ver = resolve_body_version(m, con, p, design)
    design["part"] = part["slug"]
    same_part = old["design"]["part"] == design["part"]
    meshes, used = {}, set()

    def item_id(x, prefix):
        iid = str(x.get("id") or "")[:20]
        i = 1
        while not iid or iid in used:
            iid = f"{prefix}{i}"
            i += 1
        used.add(iid)
        return iid

    def faces_of(x, before, out, label):
        """Fill out['version_id'] and out['faces'] (fingerprints) from the client item or the stored one."""
        kept = before if before and same_part else None
        if "face_ids" in x:
            try:
                ids = sorted({int(i) for i in x.get("face_ids") or []})
                vid = int(x.get("version_id") or ver["id"])
            except (TypeError, ValueError):
                raise GenStudyError(f"{label}: face_ids and version_id must be numbers") from None
            if kept and [f["id"] for f in kept.get("faces", [])] == ids and kept.get("version_id") == vid:
                out["version_id"], out["faces"] = vid, kept["faces"]
                return
            vrow = con.execute("SELECT * FROM versions WHERE id=? AND part_id=?", (vid, part["id"])).fetchone()
            if not vrow or vrow["pruned"]:
                raise GenStudyError(f"{label}: faces were picked on a version of the design part that does not exist")
            mesh = meshes.get(vid) or meshes.setdefault(vid, load_mesh(m, vrow))
            out["version_id"], out["faces"] = vid, [_fp(mesh, i) for i in ids]
        elif kept and "faces" in kept:
            out["version_id"], out["faces"] = kept.get("version_id"), kept["faces"]
        else:
            out["version_id"], out["faces"] = ver["id"], []

    old_items = {x["id"]: x for x in old["regions"] + old["supports"] + [ld for c in old["cases"] for ld in c["loads"]]}

    regions = []
    for x in _list(cfg.get("regions", old["regions"]), "regions", MAX_REGIONS):
        kind, source = x.get("kind"), x.get("source") or ("part" if x.get("part") else "faces")
        if kind not in ("keep", "keepout") or source not in ("part", "faces"):
            raise GenStudyError("a region needs kind keep|keepout and source part|faces")
        r = {"id": item_id(x, "r"), "kind": kind, "source": source}
        r["name"] = str(x.get("name") or ("Keep" if kind == "keep" else "Keep-out"))[:60]
        if source == "part":
            rp, _ = resolve_body_version(m, con, p, {"part": x.get("part"), "version": _version(x.get("version"), r["name"])})
            if rp["id"] == part["id"]:
                raise GenStudyError(f"{r['name']}: the design part cannot also be a region")
            r["part"], r["version"] = rp["slug"], _version(x.get("version"), r["name"])
        else:
            faces_of(x, old_items.get(r["id"]), r, r["name"])
            if kind == "keep":
                r["thickness"] = _num(x.get("thickness", DEFAULT_THICKNESS), f"{r['name']}: thickness (mm)", 0.05, 1000)
            else:
                r["clearance"] = _num(x.get("clearance", 0), f"{r['name']}: clearance (mm)", 0, 1000)
                r["length"] = _num(x.get("length", DEFAULT_LENGTH), f"{r['name']}: length (mm)", 0, 10000)
        regions.append(r)

    supports = []
    for x in _list(cfg.get("supports", old["supports"]), "supports", MAX_SUPPORTS):
        s = {"id": item_id(x, "s")}
        s["name"] = str(x.get("name") or f"Support {len(supports) + 1}")[:60]
        faces_of(x, old_items.get(s["id"]), s, s["name"])
        supports.append(s)

    cases_in = _list(cfg.get("cases", old["cases"]), "cases", MAX_CASES)
    if not cases_in:
        raise GenStudyError(f"a study needs 1 to {MAX_CASES} load cases")
    cases, case_ids, n_loads = [], set(), 0
    for i, c in enumerate(cases_in):
        cid = str(c.get("id") or "")[:20]
        j = 1
        while not cid or cid in case_ids:
            cid = f"c{j}"
            j += 1
        case_ids.add(cid)
        name = str(c.get("name") or f"Load case {i + 1}")[:60]
        loads = []
        for x in _list(c.get("loads", []), f"{name}: loads", MAX_LOADS):
            kind = x.get("kind")
            if kind not in LOAD_KINDS:
                raise GenStudyError("load kind must be " + ", ".join(LOAD_KINDS))
            n_loads += 1
            if n_loads > MAX_LOADS:
                raise GenStudyError(f"at most {MAX_LOADS} loads in a study")
            ld = {"id": item_id(x, "l"), "kind": kind}
            ld["name"] = str(x.get("name") or f"{kind.capitalize()} {n_loads}")[:60]
            label = ld["name"]
            if kind == "weight":
                ld["version_id"], ld["faces"] = ver["id"], []
            else:
                faces_of(x, old_items.get(ld["id"]), ld, label)
            if kind == "force":
                ld["magnitude"] = _num(x.get("magnitude", 10), f"{label}: force (N)", 1e-9, 1e9)
                dr = x.get("dir") or {"mode": "normal_in"}
                if not isinstance(dr, dict) or dr.get("mode", "normal_in") not in ("normal_in", "normal_out", "vector"):
                    raise GenStudyError(f"{label}: force direction must be normal_in, normal_out or vector")
                ld["dir"] = {"mode": dr.get("mode", "normal_in")}
                if ld["dir"]["mode"] == "vector":
                    ld["dir"]["vec"] = _vec(dr.get("vec"), f"{label}: force direction")
            elif kind == "pressure":
                ld["magnitude"] = _nonzero(x.get("magnitude", 1), f"{label}: pressure (MPa)", 1e5)
            elif kind == "torque":
                ld["magnitude"] = _nonzero(x.get("magnitude", 1), f"{label}: torque (N·m)", 1e6)
                ax = x.get("axis") or {"mode": "auto"}
                if not isinstance(ax, dict) or ax.get("mode", "auto") not in ("auto", "vector"):
                    raise GenStudyError(f"{label}: torque axis must be auto or vector")
                ld["axis"] = {"mode": ax.get("mode", "auto")}
                if ld["axis"]["mode"] == "vector":
                    ld["axis"]["vec"] = _vec(ax.get("vec"), f"{label}: torque axis")
                    ld["axis"]["point"] = None if ax.get("point") is None else _point(ax["point"], f"{label}: axis point")
            elif kind == "mass":
                ld["kg"] = _num(x.get("kg"), f"{label}: mass (kg)", 1e-6, 1e5)
                ld["point"] = _point(x.get("point"), f"{label}: centre of gravity [x,y,z]")
            if kind in ("mass", "weight"):
                ld["dir"] = _vec(x.get("dir") or [0, 0, -1], f"{label}: direction of gravity")
                ld["g"] = _num(x.get("g", 1.0), f"{label}: g factor", 1e-6, 1e4)
            loads.append(ld)
        cases.append({"id": cid, "name": name, "weight": _num(c.get("weight", 1.0), f"{name}: weight", 0, 100), "loads": loads})

    st = cfg.get("settings", old["settings"])
    if not isinstance(st, dict):
        raise GenStudyError("settings must be an object")
    return {"design": design, "regions": regions, "supports": supports, "cases": cases,
            "settings": _settings({**old["settings"], **st})}


# ---------------------------------------------------------------------- anchoring and state
def face_items(cfg):
    """Everything in a config that sits on faces of the design part: (item, is_load)."""
    out = [(r, False) for r in cfg["regions"] if r["source"] == "faces"] + [(s, False) for s in cfg["supports"]]
    return out + [(ld, True) for c in cfg["cases"] for ld in c["loads"] if ld["kind"] != "weight"]


def anchor_status(m, cfg, version):
    """Re-match every face item to `version` of the design part. -> {id: (exact|moved|weak|lost|empty, new faces or None)}"""
    mesh, out = None, {}
    for it, _ in face_items(cfg):
        if not it["faces"]:
            out[it["id"]] = ("empty", None)
            continue
        if it.get("version_id") == version["id"]:
            out[it["id"]] = ("exact", None)
            continue
        mesh = mesh or load_mesh(m, version)
        new, order, worst = [], ["exact", "moved", "weak", "lost"], "exact"
        for s in it["faces"]:
            ns, st = anchors.rematch(dict(s), mesh)
            new.append(ns)
            if order.index(st) > order.index(worst):
                worst = st
        if len({x["id"] for x in new}) < len(new) and worst in ("exact", "moved"):
            worst = "weak"               # two faces collapsed onto one: the geometry changed
        out[it["id"]] = (worst, new)
    return out


def mesh_arrays(mesh):
    """mesh.json -> (V (n,3) float64, T (m,3) int32, F (m) int32 face id per triangle)."""
    V = np.asarray(mesh["positions"], dtype=np.float64).reshape(-1, 3)
    T = np.asarray(mesh["indices"], dtype=np.int32).reshape(-1, 3)
    F = np.full(len(T), -1, dtype=np.int32)
    for i, (start, count) in enumerate(mesh["faceRanges"]):
        F[start:start + count] = i
    return V, T, F


def measure(V, T):
    """Volume (mm3) and bounding box of a closed tessellation."""
    a, b, c = (V[T[:, i]] for i in range(3))
    return {"volume": abs(float(np.einsum("ij,ij->", a, np.cross(b, c)))) / 6.0,
            "bbox": [V.min(axis=0).round(4).tolist(), V.max(axis=0).round(4).tolist()]}


def nozzle_of(p):
    try:
        return float(json.loads(p["printer"]).get("nozzle", 0.4))
    except (ValueError, TypeError, KeyError):
        return 0.4


def engine_mb(cells):
    try:
        from .engines import get_engine
        return int(get_engine().estimate_mb(cells))
    except Exception:                                   # a solver that cannot load has its own problem line
        return int(200 + cells * 0.008)


def estimate(p, settings, volume):
    """Size of the grid before anything is voxelised: {cells, cell_mm, memory_mb, min_member_mm, pad_mm}."""
    cell = settings["cell"] or (volume / QUALITY[settings["quality"]]) ** (1.0 / 3.0)
    cells = int(round(volume / cell ** 3))
    nozzle = nozzle_of(p)
    member = settings["min_member"] or max(3 * cell, 2 * nozzle)
    pad = min(member, max(1.25 * cell, 2 * nozzle)) if settings["pad"] is None else settings["pad"]
    return {"cells": cells, "cell_mm": round(cell, 4), "memory_mb": engine_mb(cells),
            "min_member_mm": round(member, 4), "pad_mm": round(pad, 4)}


def inspect(m, con, p, cfg):
    """Everything that stands between a study and a run, without any heavy work.
    -> {part, version (rows or None), mesh, volume, bbox, status {id: (..)}, estimate, problems [text], warnings [text]}"""
    out = {"part": None, "version": None, "mesh": None, "volume": None, "bbox": None, "status": {}, "estimate": None,
           "problems": [], "warnings": [], "regions": {}}
    problems, st = out["problems"], cfg["settings"]
    try:
        part, ver = resolve_body_version(m, con, p, cfg["design"])
        mesh = load_mesh(m, ver)
    except (SimError, OSError, ValueError) as ex:
        problems.append(f"Design space: {ex}")
        out["status"] = {it["id"]: ("lost", None) for it, _ in face_items(cfg)}
        return out
    out.update(part=part, version=ver, mesh=mesh)
    out["status"] = anchor_status(m, cfg, ver)
    V, T, _ = mesh_arrays(mesh)
    out.update(measure(V, T))
    if not out["volume"] > 1e-6:
        problems.append("Design space: the part is not a solid with a volume.")
        return out

    if not cfg["supports"]:
        problems.append("Add a support: without one the part would fly away.")
    loads = [ld for c in cfg["cases"] for ld in c["loads"]]
    if not loads:
        problems.append("Add a load (force, pressure, torque, mass or own weight).")
    for c in cfg["cases"]:
        if loads and not c["loads"]:
            problems.append(f"{c['name']}: it has no load (add one or delete the case).")
    if loads and not any(c["weight"] > 0 and c["loads"] for c in cfg["cases"]):
        problems.append("Every load case has weight 0: give at least one a weight above 0.")
    for it, _ in face_items(cfg):
        status = out["status"][it["id"]][0]
        if status == "empty":
            problems.append(f"{it['name']}: pick its faces first.")
        elif status in ("weak", "lost"):
            problems.append(f"{it['name']}: its geometry {'is gone' if status == 'lost' else 'changed too much'} since it was "
                            f"picked. Pick the faces again.")

    def now(it):
        status, new = out["status"].get(it["id"], ("lost", None))
        return set() if status in ("weak", "lost", "empty") else {f["id"] for f in (new or it["faces"])}

    fixed = set().union(*[now(s) for s in cfg["supports"]]) if cfg["supports"] else set()
    for ld in loads:
        if ld["kind"] != "weight" and now(ld) & fixed:
            problems.append(f"{ld['name']}: acts on a face that is also supported.")
    for r in cfg["regions"]:
        if r["source"] == "part":
            try:
                out["regions"][r["id"]] = resolve_body_version(m, con, p, {"part": r["part"], "version": r["version"]})
            except SimError as ex:
                problems.append(f"{r['name']}: {ex}")

    est = out["estimate"] = estimate(p, st, out["volume"])
    lim = limits()
    if est["cells"] > lim["max_cells"]:
        problems.append(f"Too big: about {est['cells']} cells (limit {lim['max_cells']}). Use a coarser quality or a larger cell.")
    elif est["memory_mb"] > lim["mem_mb"]:
        problems.append(f"Too big: about {est['memory_mb']} MB of memory (limit {lim['mem_mb']} MB). Use a coarser quality.")
    if est["cells"] < 100:
        problems.append(f"Only about {est['cells']} cells: use a smaller cell size or a finer quality.")
    member, cell = st["min_member"], est["cell_mm"]        # the automatic size is 3 real cells or more: only check a set one
    if member and member < (2 - 1e-6) * cell:
        problems.append(f"Smallest member {member:.2f} mm is below 2 cells ({2 * cell:.2f} mm): make it larger or use a finer quality.")
    elif member and member < (3 - 1e-3) * cell:
        out["warnings"].append(f"Smallest member {member:.2f} mm is below 3 cells ({3 * cell:.2f} mm): thin members may come out rough.")
    if st["target"]["mode"] == "mass":
        full = out["volume"] * materials.resolve(st["material"])["density"] / 1000.0
        frac = st["target"]["mass_g"] / full if full > 0 else 0
        if not 0.02 <= frac <= 0.9:
            problems.append(f"Target mass {st['target']['mass_g']:g} g is {frac * 100:.0f}% of the full design space "
                            f"({full:.1f} g): choose between 2% and 90%.")
    try:
        from .engines import get_engine
        eng = get_engine()
        ok, msg = eng.available()
        if not ok:
            problems.append(f"The solver is not available: {msg}")
        elif est["cells"] > eng.caps["max_cells"]:
            problems.append(f"About {est['cells']} cells is too many for the solver (at most {eng.caps['max_cells']}).")
    except ImportError as ex:
        problems.append(f"The solver is not installed: {ex}")
    return out


def make_snapshot(m, con, p, study, cfg):
    """The immutable description of one run. Raises GenStudyError (with .problems) when the study is not ready.
    -> (snapshot, [(item id, new anchors)] for items that moved with a rebuild)"""
    info = inspect(m, con, p, cfg)
    if info["problems"]:
        raise GenStudyError("The study is not ready to run:\n- " + "\n- ".join(info["problems"]), info["problems"])
    part, ver, st = info["part"], info["version"], info["status"]
    moved = [(iid, new) for iid, (_, new) in st.items() if new is not None]

    def plain(it):
        status, new = st[it["id"]]
        out = {k: v for k, v in it.items() if k not in ("faces", "version_id")}
        out["faces"], out["anchor"] = [f["id"] for f in (new or it["faces"])], status
        return out

    regions = []
    for r in cfg["regions"]:
        if r["source"] == "faces":
            regions.append(plain(r))
        else:
            rp, rv = info["regions"][r["id"]]
            regions.append({**r, "part_id": rp["id"], "part_name": rp["name"], "version_id": rv["id"], "version_num": rv["num"]})
    cases = []
    for c in cfg["cases"]:
        loads = [plain(ld) if ld["kind"] != "weight" else {k: v for k, v in ld.items() if k != "version_id"} for ld in c["loads"]]
        cases.append({"id": c["id"], "name": c["name"], "weight": c["weight"], "loads": loads})
    settings = dict(cfg["settings"])
    est = info["estimate"]
    mat = materials.resolve(settings["material"])
    # min_member and pad stay null when automatic: voxel.py resolves them from the cell of the grid it really makes
    settings["nozzle"] = nozzle_of(p)
    snap = {"study": {"id": study["id"], "name": study["name"]},
            "design": {"part": part["slug"], "part_id": part["id"], "part_name": part["name"], "version_id": ver["id"],
                       "version_num": ver["num"], "pinned": cfg["design"]["version"] != "latest",
                       "volume": round(info["volume"], 3), "bbox": info["bbox"]},
            "regions": regions, "supports": [plain(s) for s in cfg["supports"]], "cases": cases, "material": mat,
            "settings": settings, "estimate": est, "warnings": info["warnings"], "created": time.time()}
    return snap, moved


def apply_moved(cfg, moved, version_id):
    """Keep the re-matched anchors after a rebuild."""
    by_id = dict(moved)
    for it, _ in face_items(cfg):
        if it["id"] in by_id:
            it["faces"], it["version_id"] = by_id[it["id"]], version_id


# ---------------------------------------------------------------------- json
def item_json(it, status):
    """face_ids are the stored ones (on version_id, so the object can be sent back); face_ids_now are on the current version."""
    out = {k: v for k, v in it.items() if k != "faces"}
    if "faces" not in it:
        return out
    st, new = status.get(it["id"], ("lost", None))
    if it.get("kind") == "weight":
        out.update(face_ids=[], face_ids_now=[], status="exact")
        return out
    out["face_ids"] = [f["id"] for f in it["faces"]]
    out["face_ids_now"] = [] if st == "lost" else [f["id"] for f in (new or it["faces"])]
    out["area"] = round(sum(f.get("geom", {}).get("area", 0) for f in it["faces"]), 3)
    out["status"] = st
    return out


def config_json(cfg, status):
    return {"design": cfg["design"], "settings": cfg["settings"],
            "regions": [item_json(r, status) if r["source"] == "faces" else dict(r) for r in cfg["regions"]],
            "supports": [item_json(s, status) for s in cfg["supports"]],
            "cases": [{**c, "loads": [item_json(ld, status) for ld in c["loads"]]} for c in cfg["cases"]]}


def run_brief(r):
    summ = json.loads(r["summary"]) if r["summary"] else {}
    snap = json.loads(r["snapshot"])
    return {"n": r["n"], "kind": r["kind"], "verify": snap.get("verify"), "status": r["status"], "created": r["created"], "started": r["started"], "finished": r["finished"],
            "error": r["error"], "timings": json.loads(r["timings"]) if r["timings"] else None,
            "progress": json.loads(r["progress"]) if r["progress"] else None,
            "version_id": snap["design"]["version_id"], "version_num": snap["design"]["version_num"],
            "quality": snap["settings"]["quality"], "cases": len(snap["cases"]),
            **{k: summ.get(k) for k in ("safety_factor", "meets_target", "mass_g", "volume_mm3", "method", "approximate",
                                        "full_design_safety_factor")}}


def study_json(m, con, p, row, full=True):
    cfg = load_config(row["config"])
    runs = con.execute("SELECT * FROM gen_runs WHERE study_id=? ORDER BY n DESC", (row["id"],)).fetchall()
    design = [r for r in runs if r["kind"] == "design"]          # a verify run never takes the place of a design result
    verify = next((r for r in runs if r["kind"] == "verify"), None)
    out = {"id": row["id"], "project": p["slug"], "project_id": p["id"], "name": row["name"], "created": row["created"],
           "updated": row["updated"], "last_run": run_brief(design[0]) if design else None,
           "last_verify": run_brief(verify) if verify else None}
    done = next((r for r in design if r["status"] == "done"), None)
    out["last_done"] = run_brief(done) if done else None
    info = inspect(m, con, p, cfg)
    part, ver = info["part"], info["version"]
    changed = bool(done) and ver is not None and json.loads(done["snapshot"])["design"]["version_id"] != ver["id"]
    out["design_info"] = None if ver is None else {
        "part": part["slug"], "name": part["name"], "version_id": ver["id"], "version_num": ver["num"],
        "mesh": f"/api/versions/{ver['id']}/mesh", "changed": changed,
        "volume_mm3": info["volume"] and round(info["volume"], 2), "bbox": info["bbox"]}
    out["part_changed"] = changed
    out["config"] = config_json(cfg, info["status"])
    out["estimate"], out["problems"], out["warnings"] = info["estimate"], info["problems"], info["warnings"]
    if full:
        out["runs"] = [run_brief(r) for r in runs[:MAX_RUNS_KEPT]]
    return out
