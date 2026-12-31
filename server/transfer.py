"""Export one project to one .cladproj file and import it on any Clad server (contract 44).

Format `clad-project` 1, a zip:
  manifest.json   {format, version, clad, exported, project, counts}
  data.json       {table: [rows]} for the project's tables (SPEC below), "library": the referenced components
  files/data/...  what lives under data/projects/<pid>/ (old ids in the paths)
  files/work/<part slug>/<file>          the parts' work dirs (part.py, source.step ...)
  files/library/<item id>/rev-<n>/<file> the referenced library revisions

Import trusts nothing in the file: names, sizes and types are checked, only known columns are read, every id is given anew
(an id the file does not define becomes -1), stored paths are rebuilt, and no code from the file is run.
"""
import ast
import asyncio
import gzip
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import stat
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import activity, assembly, auth, designer, guides, library, projthumb, springs

log = logging.getLogger("clad.transfer")
FORMAT, VERSION = "clad-project", 1
CLAD_VERSION = "1.1.0"
CHUNK = 1024 * 1024


def max_bytes():
    """CLAD_IMPORT_MAX_MB: the largest file accepted, and the largest total it may unpack to."""
    try:
        return max(1, int(os.environ.get("CLAD_IMPORT_MAX_MB", "4096"))) * 1024 * 1024
    except ValueError:
        return 4096 * 1024 * 1024


MAX_ENTRIES = 200_000
MAX_DIRECTORY = 64 * 1024 * 1024        # the zip's own file list
MAX_DATA_JSON = 256 * 1024 * 1024
MAX_FILE = 2 * 1024 * 1024 * 1024
MAX_JSON_FILE = 256 * 1024 * 1024
MAX_VIEW = 512 * 1024 * 1024            # a view mesh, unpacked
MAX_ROWS = 500_000
MAX_TEXT = 4 * 1024 * 1024

# table -> {column: type}: i int, f float, s text, j JSON text; a trailing ? allows null. Only these are exported and read.
SPEC = {
    "parts": "id:i slug:s name:s kind:s created:f idx:i library_ref:i? library_rev:i? grp:s? unplaced:i print_override:i?",
    "versions": "id:i part_id:i num:i message:s? stats:j? created:f pruned:i source:s? tokens_in:i? tokens_out:i? "
                "tokens_cache_read:i? tokens_cache_write:i?",
    "instances": "id:i part_id:i name:s tx:f ty:f tz:f rx:f ry:f rz:f visible:i idx:i ground:i flex:j? printed:f?",
    "mates": "id:i name:s type:s alias:s? a_inst:i a_conn:j b_inst:i b_conn:j offset:f angle:f vals:j limits:j status:s note:s created:f",
    "batches": "id:i created:f sent:f? note:s status:s",
    "comments": "id:i version_id:i author:s text:s status:s selections:j camera:j? snapshot:s? addressed_version:i? created:f updated:f "
                "seen_by_claude:i instance_id:i? world_point:j? seen_by_claude_at:f? batch_id:i? images:j? edited:i",
    "comment_anchors": "comment_id:i version_id:i selections:j match:s",
    "replies": "id:i comment_id:i author:s text:s created:f",
    "messages": "id:i author:s text:s selections:j snapshot:s? version_id:i? read_by_claude:i created:f images:j? seen_by_claude_at:f? "
                "batch_id:i? kind:s? options:j? comment_id:i? ask_part:s? reply_to:i?",
    "assembly_guides": "id:i title:s steps:j created:f updated:f message_id:i?",
    "sim_studies": "id:i name:s type:s config:j created:f updated:f",
    "sim_runs": "id:i study_id:i n:i status:s snapshot:j log:s timings:s? summary:j? error:s? created:f started:f? finished:f?",
    "sim_rounds": "id:i study_id:i n:i status:s note:s verdict:s base:i? data:j answer:s seen:i created:f",
    "sim_guard": "data:j",
    "sim_known": "key:s text:s created:f",
    "gen_studies": "id:i name:s config:j created:f updated:f",
    "gen_runs": "id:i study_id:i n:i status:s snapshot:j log:s progress:s? timings:s? summary:j? error:s? created:f started:f? "
                "finished:f? kind:s",
    "renders": "id:i kind:s config:j status:s progress:s? error:s? files:j? stats:j? created:f started:f? finished:f?",
    "render_materials": "part_id:i preset:s? color:s?",
    "print_prefs": "part_id:i material:s? include:i? qty:i? single_qty:i?",
    "print_jobs": "id:i part_id:i? status:s printer:s nozzle:s config:j pending:j? result:j? progress:s? error:s? review:s "
                  "review_note:s? review_at:f? review_seen:i created:f finished:f?",
}
SPEC = {t: dict(c.split(":") for c in s.split()) for t, s in SPEC.items()}
PROJECT_SPEC = dict(c.split(":") for c in "name:s slug:s description:s? printer:j created:f name_auto:i".split())
SKIPPED_TABLES = {"activity", "designer_runs"}          # logs
FINAL = ("done", "failed", "cancelled")

SEG = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_ .+()-]{0,118}[A-Za-z0-9_)+-])?")
EXTS = {".py", ".step", ".stp", ".stl", ".3mf", ".brep", ".json", ".log", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".gz",
        ".bin", ".npz", ".mp4", ".txt", ".csv", ".dxf"}
STORED = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".gz", ".3mf", ".npz", ".mp4"}
PART_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
_import_lock = threading.Lock()


class TransferError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _ext(name):
    return os.path.splitext(name)[1].lower()


def _ok_name(name):
    return bool(SEG.fullmatch(name)) and _ext(name) in EXTS


# ====================================================================== export
def _walk(base, arc, out):
    """Every regular, allowed file under base -> (arcname, path). Symlinks and hidden files are left out."""
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if e.is_symlink() or not SEG.fullmatch(e.name) or ".tmp." in e.name:      # a picture being written
            continue
        if e.is_dir():
            _walk(e.path, f"{arc}/{e.name}", out)
        elif e.is_file() and _ext(e.name) in EXTS:
            out.append((f"{arc}/{e.name}", Path(e.path)))


def _one(path, arc, out):
    path = Path(path)
    if _ok_name(path.name) and path.is_file() and not path.is_symlink():
        out.append((arc, path))
        return True
    return False


def _rows(con, table, where, args):
    cols = SPEC[table]
    return [{c: r[c] for c in cols if c in r.keys()} for r in con.execute(f"SELECT * FROM {table} WHERE {where}", args)]


def _brep_hash(d):
    for name in ("part.brep", "source.step"):
        f = Path(d) / name
        if f.is_file() and not f.is_symlink():
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                while chunk := fh.read(CHUNK):
                    h.update(chunk)
            return f"{name}:{h.hexdigest()}"
    return None


def _used_components(con, data, work_sources):
    """{item id: {rev, ...}} of everything the project's parts place or call with library()."""
    used = {}

    def add(slug=None, iid=None, rev=None):
        it = con.execute("SELECT id, current_rev FROM library_items WHERE " + ("id=?" if iid is not None else "slug=?"),
                         (iid if iid is not None else slug,)).fetchone()
        if it:
            used.setdefault(it["id"], set()).add(rev if rev is not None else it["current_rev"])

    for p in data["parts"]:
        if p.get("library_ref") is not None:
            add(iid=p["library_ref"], rev=p.get("library_rev"))
    for v in data["versions"]:
        try:
            for u in (json.loads(v["stats"] or "{}").get("library") or []):
                add(slug=u.get("slug"), rev=u.get("rev"))
        except (ValueError, AttributeError):
            pass
    from . import libruntime
    for src in [v.get("source") for v in data["versions"]] + work_sources:
        if src and "library" in src:
            try:
                for slug, rev in libruntime.find_calls(src):
                    add(slug=slug, rev=rev)
            except libruntime.LibraryCallError:
                pass
    return used


def collect(m, ref, stage):
    """One consistent picture of a project: -> (manifest, data, [(arcname, path)]). Files are linked (or copied) into `stage`
    while no build can change them, so the download can take its time."""
    files, work = [], []
    with m.build_lock:
        with m.db() as con:
            con.execute("BEGIN")
            p = m.project_row(con, ref)
            pid = p["id"]
            root = m.DATA / "projects" / str(pid)
            q = "project_id=?"
            data = {"project": {c: p[c] for c in PROJECT_SPEC if c in p.keys()}}
            for t in ("parts", "versions", "instances", "mates", "batches", "comments", "messages", "sim_studies", "sim_rounds",
                      "sim_guard", "sim_known", "gen_studies", "render_materials", "print_prefs", "assembly_guides"):
                where = "part_id IN (SELECT id FROM parts WHERE project_id=?)" if t == "render_materials" else q
                data[t] = _rows(con, t, where, (pid,))
            for t in ("sim_runs", "gen_runs", "renders"):
                data[t] = _rows(con, t, q + " AND status IN ('done','failed','cancelled')", (pid,))
            data["sim_rounds"] = [r for r in data["sim_rounds"] if r["status"] != "running"]
            data["print_jobs"] = _rows(con, "print_jobs", q + " AND status NOT IN ('queued','slicing')", (pid,))
            for t in ("comment_anchors", "replies"):
                data[t] = _rows(con, t, "comment_id IN (SELECT id FROM comments WHERE project_id=?)", (pid,))

            for v in data["versions"]:
                if not v["pruned"]:
                    _walk(m.vdir(pid, v["part_id"], v["num"]), f"files/data/parts/{v['part_id']}/v{v['num']}", files)
            _one(root / "thumb.png", "files/data/thumb.png", files)
            # snapshot columns hold absolute paths of this server: only the fact travels, the file under its row's id
            for t, k in (("comments", "c"), ("messages", "m")):
                for r in data[t]:
                    path = r.get("snapshot")
                    r["snapshot"] = None
                    if path and Path(path).parent == root / "snapshots" and _one(path, f"files/data/snapshots/{k}{r['id']}.png", files):
                        r["snapshot"] = f"{k}{r['id']}.png"
            for t, sub in (("comments", "comment_images"), ("messages", "uploads")):
                for r in data[t]:
                    for name in _names(r.get("images")):
                        _one(root / sub / name, f"files/data/{sub}/{name}", files)
            for kind, table in (("sims", "sim_runs"), ("gens", "gen_runs")):
                for r in data[table]:
                    base = f"{kind}/{r['study_id']}/runs/{r['n']}"
                    _walk(root / base, f"files/data/{base}", files)
            for r in data["renders"]:
                for name in (json.loads(r["files"]) if r["files"] else []):
                    _one(root / "renders" / str(r["id"]) / name, f"files/data/renders/{r['id']}/{name}", files)
            for r in data["print_jobs"]:
                _walk(root / "prints" / str(r["id"]), f"files/data/prints/{r['id']}", files)

            sources = []
            for part in data["parts"]:
                wd = m.work_dir(p["slug"], part["slug"])
                if not wd.is_dir() or wd.is_symlink():
                    continue
                for e in sorted(os.scandir(wd), key=lambda e: e.name):
                    if e.is_file(follow_symlinks=False) and _ok_name(e.name):
                        work.append((f"files/work/{part['slug']}/{e.name}", Path(e.path)))
                        if e.name.endswith(".py"):
                            sources.append(Path(e.path).read_text(errors="replace"))

            comps = []
            for iid, revs in sorted(_used_components(con, data, sources).items()):
                it = con.execute("SELECT * FROM library_items WHERE id=?", (iid,)).fetchone()
                entry = {k: it[k] for k in ("slug", "name", "category", "description", "tags", "specs", "generic", "source_kind",
                                            "creator_name", "created")}
                entry.update(key=iid, revisions=[])
                for rev in sorted(revs):
                    r = con.execute("SELECT * FROM library_revisions WHERE item_id=? AND rev=?", (iid, rev)).fetchone()
                    if not r:
                        continue
                    d = library.rev_dir(iid, rev)
                    entry["revisions"].append({**{k: r[k] for k in ("rev", "created", "creator_name", "note", "source_kind",
                                                                    "filename", "solids", "faces", "volume", "bbox", "stats")},
                                               "hash": _brep_hash(d)})
                    _walk(d, f"files/library/{iid}/rev-{rev}", files)
                if entry["revisions"]:
                    comps.append(entry)
            data["library"] = comps

        # a hard link costs nothing and keeps the content when a version is pruned or deleted meanwhile
        staged = []
        for i, (arc, path) in enumerate(files):
            dest = stage / str(i)
            try:
                os.link(path, dest)
            except OSError:
                shutil.copyfile(path, dest)
            staged.append((arc, dest))
        for arc, path in work:                       # work files are edited in place: copies
            dest = stage / f"w{len(staged)}"
            shutil.copyfile(path, dest)
            staged.append((arc, dest))

    counts = {t: len(data[t]) for t in SPEC}
    counts.update(library=len(data["library"]), files=len(staged), bytes=sum(d.stat().st_size for _, d in staged))
    manifest = {"format": FORMAT, "version": VERSION, "clad": CLAD_VERSION, "exported": time.time(),
                "project": data["project"]["name"], "counts": counts}
    return manifest, data, staged


def _names(images):
    try:
        names = json.loads(images) if images else []
    except ValueError:
        return []
    return [n for n in names if isinstance(n, str) and designer._NAME_RE.match(n)] if isinstance(names, list) else []


class _Sink(io.RawIOBase):
    """What zipfile writes, collected until the response takes it (not seekable: zipfile adds data descriptors)."""
    def __init__(self):
        self.parts, self.size = [], 0

    def writable(self):
        return True

    def write(self, b):
        self.parts.append(bytes(b))
        self.size += len(b)
        return len(b)

    def take(self):
        out, self.parts, self.size = b"".join(self.parts), [], 0
        return out


def _zipinfo(name, stored=False):
    zi = zipfile.ZipInfo(name, time.localtime()[:6])
    zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    zi._compresslevel = zi.compress_level = 1          # fast; the big files are meshes and STEP text
    return zi


def stream(manifest, data, staged, stage):
    """The zip, piece by piece: at most about one chunk is held."""
    sink = _Sink()
    try:
        with zipfile.ZipFile(sink, "w", allowZip64=True) as z:
            z.writestr(_zipinfo("manifest.json"), json.dumps(manifest))
            z.writestr(_zipinfo("data.json"), json.dumps(data))
            for arc, path in staged:
                with open(path, "rb") as src, z.open(_zipinfo(arc, _ext(arc) in STORED), "w", force_zip64=True) as dst:
                    while chunk := src.read(CHUNK):
                        dst.write(chunk)
                        if sink.size >= CHUNK:
                            yield sink.take()
                if sink.size >= CHUNK:
                    yield sink.take()
        yield sink.take()
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _new_tmp(m, kind):
    root = m.DATA / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob(f"{kind}-*"):               # left by a server that was stopped half way
        try:
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    d = root / f"{kind}-{uuid.uuid4().hex}"
    d.mkdir()
    return d


# ====================================================================== import: the archive
def _bad(msg):
    return TransferError(f"not a valid Clad project file: {msg}")


def _open(path):
    """The zip with every entry checked; -> (ZipFile, {name: ZipInfo})."""
    try:
        with open(path, "rb") as f:
            end = zipfile._EndRecData(f)
        if not end:
            raise _bad("not a zip file")
        if end[zipfile._ECD_SIZE] > MAX_DIRECTORY or end[zipfile._ECD_ENTRIES_TOTAL] > MAX_ENTRIES:
            raise _bad("too many files")
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeDecodeError, NotImplementedError) as ex:
        raise _bad(str(ex)) from None
    infos, total = {}, 0
    for zi in z.infolist():
        name = zi.orig_filename
        parts = name.split("/")
        if name in ("manifest.json", "data.json"):
            pass
        elif len(parts) < 3 or parts[0] != "files" or parts[1] not in ("data", "work", "library") or \
                not all(SEG.fullmatch(x) for x in parts[2:]) or _ext(name) not in EXTS or len(name) > 400:
            raise _bad(f"unexpected entry {name[:80]!r}")
        mode = zi.external_attr >> 16
        if mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise _bad(f"{name[:80]!r} is not a plain file")
        if zi.flag_bits & 1 or zi.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _bad(f"{name[:80]!r}: encrypted or unknown compression")
        if name in infos:
            raise _bad(f"{name[:80]!r} is in it twice")
        if zi.file_size > MAX_FILE:
            raise TransferError(f"{name[:80]!r} is too large", 413)
        total += zi.file_size
        infos[name] = zi
    if total > max_bytes():
        raise TransferError(f"the file unpacks to more than {max_bytes() // CHUNK} MB (CLAD_IMPORT_MAX_MB)", 413)
    return z, infos, total


def _json(z, infos, name, limit):
    zi = infos.get(name)
    if zi is None:
        raise _bad(f"{name} is missing")
    if zi.file_size > limit:
        raise TransferError(f"{name} is too large", 413)
    try:
        return json.loads(z.read(zi), parse_constant=_no_constant)
    except (ValueError, RecursionError, zipfile.BadZipFile, EOFError) as ex:
        raise _bad(f"{name}: {str(ex)[:120]}") from None


def _no_constant(s):
    raise ValueError(f"{s} is not allowed")


def _check_value(v, typ, where):
    if v is None:
        if typ.endswith("?"):
            return None
        raise _bad(f"{where} is missing")
    k = typ[0]
    if k == "i" and isinstance(v, int) and not isinstance(v, bool) and abs(v) < 2 ** 62:
        return v
    if k == "f" and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    if k == "s" and isinstance(v, str) and len(v) <= MAX_TEXT:
        return v
    if k == "j" and isinstance(v, str) and len(v) <= 16 * MAX_TEXT:
        try:
            x = json.loads(v, parse_constant=_no_constant)
        except (ValueError, RecursionError):
            raise _bad(f"{where} is not JSON") from None
        if isinstance(x, (dict, list)):
            return v
    raise _bad(f"{where} has the wrong type")


def _check_data(data):
    """Only the known columns, each of its type. A column an older Clad did not have stays out (its default applies)."""
    if not isinstance(data, dict) or not isinstance(data.get("project"), dict):
        raise _bad("data.json")
    out = {"project": {c: _check_value(data["project"].get(c), t, f"project.{c}") for c, t in PROJECT_SPEC.items()
                       if c in data["project"] or c in ("name", "slug", "printer")}}
    for table, spec in SPEC.items():
        rows = data.get(table, [])
        if not isinstance(rows, list) or len(rows) > MAX_ROWS or not all(isinstance(r, dict) for r in rows):
            raise _bad(table)
        out[table] = [{c: _check_value(r[c], t, f"{table}.{c}") for c, t in spec.items() if c in r} for r in rows]
        for r in out[table]:
            missing = [c for c, t in spec.items() if c not in r and not t.endswith("?") and c in _NEEDED]
            if missing:
                raise _bad(f"{table}.{missing[0]} is missing")
        if "id" in spec:
            ids = [r["id"] for r in out[table]]
            if len(set(ids)) != len(ids):
                raise _bad(f"{table}: ids repeat")
    out["library"] = _check_library(data.get("library", []))
    return out


_NEEDED = {"id", "part_id", "slug", "name", "kind", "num", "study_id", "n", "status", "version_id", "comment_id", "a_inst",
           "b_inst", "a_conn", "b_conn", "type", "config", "snapshot", "data", "key", "text", "selections", "author",
           "title", "steps"} - {"snapshot"}


def _check_library(items):
    if not isinstance(items, list) or len(items) > 10_000:
        raise _bad("library")
    out = []
    for it in items:
        try:
            x = {"key": _check_value(it["key"], "i", "library.key"), "slug": _check_value(it["slug"], "s", "library.slug"),
                 "name": _check_value(it["name"], "s", "library.name")[:80], "revisions": []}
            if not library.slug_ok(x["slug"]):
                raise _bad("library slug")
            for k in ("category", "description", "tags", "specs", "source_kind", "creator_name"):
                x[k] = _check_value(it.get(k), "s?", f"library.{k}")
            x["generic"] = 1 if it.get("generic") else 0
            for k in ("tags", "specs"):
                v = json.loads(x[k] or "[]")
                if not isinstance(v, list):
                    raise _bad(f"library.{k}")
            x["tags"] = json.dumps(library.clean_tags(json.loads(x["tags"] or "[]")))
            x["specs"] = json.dumps(library.clean_specs(json.loads(x["specs"] or "[]")))
            for r in it["revisions"]:
                rv = {"rev": _check_value(r["rev"], "i", "library.rev"), "solids": _check_value(r.get("solids", 1), "i", "library.solids"),
                      "faces": _check_value(r.get("faces", 0), "i", "library.faces"),
                      "volume": _check_value(r.get("volume"), "f?", "library.volume")}
                for k in ("creator_name", "note", "source_kind", "filename"):
                    rv[k] = _check_value(r.get(k), "s?", f"library.{k}")
                for k in ("bbox", "stats"):
                    rv[k] = _check_value(r.get(k), "j?", f"library.{k}")
                if not 0 < rv["rev"] < 10_000:
                    raise _bad("library.rev")
                x["revisions"].append(rv)
            if not x["revisions"] or len({r["rev"] for r in x["revisions"]}) != len(x["revisions"]):
                raise _bad("library revisions")
        except (KeyError, TypeError, ValueError, HTTPException) as ex:
            raise _bad(f"library: {ex}") from None
        out.append(x)
    if len({x["key"] for x in out}) != len(out):
        raise _bad("library keys repeat")
    return out


def _check_content(path, name):
    """The file is what its name says. Nothing is executed or parsed by the CAD kernel."""
    ext = _ext(name)
    with open(path, "rb") as f:
        head = f.read(2048)
    size = path.stat().st_size
    magic = {".png": (b"\x89PNG",), ".jpg": (b"\xff\xd8",), ".jpeg": (b"\xff\xd8",), ".gif": (b"GIF8",), ".webp": (b"RIFF",),
             ".gz": (b"\x1f\x8b",), ".3mf": (b"PK",), ".npz": (b"PK",)}.get(ext)
    ok = True
    if not size:
        return
    if magic:
        ok = head.startswith(magic)
    elif ext == ".mp4":
        ok = head[4:8] == b"ftyp"
    elif ext in (".step", ".stp"):
        ok = head.lstrip().upper().startswith(b"ISO-10303-21")
    elif ext == ".json":
        ok = size <= MAX_JSON_FILE
        if ok:
            try:
                json.loads(path.read_bytes())
            except (ValueError, RecursionError):
                ok = False
    if ok and ext == ".gz":                     # the server unpacks view meshes for some browsers
        total = 0
        try:
            with gzip.open(path, "rb") as z:
                while chunk := z.read(CHUNK):
                    total += len(chunk)
                    if total > MAX_VIEW:
                        ok = False
                        break
        except (OSError, EOFError, ValueError):
            ok = False
        except Exception:                       # zlib.error
            ok = False
    if not ok:
        raise _bad(f"{name[:80]!r} is not a {ext[1:]} file")


def _extract(z, infos, stage):
    """Every file into stage/<its name under files/>. The names were checked in _open."""
    for name, zi in infos.items():
        if not name.startswith("files/"):
            continue
        dest = stage.joinpath(*name.split("/")[1:])
        dest.parent.mkdir(parents=True, exist_ok=True)
        left = zi.file_size
        try:
            with z.open(zi) as src, open(dest, "xb") as out:
                while chunk := src.read(CHUNK):
                    left -= len(chunk)
                    if left < 0:
                        raise _bad(f"{name[:80]!r} is larger than it says")
                    out.write(chunk)
        except (zipfile.BadZipFile, EOFError, FileExistsError, NotADirectoryError, IsADirectoryError) as ex:
            raise _bad(f"{name[:80]!r}: {ex}") from None
        except OSError as ex:
            raise TransferError(f"could not unpack: {ex.strerror}", 507) from None
        except Exception as ex:                  # zlib.error
            if isinstance(ex, TransferError):
                raise
            raise _bad(f"{name[:80]!r}: {ex}") from None
        _check_content(dest, name)


# ====================================================================== import: new ids
ID_KEYS = {"instance": "inst", "instance_id": "inst", "inst": "inst", "part_id": "part", "version_id": "version",
           "static_study": "study", "study_id": "study", "mate": "mate"}


def _to(maps, kind, v):
    """The new id of an old one; anything the file does not define points at nothing."""
    if v is None:
        return None
    try:
        return maps[kind].get(int(v), -1)
    except (TypeError, ValueError, OverflowError):
        return -1


def remap(x, maps, key=None, depth=0):
    """A stored JSON value with every id in it replaced. maps: {"inst"|"part"|"version"|"mate"|"study": {old: new}}."""
    if depth > 60:
        raise _bad("data nested too deeply")
    if key in ID_KEYS and not isinstance(x, dict):
        if isinstance(x, list):
            return [_to(maps, ID_KEYS[key], v) for v in x]
        return _to(maps, ID_KEYS[key], x)
    if key == "version" and not isinstance(x, (dict, list)):
        return x if x is None or x == "latest" else _to(maps, "version", x)
    if key in ("instances", "mates") and isinstance(x, list):
        kind = "inst" if key == "instances" else "mate"
        return [{**remap(v, maps, None, depth + 1), "id": _to(maps, kind, v.get("id"))} if isinstance(v, dict) and "id" in v
                else remap(v, maps, None, depth + 1) if isinstance(v, (dict, list)) else _to(maps, kind, v) for v in x]
    if key == "mate_report" and isinstance(x, list):
        return remap(x, maps, "mates", depth)
    if key == "study" and isinstance(x, dict) and "id" in x:
        return {**x, "id": _to(maps, "study", x["id"])}
    if isinstance(x, dict):
        if key in ("mates", "mate_cfg", "joints", "placed") and x and all(k.isdigit() for k in x):
            kind = "inst" if key == "placed" else "mate"
            return {str(_to(maps, kind, k)): remap(v, maps, None, depth + 1) for k, v in x.items()}
        return {_text(k, maps): remap(v, maps, k, depth + 1) for k, v in x.items()}
    if isinstance(x, list):
        return [remap(v, maps, None, depth + 1) for v in x]
    if isinstance(x, str):
        return _text(x, maps)
    return x


def _text(s, maps):
    """Labels such as "inst:12" or "joint:7" inside stored keys."""
    if "inst:" in s:
        s = re.sub(r"\binst:(\d{1,18})\b", lambda g: f"inst:{_to(maps, 'inst', g[1])}", s)
    if "joint:" in s:
        s = re.sub(r"\bjoint:(\d{1,18})\b", lambda g: f"joint:{_to(maps, 'mate', g[1])}", s)
    return s


def _remap_text(s, maps):
    return None if s is None else json.dumps(remap(json.loads(s), maps))


def rewrite_library(source, renames):
    """library("old"[, rev=N]) -> the slug and revision the component has on this server. renames: {old: (new, {old rev: new})}.
    Only the two literals change."""
    if not source or "library" not in source:
        return source
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return source
    lines = source.encode().split(b"\n")
    edits = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "library"):
            continue
        name = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "name"), None)
        if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
            continue
        hit = renames.get(name.value.strip().lower())
        if not hit:
            continue
        new, revs = hit
        if new != name.value and name.lineno == name.end_lineno:
            edits.append((name.lineno, name.col_offset, name.end_col_offset, json.dumps(new)))
        rev = n.args[1] if len(n.args) > 1 else next((k.value for k in n.keywords if k.arg == "rev"), None)
        if isinstance(rev, ast.Constant) and revs.get(rev.value, rev.value) != rev.value and rev.lineno == rev.end_lineno:
            edits.append((rev.lineno, rev.col_offset, rev.end_col_offset, str(revs[rev.value])))
    for line, a, b, text in sorted(edits, reverse=True):
        lines[line - 1] = lines[line - 1][:a] + text.encode() + lines[line - 1][b:]
    return b"\n".join(lines).decode()


# ====================================================================== import: rows and files
def _insert(con, table, row):
    cols = list(row)
    return con.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                       [row[c] for c in cols]).lastrowid


def _move(src, dest):
    if src.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        return True
    return False


def _library_import(m, con, comps, stage, made):
    """Each referenced component: an identical one already here (same geometry), else a new one in the folder "Imported".
    -> ({old key: (item id, {old rev: new rev}, new slug)}, {old slug: (new slug, revs)}, names added)"""
    by_key, renames, added = {}, {}, []
    for c in comps:
        dirs = {r["rev"]: stage / "library" / str(c["key"]) / f"rev-{r['rev']}" for r in c["revisions"]}
        hashes = {rev: _brep_hash(d) for rev, d in dirs.items()}
        if not all(hashes.values()):
            raise _bad(f"the files of the library component {c['slug']!r} are missing")
        match = None
        candidates = {}
        for r in c["revisions"]:
            for row in con.execute("SELECT r.item_id, r.rev FROM library_revisions r JOIN library_items i ON i.id=r.item_id "
                                   "WHERE i.deleted=0 AND r.faces=? AND r.solids=?", (r["faces"], r["solids"])):
                if _brep_hash(library.rev_dir(row["item_id"], row["rev"])) == hashes[r["rev"]]:
                    candidates.setdefault(row["item_id"], {}).setdefault(r["rev"], row["rev"])
        for iid, revs in sorted(candidates.items()):
            if len(revs) == len(c["revisions"]):
                match = (iid, revs)
                break
        if match:
            iid, revs = match
            slug = con.execute("SELECT slug FROM library_items WHERE id=?", (iid,)).fetchone()["slug"]
        else:
            user = auth.current()
            uid = None if not user or user["service"] else user["id"]
            folder = con.execute("SELECT id FROM library_folders WHERE parent_id IS NULL AND name='Imported' COLLATE NOCASE").fetchone()
            folder = folder[0] if folder else _insert(con, "library_folders",
                                                      {"name": "Imported", "parent_id": None, "created_by": uid,
                                                       "created": time.time(), "sort": 1000})
            slug = library.unique_slug(con, c["slug"])
            now = time.time()
            iid = _insert(con, "library_items", {
                "slug": slug, "name": c["name"], "category": library.clean_category(c["category"] or "other"),
                "description": (c["description"] or "")[:2000], "tags": c["tags"], "specs": c["specs"], "generic": c["generic"],
                "source_kind": (c["source_kind"] or "step")[:20], "creator_id": uid,
                "creator_name": (c["creator_name"] or "")[:80], "created": now, "updated": now,
                "current_rev": max(r["rev"] for r in c["revisions"]), "folder_id": folder})
            root = library.LIBDIR / str(iid)
            shutil.rmtree(root, ignore_errors=True)          # a leftover of an item that is gone
            made.append(root)
            for r in c["revisions"]:
                _insert(con, "library_revisions", {
                    "item_id": iid, "rev": r["rev"], "created": now, "creator_id": uid,
                    "creator_name": (r["creator_name"] or "")[:80], "note": (r["note"] or "")[:500],
                    "source_kind": (r["source_kind"] or "step")[:20], "filename": (r["filename"] or "")[:120] or None,
                    "solids": r["solids"], "faces": r["faces"], "volume": r["volume"], "bbox": r["bbox"], "stats": r["stats"]})
                _move(dirs[r["rev"]], library.rev_dir(iid, r["rev"]))
            revs = {r["rev"]: r["rev"] for r in c["revisions"]}
            added.append(c["name"])
        by_key[c["key"]] = (iid, revs, slug)
        renames[c["slug"]] = (slug, revs)
    return by_key, renames, added


def _project_slug(m, con, base):
    base = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:60] or "project"
    if base.isdigit() or base in ("import", "generate"):
        base = f"project-{base}"[:60]
    slug, n = base, 2
    while con.execute("SELECT 1 FROM projects WHERE slug=?", (slug,)).fetchone() or os.path.lexists(m.WORK / slug):
        slug, n = f"{base[:59 - len(str(n))].rstrip('-')}-{n}", n + 1
    return slug


def _printer(m, text):
    given = json.loads(text)
    out = dict(m.DEFAULT_PRINTER)
    for k, default in m.DEFAULT_PRINTER.items():
        v = given.get(k) if isinstance(given, dict) else None
        if isinstance(default, str) and isinstance(v, str):
            out[k] = v[:80]
        elif isinstance(default, list) and isinstance(v, list) and len(v) == len(default) \
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
            out[k] = v
        elif isinstance(default, (int, float)) and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
    return json.dumps(out)


def _check_rows(d):
    """Values that later become part of a path or choose what the server does."""
    seen = set()
    for x in d["parts"]:
        if not PART_SLUG.fullmatch(x["slug"]) or x["slug"] in seen or x["kind"] not in ("script", "imported", "library"):
            raise _bad("part slug or kind")
        seen.add(x["slug"])
    nums = set()
    for v in d["versions"]:
        if not 0 < v["num"] < 10 ** 9 or (v["part_id"], v["num"]) in nums:
            raise _bad("version numbers")
        nums.add((v["part_id"], v["num"]))
    for t in ("sim_runs", "gen_runs"):
        for r in d[t]:
            if r["status"] not in FINAL or not 0 < r["n"] < 10 ** 9:
                raise _bad(f"{t}: unfinished or bad run")
    for r in d["assembly_guides"]:
        try:
            guides.adds_of(guides.parse(json.loads(r["steps"]))["steps"])
        except guides.GuideError as ex:
            raise _bad(f"assembly guide: {ex}") from None
    for r in d["renders"]:
        files = json.loads(r.get("files") or "[]")
        if r["status"] not in FINAL or not isinstance(files, list) or not all(isinstance(f, str) and _ok_name(f) for f in files):
            raise _bad("renders")
    for r in d["print_jobs"]:
        res = json.loads(r.get("result") or "{}")
        if r["status"] in ("queued", "slicing") or not isinstance(res, dict):
            raise _bad("print jobs")
        names = [res[k] for k in ("run", "chosen") if res.get(k) is not None]
        variants = res.get("variants", {})
        if not isinstance(variants, dict) or not isinstance(res.get("materials", []), list):
            raise _bad("print result")
        if not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", x) for x in names + list(variants)):
            raise _bad("print result")


def _write(m, d, stage, made):
    """All rows and files of the new project, in one transaction. `made`: folders to remove when it fails."""
    user = auth.current()
    with m.build_lock:
        with m.db() as con:
            con.execute("BEGIN IMMEDIATE")
            comps, renames, added = _library_import(m, con, d["library"], stage, made)
            pr = d["project"]
            slug = _project_slug(m, con, pr["slug"])
            pid = _insert(con, "projects", {"name": pr["name"].strip()[:80] or "Imported project", "slug": slug,
                                            "description": (pr.get("description") or "")[:4000],
                                            "printer": _printer(m, pr["printer"]), "created": pr.get("created") or time.time(),
                                            "name_auto": 1 if pr.get("name_auto") else 0})
            auth.on_project_created(con, pid)
            root, workroot = m.DATA / "projects" / str(pid), m.WORK / slug
            shutil.rmtree(root, ignore_errors=True)           # ids are reused: nothing of an older project may show up
            made += [root, workroot]
            root.mkdir(parents=True)
            workroot.mkdir(parents=True)
            files = stage / "data"
            maps = {"part": {}, "version": {}, "inst": {}, "mate": {}, "study": {}}
            gmaps = {**maps, "study": {}}
            cmap, mmap, bmap = {}, {}, {}

            for x in d["parts"]:
                ref = x.get("library_ref")
                lib = comps.get(ref)
                if x["kind"] == "library" and not lib:
                    raise _bad(f"the library component of part {x['slug']!r} is missing")
                maps["part"][x["id"]] = _insert(con, "parts", {
                    **x, "id": None, "project_id": pid, "name": x["name"][:200],
                    "library_ref": lib[0] if lib else None,
                    "library_rev": lib[1].get(x.get("library_rev"), x.get("library_rev")) if lib else None})
            vrows = []
            for v in d["versions"]:
                part = maps["part"].get(v["part_id"])
                if part is None:
                    continue
                stats = v.get("stats")
                if stats and renames:
                    s = json.loads(stats)
                    if isinstance(s, dict) and isinstance(s.get("library"), list):
                        for u in s["library"]:
                            if isinstance(u, dict) and u.get("slug") in renames:
                                new, revs = renames[u["slug"]]
                                u["slug"], u["rev"] = new, revs.get(u.get("rev"), u.get("rev"))
                        stats = json.dumps(s)
                maps["version"][v["id"]] = _insert(con, "versions", {
                    **v, "id": None, "project_id": pid, "part_id": part, "stats": stats,
                    "source": rewrite_library(v.get("source"), renames)})
                vrows.append((v, part))
            instances = []
            for x in d["instances"]:
                part = maps["part"].get(x["part_id"])
                if part is None:
                    continue
                new = _insert(con, "instances", {**x, "id": None, "project_id": pid, "part_id": part, "flex": None})
                maps["inst"][x["id"]] = new
                instances.append((new, x.get("flex")))
            for new, flex in instances:
                if flex:
                    con.execute("UPDATE instances SET flex=? WHERE id=?", (_remap_text(flex, maps), new))
            for x in d["mates"]:
                if x["a_inst"] not in maps["inst"] or x["b_inst"] not in maps["inst"]:
                    continue
                maps["mate"][x["id"]] = _insert(con, "mates", {
                    **x, "id": None, "project_id": pid, "a_inst": maps["inst"][x["a_inst"]], "b_inst": maps["inst"][x["b_inst"]],
                    "a_conn": _remap_text(x["a_conn"], maps), "b_conn": _remap_text(x["b_conn"], maps)})
            for x in d["batches"]:
                # an unfinished batch of the other server is not waited for here
                status = "stopped" if x.get("status") == "open" and x.get("sent") else x.get("status") or "open"
                bmap[x["id"]] = _insert(con, "batches", {**x, "id": None, "project_id": pid, "status": status})
            snaps = root / "snapshots"

            def snapshot(name, prefix, new):
                if not name or not re.fullmatch(prefix + r"\d{1,18}\.png", name):
                    return None
                dest = snaps / f"{prefix}{new}.png"
                return str(dest) if _move(files / "snapshots" / name, dest) else None

            def images(text, sub):
                names = [n for n in _names(text) if (root / sub / n).is_file() or _move(files / sub / n, root / sub / n)]
                return json.dumps(names) if names else None

            for x in d["comments"]:
                version = maps["version"].get(x["version_id"])
                if version is None:
                    continue
                new = _insert(con, "comments", {
                    **x, "id": None, "project_id": pid, "version_id": version, "author": _author(x["author"]),
                    "selections": _remap_text(x["selections"], maps), "snapshot": None, "images": None,
                    "instance_id": _to(maps, "inst", x.get("instance_id")),
                    "batch_id": bmap.get(x.get("batch_id")), "seen_by_claude": 1})
                cmap[x["id"]] = new
                con.execute("UPDATE comments SET snapshot=?, images=? WHERE id=?",
                            (snapshot(x.get("snapshot"), "c", new), images(x.get("images"), "comment_images"), new))
            for x in d["comment_anchors"]:
                c, v = cmap.get(x["comment_id"]), maps["version"].get(x["version_id"])
                if c is not None and v is not None:
                    con.execute("INSERT OR REPLACE INTO comment_anchors(comment_id, version_id, selections, match) VALUES(?,?,?,?)",
                                (c, v, _remap_text(x["selections"], maps), x.get("match") or "exact"))
            for x in sorted(d["replies"], key=lambda r: r["id"]):
                if x["comment_id"] in cmap:
                    _insert(con, "replies", {**x, "id": None, "comment_id": cmap[x["comment_id"]], "author": _author(x["author"])})
            for x in sorted(d["messages"], key=lambda r: r["id"]):       # the chat keeps its order
                new = _insert(con, "messages", {
                    **x, "id": None, "project_id": pid, "author": _author(x["author"]),
                    "selections": _remap_text(x["selections"], maps), "snapshot": None, "images": None,
                    "version_id": maps["version"].get(x.get("version_id")), "batch_id": bmap.get(x.get("batch_id")),
                    "comment_id": cmap.get(x.get("comment_id")), "reply_to": mmap.get(x.get("reply_to")), "read_by_claude": 1})
                mmap[x["id"]] = new
                con.execute("UPDATE messages SET snapshot=?, images=? WHERE id=?",
                            (snapshot(x.get("snapshot"), "m", new), images(x.get("images"), "uploads"), new))

            for x in d["assembly_guides"]:
                _insert(con, "assembly_guides", {**x, "id": None, "project_id": pid, "message_id": mmap.get(x.get("message_id")),
                                                 "steps": json.dumps(guides.remap(json.loads(x["steps"]), maps))})

            # studies: first all ids (a goal names another study), then the contents
            for x in d["sim_studies"]:
                maps["study"][x["id"]] = _insert(con, "sim_studies", {**x, "id": None, "project_id": pid, "config": "{}"})
            for x in d["sim_studies"]:
                con.execute("UPDATE sim_studies SET config=? WHERE id=?", (_remap_text(x["config"], maps), maps["study"][x["id"]]))
            for x in d["sim_runs"]:
                sid = maps["study"].get(x["study_id"])
                if sid is None:
                    continue
                _insert(con, "sim_runs", {**x, "id": None, "project_id": pid, "study_id": sid,
                                          "snapshot": _remap_text(x["snapshot"], maps), "summary": _remap_text(x.get("summary"), maps)})
                _run_files(files / "sims" / str(x["study_id"]) / "runs" / str(x["n"]), root / "sims" / str(sid) / "runs" / str(x["n"]),
                           maps)
            for x in d["sim_rounds"]:
                sid = maps["study"].get(x["study_id"])
                if sid is None:
                    continue
                data = remap(json.loads(x["data"]), maps)
                if isinstance(data, dict) and isinstance(data.get("versions"), dict):     # "revert" writes into these work dirs
                    data["versions"] = {k: v for k, v in data["versions"].items() if PART_SLUG.fullmatch(k)}
                _insert(con, "sim_rounds", {**x, "id": None, "project_id": pid, "study_id": sid, "data": json.dumps(data), "seen": 1})
            for x in d["sim_guard"][:1]:
                con.execute("INSERT INTO sim_guard(project_id, data) VALUES(?,?)", (pid, _remap_text(x["data"], maps)))
            for x in d["sim_known"]:
                con.execute("INSERT OR REPLACE INTO sim_known(project_id, key, text, created) VALUES(?,?,?,?)",
                            (pid, _text(x["key"], maps), x["text"], x.get("created") or time.time()))
            for x in d["gen_studies"]:
                gmaps["study"][x["id"]] = _insert(con, "gen_studies", {**x, "id": None, "project_id": pid,
                                                                       "config": _remap_text(x["config"], maps)})
            for x in d["gen_runs"]:
                sid = gmaps["study"].get(x["study_id"])
                if sid is None:
                    continue
                _insert(con, "gen_runs", {**x, "id": None, "project_id": pid, "study_id": sid,
                                          "snapshot": _remap_text(x["snapshot"], gmaps),
                                          "summary": _remap_text(x.get("summary"), gmaps)})
                _run_files(files / "gens" / str(x["study_id"]) / "runs" / str(x["n"]), root / "gens" / str(sid) / "runs" / str(x["n"]),
                           gmaps)

            for x in d["renders"]:
                new = _insert(con, "renders", {**x, "id": None, "project_id": pid, "config": _remap_text(x["config"], maps)})
                for name in json.loads(x.get("files") or "[]"):
                    _move(files / "renders" / str(x["id"]) / name, root / "renders" / str(new) / name)
            for x in d["render_materials"]:
                if x["part_id"] in maps["part"]:
                    con.execute("INSERT OR REPLACE INTO render_materials(part_id, preset, color) VALUES(?,?,?)",
                                (maps["part"][x["part_id"]], x.get("preset"), x.get("color")))
            for x in d["print_prefs"]:
                if x["part_id"] in maps["part"]:
                    con.execute("INSERT OR REPLACE INTO print_prefs(part_id, project_id, material, include, qty, single_qty) "
                                "VALUES(?,?,?,?,?,?)", (maps["part"][x["part_id"]], pid, x.get("material"), x.get("include"),
                                                        x.get("qty"), x.get("single_qty")))
            for x in d["print_jobs"]:
                new = _insert(con, "print_jobs", {
                    **x, "id": None, "project_id": pid, "part_id": _to(maps, "part", x.get("part_id")),
                    "config": _remap_text(x["config"], maps), "pending": None, "review": "done" if x.get("review") == "done" else "none",
                    "review_seen": 1})
                _move(files / "prints" / str(x["id"]), root / "prints" / str(new))

            for v, part in vrows:
                if v.get("pruned"):
                    continue
                dest = root / "parts" / str(part) / f"v{v['num']}"
                _move(files / "parts" / str(v["part_id"]) / f"v{v['num']}", dest)
                if renames and (dest / "part.py").is_file():
                    _rewrite_file(dest / "part.py", renames)
            _move(files / "thumb.png", root / "thumb.png")

            for x in d["parts"]:
                wd = workroot / x["slug"]
                if not _move(stage / "work" / x["slug"], wd):
                    wd.mkdir(parents=True, exist_ok=True)
                if renames:
                    for f in wd.glob("*.py"):
                        _rewrite_file(f, renames)
                if not (wd / "part.py").exists():
                    mine = [v for v in d["versions"] if v["part_id"] == x["id"] and v.get("source")]
                    if mine:
                        (wd / "part.py").write_text(rewrite_library(max(mine, key=lambda v: v["num"])["source"], renames))
    springs.forget_cache(root)                      # what an earlier project with the same id left in memory
    projthumb.forget(root)
    assembly.forget_project(pid, str(root))
    activity.forget_project(pid)
    return {"project": {"id": pid, "slug": slug, "name": d["project"]["name"]},
            "parts": len(maps["part"]), "library_added": added,
            "owner": None if not user or user["service"] else user["id"]}


def _author(a):
    return a if a in ("user", "claude", "system") else "user"


def _rewrite_file(f, renames):
    text = f.read_text(errors="surrogateescape")
    new = rewrite_library(text, renames) if "library" in text else text
    if new != text:
        f.write_text(new, errors="surrogateescape")


def _run_files(src, dest, maps):
    """A run's folder; ids inside its JSON results are replaced too."""
    if not _move(src, dest):
        return
    for f in dest.glob("*.json"):
        data = json.loads(f.read_bytes())
        new = remap(data, maps)
        if new != data:
            f.write_text(json.dumps(new))


def import_file(m, path, tmp):
    """Import the archive at `path` (inside the scratch folder `tmp`) as a new project of whoever asks."""
    z, infos, total = _open(path)
    made = []
    try:
        with z:
            manifest = _json(z, infos, "manifest.json", 1024 * 1024)
            if not isinstance(manifest, dict) or manifest.get("format") != FORMAT or not isinstance(manifest.get("version"), int):
                raise _bad("manifest")
            if manifest["version"] > VERSION:
                raise TransferError(f"this file was made by a newer Clad (project format {manifest['version']}, "
                                    f"this server reads {VERSION}). Update this server first.")
            if manifest["version"] < 1:
                raise _bad("manifest version")
            free = shutil.disk_usage(tmp).free
            if total + 200 * CHUNK > free:
                raise TransferError(f"not enough disk space: the project needs {total // CHUNK} MB, {free // CHUNK} MB are free", 507)
            data = _check_data(_json(z, infos, "data.json", MAX_DATA_JSON))
            _check_rows(data)
            stage = tmp / "files"
            stage.mkdir()
            _extract(z, infos, stage)
        return _write(m, data, stage, made)
    except BaseException as ex:
        for d in made:                               # the transaction is rolled back already
            shutil.rmtree(d, ignore_errors=True)
        if isinstance(ex, (KeyError, TypeError, ValueError, AttributeError, RecursionError)) \
                or type(ex).__name__ in ("IntegrityError", "InterfaceError"):
            log.warning("project import refused", exc_info=True)
            raise _bad("its data does not fit together") from None
        raise


# ====================================================================== routes
def is_project_file(upload):
    return (upload.filename or "").lower().endswith(".cladproj")


async def receive(m, request: Request, upload=None):
    """The import route's project branch: the body (or one multipart file) is streamed to disk, then imported."""
    limit = max_bytes()
    tmp = await run_in_threadpool(_new_tmp, m, "import")
    try:
        path, size = tmp / "upload.cladproj", 0
        too_big = TransferError(f"the file is larger than {limit // CHUNK} MB (CLAD_IMPORT_MAX_MB)", 413)
        try:
            declared = int(request.headers.get("content-length", "0"))
        except ValueError:
            declared = 0
        if upload is None and declared > limit:
            raise too_big
        with open(path, "wb") as f:
            if upload is None:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise too_big
                    await run_in_threadpool(f.write, chunk)
            else:
                while chunk := await upload.read(CHUNK):
                    size += len(chunk)
                    if size > limit:
                        raise too_big
                    await run_in_threadpool(f.write, chunk)

        def run():
            with _import_lock:                       # one at a time: memory and disk
                return import_file(m, path, tmp)
        return await run_in_threadpool(run)
    except TransferError as ex:
        raise HTTPException(ex.status, str(ex)) from None
    finally:
        await asyncio.shield(run_in_threadpool(shutil.rmtree, tmp, True))


def register(app, m):
    @app.get("/api/projects/{ref}/export")
    def export_project(ref: str):
        stage = _new_tmp(m, "export")
        try:
            manifest, data, staged = collect(m, ref, stage)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        with m.db() as con:
            slug = m.project_row(con, ref)["slug"]
        name = f"{slug}-{time.strftime('%Y-%m-%d')}.cladproj"
        return StreamingResponse(stream(manifest, data, staged, stage), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"',
                                          "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
