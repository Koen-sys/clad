"""Component library (contract 13): global, read-only reusable solids (motors, bearings, screws, rails ...).

A component has revisions (data/library/<id>/rev-<n>/: source.step, part.brep, mesh.json, thumb.png, meta.json, plus the
usual build outputs). Projects *use* a component as a part of kind 'library' (pinned to a revision; its version dirs are
copies of the revision's outputs, so assemblies, measuring, comments, asm check and simulations work unchanged), or reference
it from part code with `library("slug")` (server.libruntime; the BREP is copied into the build dir before the sandboxed build).

Read-only for agents: the agent tools at the bottom (library_search/get/measure/add) are the only library functions the
designer can reach, and /api/library writes are refused for service/agent requests by server.auth.authorize and again here.
"""
import difflib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import auth, libruntime, sandbox

log = logging.getLogger("clad.library")
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLAD_DATA", ROOT / "data")).resolve()
LIBDIR = DATA / "library"
TRASH_MINUTES = max(1, int(os.environ.get("CLAD_LIBRARY_TRASH_MINUTES", "30")))   # deleted components are purged after this long
READONLY_MSG = "library parts are read-only; place, measure or reference them (library(\"slug\") in another part's part.py)"
RESERVED_SLUGS = {"categories", "reseed", "new", "search", "folders", "move", "bulk-delete", "deleted"}
CATEGORIES = ["motor", "bearing", "fastener", "extrusion", "linear motion", "pulley", "electronics", "other"]
STEP_PY = '''from pathlib import Path
from build123d import *

# Library component: the uploaded STEP file, kept in its own coordinates (a multi-solid file stays one compound).
part = import_step(Path(__file__).parent / "source.step")
'''
TABLES = """
CREATE TABLE IF NOT EXISTS library_items(
  id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
  description TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', specs TEXT NOT NULL DEFAULT '[]',
  generic INTEGER NOT NULL DEFAULT 1, source_kind TEXT NOT NULL DEFAULT 'step', generator TEXT,
  creator_id INTEGER, creator_name TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, current_rev INTEGER NOT NULL DEFAULT 0, folder_id INTEGER);
CREATE TABLE IF NOT EXISTS library_folders(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent_id INTEGER REFERENCES library_folders(id), created_by INTEGER,
  created REAL NOT NULL, sort INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS library_revisions(
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES library_items(id) ON DELETE CASCADE, rev INTEGER NOT NULL,
  created REAL NOT NULL, creator_id INTEGER, creator_name TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  source_kind TEXT NOT NULL DEFAULT 'step', filename TEXT, solids INTEGER NOT NULL DEFAULT 1, faces INTEGER NOT NULL DEFAULT 0,
  volume REAL, bbox TEXT, stats TEXT, UNIQUE(item_id, rev));
"""
_seed_state = {"running": False, "error": None}


class LibraryError(ValueError):
    """A build problem caused by a library() call (unknown name ...): reported as the build error."""


def _app():
    from . import app as appmod
    return appmod


def folder_name_for(category):
    """'motor' -> 'Motors', 'linear motion' -> 'Linear motion', 'electronics' -> 'Electronics'."""
    c = re.sub(r"\s+", " ", str(category or "other").strip()) or "other"
    c = c[:1].upper() + c[1:]
    return c if " " in c or c.lower().endswith(("s", "other")) else c + "s"


def migrate(con):
    """Additive and idempotent: the tables, parts.library_ref / parts.library_rev, library_folders and library_items.folder_id.
    The first time folder_id is added (contract 15), every distinct category becomes a top-level folder holding its items."""
    con.executescript(TABLES)
    icols = [r[1] for r in con.execute("PRAGMA table_info(library_items)")]
    if "folder_id" not in icols:
        con.execute("ALTER TABLE library_items ADD COLUMN folder_id INTEGER")
        made = {}
        for r in con.execute("SELECT id, category FROM library_items ORDER BY id").fetchall():
            cat = (r["category"] if hasattr(r, "keys") else r[1]) or "other"
            iid = r["id"] if hasattr(r, "keys") else r[0]
            if cat not in made:
                nm = folder_name_for(cat)
                row = con.execute("SELECT id FROM library_folders WHERE parent_id IS NULL AND name=? COLLATE NOCASE", (nm,)).fetchone()
                made[cat] = (row[0] if row else con.execute(
                    "INSERT INTO library_folders(name, parent_id, created_by, created, sort) VALUES(?,?,?,?,?)",
                    (nm, None, None, time.time(), len(made))).lastrowid)
            con.execute("UPDATE library_items SET folder_id=? WHERE id=?", (made[cat], iid))
    if "deleted_at" not in icols:
        con.execute("ALTER TABLE library_items ADD COLUMN deleted_at REAL")
    # components deleted before the trash timer existed get the full period starting now
    con.execute("UPDATE library_items SET deleted_at=? WHERE deleted=1 AND deleted_at IS NULL", (time.time(),))
    cols = [r[1] for r in con.execute("PRAGMA table_info(parts)")]
    if "library_ref" not in cols:
        con.execute("ALTER TABLE parts ADD COLUMN library_ref INTEGER")
    if "library_rev" not in cols:
        con.execute("ALTER TABLE parts ADD COLUMN library_rev INTEGER")
    if "grp" not in cols:                       # agent-assigned tree group (NULL = ungrouped)
        con.execute("ALTER TABLE parts ADD COLUMN grp TEXT")
    LIBDIR.mkdir(parents=True, exist_ok=True)


def rev_dir(item_id, rev):
    return LIBDIR / str(item_id) / f"rev-{rev}"


def num(x, d=2):
    return round(float(x), d)


# ------------------------------------------------------------------ items
def slug_ok(slug):
    return bool(libruntime.SLUG_RE.match(slug or ""))


def unique_slug(con, base):
    base = re.sub(r"[^a-z0-9]+", "-", (base or "").lower()).strip("-")[:60] or "component"
    if base in RESERVED_SLUGS:
        base += "-1"
    slug, n = base, 2
    while con.execute("SELECT 1 FROM library_items WHERE slug=?", (slug,)).fetchone():
        slug, n = f"{base}-{n}", n + 1
    return slug


def item_row(con, slug, include_deleted=False):
    r = con.execute("SELECT * FROM library_items WHERE slug=?", (str(slug),)).fetchone()
    if not r and str(slug).isdigit():
        r = con.execute("SELECT * FROM library_items WHERE id=?", (int(slug),)).fetchone()
    if not r or (r["deleted"] and not include_deleted):
        raise HTTPException(404, f"no library component {slug!r}")
    return r


def rev_row(con, item, rev=None):
    r = con.execute("SELECT * FROM library_revisions WHERE item_id=? AND rev=?",
                    (item["id"], int(rev) if rev is not None else item["current_rev"])).fetchone()
    if not r:
        raise HTTPException(404, f"{item['slug']} has no revision {rev}")
    return r


def can_edit(item):
    p = auth.current()
    return bool(p) and not p["service"] and (p["is_admin"] or (item["creator_id"] is not None and item["creator_id"] == p["id"]))


def require_user():
    p = auth.current()
    if not p or p["service"]:
        raise HTTPException(403, "the component library can only be changed by a logged-in user")
    return p


def require_edit(item):
    require_user()
    if not can_edit(item):
        raise HTTPException(403, "only the creator of this component or an admin can change it")


def clean_specs(specs):
    out = []
    for s in (specs or [])[:40]:
        if not isinstance(s, dict):
            continue
        key = re.sub(r"\s+", "_", str(s.get("key", "")).strip())[:40]
        val = str(s.get("value", "")).strip()[:80]
        if key and val:
            out.append({"key": key, "value": val, "unit": str(s.get("unit", "")).strip()[:12]})
    return out


def clean_tags(tags):
    if isinstance(tags, str):
        tags = [t for t in re.split(r"[,\n]", tags)]
    return [t for t in dict.fromkeys(str(t).strip().lower()[:30] for t in (tags or [])) if t][:12]


def clean_category(c):
    return re.sub(r"\s+", " ", str(c or "other").strip().lower())[:40] or "other"


def spec_text(s):
    return f"{s['key']} {s['value']}{(' ' + s['unit']) if s.get('unit') else ''}"


def rev_json(r):
    bb = json.loads(r["bbox"]) if r["bbox"] else None
    return {"rev": r["rev"], "created": r["created"], "creator": r["creator_name"], "note": r["note"], "source": r["source_kind"],
            "filename": r["filename"], "solids": r["solids"], "faces": r["faces"], "volume_mm3": r["volume"], "bbox": bb,
            "size": [num(hi - lo) for lo, hi in zip(bb["min"], bb["max"])] if bb else None}


def item_json(con, it, detail=False, fm=None):
    fm = fm if fm is not None else folder_map(con)
    r = con.execute("SELECT * FROM library_revisions WHERE item_id=? AND rev=?", (it["id"], it["current_rev"])).fetchone()
    cur = rev_json(r) if r else None
    out = {"id": it["id"], "slug": it["slug"], "name": it["name"], "category": it["category"],
           "folder_id": it["folder_id"], "folder_path": folder_path(fm, it["folder_id"]), "deleted": bool(it["deleted"]), "deleted_at": it["deleted_at"], "purge_in_s": (max(0, round(it["deleted_at"] + 60 * TRASH_MINUTES - time.time())) if it["deleted"] and it["deleted_at"] else None),
           "description": it["description"],
           "tags": json.loads(it["tags"]), "specs": json.loads(it["specs"]), "generic": bool(it["generic"]),
           "source": it["source_kind"], "creator": it["creator_name"] or ("Clad starter set" if it["creator_id"] is None else ""),
           "created": it["created"], "updated": it["updated"], "rev": it["current_rev"], "revision": cur,
           "size": cur["size"] if cur else None, "solids": cur["solids"] if cur else None,
           "thumbnail": f"/api/library/{it['slug']}/thumbnail?rev={it['current_rev']}" if r and (rev_dir(it["id"], r["rev"]) / "thumb.png").exists() else None,
           "can_edit": can_edit(it)}
    if detail:
        out["revisions"] = [rev_json(x) for x in con.execute("SELECT * FROM library_revisions WHERE item_id=? ORDER BY rev DESC", (it["id"],))]
        out["used_in"] = used_in(con, it)
    return out


def used_in(con, it):
    """Projects (visible to the asker) that use this component: library parts and script parts whose latest build called library()."""
    visible = {p["id"]: p for p in auth.visible_projects(con.execute("SELECT * FROM projects").fetchall())}
    found = {}

    def add(pid, partrow, how, rev):
        if pid in visible:
            e = found.setdefault(pid, {"project": visible[pid]["slug"], "name": visible[pid]["name"], "parts": []})
            e["parts"].append({"part": partrow["slug"], "kind": how, "rev": rev})

    for r in con.execute("SELECT * FROM parts WHERE library_ref=?", (it["id"],)):
        add(r["project_id"], r, "library", r["library_rev"])
    seen = set()
    for v in con.execute("SELECT v.part_id, v.num, v.stats, pt.* , pt.id AS ptid FROM versions v JOIN parts pt ON pt.id=v.part_id "
                         "WHERE v.stats LIKE '%\"library\"%' AND v.pruned=0 AND pt.kind != 'library' ORDER BY v.num DESC"):
        if v["part_id"] in seen:
            continue
        seen.add(v["part_id"])
        for u in (json.loads(v["stats"] or "{}").get("library") or []):
            if u.get("slug") == it["slug"]:
                add(v["project_id"], v, "script", u.get("rev"))
    return list(found.values())


# ------------------------------------------------------------------ folders (contract 15)
def folder_map(con):
    return {r["id"]: r for r in con.execute("SELECT * FROM library_folders ORDER BY sort, name COLLATE NOCASE")}


def folder_path(fm, fid):
    """'Motors / NEMA' for a folder id ('' for None / unknown)."""
    names, seen = [], set()
    while fid is not None and fid in fm and fid not in seen:
        seen.add(fid)
        names.append(fm[fid]["name"])
        fid = fm[fid]["parent_id"]
    return " / ".join(reversed(names))


def descendants(fm, fid):
    out, todo = {fid}, [fid]
    while todo:
        cur = todo.pop()
        for f in fm.values():
            if f["parent_id"] == cur and f["id"] not in out:
                out.add(f["id"])
                todo.append(f["id"])
    return out


def resolve_folder(con, ref):
    """A folder reference (id, name, or 'A / B' / 'A/B' path; 'none'/'unsorted' = no folder) -> set of folder ids incl. subfolders,
    or the string 'none'. Raises HTTPException 404 when nothing matches."""
    fm = folder_map(con)
    r = str(ref).strip()
    if r.lower() in ("none", "unsorted"):
        return "none"
    if r.isdigit() and int(r) in fm:
        return descendants(fm, int(r))
    want = [x.strip().lower() for x in re.split(r"\s*[/>]\s*", r) if x.strip()]
    hits = []
    for fid in fm:
        names = [x.lower() for x in folder_path(fm, fid).split(" / ")]
        if want and names[-len(want):] == want:
            hits.append(fid)
    if not hits:
        raise HTTPException(404, f"no library folder {ref!r}")
    out = set()
    for h in hits:
        out |= descendants(fm, h)
    return out


def folder_json(fm, f, direct, total):
    p = auth.current()
    mine = bool(p) and not p["service"] and (p["is_admin"] or (f["created_by"] is not None and f["created_by"] == p["id"]))
    return {"id": f["id"], "name": f["name"], "parent_id": f["parent_id"], "path": folder_path(fm, f["id"]), "sort": f["sort"],
            "count": direct.get(f["id"], 0), "total": total, "can_edit": mine}


def clean_folder_name(n):
    n = re.sub(r"\s+", " ", str(n or "").strip())[:60]
    if not n:
        raise HTTPException(400, "folder name required")
    if "/" in n or ">" in n:
        raise HTTPException(400, "a folder name cannot contain / or >")
    return n


def folder_row(con, fid):
    r = con.execute("SELECT * FROM library_folders WHERE id=?", (fid,)).fetchone() if fid is not None else None
    if not r:
        raise HTTPException(404, f"no library folder {fid!r}")
    return r


def can_edit_folder(f):
    p = auth.current()
    return bool(p) and not p["service"] and (p["is_admin"] or (f["created_by"] is not None and f["created_by"] == p["id"]))


def check_sibling(con, name, parent_id, skip=None):
    for r in con.execute("SELECT id FROM library_folders WHERE parent_id IS ? AND name=? COLLATE NOCASE", (parent_id, name)):
        if r["id"] != skip:
            raise HTTPException(409, f"a folder named {name!r} already exists here")


def folder_for_category(con, category):
    """Find or create the top-level folder for a starter-set category (seeding)."""
    nm = folder_name_for(category)
    r = con.execute("SELECT id FROM library_folders WHERE parent_id IS NULL AND name=? COLLATE NOCASE", (nm,)).fetchone()
    if r:
        return r["id"]
    return con.execute("INSERT INTO library_folders(name, parent_id, created_by, created, sort) VALUES(?,?,?,?,?)",
                       (nm, None, None, time.time(), 99)).lastrowid


def references(con, it):
    """Every project that still refers to the component (any revision, any user): placed parts and library() calls in part code."""
    projects = {p["id"]: p for p in con.execute("SELECT * FROM projects")}
    found = {}
    for r in con.execute("SELECT project_id, slug FROM parts WHERE library_ref=?", (it["id"],)):
        found.setdefault(r["project_id"], set()).add(r["slug"])
    for v in con.execute("SELECT pt.project_id, pt.slug, v.stats FROM versions v JOIN parts pt ON pt.id=v.part_id "
                         "WHERE v.stats LIKE '%\"library\"%' AND pt.kind != 'library'"):
        if any(u.get("slug") == it["slug"] for u in (json.loads(v["stats"] or "{}").get("library") or [])):
            found.setdefault(v["project_id"], set()).add(v["slug"])
    return [{"project": projects[pid]["slug"], "name": projects[pid]["name"], "parts": sorted(ps)} for pid, ps in found.items() if pid in projects]


def purge_item(con, it):
    """Permanently remove a deleted component (the one code path for manual and automatic purging).
    Returns the list of projects that still use it (then nothing is removed), or [] when it was purged."""
    refs = references(con, it)
    if refs:
        return refs
    con.execute("DELETE FROM library_revisions WHERE item_id=?", (it["id"],))
    con.execute("DELETE FROM library_items WHERE id=?", (it["id"],))
    shutil.rmtree(LIBDIR / str(it["id"]), ignore_errors=True)
    return []


def purge_expired(db, now=None, minutes=None):
    """Purge components deleted more than TRASH_MINUTES ago. Components a project still uses are kept (as a manual purge does).
    Returns the purged slugs."""
    cutoff = (time.time() if now is None else now) - 60 * (TRASH_MINUTES if minutes is None else minutes)
    done = []
    with db() as con:
        for it in con.execute("SELECT * FROM library_items WHERE deleted=1 AND deleted_at IS NOT NULL AND deleted_at<=?", (cutoff,)).fetchall():
            if not purge_item(con, it):
                done.append(it["slug"])
    if done:
        log.info("library: purged %d component(s) deleted more than %d min ago", len(done), TRASH_MINUTES)
    return done


def start_purger(db, interval=60):
    def run():
        while True:
            time.sleep(interval)
            try:
                purge_expired(db)
            except Exception:
                log.exception("library trash purge failed")
    threading.Thread(target=run, name="library-trash", daemon=True).start()


# ------------------------------------------------------------------ search
def _hay(it, fm=None):
    specs = json.loads(it["specs"])
    return {"name": f"{it['name']} {it['slug']}".lower(), "tags": " ".join(json.loads(it["tags"])).lower(),
            "cat": (folder_path(fm, it["folder_id"]) if fm is not None else it["category"]).lower(), "spec": " ".join(f"{s['key']} {s['value']} {s['unit']}" for s in specs).lower(),
            "desc": it["description"].lower()}


def search_items(con, q="", folder=None, limit=None, deleted=False):
    """folder: a folder reference (see resolve_folder; subfolders included) or None for everything."""
    toks = [t for t in re.split(r"[^a-z0-9.]+", (q or "").lower()) if t]
    out = []
    fm = folder_map(con)
    ids = resolve_folder(con, folder) if folder not in (None, "") else None
    for it in con.execute("SELECT * FROM library_items WHERE deleted=? ORDER BY name COLLATE NOCASE", (1 if deleted else 0,)).fetchall():
        if ids == "none" and it["folder_id"] is not None:
            continue
        if isinstance(ids, set) and it["folder_id"] not in ids:
            continue
        h = _hay(it, fm)
        score = 0
        for t in toks:
            s = 0
            for field, w in (("name", 4), ("tags", 3), ("cat", 3), ("spec", 2), ("desc", 1)):
                v = h[field]
                if t in v or t in re.sub(r"[^a-z0-9.]", "", v):
                    s = max(s, w)
            if not s:
                score = -1
                break
            score += s
        if toks and score < 0:
            continue
        out.append((score, it))
    out.sort(key=lambda x: -x[0])
    items = [x[1] for x in out]
    return items[:limit] if limit else items


def close_matches(con, slug, n=5):
    names = [r["slug"] for r in con.execute("SELECT slug FROM library_items")]
    hits = difflib.get_close_matches(slug, names, n=n, cutoff=0.45)
    for it in search_items(con, slug.replace("-", " "), limit=n):
        if it["slug"] not in hits:
            hits.append(it["slug"])
    return hits[:n]


# ------------------------------------------------------------------ building a revision
def _run_thumb(out):
    try:
        sandbox.run(["server.library_thumb", str(out)], rw_dir=out, timeout=90, mem_mb=2048)
    except Exception:
        log.exception("library thumbnail failed")


def build_revision(item_id, rev, source, step_path=None):
    """Build rev-<rev> of an item in the sandbox (the normal build pipeline). Returns (stats, mesh). Raises HTTPException."""
    m = _app()
    out = rev_dir(item_id, rev)
    shutil.rmtree(out, ignore_errors=True)
    aux = None
    if step_path:
        aux = Path(tempfile.mkdtemp(prefix="clad-libaux-", dir=m._scratch_root()))
        shutil.copyfile(step_path, aux / "source.step")
    try:
        res = m.run_build(source, out, m.DEFAULT_PRINTER, aux)
    finally:
        if aux:
            shutil.rmtree(aux, ignore_errors=True)
    if not res["ok"]:
        shutil.rmtree(out, ignore_errors=True)
        err = (res.get("error") or "build failed").strip().splitlines()
        raise HTTPException(422, "could not build the component: " + (err[-1] if err else "build failed")[:300])
    if not (out / "source.step").is_file() and (out / "part.step").is_file():
        shutil.copyfile(out / "part.step", out / "source.step")        # generator: the STEP export is the source file
    _run_thumb(out)
    mesh = json.loads((out / "mesh.json").read_text())
    return res.get("stats") or {}, mesh


def _bbox_of(mesh):
    import numpy as np
    pts = np.asarray(mesh["positions"], dtype=float).reshape(-1, 3)
    return {"min": [num(v, 4) for v in pts.min(axis=0)], "max": [num(v, 4) for v in pts.max(axis=0)]}


def _insert_revision(con, item_id, rev, who, note, kind, filename, solids, stats, mesh):
    bb = _bbox_of(mesh)
    if stats.get("bbox_mm"):                       # exact (from the BREP), the tessellation is a few hundredths smaller
        bb = {"min": stats["bbox_mm"][0], "max": stats["bbox_mm"][1]}
    con.execute("INSERT INTO library_revisions(item_id, rev, created, creator_id, creator_name, note, source_kind, filename, solids,"
                " faces, volume, bbox, stats) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, rev, time.time(), who[0], who[1], note, kind, filename, solids, len(mesh["faces"]),
                 stats.get("volume_mm3"), json.dumps(bb), json.dumps(stats)))
    out = rev_dir(item_id, rev)
    (out / "meta.json").write_text(json.dumps({"rev": rev, "bbox": bb, "solids": solids, "faces": len(mesh["faces"]),
                                               "volume_mm3": stats.get("volume_mm3"), "source": kind, "filename": filename}))
    con.execute("UPDATE library_items SET current_rev=?, updated=? WHERE id=?", (rev, time.time(), item_id))


def _who():
    p = auth.current()
    if p and not p["service"]:
        return p["id"], (p["user"] or {}).get("name") or (p["user"] or {}).get("email") or ""
    return None, ""


def create_item(*, name, category="other", description, tags, specs, generic, source, kind, upload_path=None, filename=None,
                solids=1, generator=None, who=None, slug=None, note="First revision", folder_id=None):
    """Insert an item and build its first revision. On a failed build nothing is left behind."""
    m = _app()
    who = who or _who()
    with m.build_lock:
        with m.db() as con:
            slug = unique_slug(con, slug or name)
            cur = con.execute("INSERT INTO library_items(slug, name, category, description, tags, specs, generic, source_kind, generator,"
                              " creator_id, creator_name, created, updated, folder_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (slug, name, clean_category(category), description, json.dumps(clean_tags(tags)),
                               json.dumps(clean_specs(specs)), 1 if generic else 0, kind, generator, who[0], who[1],
                               time.time(), time.time(), folder_id))
            iid = cur.lastrowid
        try:
            stats, mesh = build_revision(iid, 1, source, upload_path)
            with m.db() as con:
                _insert_revision(con, iid, 1, who, note, kind, filename, solids, stats, mesh)
        except BaseException:
            with m.db() as con:
                con.execute("DELETE FROM library_items WHERE id=?", (iid,))
            shutil.rmtree(LIBDIR / str(iid), ignore_errors=True)
            raise
    with m.db() as con:
        return item_row(con, slug)


def add_revision(it, *, source, upload_path, filename, solids, note, kind="step"):
    m = _app()
    who = _who()
    with m.build_lock:
        with m.db() as con:
            rev = con.execute("SELECT COALESCE(MAX(rev), 0) + 1 FROM library_revisions WHERE item_id=?", (it["id"],)).fetchone()[0]
        try:
            stats, mesh = build_revision(it["id"], rev, source, upload_path)
        except BaseException:
            shutil.rmtree(rev_dir(it["id"], rev), ignore_errors=True)
            raise
        with m.db() as con:
            _insert_revision(con, it["id"], rev, who, note, kind, filename, solids, stats, mesh)
            if kind != it["source_kind"]:
                con.execute("UPDATE library_items SET source_kind=? WHERE id=?", (kind, it["id"]))
    with m.db() as con:
        return item_row(con, it["slug"])


# ------------------------------------------------------------------ seed set
def seed_missing(only=None):
    """Create the starter components that are missing (restores deleted ones). Returns the slugs created."""
    from . import library_seed
    m = _app()
    done = []
    for e in library_seed.SEED:
        if only and e["slug"] not in only:
            continue
        with m.db() as con:
            row = con.execute("SELECT * FROM library_items WHERE slug=?", (e["slug"],)).fetchone()
            if row and row["deleted"] and row["generator"] == e["slug"]:
                con.execute("UPDATE library_items SET deleted=0, deleted_at=NULL WHERE id=?", (row["id"],))
                done.append(e["slug"])
                continue
            if row:
                continue
        try:
            with m.db() as con:
                fid = folder_for_category(con, e["category"])
            create_item(name=e["name"], category=e["category"], folder_id=fid, description=e["description"], tags=e["tags"], specs=e["specs"],
                        generic=e.get("generic", True), source=library_seed.source(e), kind="generator", generator=e["slug"],
                        who=(None, "Clad starter set"), slug=e["slug"], note="Starter set")
            done.append(e["slug"])
        except Exception:
            log.exception("seeding %s failed", e["slug"])
    return done


def seed_async(only=None):
    if _seed_state["running"]:
        return False

    def run():
        try:
            seed_missing(only)
        finally:
            _seed_state["running"] = False
    _seed_state["running"] = True
    threading.Thread(target=run, name="library-seed", daemon=True).start()
    return True


def startup_seed():
    """Seed the starter set once, when the library has never held anything (CLAD_LIBRARY_SEED=0 turns it off)."""
    if os.environ.get("CLAD_LIBRARY_SEED", "1") == "0":
        return
    with _app().db() as con:
        if con.execute("SELECT 1 FROM library_items LIMIT 1").fetchone():
            return
    seed_async()


# ------------------------------------------------------------------ library() in part code
def prepare_build(source, outdir):
    """Parse part code for library() calls and copy the needed BREPs into the build dir. Returns [{slug, name, rev}]."""
    if "library" not in source:
        return []
    try:
        calls = libruntime.find_calls(source)
    except libruntime.LibraryCallError as ex:
        raise LibraryError(str(ex))
    used, seen = [], set()
    if not calls:
        return used
    with _app().db() as con:
        for slug, rev in calls:
            it = con.execute("SELECT * FROM library_items WHERE slug=?", (slug,)).fetchone()     # deleted ones still resolve
            if not it:
                near = close_matches(con, slug)
                raise LibraryError(f"library({slug!r}): no such component in the library"
                                   + (f". Close matches: {', '.join(near)}" if near else ". Search with `clad lib search`"))
            r = rev if rev is not None else it["current_rev"]
            row = con.execute("SELECT 1 FROM library_revisions WHERE item_id=? AND rev=?", (it["id"], r)).fetchone()
            src = rev_dir(it["id"], r) / "part.brep"
            if not row or not src.is_file():
                revs = [x[0] for x in con.execute("SELECT rev FROM library_revisions WHERE item_id=? ORDER BY rev", (it["id"],))]
                raise LibraryError(f"library({slug!r}, rev={rev}): no such revision (available: {', '.join(map(str, revs))})")
            shutil.copyfile(src, Path(outdir) / libruntime.brep_name(slug, rev))
            if (slug, r) not in seen:
                seen.add((slug, r))
                used.append({"slug": slug, "name": it["name"], "rev": r})
    return used


def cleanup_build(outdir):
    for f in Path(outdir).glob(libruntime.PREFIX + "*.brep"):
        f.unlink(missing_ok=True)


# ------------------------------------------------------------------ using a component in a project
def part_info(con, part, items=None):
    """The `library` field of part_json: None for ordinary parts. items: {id: library_items row} fetched in one go."""
    if part["kind"] != "library" or part["library_ref"] is None:
        return None
    it = items.get(part["library_ref"]) if items is not None else \
        con.execute("SELECT * FROM library_items WHERE id=?", (part["library_ref"],)).fetchone()
    if not it:
        return {"slug": None, "name": None, "rev": part["library_rev"], "latest_rev": None, "outdated": False, "deleted": True}
    return {"slug": it["slug"], "name": it["name"], "rev": part["library_rev"], "latest_rev": it["current_rev"],
            "outdated": part["library_rev"] < it["current_rev"], "deleted": bool(it["deleted"]), "generic": bool(it["generic"])}


COPY_FILES = ("part.py", "printer.json", "build.log", "part.step", "part.brep", "part.stl", "part.3mf", "mesh.json", "report.json",
              "result.json", "thumb.png", "view.bin.gz")


def _install_version(con, p, part, it, rev, num, message):
    """Copy a revision's outputs into the part's version dir and commit the version row."""
    m = _app()
    src = rev_dir(it["id"], rev)
    out = m.vdir(p["id"], part["id"], num)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    for name in COPY_FILES:
        if (src / name).is_file() and not (src / name).is_symlink():
            shutil.copyfile(src / name, out / name)
    r = rev_row(con, it, rev)
    stats = {**json.loads(r["stats"] or "{}"), "library": [{"slug": it["slug"], "name": it["name"], "rev": rev}]}
    return m.commit_version(con, p, part, num, message, {"stats": stats}, announce=False)


def _say(con, p, text, read):
    con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                " VALUES(?,?,?,?,?,?,?)", (p["id"], "system", text, "[]", None, 1 if read else 0, time.time()))


def add_to_project(ref, slug, *, rev=None, at=None, rot=None, name=None, by_agent=False):
    """Create a part of kind 'library' (+ an instance) in project `ref`. Returns {"part": part_json, "instance": instance_json}."""
    m = _app()
    from . import assembly
    t = {}
    for key, vals, names in (("at", at, ("tx", "ty", "tz")), ("rot", rot, ("rx", "ry", "rz"))):
        if vals is not None:
            if len(vals) != 3 or not all(isinstance(v, (int, float)) and abs(v) <= 1e6 for v in vals):
                raise HTTPException(400, f"{key} must be three numbers")
            t.update(zip(names, map(float, vals)))
    with m.build_lock:
        with m.db() as con:
            p = m.project_row(con, ref)
            it = item_row(con, slug)
            r = rev_row(con, it, rev)
            if not (rev_dir(it["id"], r["rev"]) / "mesh.json").is_file():
                raise HTTPException(409, "this component revision has no geometry")
            pname = (name or it["name"]).strip()[:80] or it["name"]
            part = m.create_part_row(con, p, pname, kind="library", slug=m.slugify(pname), instance=False)
            con.execute("UPDATE parts SET library_ref=?, library_rev=? WHERE id=?", (it["id"], r["rev"], part["id"]))
            part = con.execute("SELECT * FROM parts WHERE id=?", (part["id"],)).fetchone()
            try:
                _install_version(con, p, part, it, r["rev"], 1, f"Library: {it['name']} (revision {r['rev']})")
            except BaseException:
                shutil.rmtree(m.part_dir(p["id"], part["id"]), ignore_errors=True)
                raise
            wd = m.work_dir(p["slug"], part["slug"])
            wd.mkdir(parents=True, exist_ok=True)
            (wd / "part.py").write_text(
                f"# Library part (read-only): component {it['slug']!r} ({it['name']}), revision {r['rev']}.\n"
                "# It cannot be built or edited. Place it in the assembly, measure it, or reference it from another part:\n"
                f"#     tool = library({it['slug']!r})   # build123d Shape in the component's own coordinates\n")
            # an assembly is made of instances: parts that have none yet get one first (like STEP import)
            # (not the ones whose last instance was removed on purpose)
            for other in m.part_rows(con, p["id"]):
                if other["id"] != part["id"] and not other["unplaced"] and not con.execute(
                        "SELECT 1 FROM instances WHERE part_id=?", (other["id"],)).fetchone():
                    assembly.insert_instance(con, p, other)
            iid = assembly.insert_instance(con, p, part, name=pname, t=t)
            n_inst = con.execute("SELECT COUNT(*) FROM instances WHERE project_id=?", (p["id"],)).fetchone()[0]
            _say(con, p, f"Added library component {it['name']} (revision {r['rev']}) as part {part['slug']}; "
                         f"assembly has {n_inst} instance{'' if n_inst == 1 else 's'}", by_agent)
            irow = con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname, pt.kind AS pkind FROM instances i "
                               "JOIN parts pt ON pt.id=i.part_id WHERE i.id=?", (iid,)).fetchone()
            return {"part": m.part_json(con, p, part), "instance": assembly.instance_json(con, p, irow)}


def update_part(ref, part_ref):
    """User action: move a library part to the component's latest revision (a new version of the part)."""
    m = _app()
    with m.build_lock:
        with m.db() as con:
            p = m.project_row(con, ref)
            part = m.part_row(con, p, part_ref)
            if part["kind"] != "library" or part["library_ref"] is None:
                raise HTTPException(400, "not a library part")
            it = con.execute("SELECT * FROM library_items WHERE id=?", (part["library_ref"],)).fetchone()
            if not it or part["library_rev"] >= it["current_rev"]:
                raise HTTPException(409, "already on the latest revision")
            nxt = (con.execute("SELECT MAX(num) FROM versions WHERE part_id=?", (part["id"],)).fetchone()[0] or 0) + 1
            _install_version(con, p, part, it, it["current_rev"], nxt, f"Updated to revision {it['current_rev']}")
            con.execute("UPDATE parts SET library_rev=? WHERE id=?", (it["current_rev"], part["id"]))
            _say(con, p, f"Updated library part {part['slug']} to revision {it['current_rev']}", False)
            return m.part_json(con, p, m.part_row(con, p, part["id"]))


# ------------------------------------------------------------------ compact text for agents and the CLI
def face_lines(mesh, cap=12):
    faces = mesh["faces"]

    def g(v):
        return "[" + ",".join(f"{x:g}" for x in (round(float(a), 1) + 0.0 for a in v)) + "]"
    planes, cyls, other = {}, {}, {}
    for f in faces:
        t = f["type"]
        if t == "PLANE" and f.get("normal"):
            n = f["normal"]
            off = round(sum(a * b for a, b in zip(n, f["center"])), 1)
            planes.setdefault((tuple(round(x, 2) for x in n), off), []).append(f)
        elif t == "CYLINDER" and f.get("axis"):
            d = f["axis"]["dir"]
            sgn = -1 if (d[0] < -1e-6 or (abs(d[0]) < 1e-6 and (d[1] < -1e-6 or (abs(d[1]) < 1e-6 and d[2] < 0)))) else 1
            cyls.setdefault((f.get("radius"), tuple(round(sgn * x, 2) for x in d), bool(f.get("concave"))), []).append(f)
        else:
            other.setdefault((t, f.get("radius")), []).append(f)
    out = []
    for grp in sorted(planes.values(), key=lambda gp: -max(x["area"] for x in gp))[:6]:
        f = max(grp, key=lambda x: x["area"])
        out.append(f"face:{f['id']} plane A={f['area']:.0f} c={g(f['center'])} n={g(f['normal'])}" + (f" (+{len(grp) - 1} coplanar)" if len(grp) > 1 else ""))
    for k, grp in sorted(cyls.items(), key=lambda kv: -max(x["area"] for x in kv[1]))[:6]:
        f = max(grp, key=lambda x: x["area"])
        out.append(f"face:{f['id']} cyl r={f.get('radius', 0):g} {'hole' if k[2] else 'boss'}{' x%d' % len(grp) if len(grp) > 1 else ''} "
                   f"c={g(f['center'])} axis={g(f['axis']['dir'])}"
                   + (f" thread {f['thread']['label']}" if f.get("thread") else ""))
    for k, grp in sorted(other.items(), key=lambda kv: -max(x["area"] for x in kv[1]))[:2]:
        f = max(grp, key=lambda x: x["area"])
        out.append(f"face:{f['id']} {k[0].lower()}" + (f" r={k[1]:g}" if k[1] else "") + f" A={f['area']:.0f} c={g(f['center'])}")
    return out[:cap], len(faces)


def item_text(con, it, mesh_needed=True):
    r = rev_row(con, it)
    rj = rev_json(r)
    head = (f"{it['slug']} \"{it['name']}\" [{folder_path(folder_map(con), it['folder_id']) or 'Unsorted'}] {'generic' if it['generic'] else 'exact'} model, revision {it['current_rev']}"
            f"{', ' + str(rj['solids']) + ' solids' if rj['solids'] > 1 else ''}\n"
            f"bbox min {rj['bbox']['min']} max {rj['bbox']['max']} (size {' x '.join(f'{v:g}' for v in rj['size'])} mm)\n"
            f"specs: {', '.join(spec_text(s) for s in json.loads(it['specs'])) or 'none'}\n")
    if it["description"]:
        head += it["description"][:300] + "\n"
    lines, total = [], 0
    if mesh_needed:
        mesh = json.loads((rev_dir(it["id"], r["rev"]) / "mesh.json").read_text())
        lines, total = face_lines(mesh)
    tail = (f"faces ({total} total, main ones):\n  " + "\n  ".join(lines) + "\n" if lines else "") + \
        f"use: library(\"{it['slug']}\") in part code (origin as above), library_measure(\"{it['slug']}\", [\"face:3\", \"face:7\"]), library_add(\"{it['slug']}\")"
    text = head + tail
    return text if len(text) <= 1800 else text[:1780] + "..."


def search_text(con, q, folder=None, limit=15):
    fm = folder_map(con)
    try:
        items = search_items(con, q, folder)
    except HTTPException:
        return f"no folder {folder!r}. Folders: " + ", ".join(folder_path(fm, f) for f in fm)
    lines = []
    for it in items[:limit]:
        rj = con.execute("SELECT bbox FROM library_revisions WHERE item_id=? AND rev=?", (it["id"], it["current_rev"])).fetchone()
        size = ""
        if rj and rj["bbox"]:
            bb = json.loads(rj["bbox"])
            size = " x ".join(f"{hi - lo:.4g}" for lo, hi in zip(bb["min"], bb["max"]))
        specs = ", ".join(spec_text(s) for s in json.loads(it["specs"])[:3])
        lines.append(f"{it['slug']} | {it['name']} | {folder_path(fm, it['folder_id']) or 'Unsorted'} | {size} mm | {specs}")
    if not lines:
        return "no components match" + (f" {q!r}" if q else "") + ". Folders: " + (", ".join(folder_path(fm, f) for f in fm) or "none")
    head = f"{min(len(items), limit)} of {len(items)} component(s):\n" if len(items) > limit else ""
    return head + "\n".join(lines)


def _compact(d):
    if isinstance(d, dict):
        return {k: _compact(v) for k, v in d.items() if v is not None}
    return d


# ---- agent tools (designer): read and use only. There is no create/edit/delete function in this group, by design.
def tool_search(pid, inp):
    with _app().db() as con:
        return search_text(con, str(inp.get("query") or ""), inp.get("folder") or None), False


def tool_get(pid, inp):
    with _app().db() as con:
        try:
            return item_text(con, item_row(con, str(inp.get("slug") or "").strip().lower())), False
        except HTTPException as ex:
            near = close_matches(con, str(inp.get("slug") or ""))
            return f"{ex.detail}" + (f". Close matches: {', '.join(near)}" if near else ""), True


def tool_measure(pid, inp):
    from .designer import _parse_ref
    m = _app()
    refs = inp.get("refs") or []
    if not 1 <= len(refs) <= 2:
        return "give one or two refs", True
    try:
        sels = [_parse_ref(r) for r in refs]
        with m.db() as con:
            it = item_row(con, str(inp.get("slug") or "").strip().lower())
            r = rev_row(con, it)
        res = m._measure(rev_dir(it["id"], r["rev"]), m.MeasureIn(a=sels[0], b=sels[1] if len(sels) > 1 else None))
    except HTTPException as ex:
        return f"measure failed: {ex.detail}", True
    except ValueError as ex:
        return f"{ex} (use face:3, edge:7, vertex:2, point:x,y,z@face:3)", True
    s = json.dumps(_compact(res), ensure_ascii=False, separators=(",", ":"))
    return (s if len(s) <= 1500 else s[:1480] + "..."), False


def tool_add(pid, inp):
    try:
        res = add_to_project(pid, str(inp.get("slug") or "").strip().lower(), at=inp.get("at"), rot=inp.get("rot"),
                             name=inp.get("name") or None, by_agent=True)
    except HTTPException as ex:
        return f"library_add failed: {ex.detail}", True
    i = res["instance"]
    return (f"Added part `{res['part']['slug']}` (library, revision {res['part']['library']['rev']}) as instance #{i['id']} "
            f"\"{i['name']}\" at {i['at']} rot {i['rot']}, world bbox {i['bbox']['min']} .. {i['bbox']['max']}. "
            "It is read-only: move it with assembly_move, or measure it."), False


# ------------------------------------------------------------------ routes
class LibraryPatch(BaseModel):
    name: str | None = None
    folder_id: int | None = None          # null moves it to Unsorted (only when the key is sent)
    description: str | None = None
    tags: list[str] | str | None = None
    specs: list[dict] | None = None
    generic: bool | None = None


class FolderIn(BaseModel):
    name: str
    parent_id: int | None = None


class FolderPatch(BaseModel):
    name: str | None = None
    parent_id: int | None = None          # null = top level (only when the key is sent)


class MoveIn(BaseModel):
    slugs: list[str]
    folder_id: int | None = None


class BulkDeleteIn(BaseModel):
    slugs: list[str]
    permanent: bool = False


class AddIn(BaseModel):
    slug: str
    rev: int | None = None
    at: list[float] | None = None
    rot: list[float] | None = None
    name: str | None = None


def _json_field(value, default):
    if value in (None, ""):
        return default
    try:
        return json.loads(value) if isinstance(value, str) else value
    except json.JSONDecodeError:
        raise HTTPException(400, "specs and tags must be valid JSON")


def register(app, m):
    """Routes under /api/library and the project routes that use components. m = the server.app module."""
    MeasureIn = m.MeasureIn
    app.router.on_startup.append(lambda: start_purger(m.db))

    def stage_step(upload, tmp):
        fname, path = m.stage_upload(upload, tmp)
        info = m.inspect_step(path)
        return fname, path, info

    def folder_list(con):
        fm = folder_map(con)
        direct = {}
        for r in con.execute("SELECT folder_id, COUNT(*) FROM library_items WHERE deleted=0 AND folder_id IS NOT NULL GROUP BY folder_id"):
            direct[r[0]] = r[1]
        out = [folder_json(fm, f, direct, sum(direct.get(d, 0) for d in descendants(fm, f["id"]))) for f in fm.values()]
        return {"folders": out, "all": con.execute("SELECT COUNT(*) FROM library_items WHERE deleted=0").fetchone()[0],
                "unsorted": con.execute("SELECT COUNT(*) FROM library_items WHERE deleted=0 AND folder_id IS NULL").fetchone()[0],
                "deleted": con.execute("SELECT COUNT(*) FROM library_items WHERE deleted=1").fetchone()[0] if _is_admin() else 0}

    def _is_admin():
        p = auth.current()
        return bool(p and not p["service"] and p["is_admin"])

    @app.get("/api/library")
    def list_library(q: str = "", folder: str = "", deleted: int = 0):
        if deleted and not _is_admin():
            raise HTTPException(403, "only an admin can see deleted components")
        with m.db() as con:
            try:
                items = search_items(con, q, folder or None, deleted=bool(deleted))
            except HTTPException:
                items = []
                if folder:
                    raise
            fm = folder_map(con)
            return {"items": [item_json(con, it, fm=fm) for it in items], "seeding": _seed_state["running"]}

    @app.get("/api/library/folders")
    def list_folders():
        with m.db() as con:
            return folder_list(con)

    @app.post("/api/library/folders", status_code=201)
    def create_folder(body: FolderIn):
        p = require_user()
        name = clean_folder_name(body.name)
        with m.db() as con:
            if body.parent_id is not None:
                folder_row(con, body.parent_id)
            check_sibling(con, name, body.parent_id)
            n = con.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM library_folders").fetchone()[0]
            fid = con.execute("INSERT INTO library_folders(name, parent_id, created_by, created, sort) VALUES(?,?,?,?,?)",
                              (name, body.parent_id, p["id"], time.time(), n)).lastrowid
            return next(f for f in folder_list(con)["folders"] if f["id"] == fid)

    @app.patch("/api/library/folders/{fid}")
    def patch_folder(fid: int, body: FolderPatch):
        require_user()
        with m.db() as con:
            f = folder_row(con, fid)
            if not can_edit_folder(f):
                raise HTTPException(403, "only the creator of this folder or an admin can change it")
            name, parent = f["name"], f["parent_id"]
            if body.name is not None:
                name = clean_folder_name(body.name)
            if "parent_id" in body.model_fields_set:
                parent = body.parent_id
                if parent is not None:
                    folder_row(con, parent)
                    if parent in descendants(folder_map(con), fid):
                        raise HTTPException(400, "a folder cannot be moved into itself or one of its subfolders")
            check_sibling(con, name, parent, skip=fid)
            con.execute("UPDATE library_folders SET name=?, parent_id=? WHERE id=?", (name, parent, fid))
            return next(x for x in folder_list(con)["folders"] if x["id"] == fid)

    @app.delete("/api/library/folders/{fid}")
    def delete_folder(fid: int, contents: str = "parent"):
        """Components are never deleted with a folder: contents=parent moves items and subfolders up one level, contents=unsorted
        moves the items to Unsorted and the subfolders to the top level."""
        require_user()
        if contents not in ("parent", "unsorted"):
            raise HTTPException(400, "contents must be 'parent' or 'unsorted'")
        with m.db() as con:
            f = folder_row(con, fid)
            if not can_edit_folder(f):
                raise HTTPException(403, "only the creator of this folder or an admin can change it")
            up = f["parent_id"]
            item_dest = up if contents == "parent" else None
            sub_dest = up if contents == "parent" else None
            moved = con.execute("SELECT COUNT(*) FROM library_items WHERE folder_id=?", (fid,)).fetchone()[0]
            for sub in con.execute("SELECT id, name FROM library_folders WHERE parent_id=?", (fid,)).fetchall():
                nm, n = sub["name"], 2
                while con.execute("SELECT 1 FROM library_folders WHERE parent_id IS ? AND name=? COLLATE NOCASE AND id!=?",
                                  (sub_dest, nm, sub["id"])).fetchone():
                    nm, n = f"{sub['name']} ({n})", n + 1
                con.execute("UPDATE library_folders SET parent_id=?, name=? WHERE id=?", (sub_dest, nm, sub["id"]))
            con.execute("UPDATE library_items SET folder_id=? WHERE folder_id=?", (item_dest, fid))
            con.execute("DELETE FROM library_folders WHERE id=?", (fid,))
        return {"deleted": fid, "moved_items": moved, "to": "parent" if contents == "parent" else "unsorted"}

    def _each(slugs, fn):
        """Apply fn(con, item) to the components the asker may change. Returns (done, denied, missing)."""
        done, denied, missing = [], [], []
        with m.db() as con:
            for slug in dict.fromkeys(slugs):
                try:
                    it = item_row(con, slug, include_deleted=True)
                except HTTPException:
                    missing.append(slug)
                    continue
                if not can_edit(it):
                    denied.append(slug)
                    continue
                fn(con, it)
                done.append(slug)
        return done, denied, missing

    def _result(done, denied, missing, **extra):
        if denied and not done:
            raise HTTPException(403, "you can only change components you added (or any, as an admin): " + ", ".join(denied))
        return {"done": done, "denied": denied, "missing": missing, **extra}

    @app.post("/api/library/move")
    def move_components(body: MoveIn):
        require_user()
        with m.db() as con:
            if body.folder_id is not None:
                folder_row(con, body.folder_id)
        done, denied, missing = _each(body.slugs, lambda con, it: con.execute(
            "UPDATE library_items SET folder_id=?, updated=? WHERE id=?", (body.folder_id, time.time(), it["id"])))
        return _result(done, denied, missing, folder_id=body.folder_id)

    @app.post("/api/library/bulk-delete")
    def bulk_delete(body: BulkDeleteIn):
        """Soft delete (hidden, projects keep working). permanent=true (admin, only for already deleted components) removes them
        for good unless a project still refers to one of their revisions."""
        require_user()
        if not body.permanent:
            def soft(con, it):
                con.execute("UPDATE library_items SET deleted=1, deleted_at=?, updated=? WHERE id=?", (time.time(), time.time(), it["id"]))
            done, denied, missing = _each(body.slugs, soft)
            return _result(done, denied, missing)
        if not _is_admin():
            raise HTTPException(403, "only an admin can delete components permanently")
        done, blocked, missing = [], [], []
        with m.db() as con:
            for slug in dict.fromkeys(body.slugs):
                try:
                    it = item_row(con, slug, include_deleted=True)
                except HTTPException:
                    missing.append(slug)
                    continue
                if not it["deleted"]:
                    blocked.append({"slug": slug, "name": it["name"], "reason": "not deleted yet", "projects": []})
                    continue
                refs = purge_item(con, it)
                if refs:
                    blocked.append({"slug": slug, "name": it["name"], "reason": "used by " + ", ".join(
                        f"{r['name']} ({', '.join(r['parts'])})" for r in refs), "projects": refs})
                    continue
                done.append(slug)
        return {"done": done, "blocked": blocked, "missing": missing, "denied": []}

    @app.post("/api/library/{slug}/restore")
    def restore_component(slug: str):
        if not _is_admin():
            raise HTTPException(403, "only an admin can restore deleted components")
        with m.db() as con:
            it = item_row(con, slug, include_deleted=True)
            fid = it["folder_id"] if it["folder_id"] in folder_map(con) else None
            con.execute("UPDATE library_items SET deleted=0, deleted_at=NULL, folder_id=?, updated=? WHERE id=?", (fid, time.time(), it["id"]))
            return item_json(con, item_row(con, slug), detail=True)

    @app.post("/api/library/reseed", status_code=202)
    def reseed():
        p = require_user()
        if not p["is_admin"]:
            raise HTTPException(403, "only an admin can re-seed the starter set")
        from . import library_seed
        with m.db() as con:
            have = {r["slug"] for r in con.execute("SELECT slug FROM library_items WHERE deleted=0")}
        missing = [e["slug"] for e in library_seed.SEED if e["slug"] not in have]
        started = seed_async() if missing else False
        return {"missing": missing, "started": started}

    @app.post("/api/library", status_code=201)
    def create_component(file: UploadFile = File(...), name: str = Form(""), category: str = Form(""),
                         description: str = Form(""), tags: str = Form(""), specs: str = Form("[]"), generic: str = Form("false"),
                         folder_id: str = Form("")):
        require_user()
        fid = int(folder_id) if folder_id.strip().isdigit() else None
        if fid is not None:
            with m.db() as con:
                folder_row(con, fid)
        tmp = Path(tempfile.mkdtemp(prefix="clad-libup-", dir=m._scratch_root()))
        try:
            fname, path, info = stage_step(file, tmp)
            nm = (name or Path(fname).stem.replace("_", " ")).strip()[:80]
            if not nm:
                raise HTTPException(400, "name required")
            it = create_item(name=nm, category="other", folder_id=fid, description=description.strip()[:2000],
                             tags=_json_field(tags, []) if tags.strip().startswith("[") else tags,
                             specs=_json_field(specs, []), generic=str(generic).lower() in ("1", "true", "yes", "on"),
                             source=STEP_PY, kind="step", upload_path=path, filename=fname, solids=info["solids"])
            with m.db() as con:
                return item_json(con, it, detail=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.get("/api/library/{slug}")
    def get_component(slug: str):
        with m.db() as con:
            return item_json(con, item_row(con, slug), detail=True)

    @app.get("/api/library/{slug}/summary")
    def component_summary(slug: str):
        with m.db() as con:
            it = item_row(con, slug)
            return {"slug": it["slug"], "text": item_text(con, it)}

    @app.patch("/api/library/{slug}")
    def patch_component(slug: str, body: LibraryPatch):
        with m.db() as con:
            it = item_row(con, slug)
            require_edit(it)
            sets = {}
            if body.name is not None:
                if not body.name.strip():
                    raise HTTPException(400, "name required")
                sets["name"] = body.name.strip()[:80]
            if "folder_id" in body.model_fields_set:
                if body.folder_id is not None:
                    folder_row(con, body.folder_id)
                sets["folder_id"] = body.folder_id
            if body.description is not None:
                sets["description"] = body.description.strip()[:2000]
            if body.tags is not None:
                sets["tags"] = json.dumps(clean_tags(body.tags))
            if body.specs is not None:
                sets["specs"] = json.dumps(clean_specs(body.specs))
            if body.generic is not None:
                sets["generic"] = 1 if body.generic else 0
            if sets:
                sets["updated"] = time.time()
                con.execute(f"UPDATE library_items SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), it["id"]))
            return item_json(con, item_row(con, slug), detail=True)

    @app.post("/api/library/{slug}/revisions", status_code=201)
    def replace_step(slug: str, file: UploadFile = File(...), note: str = Form("")):
        with m.db() as con:
            it = item_row(con, slug)
        require_edit(it)
        tmp = Path(tempfile.mkdtemp(prefix="clad-libup-", dir=m._scratch_root()))
        try:
            fname, path, info = stage_step(file, tmp)
            it = add_revision(it, source=STEP_PY, upload_path=path, filename=fname, solids=info["solids"],
                              note=(note.strip() or f"Replaced by {fname}")[:200])
            with m.db() as con:
                return item_json(con, it, detail=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.delete("/api/library/{slug}", status_code=204)
    def delete_component(slug: str):
        with m.db() as con:
            it = item_row(con, slug)
            require_edit(it)
            con.execute("UPDATE library_items SET deleted=1, deleted_at=?, updated=? WHERE id=?", (time.time(), time.time(), it["id"]))
        return JSONResponse(None, status_code=204)

    def _rev_dir(slug, rev):
        with m.db() as con:
            it = item_row(con, slug)
            return it, rev_dir(it["id"], rev_row(con, it, rev)["rev"])

    @app.get("/api/library/{slug}/mesh")
    def component_mesh(slug: str, rev: int | None = None):
        return FileResponse(_rev_dir(slug, rev)[1] / "mesh.json", media_type="application/json")

    @app.get("/api/library/{slug}/thumbnail")
    def component_thumb(slug: str, rev: int | None = None):
        f = _rev_dir(slug, rev)[1] / "thumb.png"
        if not f.is_file():
            raise HTTPException(404)
        return FileResponse(f, media_type="image/png", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/library/{slug}/step")
    def component_step(slug: str, rev: int | None = None):
        it, d = _rev_dir(slug, rev)
        f = d / "source.step" if (d / "source.step").is_file() else d / "part.step"
        if not f.is_file() or f.is_symlink():
            raise HTTPException(404)
        return FileResponse(f, media_type="application/step", filename=f"{it['slug']}.step")

    @app.post("/api/library/{slug}/measure")
    def component_measure(slug: str, body: MeasureIn, rev: int | None = None):
        return m._measure(_rev_dir(slug, rev)[1], body)

    # ---- using a component in a project (project routes: owner-checked by the middleware)
    @app.post("/api/projects/{ref}/library", status_code=201)
    def add_component(ref: str, body: AddIn):
        p = auth.current()
        return add_to_project(ref, body.slug.strip().lower(), rev=body.rev, at=body.at, rot=body.rot, name=body.name,
                              by_agent=bool(p and p["service"]))

    class PartToLibIn(BaseModel):
        name: str = ""
        folder_id: int | None = None
        description: str = ""

    @app.post("/api/projects/{ref}/parts/{part}/to-library", status_code=201)
    def part_to_library(ref: str, part: str, body: PartToLibIn):
        """User action: save the part's latest successful build as a new library component (never for agents)."""
        require_user()
        with m.db() as con:
            p = m.project_row(con, ref)
            pt = m.part_row(con, p, part)
            if pt["kind"] == "library":
                raise HTTPException(400, "this part already is a library component")
            src = None
            for v in m.visible_versions(con, pt["id"], desc=True):
                f = m.vdir_row(v) / "part.step"
                if f.is_file() and not f.is_symlink():
                    src = f
                    break
            if body.folder_id is not None:
                folder_row(con, body.folder_id)
        if src is None:
            raise HTTPException(400, "this part has no successful build to save")
        nm = (body.name or pt["name"]).strip()[:80]
        if not nm:
            raise HTTPException(400, "name required")
        tmp = Path(tempfile.mkdtemp(prefix="clad-libup-", dir=m._scratch_root()))
        try:
            path = tmp / f"{pt['slug']}.step"
            shutil.copyfile(src, path)
            info = m.inspect_step(path)
            it = create_item(name=nm, category="other", folder_id=body.folder_id, description=body.description.strip()[:2000],
                             tags=[], specs=[], generic=False, source=STEP_PY, kind="step", upload_path=path,
                             filename=f"{pt['slug']}.step", solids=info["solids"])
            with m.db() as con:
                return item_json(con, it, detail=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @app.post("/api/projects/{ref}/parts/{part}/library/update")
    def update_library_part(ref: str, part: str):
        p = auth.current()
        if not p or p["service"]:
            raise HTTPException(403, "updating to the latest revision is a user action")
        return update_part(ref, part)
