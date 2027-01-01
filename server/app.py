"""Clad server: projects > parts > versions (builds) with comments/anchors; per-project assemblies of part instances."""
import asyncio
import base64
import collections
import json
import logging
import math
import os
import re
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import activity, anchors, asks, assembly, auth, batches, commentimages, compress, designer, designerstatus, guides, library, libtransfer, local, mates, mcp_server, printlist, projthumb, retention, sandbox, springs, tokens, transfer, usagelimits, viewmesh
from .gen import routes as genroutes
from .print import agent as printagent, routes as printroutes, store as printstore
from .printer import routes as printerroutes
from .render import routes as renderroutes
from .sim import routes as simroutes

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLAD_DATA", ROOT / "data")).resolve()
WORK = Path(os.environ.get("CLAD_WORK", ROOT / "work")).resolve()
BACKUP_DIR = Path(os.environ.get("CLAD_BACKUP_DIR", ROOT)).resolve()
WEB = ROOT / "web"
BUILD_TIMEOUT = int(os.environ.get("CLAD_BUILD_TIMEOUT", "120"))
BUILD_MEM_MB = int(os.environ.get("CLAD_BUILD_MEM_MB", "4096"))
MAX_IMPORT_MB = int(os.environ.get("CLAD_MAX_IMPORT_MB", "100"))
DEFAULT_PRINTER = {"name": "Generic FDM", "build_volume": [220, 220, 250], "nozzle": 0.4,
                   "layer": 0.2, "material": "PLA", "density": 1.24, "max_overhang_deg": 45}
DOWNLOADS = {"part.py": "text/x-python", "part.step": "application/step", "part.stl": "model/stl",
             "part.3mf": "model/3mf", "report.json": "application/json", "build.log": "text/plain"}
PLACEHOLDER = '''from build123d import *

# Placeholder: replace with your own design. Units mm, Z up, the part sits on z = 0.
size = 20

part = Box(size, size, size, align=(Align.CENTER, Align.CENTER, Align.MIN))
'''
IMPORT_PY = '''from pathlib import Path
from build123d import *

part = import_step(Path(__file__).parent / "source.step")%s
# sit on the bed for review: min Z = 0, centred in XY. The assembly instance puts it back at its STEP position
# (translation %s).
part = part.moved(Location((%r, %r, %r)))
'''

DATA.mkdir(parents=True, exist_ok=True)
WORK.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "clad.db"
build_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL, description TEXT DEFAULT '',
  printer TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS parts(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  slug TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'script', created REAL NOT NULL,
  idx INTEGER NOT NULL DEFAULT 0, UNIQUE(project_id, slug));
CREATE TABLE IF NOT EXISTS versions(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  part_id INTEGER REFERENCES parts(id) ON DELETE CASCADE,
  num INTEGER NOT NULL, message TEXT DEFAULT '', stats TEXT, created REAL NOT NULL,
  UNIQUE(part_id, num));
CREATE TABLE IF NOT EXISTS instances(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  part_id INTEGER NOT NULL REFERENCES parts(id) ON DELETE CASCADE, name TEXT NOT NULL,
  tx REAL NOT NULL DEFAULT 0, ty REAL NOT NULL DEFAULT 0, tz REAL NOT NULL DEFAULT 0,
  rx REAL NOT NULL DEFAULT 0, ry REAL NOT NULL DEFAULT 0, rz REAL NOT NULL DEFAULT 0,
  visible INTEGER NOT NULL DEFAULT 1, idx INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mates(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, alias TEXT, a_inst INTEGER NOT NULL, a_conn TEXT NOT NULL,
  b_inst INTEGER NOT NULL, b_conn TEXT NOT NULL, offset REAL NOT NULL DEFAULT 0, angle REAL NOT NULL DEFAULT 0,
  vals TEXT NOT NULL DEFAULT '[]', limits TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'ok',
  note TEXT NOT NULL DEFAULT '', created REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS comments(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  version_id INTEGER NOT NULL REFERENCES versions(id), author TEXT NOT NULL DEFAULT 'user',
  text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', selections TEXT NOT NULL,
  camera TEXT, snapshot TEXT, addressed_version INTEGER, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS comment_anchors(
  comment_id INTEGER NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
  version_id INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
  selections TEXT NOT NULL, match TEXT NOT NULL, PRIMARY KEY(comment_id, version_id));
CREATE TABLE IF NOT EXISTS replies(
  id INTEGER PRIMARY KEY, comment_id INTEGER NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
  author TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  author TEXT NOT NULL DEFAULT 'user', text TEXT NOT NULL, selections TEXT NOT NULL DEFAULT '[]',
  snapshot TEXT, version_id INTEGER, read_by_claude INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
"""


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def part_dir(pid, part_id):
    return DATA / "projects" / str(pid) / "parts" / str(part_id)


def vdir(pid, part_id, num):
    return part_dir(pid, part_id) / f"v{num}"


def vdir_row(v):
    return vdir(v["project_id"], v["part_id"], v["num"])


def work_dir(pslug, partslug):
    return WORK / pslug / partslug


# ------------------------------------------------------------------ migration (idempotent, runs at startup)
def backup_before_migration(tag="plates"):
    ts = time.strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"backup-pre-{tag}-{ts}"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(DATA, dest / "data")
    if WORK.exists():
        shutil.copytree(WORK, dest / "work", symlinks=True)
    print(f"clad: backed up data and work to {dest}", file=sys.stderr)


def migrate():
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=OFF")
        had_versions = con.execute("SELECT 1 FROM sqlite_master WHERE name='versions'").fetchone()
        legacy = bool(had_versions) and "part_id" not in [r[1] for r in con.execute("PRAGMA table_info(versions)")]
        if legacy and con.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
            backup_before_migration()
        has_plates = bool(con.execute("SELECT 1 FROM sqlite_master WHERE name IN ('plates','placements')").fetchone())
        if has_plates and con.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
            backup_before_migration("assembly")
        con.executescript(SCHEMA)
        con.execute("BEGIN")
        if legacy:
            con.execute("""CREATE TABLE versions_new(
              id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
              part_id INTEGER REFERENCES parts(id) ON DELETE CASCADE,
              num INTEGER NOT NULL, message TEXT DEFAULT '', stats TEXT, created REAL NOT NULL, UNIQUE(part_id, num))""")
            for p in con.execute("SELECT * FROM projects").fetchall():
                cur = con.execute("INSERT INTO parts(project_id, slug, name, kind, created, idx) VALUES(?,?,?,?,?,0)",
                                  (p["id"], p["slug"], p["name"], "script", p["created"]))
                con.execute("""INSERT INTO versions_new(id, project_id, part_id, num, message, stats, created)
                               SELECT id, project_id, ?, num, message, stats, created FROM versions WHERE project_id=?""",
                            (cur.lastrowid, p["id"]))
            con.execute("DROP TABLE versions")
            con.execute("ALTER TABLE versions_new RENAME TO versions")
        if "seen_by_claude" not in [r[1] for r in con.execute("PRAGMA table_info(comments)")]:
            con.execute("ALTER TABLE comments ADD COLUMN seen_by_claude INTEGER NOT NULL DEFAULT 0")
            con.execute("UPDATE comments SET seen_by_claude=1")
        if "edited" not in [r[1] for r in con.execute("PRAGMA table_info(comments)")]:
            con.execute("ALTER TABLE comments ADD COLUMN edited INTEGER NOT NULL DEFAULT 0")     # user edited it after sending
        # assembly: comments remember the instance and the world point they were made on
        ccols = [r[1] for r in con.execute("PRAGMA table_info(comments)")]
        if "instance_id" not in ccols:
            con.execute("ALTER TABLE comments ADD COLUMN instance_id INTEGER")
        if "world_point" not in ccols:
            con.execute("ALTER TABLE comments ADD COLUMN world_point TEXT")
        # parts.unplaced: the last instance was removed on purpose (library_add leaves it out). When the column is added,
        # a part without instances in a project that has some was removed: new parts get one there automatically
        if "unplaced" not in [r[1] for r in con.execute("PRAGMA table_info(parts)")]:
            con.execute("ALTER TABLE parts ADD COLUMN unplaced INTEGER NOT NULL DEFAULT 0")
            con.execute("UPDATE parts SET unplaced=1 WHERE project_id IN (SELECT project_id FROM instances) "
                        "AND id NOT IN (SELECT part_id FROM instances)")
        # build plates are gone: multi-part projects get one instance per placed part (at the origin), then drop them
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='placements'").fetchone():
            for p in con.execute("SELECT * FROM projects").fetchall():
                if con.execute("SELECT 1 FROM instances WHERE project_id=?", (p["id"],)).fetchone():
                    continue
                if con.execute("SELECT COUNT(*) FROM parts WHERE project_id=?", (p["id"],)).fetchone()[0] < 2:
                    continue
                for r in con.execute("SELECT pm.part_id, pt.name FROM placements pm JOIN plates pl ON pl.id=pm.plate_id "
                                     "JOIN parts pt ON pt.id=pm.part_id WHERE pl.project_id=? ORDER BY pl.idx, pm.id",
                                     (p["id"],)).fetchall():
                    assembly.insert_instance(con, p, {"id": r["part_id"], "name": r["name"]}, t={"tx": 0, "ty": 0, "tz": 0})
            con.execute("DROP TABLE IF EXISTS placements")
        con.execute("DROP TABLE IF EXISTS plates")
        if "ground" not in [r[1] for r in con.execute("PRAGMA table_info(instances)")]:
            con.execute("ALTER TABLE instances ADD COLUMN ground INTEGER NOT NULL DEFAULT 0")     # mates: fixed reference
        con.execute("CREATE INDEX IF NOT EXISTS ix_versions_part ON versions(part_id)")
        springs.migrate(con)                   # instances.flex (contract 18)
        printlist.migrate(con)                 # instances.printed, parts.print_override (contract 33)
        retention.migrate(con, vdir_row)       # versions.pruned/source (contract 9)
        tokens.migrate(con)                    # versions.tokens_*
        con.execute("COMMIT")
        # files: data/projects/<pid>/v* -> parts/<part_id>/, work/<slug>/* -> work/<slug>/<slug>/
        for p in con.execute("SELECT * FROM projects").fetchall():
            part = con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id LIMIT 1", (p["id"],)).fetchone()
            if not part:
                continue
            base = DATA / "projects" / str(p["id"])
            for old in list(base.glob("v[0-9]*")) + ([base / "last_failed"] if (base / "last_failed").exists() else []):
                dest = part_dir(p["id"], part["id"]) / old.name
                if old.is_dir() and not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old), str(dest))
            w = WORK / p["slug"]
            if part["slug"] == p["slug"] and (w / "part.py").is_file() and not (w / p["slug"] / "part.py").exists():
                tmp = w.parent / f".{p['slug']}.migrating"
                shutil.move(str(w), str(tmp))
                w.mkdir()
                shutil.move(str(tmp), str(w / p["slug"]))
    finally:
        con.close()


def sweep_orphans():
    """Startup cleanup (idempotent, only under data/projects): version dirs without a DB row. Build scopes survive a
    service restart, so leftovers are killed first; if one cannot be stopped, nothing is swept."""
    left = sandbox.stop_leftover_scopes()
    if left:
        logging.getLogger("clad").warning("build scopes still running (%s): skipping the orphan sweep", left)
        return 0
    root, n = DATA / "projects", 0
    if not root.is_dir():
        return 0
    with db() as con:
        known = {(r["project_id"], r["part_id"], r["num"]) for r in con.execute("SELECT project_id, part_id, num FROM versions")}
    for d in root.glob("*/parts/*/v[0-9]*"):
        try:
            pid, part_id, num = int(d.parts[-4]), int(d.parts[-2]), int(d.name[1:])
        except ValueError:
            continue
        if d.is_dir() and not d.is_symlink() and (pid, part_id, num) not in known:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


migrate()
app = FastAPI(title="Clad")
auth.init(db, DB_PATH, DATA, WORK, BACKUP_DIR)      # accounts: tables/columns, service token, secret key
app.add_middleware(auth.AuthMiddleware)              # login + project ownership for every /api route
app.include_router(auth.router)                      # registered first: designer.router's POST .../messages (images) wins
app.include_router(designer.router)
app.include_router(usagelimits.router)               # GET /api/claude/limits (contract 25)
app.router.on_startup.append(sweep_orphans)
app.router.on_startup.append(lambda: retention.prune_all(db, vdir_row))      # contract 9: once at startup (idempotent)


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "project"


def project_row(con, ref):
    if isinstance(ref, int) and not isinstance(ref, bool):     # an int is an id, never a slug (a project named "7")
        row = con.execute("SELECT * FROM projects WHERE id=?", (ref,)).fetchone()
    else:
        row = con.execute("SELECT * FROM projects WHERE id=? OR slug=?",
                          (int(ref) if str(ref).isdigit() else -1, str(ref))).fetchone()
    if not row:
        raise HTTPException(404, f"project {ref!r} not found")
    return row


def part_rows(con, pid):
    return con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id", (pid,)).fetchall()


def unique_part_slug(con, pid, base):
    slug, n = base, 2
    while con.execute("SELECT 1 FROM parts WHERE project_id=? AND slug=?", (pid, slug)).fetchone():
        slug, n = f"{base}-{n}", n + 1
    return slug


def create_part_row(con, p, name, kind="script", slug=None, instance=True, transform=None):
    """The one place that creates parts (API, STEP import, designer). Assembly: with `transform` (dict of tx..rz)
    an instance is created there; otherwise, when the project already has an assembly, one is added next to it
    unless instance=False."""
    slug = unique_part_slug(con, p["id"], slug or slugify(name))
    top = con.execute("SELECT MAX(idx) FROM parts WHERE project_id=?", (p["id"],)).fetchone()[0]
    idx = 0 if top is None else top + 1
    cur = con.execute("INSERT INTO parts(project_id, slug, name, kind, created, idx) VALUES(?,?,?,?,?,?)",
                      (p["id"], slug, name, kind, time.time(), idx))
    part =con.execute("SELECT * FROM parts WHERE id=?", (cur.lastrowid,)).fetchone()
    if transform is not None:
        assembly.insert_instance(con, p, part, t=transform)
    elif instance and assembly.has_instances(con, p["id"]):
        assembly.insert_instance(con, p, part)
    return part


def part_row(con, p, ref=None, create=False):
    """A part of project p by id or slug; None -> the default (first) part."""
    if ref is None:
        rows = part_rows(con, p["id"])
        if rows:
            return rows[0]
        if create:
            part = create_part_row(con, p, p["name"], slug=p["slug"])
            work_dir(p["slug"], part["slug"]).mkdir(parents=True, exist_ok=True)
            return part
        raise HTTPException(404, "project has no parts yet")
    row = None
    if not isinstance(ref, int) or isinstance(ref, bool):      # an int is an id, never a slug (like project_row)
        row = con.execute("SELECT * FROM parts WHERE project_id=? AND slug=?", (p["id"], str(ref))).fetchone()
    if not row and str(ref).isdigit():
        row = con.execute("SELECT * FROM parts WHERE project_id=? AND id=?", (p["id"], int(ref))).fetchone()
    if not row:
        raise HTTPException(404, f"part {ref!r} not found in project {p['slug']!r}")
    return row


def latest_version(con, part_id):
    return con.execute("SELECT * FROM versions WHERE part_id=? AND pruned=0 ORDER BY num DESC LIMIT 1", (part_id,)).fetchone()


def part_geom(v):
    if not v:
        return None
    try:
        return assembly.compute_geom(vdir_row(v))
    except Exception:
        return None


def version_json(v):
    return {"id": v["id"], "num": v["num"], "message": v["message"], "created": v["created"],
            "stats": json.loads(v["stats"] or "{}"), "tokens": tokens.row_tokens(v)}


def visible_versions(con, part_id, desc=False):
    """Versions of a part that still exist (pruned ones are hidden from every list)."""
    return con.execute("SELECT * FROM versions WHERE part_id=? AND pruned=0 ORDER BY num" + (" DESC" if desc else ""),
                       (part_id,)).fetchall()


def live_version(con, vid):
    """The version row, 404 when unknown, 410 when pruned (its files are gone)."""
    v = con.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
    if not v:
        raise HTTPException(404)
    if v["pruned"]:
        raise HTTPException(410, f"v{v['num']} was removed (only the original and the newest versions are kept)")
    return v


def build_failed(pid, part_id, last):
    """True when the part's last failed build is newer than `last` (its newest version row, or None). The row's time, not
    the version folder's: a picture or mesh written there later must not hide the failure."""
    try:
        t = (part_dir(pid, part_id) / "last_failed").stat().st_mtime
    except FileNotFoundError:
        return False
    return not last or t > last["created"]


def part_edit_counts(con, pid):
    """{part id: (edits on its versions, how many of them are open)}: the start page shows and confirms them."""
    return {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT v.part_id, COUNT(*), SUM(c.status='open') FROM comments c JOIN versions v ON v.id=c.version_id "
        "WHERE c.project_id=? GROUP BY v.part_id", (pid,))}


def project_rows(con, pid):
    """What the parts and instances of one project need, one query per kind (instead of a few per part and instance)."""
    mine = "(SELECT id FROM parts WHERE project_id=?)"
    versions = {}          # part id -> all its version rows by num, pruned ones included
    for v in con.execute(f"SELECT * FROM versions WHERE part_id IN {mine} ORDER BY part_id, num", (pid,)):
        versions.setdefault(v["part_id"], []).append(v)
    return {"versions": versions,
            "instances": dict(con.execute("SELECT part_id, COUNT(*) FROM instances WHERE part_id IN " + mine +
                                          " GROUP BY part_id", (pid,)).fetchall()),
            "library": {r["id"]: r for r in con.execute(
                "SELECT * FROM library_items WHERE id IN (SELECT library_ref FROM parts WHERE project_id=?)", (pid,))}}


def part_json(con, p, part, edits=None, rows=None):
    total, open_ = (part_edit_counts(con, p["id"]) if edits is None else edits).get(part["id"], (0, 0))
    rows = project_rows(con, p["id"]) if rows is None else rows
    all_rows = rows["versions"].get(part["id"], [])
    vers = [v for v in all_rows if v["pruned"] == 0]
    last = vers[-1] if vers else None
    status = "failed" if build_failed(p["id"], part["id"], last) else "ok" if last else "empty"
    if last and not (vdir_row(last) / "thumb.png").exists():
        projthumb.schedule_part(vdir_row(last))       # until it is there, the picture of an older version stands in
    thumb = None
    for v in reversed(vers):
        if (vdir_row(v) / "thumb.png").exists():
            thumb = f"/api/versions/{v['id']}/thumbnail"
            break
    g = part_geom(last)
    flex = springs.spec_of(last)
    return {**({"flex": flex} if flex else {}), "id": part["id"], "slug": part["slug"], "name": part["name"], "kind": part["kind"], "idx": part["idx"],
            "created": part["created"], "status": status, "thumbnail": thumb,
            "work_dir": str(work_dir(p["slug"], part["slug"])), "version_count": len(vers),
            "tokens_total": tokens.sum_tokens(all_rows), "edits": total, "open_edits": open_,
            "latest": version_json(last) if last else None,
            "mesh": f"/api/versions/{last['id']}/mesh" if last else None,
            "bbox": {"min": g["min"], "max": g["max"]} if g else None,
            "library": library.part_info(con, part, rows["library"]),
            "group": part["grp"] if "grp" in part.keys() else None,
            "not_printed": printlist.not_printed(part["kind"], part["slug"], part["print_override"], last),
            "instances": rows["instances"].get(part["id"], 0)}


def project_thumb_url(con, p, pj, asm, rows):
    """Iso thumbnail of the whole assembly (or of the single part). Current -> its URL; stale/missing -> render it in the
    background (projthumb) and return None for now (the caller falls back to a part thumbnail)."""
    items = [(i.get("geom_key") or i["version_id"], i["matrix"]) for i in asm["instances"] if i["visible"] and i["version_id"]]
    if not items:
        if asm["instances"] or len([x for x in pj if x["latest"]]) != 1:
            return None
        items = [(next(x for x in pj if x["latest"])["latest"]["id"], [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])]
    d = DATA / "projects" / str(p["id"])
    sig = projthumb.signature(items)
    if projthumb.current(d, sig):
        return f"/api/projects/{p['slug']}/thumbnail?s={sig}"
    try:
        if (d / "thumb.sig").read_text().strip() == "failed-" + sig:
            return None
    except OSError:
        pass
    jobs = []
    by_id = {str(v["id"]): v for vs in rows["versions"].values() for v in vs}
    for vid, M in items:
        vid, _, length = str(vid).partition(":")        # "id:length[~]" for a flexible part
        v = by_id.get(str(vid))
        if v and (vdir_row(v) / "mesh.json").is_file():
            jobs.append((springs.thumb_dir(vdir_row(v), length), M))
    projthumb.schedule(d, sig, jobs)
    return None


def project_json(con, p):
    parts = part_rows(con, p["id"])
    edits = part_edit_counts(con, p["id"])
    rows = project_rows(con, p["id"])
    pj = [part_json(con, p, x, edits, rows) for x in parts]
    vers = [v for v in rows["versions"].get(parts[0]["id"], []) if v["pruned"] == 0] if parts else []
    counts = dict(con.execute("SELECT status, COUNT(*) FROM comments WHERE project_id=? GROUP BY status",
                              (p["id"],)).fetchall())
    thumb = max((x for x in pj if x["thumbnail"]), key=lambda x: x["latest"]["created"], default=None)
    last = max([p["created"]] + [x["latest"]["created"] for x in pj if x["latest"]]
               + [r[0] or 0 for r in (con.execute("SELECT MAX(updated) FROM comments WHERE project_id=?", (p["id"],)).fetchone(),
                                      con.execute("SELECT MAX(created) FROM messages WHERE project_id=?", (p["id"],)).fetchone())])
    asm = assembly.assembly_json(con, p, rows)
    pthumb = project_thumb_url(con, p, pj, asm, rows) or (thumb["thumbnail"] if thumb else None)
    return {"id": p["id"], "name": p["name"], "slug": p["slug"], "description": p["description"],
            "host": auth.is_host(con, p), "name_auto": bool(p["name_auto"]),
            "printer": json.loads(p["printer"]), "created": p["created"], "comments": counts,
            "thumbnail": pthumb, "last_activity": last, "unread_for_user": 0,
            "versions": [version_json(v) for v in vers],      # versions of the default part (old API shape)
            "parts": pj, "assembly": asm}


# ------------------------------------------------------------------ presence
PRESENCE = {"last_seen": None, "activity": None, "activity_project": None, "activity_at": 0.0, "waiting": 0,
            "ready_until": 0.0, "reported": None,   # the watcher's last report (see report_ready)
            "gen": 0}                               # raised when waits in flight stop counting
CONNECTED_WINDOW = 120
ACTIVITY_TTL = 600
READY_TTL = 45          # a `ready` report counts this long; a watcher that stops reporting has died
_clock = time.monotonic
_ready_lock = threading.Lock()
_ready_timer = None
PROJECT_READY = {}      # slug -> (ready, until, timer): reports about one project's own session, over the global one
PROJECT_READY_MAX = 64


class PresenceIn(BaseModel):
    agent: str = "claude"
    project: str | None = None
    activity: str | None = None
    clear_activity: bool = False
    ready: bool | None = None        # from the process watching the host session: can it take a message right now?


def designer_ready():
    """The watcher says the host session is ready: it counts as connected and waiting. Used by presence_json and activity."""
    return _clock() < PRESENCE["ready_until"]


def report_ready(ready):
    global _ready_timer
    with _ready_lock:
        was = PRESENCE["reported"]
        if was and not designer_ready():
            was = None                          # the last "ready" ran out
        PRESENCE["ready_until"] = _clock() + READY_TTL if ready else 0.0
        PRESENCE["reported"] = ready
        changed = was is not ready
        if changed and not ready:               # gone at once: what its earlier calls and waits left behind is stale
            PRESENCE.update(last_seen=None, activity=None, activity_project=None, waiting=0, gen=PRESENCE["gen"] + 1)
            activity.drop_waits()
        if _ready_timer:
            _ready_timer.cancel()
        _ready_timer = None
        if ready:                               # open browsers hear about an expiry too
            _ready_timer = threading.Timer(READY_TTL + 0.1, expire_ready)
            _ready_timer.daemon = True
            _ready_timer.start()
    if changed:
        activity.presence_changed()


def expire_ready():
    with _ready_lock:
        if not PRESENCE["reported"] or designer_ready():
            return
        PRESENCE["reported"] = None
    activity.presence_changed()


def project_ready(slug):
    """True / False while a report about this project's session counts, else None."""
    e = PROJECT_READY.get(slug)
    return e[0] if e and _clock() < e[1] else None


def report_project_ready(slug, ready):
    with _ready_lock:
        was = project_ready(slug)
        old = PROJECT_READY.pop(slug, None)
        if old:
            old[2].cancel()
        while len(PROJECT_READY) >= PROJECT_READY_MAX:            # the oldest report goes
            PROJECT_READY.pop(next(iter(PROJECT_READY)))[2].cancel()
        timer = threading.Timer(READY_TTL + 0.1, expire_project_ready, (slug,))      # open browsers hear about the expiry
        timer.daemon = True
        PROJECT_READY[slug] = (ready, _clock() + READY_TTL, timer)
        timer.start()
    if was is not ready:
        activity.presence_changed(slug)


def expire_project_ready(slug):
    with _ready_lock:
        e = PROJECT_READY.get(slug)
        if not e or _clock() < e[1]:
            return
        del PROJECT_READY[slug]
    activity.presence_changed(slug)


def presence_json():
    now = time.time()
    ls = PRESENCE["last_seen"]
    waiting = PRESENCE["waiting"] > 0 or designer_ready()
    act = PRESENCE["activity"]
    if act and now - PRESENCE["activity_at"] > ACTIVITY_TTL:
        PRESENCE["activity"] = PRESENCE["activity_project"] = act = None
    return {"connected": waiting or (ls is not None and now - ls < CONNECTED_WINDOW),
            "last_seen": ls, "seconds_ago": round(now - ls, 1) if ls else None, "waiting": waiting,
            "activity": act, "activity_project": PRESENCE["activity_project"] if act else None}


@app.post("/api/presence")
def post_presence(body: PresenceIn):
    if body.project is not None and (auth.current() or {}).get("designer"):     # contract 39: the slug is in the body
        with db() as con:
            r = con.execute("SELECT owner_id FROM projects WHERE slug=?", (body.project,)).fetchone()
            if r and not auth.is_host(con, r):
                return presence_json()
    if body.ready is not None:                  # a report about the session, not a sign of life from it
        if body.project is None:
            report_ready(body.ready)
        elif 0 < len(body.project) <= 100:
            report_project_ready(body.project, body.ready)
        return presence_json()
    PRESENCE["last_seen"] = time.time()
    if body.clear_activity:
        PRESENCE["activity"] = PRESENCE["activity_project"] = None
    elif body.activity:
        PRESENCE.update(activity=body.activity, activity_project=body.project, activity_at=time.time())
    return presence_json()


@app.get("/api/presence")
def get_presence():
    return auth.scrub_presence({**presence_json(), "busy": activity.busy()})


# ------------------------------------------------------------------ projects
class ProjectIn(BaseModel):
    name: str
    description: str = ""
    printer: dict | None = None


class ProjectPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    printer: dict | None = None


LIGHT_PART = ("slug", "name", "group", "kind", "status", "thumbnail", "bbox", "instances", "open_edits", "edits", "version_count")


def light_project(p):
    """What the start page and the library's project picker use of project_json (contract 36)."""
    return {**{k: p[k] for k in ("id", "slug", "name", "description", "thumbnail", "last_activity", "comments")},
            "placed": len(p["assembly"]["instances"]),
            "parts": [{**{k: x[k] for k in LIGHT_PART}, "latest": bool(x["latest"])} for x in p["parts"]]}


@app.get("/api/projects")
def list_projects(light: bool = False):
    with db() as con:
        out = [project_json(con, p) for p in auth.visible_projects(con.execute("SELECT * FROM projects").fetchall())]
        out.sort(key=lambda p: p["last_activity"], reverse=True)
        return [light_project(p) for p in out] if light else out


def new_project(con, name, description="", printer=None):
    base, n = slugify(name), 2
    if base.isdigit():                       # an all-digit slug would read as another project's id
        base = f"project-{base}"[:60]
    slug = base
    while con.execute("SELECT 1 FROM projects WHERE slug=?", (slug,)).fetchone():
        slug, n = f"{base[:59 - len(str(n))].rstrip('-')}-{n}", n + 1          # at most 60 with the number
    printer = {**DEFAULT_PRINTER, **(printer or {})}
    cur = con.execute("INSERT INTO projects(name, slug, description, printer, created) VALUES(?,?,?,?,?)",
                      (name, slug, description, json.dumps(printer), time.time()))
    auth.on_project_created(con, cur.lastrowid)       # the owner
    return con.execute("SELECT * FROM projects WHERE id=?", (cur.lastrowid,)).fetchone()


@app.post("/api/projects", status_code=201)
def create_project(body: ProjectIn):
    with db() as con:
        return project_json(con, new_project(con, body.name, body.description, body.printer))


@app.get("/api/projects/{ref}")
def get_project(ref: str):
    with db() as con:
        return project_json(con, project_row(con, ref))


@app.patch("/api/projects/{ref}")
def patch_project(ref: str, body: ProjectPatch):
    with db() as con:
        p = project_row(con, ref)
        if body.name is not None:
            con.execute("UPDATE projects SET name=? WHERE id=?", (body.name, p["id"]))
        if body.description is not None:
            con.execute("UPDATE projects SET description=? WHERE id=?", (body.description, p["id"]))
        if body.printer is not None:
            printer = {**json.loads(p["printer"]), **body.printer}
            con.execute("UPDATE projects SET printer=? WHERE id=?", (json.dumps(printer), p["id"]))
        return project_json(con, project_row(con, p["id"]))


# ------------------------------------------------------------------ builds
class BuildIn(BaseModel):
    source: str
    message: str = ""
    addresses: list[int] = []          # comment ids this version addresses
    author: str = "claude"


def _limits():
    mem = BUILD_MEM_MB * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    resource.setrlimit(resource.RLIMIT_CPU, (BUILD_TIMEOUT + 30, BUILD_TIMEOUT + 60))
    os.setsid()


RESERVED = set(DOWNLOADS) | {"mesh.json", "result.json", "printer.json", "geom.json", "thumb.png", "part.brep", viewmesh.SIDECAR}


def link_aux(outdir, aux):
    """Copy the part's extra files (e.g. source.step) next to the version's part.py so Path(__file__) works.
    Copies, not symlinks: the sandbox only reaches the build's own dir (Landlock checks the resolved path)."""
    if not aux or not Path(aux).is_dir():
        return
    for f in Path(aux).iterdir():
        if f.is_file() and not f.is_symlink() and f.name not in RESERVED and not f.name.startswith("."):
            link = outdir / f.name
            if link.is_symlink() or link.exists():
                link.unlink()
            shutil.copyfile(f, link)


def run_build(source, outdir, printer, aux=None, on_line=None):
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "part.py").write_text(source)
    (outdir / "printer.json").write_text(json.dumps(printer))
    try:
        used = library.prepare_build(source, outdir)      # contract 13: library("slug") BREPs are copied into the build dir
    except library.LibraryError as ex:
        return {"ok": False, "error": str(ex), "log": ""}
    link_aux(outdir, aux)
    t0 = time.time()
    r = sandbox.run(["server.worker", str(outdir / "part.py"), str(outdir), str(outdir / "printer.json")],
                    rw_dir=outdir, timeout=BUILD_TIMEOUT, mem_mb=BUILD_MEM_MB, on_line=on_line)
    log = r.stdout + r.stderr
    sandbox.sanitize_dir(outdir)
    library.cleanup_build(outdir)
    (outdir / viewmesh.SIDECAR).unlink(missing_ok=True)     # only the server writes it, never part code
    if r.sandbox_error:
        (outdir / "build.log").write_text(log)
        return {"ok": False, "error": r.sandbox_error, "log": log[-5000:]}
    if r.timed_out:
        (outdir / "build.log").write_text(log + f"\nTIMEOUT after {BUILD_TIMEOUT}s")
        return {"ok": False, "error": f"Build timed out after {BUILD_TIMEOUT}s", "log": log[-5000:]}
    (outdir / "build.log").write_text(log)
    try:
        res = sandbox.read_json(outdir / "result.json", 4 * 1024 * 1024)
        if not isinstance(res, dict):
            raise ValueError("result.json is not an object")
        res = {k: res[k] for k in ("ok", "error", "stats") if k in res}
        if res.get("ok") and not (outdir / "mesh.json").is_file():
            raise ValueError("mesh.json missing")
    except Exception:
        res = {"ok": False, "error": "Worker crashed (out of memory or killed by the sandbox?)\n" + log[-3000:]}
    if res.get("ok"):
        try:
            viewmesh.build(outdir, _scratch_root())
        except Exception:                                   # never a reason to fail the build
            logging.getLogger("clad").exception("view mesh failed (the viewer gets the full mesh)")
    res["log"] = log[-5000:]
    res["seconds"] = round(time.time() - t0, 2)
    if used and res.get("ok"):
        res.setdefault("stats", {})["library"] = used      # the version records which component revisions it used
    return res


def commit_version(con, p, part, num, message, res, addresses=(), author="claude", announce=True, tok=(None,) * 4):
    out = vdir(p["id"], part["id"], num)
    mesh = json.loads((out / "mesh.json").read_text())
    try:
        src = (out / "part.py").read_text()
    except (OSError, UnicodeDecodeError):
        src = None
    cur = con.execute("INSERT INTO versions(project_id, part_id, num, message, stats, created, source, tokens_in,"
                      " tokens_out, tokens_cache_read, tokens_cache_write) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (p["id"], part["id"], num, message, json.dumps(res.get("stats", {})), time.time(), src, *tok))
    vid = cur.lastrowid
    moved = reanchor(con, part["id"], vid, mesh)
    mates.safe_after_build(con, p, part, mesh)        # mates: re-find reference geometry, re-solve the assembly
    springs.safe_after_build(con, p, part, mesh)      # springs: re-find their seats, new length
    for cid in addresses:
        c = con.execute("""SELECT c.* FROM comments c JOIN versions v ON v.id=c.version_id
                           WHERE c.id=? AND v.part_id=?""", (cid, part["id"])).fetchone()
        if c:
            con.execute("UPDATE comments SET status='addressed', addressed_version=?, updated=? WHERE id=?",
                        (num, time.time(), cid))
            con.execute("INSERT INTO replies(comment_id, author, text, created) VALUES(?,?,?,?)",
                        (cid, author, f"Addressed in v{num}" + (f": {message}" if message else ""), time.time()))
    if announce:
        label = f"{part['name']} " if len(part_rows(con, p["id"])) > 1 else ""
        con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (p["id"], "system", f"{label}v{num} built: {message}".rstrip(": ").rstrip(), "[]", vid, 1, time.time()))
    return vid, moved


def sync_work_source(p, part, source):
    f = work_dir(p["slug"], part["slug"]) / "part.py"
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists() or f.read_text() != source:
            f.write_text(source)
    except OSError:
        pass


@app.post("/api/projects/{ref}/versions", status_code=201)
@app.post("/api/projects/{ref}/parts/{part}/versions", status_code=201)
def create_version(ref: str, body: BuildIn, part: str | None = None):
    with building_part(ref, part):
        bt = activity.build_queued(ref, part)          # live activity: stage reporting around the build
        try:
            return _create_version(ref, body, part, bt)
        except BaseException as e:                     # any error after bt.begin must end the building state at once
            bt.abort(e)
            raise
        finally:
            bt.abort("build ended without a result")   # no-op when bt.done / bt.fail already ran


BUILDING = collections.Counter()          # part id -> builds of it queued or running (deleting such a part is refused)
_building_lock = threading.Lock()


@contextmanager
def building_part(ref, part):
    with db() as con:
        try:
            pid = part_row(con, project_row(con, ref), part)["id"]
        except HTTPException:
            pid = None                    # no such part (yet): nothing that could be deleted
    with _building_lock:
        BUILDING[pid] += 1
    try:
        yield
    finally:
        with _building_lock:
            BUILDING[pid] -= 1
            if not BUILDING[pid]:
                del BUILDING[pid]


def _create_version(ref, body, part, bt):
    with build_lock:
        with db() as con:
            p = project_row(con, ref)
            pt = part_row(con, p, part, create=True)
            if pt["kind"] == "library":
                raise HTTPException(409, library.READONLY_MSG)
            pid, printer = p["id"], json.loads(p["printer"])
            num = (con.execute("SELECT MAX(num) FROM versions WHERE part_id=?", (pt["id"],)).fetchone()[0] or 0) + 1
        out = vdir(pid, pt["id"], num)
        if out.exists():
            shutil.rmtree(out)
        bt.begin(num)
        try:
            return _build_and_commit(body, p, pt, pid, printer, num, out, bt)
        except BaseException:
            with db() as con:        # no row => no half-written output dir (a failed build is moved to last_failed instead)
                row = con.execute("SELECT 1 FROM versions WHERE part_id=? AND num=?", (pt["id"], num)).fetchone()
            if not row:
                shutil.rmtree(out, ignore_errors=True)
            raise


def _build_and_commit(body, p, pt, pid, printer, num, out, bt):
    res = run_build(body.source, out, printer, work_dir(p["slug"], pt["slug"]), on_line=bt.on_line)
    if not res["ok"]:
        bt.fail(res)
        fail = part_dir(pid, pt["id"]) / "last_failed"
        if fail.exists():
            shutil.rmtree(fail)
        out.rename(fail)
        return JSONResponse({"ok": False, "error": res.get("error"), "log": res.get("log")}, status_code=422)
    bt.stage("anchoring")
    tok = tokens.for_build(pid, p, getattr(bt, "prior_start", None))
    with db() as con:
        vid, moved = commit_version(con, p, pt, num, body.message, res, body.addresses, body.author, tok=tok)
    prune_part_safe(pt["id"])
    sync_work_source(p, pt, body.source)
    bt.done(num, vid, body.message)
    report = json.loads((out / "report.json").read_text())
    report.pop("overhangTris", None)
    return {"ok": True, "part": pt["slug"], "version": {"id": vid, "num": num}, "stats": res.get("stats"),
            "seconds": res.get("seconds"), "checks": report["checks"], "anchors": moved}


def prune_part_safe(part_id):
    try:
        with db() as con:
            retention.prune_part(con, part_id, vdir_row)
    except Exception:
        logging.getLogger("clad").exception("retention failed (part %s)", part_id)


MATCH_ORDER = ["exact", "moved", "weak", "lost"]


def worst_match(statuses):
    return max(statuses, key=MATCH_ORDER.index, default="exact")


def fingerprint_sels(con, p, v, sels, instance_id=None):
    """Fingerprint selections made on version row v; "part" selections get part/instance context (they may name other instances).
    A face/edge/vertex/point naming an instance other than instance_id is fingerprinted against that instance's part."""
    mesh, out = json.loads((vdir_row(v) / "mesh.json").read_text()), []
    for s in springs.safe_selections(con, p, sels, instance_id):
        if s.get("kind") != "part":
            iid = s.get("instance")
            s = {k: x for k, x in s.items() if k not in ("instance", "instanceName", "part", "partName", "version_id", "anchor")
                 or (k == "version_id" and iid is not None and iid != instance_id)}
            if iid is None or iid == instance_id or s.get("kind") not in ("face", "edge", "vertex", "point"):
                s.pop("version_id", None)
                out.append(anchors.fingerprint(s, mesh))
            else:
                out.append(fingerprint_foreign(con, p, v, mesh, s, iid))
            continue
        iid = s.get("instance", instance_id)
        row = con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname, pt.kind AS pkind FROM instances i JOIN parts pt ON pt.id=i.part_id "
                          "WHERE i.id=? AND i.project_id=?", (iid, p["id"])).fetchone() if iid is not None else None
        if iid is not None and not row:
            raise HTTPException(400, f"unknown instance {iid} in part selection")
        pt = row or con.execute("SELECT * FROM parts WHERE id=?", (v["part_id"],)).fetchone()
        pv = con.execute("SELECT * FROM versions WHERE part_id=? ORDER BY num DESC LIMIT 1", (pt["part_id"] if row else pt["id"],)).fetchone() or v
        m = mesh if pv["id"] == v["id"] else json.loads((vdir_row(pv) / "mesh.json").read_text())
        ctx = {"part": row["pslug"] if row else pt["slug"], "partName": row["pname"] if row else pt["name"],
               "volume": (json.loads(pv["stats"] or "{}")).get("volume_mm3")}
        if row:
            ij = assembly.instance_json(con, p, row)
            ctx.update(instance=row["id"], instanceName=row["name"])
            if ij.get("bbox"):
                ctx["worldBbox"] = [[round(x, 2) for x in ij["bbox"]["min"]], [round(x, 2) for x in ij["bbox"]["max"]]]
        out.append(anchors.fingerprint(s, m, ctx))
    return out


def fingerprint_foreign(con, p, v, mesh, sel, iid):
    """A non-part pick on another instance. Ids end up referring to the latest mesh of that instance's part
    (to v's mesh when it is the same part as v, so that it re-anchors with the comment)."""
    vid = sel.pop("version_id", None)
    row = con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname FROM instances i JOIN parts pt ON pt.id=i.part_id "
                      "WHERE i.id=? AND i.project_id=?", (iid, p["id"])).fetchone() if isinstance(iid, int) else None
    if not row:
        raise HTTPException(400, f"unknown instance {iid} in selection")
    if not isinstance(sel.get("id"), int) or sel["id"] < 0:
        raise HTTPException(400, f"bad selection: id {sel.get('id')!r}")
    target = v if row["part_id"] == v["part_id"] else latest_version(con, row["part_id"])
    src = con.execute("SELECT * FROM versions WHERE id=? AND part_id=? AND pruned=0",
                      (vid, row["part_id"])).fetchone() if isinstance(vid, int) else None
    src = src or target
    if not src:
        raise HTTPException(400, f"instance {iid} has no built version")
    load = lambda x: mesh if x["id"] == v["id"] else json.loads((vdir_row(x) / "mesh.json").read_text())
    m = load(src)
    out = anchors.fingerprint(sel, m)
    if sel["kind"] == "point":                  # keep the face too: the pick has to follow rebuilds of the other part
        out["geom"] = m["faces"][sel["id"]]
    status = "exact"
    if target and target["id"] != src["id"]:
        out, status = anchors.rematch(out, load(target))
    return {**out, "instance": row["id"], "instanceName": row["name"], "part": row["pslug"], "partName": row["pname"],
            "anchor": status}


def rematch_tagged(sel, mesh, mixed):
    """anchors.rematch; in comments with picks on other instances (mixed) every such pick, and every lost one, records its
    status in "anchor", so a loss is not forgotten when another part is rebuilt."""
    new, st = anchors.rematch(sel, mesh)
    if mixed:
        new = {k: x for k, x in new.items() if k != "anchor"}
        if st == "lost" or new.get("instance") is not None and new.get("kind") != "part":
            new["anchor"] = st
    return new, st


def rematch_part(sels, mesh, pslug):
    """Re-attach the selections that belong to part pslug; those of other parts stay as they are."""
    mixed, new, statuses = any("anchor" in s for s in sels), [], []
    for s in sels:
        if s.get("part") not in (None, pslug):      # another part of a multi-part selection
            new.append(s)
            statuses.append(s.get("anchor", "exact"))
            continue
        ns, st = rematch_tagged(s, mesh, mixed)
        new.append(ns)
        statuses.append(st)
    return new, worst_match(statuses)


def reanchor(con, part_id, vid, mesh):
    """Re-attach every comment of the part to the new version's geometry, and picks on this part in other parts' comments."""
    summary = {}
    part = con.execute("SELECT slug, project_id FROM parts WHERE id=?", (part_id,)).fetchone()
    pslug = part["slug"] if part else None
    for c in con.execute("""SELECT c.* FROM comments c JOIN versions v ON v.id=c.version_id
                            WHERE v.part_id=?""", (part_id,)).fetchall():
        prev = con.execute("""SELECT ca.selections FROM comment_anchors ca JOIN versions v ON v.id=ca.version_id
                              WHERE ca.comment_id=? ORDER BY v.num DESC LIMIT 1""", (c["id"],)).fetchone()
        new, worst = rematch_part(json.loads(prev["selections"] if prev else c["selections"]), mesh, pslug)
        con.execute("INSERT OR REPLACE INTO comment_anchors(comment_id, version_id, selections, match) VALUES(?,?,?,?)",
                    (c["id"], vid, json.dumps(new), worst))
        summary[c["id"]] = worst
    if not part:
        return summary
    for c in con.execute("""SELECT c.id FROM comments c JOIN versions v ON v.id=c.version_id
                            WHERE c.project_id=? AND v.part_id!=?""", (part["project_id"], part_id)).fetchall():
        row = con.execute("""SELECT ca.version_id, ca.selections, ca.match FROM comment_anchors ca JOIN versions v ON v.id=ca.version_id
                             WHERE ca.comment_id=? ORDER BY v.num DESC LIMIT 1""", (c["id"],)).fetchone()
        sels = json.loads(row["selections"]) if row else []
        new, statuses = [], []
        for s in sels:
            if s.get("kind") != "part" and s.get("part") == pslug:
                s, st = rematch_tagged(s, mesh, True)
                statuses.append(st)
            new.append(s)
        if statuses:
            summary[c["id"]] = worst_match([row["match"], *statuses])
            con.execute("UPDATE comment_anchors SET selections=?, match=? WHERE comment_id=? AND version_id=?",
                        (json.dumps(new), summary[c["id"]], c["id"], row["version_id"]))
    return summary


@app.get("/api/versions/{vid}")
def get_version(vid: int):
    with db() as con:
        v = live_version(con, vid)
        out = vdir_row(v)
        report = json.loads((out / "report.json").read_text())
        return {"id": v["id"], "num": v["num"], "project_id": v["project_id"], "part_id": v["part_id"],
                "message": v["message"], "created": v["created"], "stats": json.loads(v["stats"] or "{}"),
                "tokens": tokens.row_tokens(v), "report": report, "files": [f for f in DOWNLOADS if (out / f).exists()]}


@app.get("/api/versions/{vid}/mesh")
def get_mesh(vid: int, length: float | None = None):
    with db() as con:
        v = live_version(con, vid)
        if length is not None:                  # a flexible part at another length (contract 18)
            try:
                return springs.mesh_response(con, v, vdir_row(v), length)
            except springs.FlexError as ex:
                raise HTTPException(ex.status, str(ex))
    return FileResponse(vdir_row(v) / "mesh.json", media_type="application/json")


@app.get("/api/versions/{vid}/mesh.bin")
def get_mesh_bin(vid: int, request: Request, length: float | None = None, k: str | None = None):
    with db() as con:
        v = live_version(con, vid)
    vdir = vdir_row(v)
    try:
        if length is not None:                  # only a length that is built; the viewer falls back to /mesh?length=
            vdir = springs.built_dir(v, vdir, length)
        status, body, headers = viewmesh.response(vdir, request.headers, k)
    except springs.FlexError as ex:
        raise HTTPException(ex.status, str(ex))
    except FileNotFoundError:
        raise HTTPException(404)
    return Response(body, status, headers, media_type="application/octet-stream")


def _file_response(v, name):
    if name not in DOWNLOADS:
        raise HTTPException(404)
    path = vdir_row(v) / name
    if path.is_symlink() or not path.is_file():
        raise HTTPException(404)
    stem, ext = os.path.splitext(name)
    return FileResponse(path, media_type=DOWNLOADS[name], filename=f"{v['pslug']}-v{v['num']}{ext}")


def _version_with_slug(con, vid):
    v = con.execute("SELECT v.*, pt.slug AS pslug FROM versions v JOIN parts pt ON pt.id=v.part_id WHERE v.id=?",
                    (vid,)).fetchone()
    if v and v["pruned"]:
        live_version(con, vid)             # 410
    return v


@app.get("/api/versions/{vid}/files/{name}")
def get_file(vid: int, name: str):
    with db() as con:
        v = _version_with_slug(con, vid)
    if not v:
        raise HTTPException(404)
    return _file_response(v, name)


def _latest_for(ref, part):
    with db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
        v = latest_version(con, pt["id"])
        if not v:
            raise HTTPException(404, "no versions yet")
        return _version_with_slug(con, v["id"])


@app.get("/api/projects/{ref}/versions")
@app.get("/api/projects/{ref}/parts/{part}/versions")
def list_versions(ref: str, part: str | None = None):
    with db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
        return [version_json(v) for v in visible_versions(con, pt["id"])]


@app.get("/api/projects/{ref}/mesh")
@app.get("/api/projects/{ref}/parts/{part}/mesh")
def latest_mesh(ref: str, part: str | None = None):
    return FileResponse(vdir_row(_latest_for(ref, part)) / "mesh.json", media_type="application/json")


@app.get("/api/projects/{ref}/files/{name}")
@app.get("/api/projects/{ref}/parts/{part}/files/{name}")
def latest_file(ref: str, name: str, part: str | None = None):
    return _file_response(_latest_for(ref, part), name)


@app.get("/api/projects/{ref}/thumbnail")
@app.get("/api/projects/{ref}/parts/{part}/thumbnail")
def latest_thumbnail(ref: str, part: str | None = None):
    with db() as con:
        p = project_row(con, ref)
        if not part and (DATA / "projects" / str(p["id"]) / "thumb.png").is_file():
            return FileResponse(DATA / "projects" / str(p["id"]) / "thumb.png", media_type="image/png",
                                headers={"Cache-Control": "private, max-age=3600"})
        parts = [part_row(con, p, part)] if part else part_rows(con, p["id"])
        for pt in parts:
            for v in visible_versions(con, pt["id"], desc=True):
                if (vdir_row(v) / "thumb.png").exists():
                    return FileResponse(vdir_row(v) / "thumb.png", media_type="image/png")
    raise HTTPException(404)


@app.get("/api/projects/{ref}/last_failed")
@app.get("/api/projects/{ref}/parts/{part}/last_failed")
def last_failed(ref: str, part: str | None = None):
    with db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
    f = part_dir(p["id"], pt["id"]) / "last_failed"
    if not f.exists():
        raise HTTPException(404, "no failed build")
    res = json.loads((f / "result.json").read_text()) if (f / "result.json").exists() else {}
    return {"error": res.get("error"), "log": (f / "build.log").read_text() if (f / "build.log").exists() else ""}


# ------------------------------------------------------------------ parts
class PartIn(BaseModel):
    name: str
    group: str | None = None


class PartPatchIn(BaseModel):
    name: str | None = None
    group: str | None = None
    set_group: bool = False        # true: apply `group` (empty/null = ungrouped)


class GroupsIn(BaseModel):
    groups: dict[str, list[str]]


def clean_group(name):
    return (name or "").strip()[:60] or None


def require_agent(request: Request):
    """Groups are assigned by the agent (the host session through the service token, or MCP) only."""
    pr = request.scope.get("clad_principal")
    if pr is not None and not pr.get("service"):
        raise HTTPException(403, "groups are set by the agent, ask the Designer in the chat")


def set_part_groups(con, p, groups):
    """groups: {name: [part slug or id]}. Parts not mentioned keep their group. Returns (changed slugs, unknown refs)."""
    changed, unknown = [], []
    for name, refs in (groups or {}).items():
        g = clean_group(name)
        for ref in refs or []:
            try:
                pt = part_row(con, p, str(ref))
            except HTTPException:
                unknown.append(str(ref))
                continue
            con.execute("UPDATE parts SET grp=? WHERE id=?", (g, pt["id"]))
            changed.append(pt["slug"])
    return changed, unknown


@app.get("/api/projects/{ref}/parts")
def list_parts(ref: str):
    with db() as con:
        p = project_row(con, ref)
        edits, rows = part_edit_counts(con, p["id"]), project_rows(con, p["id"])
        return [part_json(con, p, x, edits, rows) for x in part_rows(con, p["id"])]


@app.get("/api/projects/{ref}/parts/{part}")
def get_part(ref: str, part: str):
    with db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
        out = part_json(con, p, pt)
        out["versions"] = [{**version_json(v), "mesh_key": viewmesh.known_key(vdir_row(v))} for v in visible_versions(con, pt["id"])]
        return out


@app.post("/api/projects/{ref}/parts", status_code=201)
def create_part(ref: str, body: PartIn):
    name = body.name.strip()[:80]
    if not name:
        raise HTTPException(400, "name required")
    with db() as con:
        p = project_row(con, ref)
        pt = create_part_row(con, p, name)
        if body.group:
            con.execute("UPDATE parts SET grp=? WHERE id=?", (clean_group(body.group), pt["id"]))
            pt = part_row(con, p, pt["id"])
        wd = work_dir(p["slug"], pt["slug"])
        wd.mkdir(parents=True, exist_ok=True)
        (wd / "part.py").write_text(PLACEHOLDER)
        return part_json(con, p, pt)


@app.patch("/api/projects/{ref}/parts/{part}")
def patch_part(ref: str, part: str, body: PartPatchIn, request: Request):
    with db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
        if body.name is not None:
            con.execute("UPDATE parts SET name=? WHERE id=?", ((body.name or "").strip()[:80] or pt["name"], pt["id"]))
        if body.set_group or body.group is not None:
            require_agent(request)
            con.execute("UPDATE parts SET grp=? WHERE id=?", (clean_group(body.group), pt["id"]))
        return part_json(con, p, part_row(con, p, pt["id"]))


@app.post("/api/projects/{ref}/groups")
def post_groups(ref: str, body: GroupsIn, request: Request):
    require_agent(request)
    with db() as con:
        p = project_row(con, ref)
        changed, unknown = set_part_groups(con, p, body.groups)
        return {"changed": changed, "unknown": unknown,
                "parts": [{"slug": x["slug"], "group": x["grp"]} for x in part_rows(con, p["id"])]}


def check_delete_ref(con, ref):
    """409 when a number is one project's id and another's slug: deleting cannot be undone, so never guess.
    Only projects the caller may see count, so the message names nothing of another user."""
    if not ref.isdigit():
        return
    by_id = con.execute("SELECT * FROM projects WHERE id=?", (int(ref),)).fetchone()
    by_slug = con.execute("SELECT * FROM projects WHERE slug=?", (ref,)).fetchone()
    if not by_id or not by_slug or by_id["id"] == by_slug["id"] or len(auth.visible_projects([by_id, by_slug])) < 2:
        return

    def only(p):                             # a ref that means only p: its slug, or its id with zeros in front
        if not p["slug"].isdigit():
            return p["slug"]
        r = str(p["id"])
        while con.execute("SELECT 1 FROM projects WHERE slug=?", (r,)).fetchone():
            r = "0" + r
        return r
    raise HTTPException(409, f"Nothing was deleted: {ref!r} is the id of project {by_id['name']!r} and the slug of project "
                             f"{by_slug['name']!r}. To delete {by_id['name']!r} use {only(by_id)!r}, to delete "
                             f"{by_slug['name']!r} use {only(by_slug)!r} (clad delete REF --yes).")


@app.delete("/api/projects/{ref}", status_code=204)
def delete_project_route(ref: str):
    from . import projectdelete
    with db() as con:
        check_delete_ref(con, ref)
    projectdelete.delete_project(sys.modules[__name__], ref)
    return Response(status_code=204)


@app.delete("/api/projects/{ref}/parts/{part}", status_code=204)
def delete_part(ref: str, part: str):
    with db() as con:
        pt = part_row(con, project_row(con, ref), part)
    if BUILDING[pt["id"]]:          # asked before the build lock: that is held by the very build we refuse for
        raise HTTPException(409, f"{pt['name']!r} is being built right now. Wait until the build has finished, then delete it.")
    with build_lock, db() as con:
        p = project_row(con, ref)
        pt = part_row(con, p, part)
        printroutes.forget_part(sys.modules[__name__], p["id"], pt["id"])      # before our first write: cancelling writes too
        vids = [r[0] for r in con.execute("SELECT id FROM versions WHERE part_id=?", (pt["id"],))]
        for vid in vids:
            con.execute("UPDATE messages SET version_id=NULL WHERE version_id=?", (vid,))
            for c in con.execute("SELECT id, snapshot, images FROM comments WHERE version_id=?", (vid,)).fetchall():
                if c["snapshot"]:
                    Path(c["snapshot"]).unlink(missing_ok=True)
                commentimages.remove_files(p["id"], commentimages.names_of(c))
                con.execute("DELETE FROM comments WHERE id=?", (c["id"],))
        simroutes.forget_part(sys.modules[__name__], con, p, pt["slug"])       # contract 11: studies on this part
        genroutes.forget_part(sys.modules[__name__], con, p, pt["slug"])       # contract 19: generative studies of this part
        gone = {r[0] for r in con.execute("SELECT id FROM instances WHERE part_id=?", (pt["id"],))}
        con.execute("DELETE FROM instances WHERE part_id=?", (pt["id"],))
        for iid in gone:            # now, not at the next load: instance ids are reused
            con.execute("DELETE FROM mates WHERE project_id=? AND (a_inst=? OR b_inst=?)", (p["id"], iid, iid))
        springs.forget_seats(con, p["id"], gone)
        con.execute("DELETE FROM versions WHERE part_id=?", (pt["id"],))
        jobs = [r[0] for r in con.execute("SELECT id FROM print_jobs WHERE project_id=? AND part_id=?", (p["id"], pt["id"]))]
        con.execute("DELETE FROM print_jobs WHERE project_id=? AND part_id=?", (p["id"], pt["id"]))
        con.execute("DELETE FROM parts WHERE id=?", (pt["id"],))
        con.commit()                                       # rows first: no new request can schedule a length build
        springs.forget_cache(part_dir(p["id"], pt["id"]))  # ids and paths are reused: running builds are dropped
        shutil.rmtree(part_dir(p["id"], pt["id"]), ignore_errors=True)
        shutil.rmtree(work_dir(p["slug"], pt["slug"]), ignore_errors=True)
        assembly.forget_geometry(part_dir(p["id"], pt["id"]))  # also what an older request scheduled or cached meanwhile
        for jid in jobs:
            printstore.remove_job_files(sys.modules[__name__], p["id"], jid)


# ------------------------------------------------------------------ STEP import
def clean_filename(name):
    base = (name or "model.step").replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch.isprintable())[:120]
    return base or "model.step"


def stage_upload(upload: UploadFile, tmpdir: Path):
    fname = clean_filename(upload.filename)
    if not fname.lower().endswith((".step", ".stp")):
        raise HTTPException(400, f"{fname!r}: only .step and .stp files can be imported")
    path = tmpdir / "upload.step"
    size, limit = 0, MAX_IMPORT_MB * 1024 * 1024
    with open(path, "wb") as f:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, f"file is larger than {MAX_IMPORT_MB} MB")
            f.write(chunk)
    if size == 0:
        raise HTTPException(400, f"{fname!r} is empty")
    with open(path, "rb") as f:
        head = f.read(2048).lstrip()
    if not head.upper().startswith(b"ISO-10303-21"):
        raise HTTPException(400, f"{fname!r}: not a valid STEP file (missing ISO-10303-21 header)")
    return fname, path


def inspect_step(path):
    path = Path(path)
    r = sandbox.run(["server.worker", "--inspect", str(path)], rw_dir=path.parent, ro_paths=[path],
                    timeout=BUILD_TIMEOUT, mem_mb=BUILD_MEM_MB)
    if r.sandbox_error:
        raise HTTPException(500, r.sandbox_error)
    if r.timed_out:
        raise HTTPException(422, f"build timed out reading the STEP file after {BUILD_TIMEOUT}s")
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
        assert isinstance(res, dict)
    except Exception:
        raise HTTPException(422, "not a valid STEP file (the reader crashed)")
    if not res.get("ok"):
        raise HTTPException(422, str(res.get("error") or "not a valid STEP file")[:300])
    return res


def import_into(ref, uploads, name, split, plate_id):
    """Shared by both import endpoints. ref=None creates a new project named after the first file.
    All files are parsed before anything is created; if a build fails, everything created is removed."""
    tmp = DATA / "tmp" / uuid.uuid4().hex
    tmp.mkdir(parents=True)
    created_parts, new_proj, p = [], None, None
    imp = activity.import_started(ref, [getattr(u, "filename", "") for u in uploads])    # live activity: progress, never raises
    try:
        files = []
        for i, up in enumerate(uploads):
            d = tmp / str(i)
            d.mkdir()
            fname, path = stage_upload(up, d)
            imp.stage(f"Reading {fname}", label="reading file", file=fname if len(uploads) == 1 else None)
            files.append((fname, path, inspect_step(path)))
            ns = files[-1][2]["solids"]
            imp.stage(f"Found {ns} solid{'' if ns == 1 else 's'} in {fname}", label=f"found {ns} solid{'' if ns == 1 else 's'}")
        with build_lock:
            with db() as con:
                if ref is None:
                    stem = Path(files[0][0]).stem
                    pname = (name or stem.replace("_", " ")).strip()[:80] or "Imported part"
                    p = new_project(con, pname)
                    new_proj = p["id"]
                else:
                    p = project_row(con, ref)
                printer = json.loads(p["printer"])
                plan = []
                for fname, path, info in files:
                    stem = (name if (name and len(files) == 1) else Path(fname).stem).strip()[:70] or "part"
                    n = info["solids"]
                    if split and n > 1:
                        plan += [(f"{stem}-{i + 1}", path, i, fname, info["faces"][i], info["bboxes"][i]) for i in range(n)]
                    else:
                        plan.append((stem, path, None, fname, sum(info["faces"]), info["bbox"]))
                # several parts, or parts added to a project that already has some, form an assembly at the STEP positions
                want_asm = len(plan) > 1 or bool(part_rows(con, p["id"]))
                for pname, path, solid, fname, _, bb in plan:
                    cx, cy, z0 = round((bb[0][0] + bb[1][0]) / 2, 6), round((bb[0][1] + bb[1][1]) / 2, 6), bb[0][2]
                    pt = create_part_row(con, p, pname, kind="imported", instance=False,
                                         transform={"tx": cx, "ty": cy, "tz": z0} if want_asm else None)
                    wd = work_dir(p["slug"], pt["slug"])
                    wd.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, wd / "source.step")
                    src = IMPORT_PY % ("" if solid is None else f".solids()[{solid}]", f"{cx}, {cy}, {z0}", -cx, -cy, -z0)
                    (wd / "part.py").write_text(src)
                    created_parts.append((pt["id"], pt["slug"], src, fname))
            imp.attach(p["id"])                        # (outside any open DB transaction: it writes activity rows)
            built = []
            for k, (pid_, pslug, src, fname) in enumerate(created_parts, 1):
                with db() as con:
                    pt = con.execute("SELECT * FROM parts WHERE id=?", (pid_,)).fetchone()
                out = vdir(p["id"], pid_, 1)
                imp.stage(f"Building part {k} of {len(created_parts)}: {pslug}", label=f"part {k} of {len(created_parts)}",
                          i=k, n=len(created_parts))
                res = run_build(src, out, printer, work_dir(p["slug"], pslug), on_line=imp.on_line)
                if not res["ok"]:
                    err = res.get("error") or "build failed"
                    last = [ln for ln in err.strip().splitlines() if ln.strip()]
                    raise HTTPException(422, ("build timed out: " if "timed out" in err else
                                              "could not build the imported shape: ") + (last[-1] if last else err)[:300])
                built.append((pt, res, fname))
            imp.stage("Placing in assembly" if want_asm else "Saving the part", label="placing in assembly")
            with db() as con:
                msgs = []
                for pt, res, fname in built:
                    commit_version(con, p, pt, 1, f"Imported from {fname}", res, announce=False)
                    con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                                " VALUES(?,?,?,?,?,?,?)",
                                (p["id"], "system", f"Imported {fname} as part {pt['slug']} ({res['stats']['faces']} faces)",
                                 "[]", None, 0, time.time()))
                p = project_row(con, p["id"])
                if want_asm:
                    # parts that were already in the project but not in an assembly yet go next to the imported ones
                    for part in part_rows(con, p["id"]):
                        # (not the ones whose last instance was removed on purpose)
                        if not part["unplaced"] and not con.execute(
                                "SELECT 1 FROM instances WHERE part_id=?", (part["id"],)).fetchone():
                            assembly.insert_instance(con, p, part)
                    n_inst = con.execute("SELECT COUNT(*) FROM instances WHERE project_id=?", (p["id"],)).fetchone()[0]
                    con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                                " VALUES(?,?,?,?,?,?,?)", (p["id"], "system", f"Assembly updated ({n_inst} instances)",
                                                           "[]", None, 0, time.time()))
                ids = [pt["id"] for pt, _, _ in built]
                result = {"project": project_json(con, p),
                          "parts": [part_json(con, p, part_row(con, p, i)) for i in ids],
                          "instances": [i for i in assembly.assembly_json(con, p)["instances"] if i["part_id"] in ids]}
            imp.done(f"Imported {len(built)} part{'' if len(built) == 1 else 's'} from {imp.d['file']}")
            return result
    except BaseException as e:
        imp.fail(e)
        with db() as con:
            for pid_, pslug, _, _ in created_parts:
                con.execute("DELETE FROM versions WHERE part_id=?", (pid_,))
                con.execute("DELETE FROM parts WHERE id=?", (pid_,))
                if p is not None:
                    shutil.rmtree(part_dir(p["id"], pid_), ignore_errors=True)
                    shutil.rmtree(work_dir(p["slug"], pslug), ignore_errors=True)
            if new_proj is not None:
                con.execute("DELETE FROM projects WHERE id=?", (new_proj,))
                shutil.rmtree(DATA / "projects" / str(new_proj), ignore_errors=True)
                if p is not None:
                    shutil.rmtree(WORK / p["slug"], ignore_errors=True)
        raise
    finally:
        imp.abort()                                # the import state never stays active
        shutil.rmtree(tmp, ignore_errors=True)


def _split_flag(split):
    return str(split).lower() not in ("0", "false", "no", "off")


@app.post("/api/projects/import", status_code=201)
async def import_new_project(request: Request):
    """STEP files (multipart, fields file/name/split) make a new project; so does one .cladproj (contract 44), sent as the
    request body itself or as the multipart file."""
    if not request.headers.get("content-type", "").startswith("multipart/"):
        return await transfer.receive(sys.modules[__name__], request)
    async with request.form() as form:
        files = [f for f in form.getlist("file") if not isinstance(f, str)]
        if not files:
            raise HTTPException(422, "no file")
        if len(files) == 1 and transfer.is_project_file(files[0]):
            return await transfer.receive(sys.modules[__name__], request, files[0])
        name, split = form.get("name"), form.get("split")
        return await run_in_threadpool(import_into, None, files, name if isinstance(name, str) else None,
                                       _split_flag("true" if split is None else split), None)


@app.post("/api/projects/{ref}/import", status_code=201)
def import_to_project(ref: str, file: list[UploadFile] = File(...), name: str | None = Form(None),
                      split: str = Form("true")):
    return import_into(ref, file, name, _split_flag(split), None)


# ------------------------------------------------------------------ comments
class CommentIn(BaseModel):
    version_id: int
    text: str
    selections: list[dict] = []
    camera: dict | None = None
    snapshot: str | None = None        # data URL (image/png)
    author: str = "user"
    instance_id: int | None = None     # made in the assembly view on this instance
    world_point: list[float] | None = None
    draft: bool = False                # collected in the Edits tray, sent later as a batch
    images: list[str] = []             # data URLs (PNG/JPEG/WebP/GIF, max 6, 5 MB each): snips, pasted screenshots


class CommentPatch(BaseModel):
    status: str | None = None          # open | addressed | resolved
    text: str | None = None
    images: list[str] | None = None    # the full new list: kept file names / URLs plus new data URLs (user comments only)
    selections: list[dict] | None = None   # the full new selection list (contract 14); items without "geom" are new picks
    version_id: int | None = None          # the version the picks' ids refer to (default: the part's latest)


class ReplyIn(BaseModel):
    text: str
    author: str = "user"


def lost_sels(sels):
    """Ids in a lost anchor refer to an older version; don't point at random geometry. With picks on other instances only
    the picks marked lost are stripped."""
    mixed = any("anchor" in s for s in sels)
    return [s if mixed and s.get("anchor") != "lost" else {k: v for k, v in s.items() if k != "id"} | {"lostFrom": s.get("id")}
            for s in sels]


def comment_json(con, c, version_id=None):
    sels, match = json.loads(c["selections"]), "exact"
    if not version_id:         # no view version: the newest anchor (the creation-time ids may be stale after rebuilds)
        la = con.execute("SELECT ca.selections, ca.match FROM comment_anchors ca JOIN versions vv ON vv.id=ca.version_id "
                         "WHERE ca.comment_id=? ORDER BY vv.num DESC LIMIT 1", (c["id"],)).fetchone()
        newest = json.loads(la["selections"]) if la else []
        if la and la["match"] != "lost":
            sels = newest
        elif any("anchor" in s for s in newest):      # the creation-time ids of picks on other parts may be stale
            sels, match = lost_sels(newest), "lost"
    if version_id:
        a = con.execute("SELECT * FROM comment_anchors WHERE comment_id=? AND version_id=?",
                        (c["id"], version_id)).fetchone()
        if a:
            sels, match = json.loads(a["selections"]), a["match"]
            if match == "lost":
                sels = lost_sels(sels)
        elif version_id != c["version_id"]:
            match = "not-yet"          # comment made on a later version than the one viewed
    v = con.execute("SELECT v.num, v.pruned, pt.slug AS pslug, pt.id AS pid FROM versions v JOIN parts pt ON pt.id=v.part_id "
                    "WHERE v.id=?", (c["version_id"],)).fetchone()
    reps = con.execute("SELECT author, text, created FROM replies WHERE comment_id=? ORDER BY created",
                       (c["id"],)).fetchall()
    inst = con.execute("SELECT name FROM instances WHERE id=?", (c["instance_id"],)).fetchone() if c["instance_id"] else None
    return {"instance_id": c["instance_id"] if inst else None, "instance_name": inst["name"] if inst else None,
            "world_point": json.loads(c["world_point"]) if c["world_point"] and inst else None,
            "id": c["id"], "text": c["text"], "author": c["author"], "status": c["status"],
            "batch_id": c["batch_id"], "draft": c["status"] == "draft",
            "version_num": v["num"] if v else None, "version_id": c["version_id"],
            "version_pruned": bool(v and v["pruned"]),
            "part": v["pslug"] if v else None, "part_id": v["pid"] if v else None,
            "addressed_version": c["addressed_version"], "selections": sels, "match": match,
            "description": [anchors.describe(s) for s in sels] or ["general comment (no selection)"],
            "camera": json.loads(c["camera"]) if c["camera"] else None,
            "snapshot": f"/api/comments/{c['id']}/snapshot" if c["snapshot"] else None,
            "snapshot_path": c["snapshot"], "replies": [dict(r) for r in reps],
            "images": commentimages.urls(c["id"], commentimages.names_of(c)),
            "image_paths": commentimages.paths(c["project_id"], commentimages.names_of(c)),
            "seen_by_claude": bool(c["seen_by_claude"]), "seen_by_claude_at": c["seen_by_claude_at"],
            "edited": bool(c["edited"]),
            "created": c["created"], "updated": c["updated"]}


@app.get("/api/projects/{ref}/comments")
@app.get("/api/projects/{ref}/parts/{part}/comments")
def list_comments(ref: str, part: str | None = None, version: int | None = None, status: str | None = None,
                  all: bool = False):
    """Comments of one part (default: the first part); all=1 lists the whole project."""
    with db() as con:
        p = project_row(con, ref)
        q, args = "SELECT c.* FROM comments c JOIN versions v ON v.id=c.version_id WHERE c.project_id=?", [p["id"]]
        if not all:
            pt = part_row(con, p, part) if (part or part_rows(con, p["id"])) else None
            if pt is None:
                return []
            if version is None:
                last = latest_version(con, pt["id"])
                version = last["id"] if last else None
            q += " AND v.part_id=?"
            args.append(pt["id"])
        if status:
            q += " AND c.status IN (%s)" % ",".join("?" * len(status.split(",")))
            args += status.split(",")
        else:
            q += " AND c.status!='draft'"          # drafts are only listed on request (status=draft)
        rows = con.execute(q + " ORDER BY c.id", args).fetchall()
        return [comment_json(con, c, version) for c in rows]


@app.post("/api/projects/{ref}/comments", status_code=201)
@app.post("/api/projects/{ref}/parts/{part}/comments", status_code=201)
def create_comment(ref: str, body: CommentIn, part: str | None = None):
    with db() as con:
        p = project_row(con, ref)
        v = con.execute("SELECT * FROM versions WHERE id=? AND project_id=?", (body.version_id, p["id"])).fetchone()
        if not v:
            raise HTTPException(400, "unknown version")
        if part is not None and v["part_id"] != part_row(con, p, part)["id"]:
            raise HTTPException(400, "version belongs to a different part")
        try:
            sels = fingerprint_sels(con, p, v, body.selections, body.instance_id)
        except (IndexError, KeyError) as ex:
            raise HTTPException(400, f"bad selection: {ex}")
        img_items = commentimages.decode(body.images)         # 400/413 before anything is written
        now = time.time()
        cur = con.execute("""INSERT INTO comments(project_id, version_id, author, text, selections, camera,
                             created, updated, seen_by_claude) VALUES(?,?,?,?,?,?,?,?,?)""",
                          (p["id"], v["id"], body.author, body.text, json.dumps(sels),
                           json.dumps(body.camera) if body.camera else None, now, now,
                           1 if body.author == "claude" else 0))
        cid = cur.lastrowid
        if body.draft:
            con.execute("UPDATE comments SET status='draft' WHERE id=?", (cid,))
        con.execute("INSERT INTO comment_anchors(comment_id, version_id, selections, match) VALUES(?,?,?,?)",
                    (cid, v["id"], json.dumps(sels), worst_match([s.get("anchor", "exact") for s in sels])))
        if body.instance_id is not None:
            if not con.execute("SELECT 1 FROM instances WHERE id=? AND project_id=? AND part_id=?",
                               (body.instance_id, p["id"], v["part_id"])).fetchone():
                raise HTTPException(400, "unknown instance for this version's part")
            con.execute("UPDATE comments SET instance_id=?, world_point=? WHERE id=?",
                        (body.instance_id, json.dumps(body.world_point[:3]) if body.world_point else None, cid))
        if body.snapshot and body.snapshot.startswith("data:image/png;base64,"):
            snapdir = DATA / "projects" / str(p["id"]) / "snapshots"
            snapdir.mkdir(parents=True, exist_ok=True)
            path = snapdir / f"c{cid}.png"
            path.write_bytes(base64.b64decode(body.snapshot.split(",", 1)[1]))
            con.execute("UPDATE comments SET snapshot=? WHERE id=?", (str(path), cid))
        if img_items:
            con.execute("UPDATE comments SET images=? WHERE id=?", (json.dumps(commentimages.store(p["id"], img_items)), cid))
        return comment_json(con, con.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone(), v["id"])


def _sel_key(s):
    return (s.get("kind"), s.get("id"), s.get("instance"), tuple(round(x, 3) for x in s["point"]) if s.get("point") else None,
            s.get("axis"))


def _patch_selections(con, c, body):
    """Replace a comment's selections (contract 14). Picks without geometry are fingerprinted against the version they
    were made on; kept ones are stored as they are. Updates comments.selections and the comment_anchors rows."""
    p = con.execute("SELECT * FROM projects WHERE id=?", (c["project_id"],)).fetchone()
    cv = con.execute("SELECT * FROM versions WHERE id=?", (c["version_id"],)).fetchone()
    latest = con.execute("SELECT * FROM versions WHERE part_id=? AND pruned=0 ORDER BY num DESC LIMIT 1", (cv["part_id"],)).fetchone() or cv
    v = latest
    if body.version_id is not None:
        v = con.execute("SELECT * FROM versions WHERE id=? AND part_id=?", (body.version_id, cv["part_id"])).fetchone()
        if not v:
            raise HTTPException(400, "unknown version for this comment's part")
    new = []
    for s in body.selections:
        if not isinstance(s, dict) or not s.get("kind"):
            raise HTTPException(400, "bad selection")
        try:
            if s.get("geom") is not None and s["kind"] != "part":
                new.append({k: x for k, x in s.items() if k != "version_id"})
            elif s["kind"] == "part" and s.get("geom") is not None:
                if s.get("instance") is not None and not con.execute("SELECT 1 FROM instances WHERE id=? AND project_id=?",
                                                                      (s["instance"], p["id"])).fetchone():
                    raise HTTPException(400, f"unknown instance {s['instance']} in part selection")
                new.append(s)
            else:
                new.append(fingerprint_sels(con, p, v, [s], c["instance_id"])[0])
        except (IndexError, KeyError, TypeError) as ex:
            raise HTTPException(400, f"bad selection: {ex}")
    prev = con.execute("""SELECT ca.selections FROM comment_anchors ca JOIN versions vv ON vv.id=ca.version_id
                          WHERE ca.comment_id=? ORDER BY vv.num DESC LIMIT 1""", (c["id"],)).fetchone()
    old = json.loads(prev["selections"] if prev else c["selections"])
    changed = [_sel_key(x) for x in old] != [_sel_key(x) for x in new]
    if changed:
        con.execute("UPDATE comments SET selections=?, updated=? WHERE id=?", (json.dumps(new), time.time(), c["id"]))
        con.execute("INSERT OR REPLACE INTO comment_anchors(comment_id, version_id, selections, match) VALUES(?,?,?,?)",
                    (c["id"], v["id"], json.dumps(new), worst_match([s.get("anchor", "exact") for s in new])))
        if v["id"] != latest["id"]:        # picks were made on an older version: carry them to the newest one
            mesh = json.loads((vdir_row(latest) / "mesh.json").read_text())
            pslug = (con.execute("SELECT slug FROM parts WHERE id=?", (cv["part_id"],)).fetchone() or {"slug": None})["slug"]
            out, worst = rematch_part(new, mesh, pslug)
            con.execute("INSERT OR REPLACE INTO comment_anchors(comment_id, version_id, selections, match) VALUES(?,?,?,?)",
                        (c["id"], latest["id"], json.dumps(out), worst))
    return changed


@app.patch("/api/comments/{cid}")
def patch_comment(cid: int, body: CommentPatch):
    with db() as con:
        c = con.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone()
        if not c:
            raise HTTPException(404)
        changed = False                 # the user's words or images changed
        if body.status:
            if body.status not in ("open", "addressed", "resolved"):
                raise HTTPException(400, "bad status")
            con.execute("UPDATE comments SET status=?, updated=? WHERE id=?", (body.status, time.time(), cid))
            if body.status == "open" and c["status"] in ("addressed", "resolved") and c["author"] == "user":
                # reopened (contract 14): Claude has to read it again
                con.execute("UPDATE comments SET seen_by_claude=0, seen_by_claude_at=NULL WHERE id=?", (cid,))
        if body.text is not None:
            if body.text != c["text"]:
                changed = True
            con.execute("UPDATE comments SET text=?, updated=? WHERE id=?", (body.text, time.time(), cid))
        if body.images is not None:
            if c["author"] != "user":
                raise HTTPException(400, "images can only be changed on comments written by the user")
            names, removed = commentimages.merge(c["project_id"], commentimages.names_of(c), body.images)
            changed = changed or names != commentimages.names_of(c)
            con.execute("UPDATE comments SET images=?, updated=? WHERE id=?", (json.dumps(names) if names else None, time.time(), cid))
            commentimages.remove_files(c["project_id"], removed)
        if body.selections is not None:
            if c["author"] != "user":
                raise HTTPException(400, "selections can only be changed on comments written by the user")
            changed = _patch_selections(con, c, body) or changed
        if changed and c["author"] == "user" and c["status"] == "open" and not body.status:
            # an already-sent comment was edited: Claude has to read it again (inbox / wait / get_work)
            if c["seen_by_claude"]:
                con.execute("UPDATE comments SET edited=1, seen_by_claude=0, seen_by_claude_at=NULL WHERE id=?", (cid,))
        out = comment_json(con, con.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone())
    return out


@app.post("/api/comments/{cid}/replies", status_code=201)
def add_reply(cid: int, body: ReplyIn):
    if (auth.current() or {}).get("designer"):
        body.author = "claude"                      # contract 39: never in the user's name
    with db() as con:
        if not con.execute("SELECT 1 FROM comments WHERE id=?", (cid,)).fetchone():
            raise HTTPException(404)
        con.execute("INSERT INTO replies(comment_id, author, text, created) VALUES(?,?,?,?)",
                    (cid, body.author, body.text, time.time()))
        return comment_json(con, con.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone())


@app.delete("/api/comments/{cid}", status_code=204)
def delete_comment(cid: int):
    with db() as con:
        c = con.execute("SELECT snapshot, images, project_id FROM comments WHERE id=?", (cid,)).fetchone()
        if c and c["snapshot"]:
            Path(c["snapshot"]).unlink(missing_ok=True)
        if c:
            commentimages.remove_files(c["project_id"], commentimages.names_of(c))
        con.execute("DELETE FROM comments WHERE id=?", (cid,))


@app.get("/api/comments/{cid}/snapshot")
def get_snapshot(cid: int):
    with db() as con:
        c = con.execute("SELECT snapshot FROM comments WHERE id=?", (cid,)).fetchone()
    if not c or not c["snapshot"] or not Path(c["snapshot"]).exists():
        raise HTTPException(404)
    return FileResponse(c["snapshot"], media_type="image/png")


@app.get("/api/comments/{cid}/images/{name}")
def get_comment_image(cid: int, name: str):
    if not designer._NAME_RE.match(name):
        raise HTTPException(404)
    with db() as con:
        c = con.execute("SELECT project_id, images FROM comments WHERE id=?", (cid,)).fetchone()
    if not c or name not in commentimages.names_of(c):
        raise HTTPException(404)
    f = commentimages.images_dir(c["project_id"]) / name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type=designer._MIME[name.rsplit(".", 1)[1]])


class SeenIn(BaseModel):
    ids: list[int]


@app.post("/api/comments/seen")
def comments_seen(body: SeenIn):
    host = f" AND project_id IN (SELECT p.id FROM projects p WHERE {auth.host_sql('p')})" \
        if (auth.current() or {}).get("designer") else ""           # contract 39: the ids are in the body
    with db() as con:
        for i in body.ids:
            con.execute("UPDATE comments SET seen_by_claude=1 WHERE id=?" + host, (i,))
    return {"ok": True, "ids": body.ids}


# ------------------------------------------------------------------ chat
class MessageIn(BaseModel):
    text: str
    author: str = "user"
    version_id: int | None = None
    selections: list[dict] = []
    snapshot: str | None = None
    reply_to: int | None = None         # answer to a question message (default without selections: the most recent open question)


class ReadIn(BaseModel):
    upto: int


def message_refs(con, msgs):
    """The rows other messages and versions contribute to these messages: one query per kind."""
    def get(sql, ids):
        ids = [i for i in ids if i]
        return con.execute(sql, (json.dumps(ids),)).fetchall() if ids else []
    ids = "(SELECT value FROM json_each(?))"
    answers = {}
    for a in get(f"SELECT id, text, reply_to FROM messages WHERE reply_to IN {ids} ORDER BY id",
                 [m["id"] for m in msgs if m["kind"] == "question"]):
        answers.setdefault(a["reply_to"], a)                     # the first answer counts
    return {"versions": {r["id"]: r for r in get("SELECT v.id, v.num, pt.slug AS pslug FROM versions v "
                                                 f"JOIN parts pt ON pt.id=v.part_id WHERE v.id IN {ids}",
                                                 [m["version_id"] for m in msgs])},
            "answers": answers,
            "guides": {r["message_id"]: {"id": r["id"], "steps": r["n"]} for r in
                       get("SELECT id, message_id, json_array_length(steps, '$.steps') AS n FROM assembly_guides "
                           f"WHERE message_id IN {ids}", [m["id"] for m in msgs if m["kind"] == "guide"])},
            "questions": {r["id"]: r["text"] for r in get(f"SELECT id, text FROM messages WHERE id IN {ids}",
                                                          [m["reply_to"] for m in msgs if m["kind"] != "question"])}}


def question_fields(m, refs):
    """kind/options/comment_id/ask_part/reply_to; a question also reports its answer, an answer the question text."""
    out = {"kind": m["kind"] or "message", "reply_to": m["reply_to"]}
    if m["kind"] == "question":
        a = refs["answers"].get(m["id"])
        out.update(options=json.loads(m["options"]) if m["options"] else [], comment_id=m["comment_id"], ask_part=m["ask_part"],
                   answer_id=a["id"] if a else None, answer=a["text"] if a else None)
    elif m["kind"] == "guide":
        out["guide"] = refs["guides"].get(m["id"])
    elif m["reply_to"]:
        out["question_text"] = refs["questions"].get(m["reply_to"])
    return out


def messages_json(con, msgs):
    refs = message_refs(con, msgs)
    return [message_json(con, m, refs) for m in msgs]


def message_json(con, m, refs=None):
    refs = message_refs(con, [m]) if refs is None else refs
    sels = json.loads(m["selections"])
    v = refs["versions"].get(m["version_id"])
    return {"id": m["id"], "author": m["author"], "text": m["text"], "selections": sels,
            "description": [anchors.describe(s) for s in sels],
            "snapshot": f"/api/messages/{m['id']}/snapshot" if m["snapshot"] else None,
            "snapshot_path": m["snapshot"], "version_id": m["version_id"],
            "version_num": v["num"] if v else None, "part": v["pslug"] if v else None,
            "read_by_claude": bool(m["read_by_claude"]), "batch_id": m["batch_id"], "images": designer.message_images(con, m),
            "image_paths": designer.message_image_paths(m["project_id"], m["images"]) if (auth.current() or {}).get("service") else [],
            "seen_by_claude_at": m["seen_by_claude_at"],
            "created": m["created"], **question_fields(m, refs)}


@app.get("/api/projects/{ref}/messages")
def list_messages(ref: str, after: int = 0, limit: int | None = None, before: int | None = None):
    """All messages after `after`. With `limit` (the web viewer): {messages: the newest `limit` (before `before`), more,
    open: on the first page, the unanswered questions older than it}."""
    with db() as con:
        p = project_row(con, ref)
        if limit is None:
            rows = con.execute("SELECT * FROM messages WHERE project_id=? AND id>? ORDER BY id", (p["id"], after)).fetchall()
            return messages_json(con, rows)
        limit = max(1, min(limit, 200))
        rows = con.execute("SELECT * FROM messages WHERE project_id=? AND id<? ORDER BY id DESC LIMIT ?",
                           (p["id"], before if before is not None else 2 ** 62, limit + 1)).fetchall()
        more, rows = len(rows) > limit, rows[:limit][::-1]
        older = []
        if before is None and more:
            older = con.execute("SELECT * FROM messages q WHERE q.project_id=? AND q.kind='question' AND q.id<? AND "
                                "NOT EXISTS (SELECT 1 FROM messages a WHERE a.reply_to=q.id) ORDER BY q.id",
                                (p["id"], rows[0]["id"])).fetchall()
        return {"messages": messages_json(con, rows), "open": messages_json(con, older), "more": more}


@app.post("/api/projects/{ref}/messages", status_code=201)
def create_message(ref: str, body: MessageIn):
    with db() as con:
        p = project_row(con, ref)
        if body.version_id is not None:
            v = con.execute("SELECT * FROM versions WHERE id=? AND project_id=?", (body.version_id, p["id"])).fetchone()
            if not v:
                raise HTTPException(400, "unknown version")
        else:
            parts = part_rows(con, p["id"])
            v = latest_version(con, parts[0]["id"]) if parts else None
        sels = body.selections
        if v and sels:
            try:
                sels = fingerprint_sels(con, p, v, sels)
            except (IndexError, KeyError) as ex:
                raise HTTPException(400, f"bad selection: {ex}")
        reply_to = None
        if body.author == "user":                   # an answer: explicit reply_to, else the most recent open question
            if body.reply_to is not None:
                q = con.execute("SELECT id FROM messages WHERE id=? AND project_id=? AND kind='question'", (body.reply_to, p["id"])).fetchone()
                if not q:
                    raise HTTPException(400, "reply_to is not a question of this project")
                reply_to = q["id"]
            elif not sels:                          # pointing at geometry is a request of its own: the question stays open
                reply_to = asks.open_question(con, p["id"])
        cur = con.execute("""INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created, reply_to)
                             VALUES(?,?,?,?,?,?,?,?)""",
                          (p["id"], body.author, body.text, json.dumps(sels), v["id"] if v else None,
                           0 if body.author == "user" else 1, time.time(), reply_to))
        mid = cur.lastrowid
        if body.snapshot and body.snapshot.startswith("data:image/png;base64,"):
            snapdir = DATA / "projects" / str(p["id"]) / "snapshots"
            snapdir.mkdir(parents=True, exist_ok=True)
            path = snapdir / f"m{mid}.png"
            path.write_bytes(base64.b64decode(body.snapshot.split(",", 1)[1]))
            con.execute("UPDATE messages SET snapshot=? WHERE id=?", (str(path), mid))
        return message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())


@app.post("/api/projects/{ref}/messages/read")
def mark_messages_read(ref: str, body: ReadIn):
    with db() as con:
        p = project_row(con, ref)
        cur = con.execute("UPDATE messages SET read_by_claude=1 WHERE project_id=? AND author IN ('user','system') AND id<=?",
                          (p["id"], body.upto))
        return {"ok": True, "marked": cur.rowcount}


SNAPSHOT_SMALL = 800          # px, long side: what the chat shows; the stored picture stays as it is


def small_snapshot(path: Path):
    """The WebP copy of a stored snapshot, made once next to it; the picture itself if that fails."""
    small = path.with_suffix(".small.webp")
    try:
        if not small.exists() or small.stat().st_mtime_ns < path.stat().st_mtime_ns:
            from PIL import Image
            with Image.open(path) as im:
                im.thumbnail((SNAPSHOT_SMALL, SNAPSHOT_SMALL))
                tmp = small.with_name(f"{small.name}.{threading.get_ident()}")
                im.save(tmp, "WEBP", quality=80)
            os.replace(tmp, small)
        return small, "image/webp"
    except (OSError, ValueError, SyntaxError):
        return path, "image/png"


@app.get("/api/messages/{mid}/snapshot")
def get_message_snapshot(mid: int, small: bool = False):
    with db() as con:
        m = con.execute("SELECT snapshot FROM messages WHERE id=?", (mid,)).fetchone()
    if not m or not m["snapshot"] or not Path(m["snapshot"]).exists():
        raise HTTPException(404)
    path, kind = small_snapshot(Path(m["snapshot"])) if small else (m["snapshot"], "image/png")
    return FileResponse(path, media_type=kind)


def pending_events(project=None):
    """What `/api/wait` hands the Claude Code session on this server: host projects only (auth.host_sql), never another
    user's. Messages, comments and batches of a project are also held back while the owner's MCP connection is waiting
    on it (it gets them then); the print review is not, MCP cannot do it."""
    with db() as con:
        pid = project_row(con, project)["id"] if project else None
        host = auth.host_sql("p")
        held = mcp_server.waited_projects(con)
        free = host + (" AND p.id NOT IN (%s)" % ",".join(str(int(i)) for i in held) if held else "")
        ev = []
        q = ("SELECT m.id, m.text, m.images, m.project_id AS pid, p.slug FROM messages m JOIN projects p ON p.id=m.project_id "
             f"WHERE m.author='user' AND m.read_by_claude=0 AND {free}" + (" AND m.project_id=?" if pid else "") + " ORDER BY m.id")
        for r in con.execute(q, (pid,) if pid else ()).fetchall():
            ev.append({"type": "message", "project": r["slug"], "id": r["id"], "text": r["text"],
                       "images": designer.message_image_paths(r["pid"], r["images"])})
        q = ("SELECT c.id, c.text, c.edited, c.images, c.project_id AS pid, p.slug FROM comments c JOIN projects p ON p.id=c.project_id "
             f"WHERE c.author='user' AND c.status='open' AND c.seen_by_claude=0 AND c.batch_id IS NULL AND {free}"
             + (" AND c.project_id=?" if pid else "") + " ORDER BY c.id")
        for r in con.execute(q, (pid,) if pid else ()).fetchall():
            ev.append({"type": "comment", "project": r["slug"], "id": r["id"], "text": ("(edited) " if r["edited"] else "") + r["text"],
                       "images": commentimages.paths(r["pid"], commentimages.names_of(r))})
        ev += batches.pending_events(con, pid, free)     # a sent batch is ONE event
        ev += printagent.pending_events(con, pid, host)  # a print job waiting for review (contract 23)
        return ev


@app.get("/api/wait")
async def wait_for_events(project: str | None = None, timeout: float = 60, watcher: bool = False):
    timeout = max(0.0, min(float(timeout), 600.0))
    if project:
        with db() as con:
            project_row(con, project)
    gen = PRESENCE["gen"]
    if not watcher:                  # a watcher's polling says nothing about the session it watches
        PRESENCE["waiting"] += 1
        PRESENCE["last_seen"] = time.time()
    try:
        end = time.time() + timeout
        while True:
            ev = await asyncio.to_thread(pending_events, project)
            if ev:
                return {"events": ev}
            if time.time() >= end or activity.SHUTDOWN.is_set():   # long-poll ends on shutdown (like SSE)
                return {"events": []}
            await asyncio.sleep(1)
    finally:
        if not watcher and gen == PRESENCE["gen"]:
            PRESENCE["waiting"] -= 1
            PRESENCE["last_seen"] = time.time()


# ------------------------------------------------------------------ thumbnails
class ThumbIn(BaseModel):
    image: str


def _version_dir(vid):
    with db() as con:
        v = live_version(con, vid)
    return vdir_row(v)


@app.post("/api/versions/{vid}/thumbnail")
def post_thumbnail(vid: int, body: ThumbIn):
    path = _version_dir(vid) / "thumb.png"
    if path.exists():
        return {"ok": True, "stored": False}
    if not body.image.startswith("data:image/png;base64,"):
        raise HTTPException(400, "image must be a PNG data URL")
    path.write_bytes(base64.b64decode(body.image.split(",", 1)[1]))
    return {"ok": True, "stored": True}


@app.get("/api/versions/{vid}/thumbnail")
def get_thumbnail(vid: int):
    path = _version_dir(vid) / "thumb.png"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")


# ------------------------------------------------------------------ exact measurement
class MeasureIn(BaseModel):
    a: dict
    b: dict | None = None


def ensure_brep(d):
    """Old versions have no part.brep: regenerate it by re-running the worker in a temp dir."""
    if (d / "part.brep").exists():
        return
    import shutil
    import tempfile
    with build_lock:
        if (d / "part.brep").exists():
            return
        tmp = Path(tempfile.mkdtemp(prefix="clad-rebuild-"))
        try:
            (tmp / "part.py").write_bytes((d / "part.py").read_bytes())
            (tmp / "printer.json").write_bytes((d / "printer.json").read_bytes())
            for f in d.iterdir():       # aux files such as source.step
                if f.is_file() and not f.is_symlink() and f.name not in RESERVED:
                    shutil.copyfile(f, tmp / f.name)
            sandbox.run(["server.worker", str(tmp / "part.py"), str(tmp), str(tmp / "printer.json")],
                        rw_dir=tmp, timeout=BUILD_TIMEOUT, mem_mb=BUILD_MEM_MB)
            if (tmp / "part.brep").is_file() and not (tmp / "part.brep").is_symlink():
                shutil.copy(tmp / "part.brep", d / "part.brep")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if not (d / "part.brep").exists():
        raise HTTPException(500, "could not regenerate part.brep for this version")


@app.post("/api/versions/{vid}/measure")
def measure_version(vid: int, body: MeasureIn):
    return _measure(_version_dir(vid), body)


@app.post("/api/projects/{ref}/measure")
@app.post("/api/projects/{ref}/parts/{part}/measure")
def measure_latest(ref: str, body: MeasureIn, part: str | None = None):
    return _measure(vdir_row(_latest_for(ref, part)), body)


def _scratch_root():
    r = DATA / "tmp"
    r.mkdir(parents=True, exist_ok=True)
    return r


def _measure(d, body):
    ensure_brep(d)
    scratch = Path(tempfile.mkdtemp(prefix="clad-measure-", dir=_scratch_root()))
    try:
        proc = sandbox.run(["server.measure", str(d), json.dumps(body.model_dump())], rw_dir=scratch,
                           ro_paths=[d], timeout=30, mem_mb=min(BUILD_MEM_MB, 2048))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if proc.timed_out:
        raise HTTPException(504, "measurement timed out")
    try:
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        assert isinstance(res, dict)
    except Exception:
        raise HTTPException(500, "measure failed: " + (proc.sandbox_error or proc.stderr or proc.stdout)[-1000:])
    if "error" in res:
        raise HTTPException(400, res["error"])
    return res


sandbox.startup_log()
mates.register(app, sys.modules[__name__])         # /api/projects/{ref}/mates... (agent-only writes, drive for users)
assembly.register(app, sys.modules[__name__])      # /api/projects/{ref}/assembly... (must precede the static mount)
printlist.register(app, sys.modules[__name__])     # printed marks in the assembly (contract 33)
springs.register(app, sys.modules[__name__])       # PATCH .../instances/{iid}/flex (contract 18)
batches.register(app, sys.modules[__name__])       # edit batches (contract 8)
asks.register(app, sys.modules[__name__])          # questions in the chat (kind=question, reply_to)
guides.register(app, sys.modules[__name__])        # assembly guides (contract 50; after asks: its message columns)
with db() as _con:
    commentimages.migrate(_con)                    # comments.images (contract 10)
    library.migrate(_con)                          # component library tables + parts.library_ref/rev (contract 13)
activity.register(app, sys.modules[__name__])      # live activity: SSE events, steps, diff (contract 6)
simroutes.register(app, sys.modules[__name__])      # simulations: studies, runs, results (contract 11)
genroutes.register(app, sys.modules[__name__])      # generative design: studies, runs, results (contract 19)
renderroutes.register(app, sys.modules[__name__])   # still renders (contract 21)
printroutes.register(app, sys.modules[__name__])    # print window: slicing jobs (contract 23)
printerroutes.register(app, sys.modules[__name__])  # the printer: settings, status, test (contract 29)
libtransfer.register(app, sys.modules[__name__])   # .cladlib export / import (contract 51): before the {slug} routes
library.register(app, sys.modules[__name__])       # component library (contract 13)
transfer.register(app, sys.modules[__name__])       # GET .../export: a project as one file (contract 44)
designerstatus.register(app, sys.modules[__name__])   # live status and tokens of the designer container (contract 39)
app.router.on_startup.append(library.startup_seed)
mcp_server.register(app, sys.modules[__name__])     # /mcp + OAuth for users' own Claude (contract 17; before the static mount)
if local.ENABLED:
    local.register(app, sys.modules[__name__])        # local mode: login link and packs (contract 41; before the static mount)


@app.get("/healthz")
def healthz():
    return {"ok": True, "public_url": os.environ.get("CLAD_PUBLIC_URL", "").rstrip("/") or None}


@app.get("/")
def index(request: Request):
    resp = compress.static_response(WEB / "index.html", os.stat(WEB / "index.html"), request.scope,
                                    not_modified=_web.is_not_modified)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


class _WebFiles(StaticFiles):
    """The UI's JS/CSS change often: make browsers revalidate (ETag, so unchanged files are a cheap 304) on every load."""
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    def file_response(self, full_path, stat_result, scope, status_code=200):
        return compress.static_response(full_path, stat_result, scope, status_code, self.is_not_modified)


_web = _WebFiles(directory=WEB)
app.mount("/", _web, name="web")
# Last, so that it is the outermost: the middlewares added above (activity.py) read the response bodies.
app.add_middleware(compress.GzipText)  # gzip for text answers, never for streams or login (contract 36)

