"""Print window (contract 23): tables, which parts get printed, the job's JSON and its files.
Files: data/projects/<pid>/prints/<job>/run-<n>/ (the slices of one run) and data/projects/<pid>/prints/cache/<hash>/."""
import json
import os
import re
import shutil
import time

from .. import assembly, springs

SCHEMA = """
CREATE TABLE IF NOT EXISTS print_prefs(
  part_id INTEGER PRIMARY KEY REFERENCES parts(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE, material TEXT, include INTEGER, qty INTEGER, single_qty INTEGER);
CREATE TABLE IF NOT EXISTS print_jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  part_id INTEGER, status TEXT NOT NULL, printer TEXT NOT NULL, nozzle TEXT NOT NULL, config TEXT NOT NULL,
  pending TEXT, result TEXT, progress TEXT, error TEXT, review TEXT NOT NULL DEFAULT 'none', review_note TEXT,
  review_at REAL, review_seen INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, finished REAL);
CREATE INDEX IF NOT EXISTS ix_print_jobs_project ON print_jobs(project_id);
"""
ACTIVE = ("queued", "slicing")
KEEP = 10
MAX_QTY = 99
MAX_PARTS = 120          # pieces in one job
MAX_INSTANCES = 500      # selected components in one job
REVIEW_TTL = 300


class PrintError(ValueError):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def env_int(name, default):
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def migrate(con):
    con.executescript(SCHEMA)


# ------------------------------------------------------------------ files
def prints_dir(m, pid):
    return m.DATA / "projects" / str(int(pid)) / "prints"


def job_dir(m, pid, jid):
    return prints_dir(m, pid) / str(int(jid))


def remove_job_files(m, pid, jid):
    d = job_dir(m, pid, jid)
    if d.is_dir() and not d.is_symlink():
        shutil.rmtree(d, ignore_errors=True)


def prune(m, pid):
    """Keep the newest KEEP jobs of a project (never a running one), and only the cached slices they use."""
    with m.db() as con:
        rows = con.execute("SELECT id, status, pending FROM print_jobs WHERE project_id=? ORDER BY id DESC", (pid,)).fetchall()
        old = [r["id"] for r in rows[KEEP:] if r["status"] not in ACTIVE and not r["pending"]]
        for i in old:
            con.execute("DELETE FROM print_jobs WHERE id=?", (i,))
        kept = con.execute("SELECT result, status, pending FROM print_jobs WHERE project_id=?", (pid,)).fetchall()
    for i in old:
        remove_job_files(m, pid, i)
    cache = prints_dir(m, pid) / "cache"
    if not cache.is_dir() or any(r["status"] in ACTIVE or r["pending"] for r in kept):
        return                                  # a running job may be about to use an entry
    used = set()
    for r in kept:
        used.update(json.loads(r["result"] or "{}").get("cache", []))
    for d in cache.iterdir():
        if d.name not in used:
            shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ what gets printed
def why_excluded(part, version, instances, in_assembly):
    """(reason or None, may the user switch it on)"""
    if version is None:
        return "no shape yet", False
    if part["kind"] == "library":
        return "library part", True
    if springs.spec_of(version) and re.search(r"\bcompression_spring\s*\(", version["source"] or ""):
        return "spring", True
    if part["slug"].startswith("ref-"):
        return "bought part", True
    if in_assembly and not instances:
        return "not in the assembly", True
    return None, True


def selected_instances(con, p, ids):
    """The instance rows of a selection (the print window's ~ids): 400 for nonsense, 404 for an id not in this project."""
    if not (isinstance(ids, list) and 0 < len(ids) <= MAX_INSTANCES
            and all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        raise PrintError(f"instances must be 1 to {MAX_INSTANCES} component ids")
    rows = {r["id"]: r for r in con.execute("SELECT * FROM instances WHERE project_id=? ORDER BY idx, id", (p["id"],))}
    if any(i not in rows for i in ids):
        raise PrintError("no such component in this project", 404)
    return [r for i, r in rows.items() if i in set(ids)]


def setup_parts(con, p, part_ref=None, instances=None):
    """[{part, part_id, name, group, qty, instances, include, why_excluded, material, size, version_id, num, flex}]"""
    parts = con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id", (p["id"],)).fetchall()
    if part_ref:
        parts = [x for x in parts if x["slug"] == part_ref or str(x["id"]) == str(part_ref)]
        if not parts:
            raise PrintError(f"no part {str(part_ref)[:60]!r} in this project", 404)
    insts = {}
    picked = None if instances is None else selected_instances(con, p, instances)
    for r in picked if picked is not None else con.execute("SELECT * FROM instances WHERE project_id=? ORDER BY idx, id", (p["id"],)):
        insts.setdefault(r["part_id"], []).append(r)
    prefs = {r["part_id"]: r for r in con.execute("SELECT * FROM print_prefs WHERE project_id=?", (p["id"],))}
    if picked is not None:
        parts = [x for x in parts if x["id"] in insts]
    out = []
    for part in parts:
        v, _ = assembly.version_dir(con, part["id"])
        mine = insts.get(part["id"], [])
        why, switchable = why_excluded(part, v, mine, bool(insts))
        pref = prefs.get(part["id"])
        include = why is None
        qty = len(mine) or 1
        if picked is not None:                           # selected: everything with a shape, as many as were picked
            include, why, qty = switchable, None if switchable else why, len(mine)
        elif part_ref:                                   # asked for by name: that part, whatever it is
            include, why = switchable, None if switchable else why
            qty = pref["single_qty"] if pref is not None and pref["single_qty"] is not None else 1
        else:
            if pref is not None and pref["include"] is not None and switchable:
                include = bool(pref["include"])
            if pref is not None and pref["qty"] is not None:
                qty = pref["qty"]
        size = None
        if v is not None:
            try:
                size = json.loads(v["stats"] or "{}").get("size_mm")
            except ValueError:
                pass
        flex = None
        if v is not None and mine and springs.spec_of(v):
            flex = springs.length_of(mine[0], v)
        out.append({"part": part["slug"], "part_id": part["id"], "name": part["name"], "group": part["grp"] or None,
                    "qty": qty if picked is not None else min(qty, MAX_QTY), "instances": len(mine), "include": include, "why_excluded": why,
                    "material": pref["material"] if pref else None, "size": size,
                    "version_id": v["id"] if v else None, "num": v["num"] if v else None, "flex": flex})
    return out


def public_part(x):
    return {k: v for k, v in x.items() if k not in ("part_id", "version_id", "num", "flex")}


def save_prefs(con, p, items, known_materials, part_ref=None, instances=None):
    """PUT prints/setup: [{part, material?, include?, qty?}] (only the given keys change). The single-part window
    (?part=, or a list naming one part of a project with several) keeps its own quantity and leaves `include` alone. For a selection of instances only the material is stored."""
    if not isinstance(items, list) or len(items) > 2000:
        raise PrintError("parts must be a list")
    rows = {x["part"]: x for x in setup_parts(con, p, instances=instances)}
    if instances is not None:
        items = [{k: v for k, v in it.items() if k in ("part", "material")} if isinstance(it, dict) else it for it in items]
    single = bool(part_ref) or (len(items) == 1 and len(rows) > 1)
    for it in items:
        if not isinstance(it, dict) or it.get("part") not in rows:
            raise PrintError(f"no part {str(it.get('part') if isinstance(it, dict) else it)[:60]!r} in this project", 404)
        x = rows[it["part"]]
        old = con.execute("SELECT * FROM print_prefs WHERE part_id=?", (x["part_id"],)).fetchone()
        material, include, qty, single_qty = ((old["material"], old["include"], old["qty"], old["single_qty"])
                                              if old else (None, None, None, None))
        if "material" in it:
            material = it["material"]
            if material is not None and material not in known_materials:
                raise PrintError(f"unknown material {str(material)[:60]!r}")
        if "include" in it and not single:
            include = None if it["include"] is None else int(bool(it["include"]))
        if "qty" in it:
            n = it["qty"]
            if n is not None and (isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_QTY):
                raise PrintError(f"quantity must be 0 to {MAX_QTY}")
            if single:
                single_qty = n
            else:
                qty = None if n == (x["instances"] or 1) else n          # None follows the assembly
        con.execute("INSERT INTO print_prefs(part_id, project_id, material, include, qty, single_qty) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(part_id) DO UPDATE SET material=excluded.material, include=excluded.include, "
                    "qty=excluded.qty, single_qty=excluded.single_qty",
                    (x["part_id"], p["id"], material, include, qty, single_qty))


# ------------------------------------------------------------------ job JSON
def expire_review(con, r):
    if r["review"] == "waiting" and time.time() - (r["review_at"] or 0) > REVIEW_TTL:
        con.execute("UPDATE print_jobs SET review='none' WHERE id=? AND review='waiting'", (r["id"],))
        return "none"
    return r["review"]


def parts_changed(con, cfg):
    for x in cfg.get("parts", []):
        v = con.execute("SELECT id FROM versions WHERE part_id=? ORDER BY num DESC LIMIT 1", (x["part_id"],)).fetchone()
        if not v or v["id"] != x["version_id"]:
            return True
    return False


def job_json(con, p, r):
    cfg, res = json.loads(r["config"]), json.loads(r["result"] or "{}")
    review = expire_review(con, r)
    chosen = res.get("chosen")
    var = (res.get("variants") or {}).get(chosen) or {}
    progress = json.loads(r["progress"] or "null") or {"done": 0, "total": 0, "text": ""}
    if r["status"] == "ready" and not r["pending"]:
        n = len(res.get("options", []))
        progress = {"done": n, "total": n, "text": "Ready"}
    name = None
    if r["status"] == "slicing" and not r["pending"] and var:
        progress = {**progress, "text": progress["text"] + " - first results below"}
    if r["status"] == "ready":
        many = len(res.get("materials", [])) > 1
        base = f"{p['slug']}" + (f"-{cfg['part']}" if cfg.get("part") else "-selection" if cfg.get("instances") else "")
        name = {"name": f"{base}-print.zip" if many else f"{base}.3mf", "zip": many}
    part = None
    if cfg.get("part"):
        part = cfg["part"]
    return {"id": r["id"], "status": r["status"], "progress": progress, "part": part, "printer": r["printer"],
            "instances": cfg.get("instances"), "one_plate": bool(cfg.get("one_plate")),
            "one_plate_failed": bool(res.get("one_plate_failed")),
            "bed": res.get("bed"), "enclosed": res.get("enclosed"), "nozzle": r["nozzle"],
            "materials": res.get("materials", []), "problems": res.get("problems", []),
            "warnings": res.get("warnings", []) + var.get("warnings", []), "options": res.get("options", []),
            "chosen": chosen, "plates": var.get("plates", []), "totals": var.get("totals"),
            "summary": var.get("summary"), "review": review, "review_note": r["review_note"],
            "revising": bool(r["pending"]), "parts_changed": parts_changed(con, cfg), "file": name,
            "error": r["error"], "created": r["created"]}
