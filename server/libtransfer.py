"""Component library transfer between Clad servers (contract 51), and the library matching project import uses too.

Format `clad-library` 1 (.cladlib), a zip:
  manifest.json   {format, version, clad, exported, counts}
  data.json       {"items": [{key, slug, name, category, description, tags, specs, generic, source_kind, generator,
                   creator_name, created, folder: [names from the export root down], revisions: [{rev, ...}]}]}
  files/library/<key>/rev-<n>/<file>    every revision's files as stored

Import trusts nothing in the file (server.archive), never deletes or overwrites, and runs nothing from it.
"""
import hashlib
import json
import logging
import math
import re
import shutil
import socket
import time
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from . import archive, library
from .archive import CHUNK, _bad, _check_value

log = logging.getLogger("clad.libtransfer")
FORMAT, VERSION = "clad-library", 1
MAX_ITEMS, MAX_DEPTH = 10_000, 32


# ====================================================================== shared with project export / import
def brep_hash(d):
    """What a revision is: the hash of its geometry file."""
    for name in ("part.brep", "source.step"):
        f = Path(d) / name
        if f.is_file() and not f.is_symlink():
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                while chunk := fh.read(CHUNK):
                    h.update(chunk)
            return f"{name}:{h.hexdigest()}"
    return None


class Matcher:
    """This server's components (not deleted) as they are when it is made; files are hashed only when a revision with the
    same solid and face count is asked for. A revision to look for is (solids, faces, hash)."""
    def __init__(self, con):
        self.history = {}       # item id -> [(rev, solids, faces)] in order
        self.slugs = {}         # slug -> item id
        self.shapes = {}        # (solids, faces) -> [(item id, rev)]
        self._hashes = {}
        for r in con.execute("SELECT i.id, i.slug, r.rev, r.solids, r.faces FROM library_items i "
                             "JOIN library_revisions r ON r.item_id=i.id WHERE i.deleted=0 ORDER BY i.id, r.rev"):
            self.history.setdefault(r["id"], []).append((r["rev"], r["solids"], r["faces"]))
            self.slugs[r["slug"]] = r["id"]
            self.shapes.setdefault((r["solids"], r["faces"]), []).append((r["id"], r["rev"]))

    def _hash(self, iid, rev):
        if (iid, rev) not in self._hashes:
            self._hashes[iid, rev] = brep_hash(library.rev_dir(iid, rev))
        return self._hashes[iid, rev]

    def containing(self, wanted):
        """{their rev: (solids, faces, hash)} -> (item id, {their rev: rev here}) of the first item that has all of them."""
        found = {}
        for theirs, (solids, faces, h) in wanted.items():
            for iid, rev in self.shapes.get((solids, faces), ()):
                if self._hash(iid, rev) == h:
                    found.setdefault(iid, {}).setdefault(theirs, rev)
        return next(((iid, revs) for iid, revs in sorted(found.items()) if len(revs) == len(wanted)), None)

    def starts(self, iid, seq):
        """The item's whole history is the first len(history) revisions of seq."""
        mine = self.history[iid]
        return len(mine) <= len(seq) and all((s, f) == w[:2] and self._hash(iid, rev) == w[2]
                                             for (rev, s, f), w in zip(mine, seq))

    def behind(self, iid, seq):
        """seq is the first len(seq) revisions of the item's history (this server is ahead)."""
        mine = self.history[iid]
        return len(seq) <= len(mine) and all((s, f) == w[:2] and self._hash(iid, rev) == w[2]
                                             for (rev, s, f), w in zip(mine, seq))

    def part_of(self, seq):
        """An item every revision of which is in seq, in the same order (e.g. one a project import brought with only the
        revisions that project used) -> (item id, index in seq of its last revision), or None."""
        ids = dict.fromkeys(iid for w in seq for iid, _ in self.shapes.get(w[:2], ()))
        for iid in ids:
            at = -1
            for rev, s, f in self.history[iid]:
                at = next((i for i in range(at + 1, len(seq)) if seq[i][:2] == (s, f) and self._hash(iid, rev) == seq[i][2]), None)
                if at is None:
                    break
            else:
                return iid, at
        return None

    def identical(self, seq, slug=None):
        """An item with exactly this history (the one called `slug` first) -> id or None."""
        ids = [iid for iid, _ in self.shapes.get(seq[0][:2], ())]
        if slug in self.slugs:
            ids.insert(0, self.slugs[slug])
        return next((i for i in dict.fromkeys(ids) if len(self.history[i]) == len(seq) and self.starts(i, seq)), None)


def _bbox_ok(text):
    b = json.loads(text)
    return isinstance(b, dict) and all(
        isinstance(b.get(k), list) and len(b[k]) == 3 and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in b[k])
        for k in ("min", "max"))


def check_items(items):
    """The component entries of a project or library file: known fields only, each of its type."""
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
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
                if rv["bbox"] is not None and not _bbox_ok(rv["bbox"]):     # every listing reads it
                    raise _bad("library.bbox")
                if rv["stats"] is not None and not isinstance(json.loads(rv["stats"]), dict):
                    raise _bad("library.stats")
                rv["created"] = _check_value(r.get("created"), "f?", "library.created")
                if not 0 < rv["rev"] < 10_000:
                    raise _bad("library.rev")
                x["revisions"].append(rv)
            x["revisions"].sort(key=lambda r: r["rev"])
            if not x["revisions"] or len({r["rev"] for r in x["revisions"]}) != len(x["revisions"]):
                raise _bad("library revisions")
        except (KeyError, TypeError, ValueError, HTTPException) as ex:
            raise _bad(f"library: {ex}") from None
        out.append(x)
    if len({x["key"] for x in out}) != len(out):
        raise _bad("library keys repeat")
    return out


def insert(con, table, row):
    cols = list(row)
    return con.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                       [row[c] for c in cols]).lastrowid


def move(src, dest):
    if src.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        return True
    return False


def _meta(c):
    return {"name": c["name"], "category": library.clean_category(c["category"] or "other"),
            "description": (c["description"] or "")[:2000], "tags": c["tags"], "specs": c["specs"], "generic": c["generic"],
            "source_kind": (c["source_kind"] or "step")[:20]}


def add_revision(con, iid, num, r, src, uid, created, made):
    """One imported revision as rev `num` of an item here; its folder moves to where the library keeps it."""
    dest = library.rev_dir(iid, num)
    shutil.rmtree(dest, ignore_errors=True)              # a leftover of a revision that never got its row
    made.append(dest)
    insert(con, "library_revisions", {
        "item_id": iid, "rev": num, "created": created, "creator_id": uid,
        "creator_name": (r["creator_name"] or "")[:80], "note": (r["note"] or "")[:500],
        "source_kind": (r["source_kind"] or "step")[:20], "filename": (r["filename"] or "")[:120] or None,
        "solids": r["solids"], "faces": r["faces"], "volume": r["volume"], "bbox": r["bbox"], "stats": r["stats"]})
    move(src, dest)


def new_item(con, c, dirs, uid, folder, made, *, created=None, generator=None):
    """A component from a file as a new item here, made by whoever imports it. -> (id, slug)"""
    now = time.time()
    slug = library.unique_slug(con, c["slug"])
    iid = insert(con, "library_items", {
        **_meta(c), "slug": slug, "generator": generator if generator == slug else None, "creator_id": uid,
        "creator_name": (c["creator_name"] or "")[:80], "created": created or now, "updated": now,
        "current_rev": c["revisions"][-1]["rev"], "folder_id": folder})
    root = library.LIBDIR / str(iid)
    shutil.rmtree(root, ignore_errors=True)              # a leftover of an item that is gone
    made.append(root)
    for r in c["revisions"]:
        add_revision(con, iid, r["rev"], r, dirs[r["rev"]], uid, r.get("created") or now, made)
    return iid, slug


# ====================================================================== export
def collect(m, folder, slugs, stage):
    """-> (manifest, data, [(arcname, path)]). folder: a folder id (with its subfolders), slugs: a selection, neither:
    everything that is not deleted."""
    files, items, left_out = [], [], 0
    with m.build_lock:
        with m.db() as con:
            con.execute("BEGIN")
            fm = library.folder_map(con)
            rows = con.execute("SELECT * FROM library_items WHERE deleted=0 ORDER BY id").fetchall()
            top = None                                   # the folder names start below this one
            if folder is not None:
                if folder not in fm:
                    raise HTTPException(404, f"no library folder {folder}")
                inside, top = library.descendants(fm, folder), fm[folder]["parent_id"]
                rows = [r for r in rows if r["folder_id"] in inside]
            if slugs is not None:
                missing = set(slugs) - {r["slug"] for r in rows}
                if missing:
                    raise HTTPException(404, "no library component " + ", ".join(sorted(missing))[:200])
                rows = [r for r in rows if r["slug"] in slugs]
            revs = {}
            for r in con.execute("SELECT * FROM library_revisions ORDER BY item_id, rev"):
                revs.setdefault(r["item_id"], []).append(r)
            for it in rows:
                names, fid = [], it["folder_id"]
                while fid != top and fid in fm and len(names) < MAX_DEPTH:
                    names.append(fm[fid]["name"])
                    fid = fm[fid]["parent_id"]
                entry = {k: it[k] for k in ("slug", "name", "category", "description", "tags", "specs", "generic", "source_kind",
                                            "generator", "creator_name", "created")}
                entry.update(key=it["id"], folder=names[::-1], revisions=[])
                own, complete = [], bool(revs.get(it["id"]))
                for r in revs.get(it["id"], []):
                    d = library.rev_dir(it["id"], r["rev"])
                    complete &= (d / "mesh.json").is_file() and ((d / "part.brep").is_file() or (d / "source.step").is_file())
                    entry["revisions"].append({k: r[k] for k in ("rev", "created", "creator_name", "note", "source_kind",
                                                                 "filename", "solids", "faces", "volume", "bbox", "stats")})
                    archive._walk(d, f"files/library/{it['id']}/rev-{r['rev']}", own)
                if not complete:                         # it could not be imported anywhere
                    log.warning("library export: %s has a revision without its files, left out", it["slug"])
                    left_out += 1
                    continue
                items.append(entry)
                files += own
        staged = archive.link_files(files, stage)
    counts = {"items": len(items), "revisions": sum(len(i["revisions"]) for i in items), "files": len(staged),
              "bytes": sum(d.stat().st_size for _, d in staged), "left_out": left_out}
    manifest = {"format": FORMAT, "version": VERSION, "clad": archive.CLAD_VERSION, "exported": time.time(), "counts": counts}
    return manifest, {"items": items}, staged


def export_name(host):
    """<the server as the user calls it>-library-<date>.cladlib"""
    host = re.sub(r":\d+$", "", host or "").strip("[]").lower()
    if host in ("", "localhost", "127.0.0.1", "::1", "testserver"):
        host = socket.gethostname().lower()
    host = re.sub(r"[^a-z0-9.-]+", "-", host).strip(".-")[:60] or "clad"
    return f"{host}-library-{time.strftime('%Y-%m-%d')}.cladlib"


# ====================================================================== import
def _check_data(data):
    if not isinstance(data, dict):
        raise _bad("data.json")
    raw = data.get("items")
    items = check_items(raw)
    for x, it in zip(items, raw):
        names = it.get("folder", [])
        if not isinstance(names, list) or len(names) > MAX_DEPTH or not all(isinstance(n, str) for n in names):
            raise _bad("library folder")
        try:
            x["folder"] = [library.clean_folder_name(n) for n in names]
        except HTTPException as ex:
            raise _bad(f"library folder: {ex.detail}") from None
        x["created"] = _check_value(it.get("created"), "f?", "library.created")
        x["generator"] = _check_value(it.get("generator"), "s?", "library.generator")
    if len({x["slug"] for x in items}) != len(items):
        raise _bad("library slugs repeat")
    return items


def _folders(con, uid):
    """-> make(names): the id of that folder path under the library root, reusing folders of the same name."""
    known = {}

    def make(names):
        parent = None
        for name in names:
            key = (parent, name.lower())
            if key not in known:
                row = con.execute("SELECT id FROM library_folders WHERE parent_id IS ? AND name=? COLLATE NOCASE ORDER BY id",
                                  (parent, name)).fetchone()
                known[key] = row[0] if row else insert(con, "library_folders", {
                    "name": name, "parent_id": parent, "created_by": uid, "created": time.time(),
                    "sort": con.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM library_folders").fetchone()[0]})
            parent = known[key]
        return parent
    return make


def _write(m, items, seqs, stage, made):
    uid = library.require_user()["id"]
    done = {"imported": [], "updated": [], "skipped": []}
    with m.build_lock:
        with m.db() as con:
            con.execute("BEGIN IMMEDIATE")
            here, folder = Matcher(con), _folders(con, uid)
            for c, seq in zip(items, seqs):
                dirs = {r["rev"]: stage / "library" / str(c["key"]) / f"rev-{r['rev']}" for r in c["revisions"]}
                if here.identical(seq, c["slug"]) is not None:
                    done["skipped"].append({"slug": c["slug"], "reason": "already here"})
                    continue
                iid = here.slugs.get(c["slug"])
                if iid is not None and here.behind(iid, seq):
                    done["skipped"].append({"slug": c["slug"], "reason": "newer here"})
                    continue
                if iid is None or not here.starts(iid, seq):
                    part = here.part_of(seq)
                    if part:                    # a copy of this component is here already: add only what it lacks, no second copy
                        iid, at = part
                        item = con.execute("SELECT * FROM library_items WHERE id=?", (iid,)).fetchone()
                        tail = c["revisions"][at + 1:]
                        if not tail:
                            done["skipped"].append({"slug": item["slug"], "reason": "already here"})
                        elif not library.can_edit(item):
                            done["skipped"].append({"slug": item["slug"], "reason": "newer revisions: only the creator or an admin can add them"})
                        else:
                            last = here.history[iid][-1][0]
                            for r in tail:
                                last += 1
                                add_revision(con, iid, last, r, dirs[r["rev"]], uid, r.get("created") or time.time(), made)
                            con.execute("UPDATE library_items SET current_rev=?, updated=? WHERE id=?", (last, time.time(), iid))
                            done["updated"].append(item["slug"])
                        continue
                    _, slug = new_item(con, c, dirs, uid, folder(c["folder"]), made, created=c["created"], generator=c["generator"])
                    done["imported"].append(slug)
                    continue
                item = con.execute("SELECT * FROM library_items WHERE id=?", (iid,)).fetchone()
                if not library.can_edit(item):
                    done["skipped"].append({"slug": c["slug"], "reason": "newer revisions: only the creator or an admin can add them"})
                    continue
                last = here.history[iid][-1][0]
                for r in c["revisions"][len(here.history[iid]):]:
                    last += 1
                    add_revision(con, iid, last, r, dirs[r["rev"]], uid, r.get("created") or time.time(), made)
                row = {**_meta(c), "current_rev": last, "updated": time.time()}
                con.execute(f"UPDATE library_items SET {', '.join(k + '=?' for k in row)} WHERE id=?", (*row.values(), iid))
                done["updated"].append(c["slug"])
    return {**{k: len(v) for k, v in done.items()}, "items": done}


def import_file(m, path, tmp):
    archive.what.set("library")
    z, infos, total = archive._open(path, lambda name: archive.plain_name(name, ("library",)))
    made = []
    try:
        with z:
            archive.read_manifest(z, infos, FORMAT, VERSION)
            archive.check_space(total, tmp)
            items = _check_data(archive._json(z, infos, "data.json", archive.MAX_DATA_JSON))
            stage = tmp / "files"
            stage.mkdir()
            archive._extract(z, infos, stage)
        seqs = []
        for c in items:
            seq = []
            for r in c["revisions"]:
                d = stage / "library" / str(c["key"]) / f"rev-{r['rev']}"
                h = brep_hash(d)
                if not h or not (d / "mesh.json").is_file():
                    raise _bad(f"the files of the component {c['slug']!r} are missing")
                seq.append((r["solids"], r["faces"], h))
            seqs.append(seq)
        return _write(m, items, seqs, stage, made)
    except BaseException as ex:
        for d in made:                               # the transaction is rolled back already
            shutil.rmtree(d, ignore_errors=True)
        refusal = archive.refused(ex, log)
        if refusal:
            raise refusal from None
        raise


# ====================================================================== routes (before library's /api/library/{slug})
def register(app, m):
    @app.get("/api/library/export")
    def export_library(request: Request, folder: int | None = None, items: str | None = None):
        slugs = None if items is None else {s for s in items.split(",") if s}
        stage = archive._new_tmp(m, "export")
        try:
            manifest, data, staged = collect(m, folder, slugs, stage)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        name = export_name(request.headers.get("host"))
        return StreamingResponse(archive.stream(manifest, data, staged, stage), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"',
                                          "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.post("/api/library/import")
    async def import_library(request: Request):
        library.require_user()
        return await archive.receive(m, request, None, "upload.cladlib", lambda path, tmp: import_file(m, path, tmp))
