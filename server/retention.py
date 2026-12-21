"""Version retention (contract 9): per part keep v1 (the original) and the CLAD_KEEP_VERSIONS newest versions.

Older versions are pruned: the build artifact dir is deleted and the row is marked pruned=1, but the row (number,
message, source text, tokens) stays so comments, diffs and token totals remain valid. Failed builds are not versions.
A version is also kept while an open (not addressed/resolved) comment or draft made on it has no anchor on any kept
version (normally re-anchoring has already moved every comment to the newest version).
"""
import logging
import os
import shutil

KEEP = max(1, int(os.environ.get("CLAD_KEEP_VERSIONS", "3")))
log = logging.getLogger("clad")


def migrate(con, vdir_of):
    cols = [r[1] for r in con.execute("PRAGMA table_info(versions)")]
    if "pruned" not in cols:
        con.execute("ALTER TABLE versions ADD COLUMN pruned INTEGER NOT NULL DEFAULT 0")
    if "source" not in cols:
        con.execute("ALTER TABLE versions ADD COLUMN source TEXT")
    backfill_source(con, vdir_of)


def backfill_source(con, vdir_of):
    for v in con.execute("SELECT * FROM versions WHERE source IS NULL").fetchall():
        f = vdir_of(v) / "part.py"
        if f.is_file() and not f.is_symlink():
            try:
                con.execute("UPDATE versions SET source=? WHERE id=?", (f.read_text(), v["id"]))
            except (OSError, UnicodeDecodeError):
                pass


def prune_part(con, part_id, vdir_of, keep=None):
    """Prune one part. Returns the pruned version numbers. Idempotent."""
    keep = KEEP if keep is None else keep
    rows = con.execute("SELECT * FROM versions WHERE part_id=? AND pruned=0 ORDER BY num", (part_id,)).fetchall()
    if len(rows) <= keep + 1:
        return []
    kept = {rows[0]["id"]} | {r["id"] for r in rows[-keep:]}
    out = []
    for v in rows:
        if v["id"] in kept:
            continue
        open_c = con.execute("SELECT id FROM comments WHERE version_id=? AND status NOT IN ('addressed','resolved')",
                             (v["id"],)).fetchall()
        if any(not con.execute("SELECT 1 FROM comment_anchors WHERE comment_id=? AND version_id IN (%s)"
                               % ",".join("?" * len(kept)), (c["id"], *kept)).fetchone() for c in open_c):
            continue
        d = vdir_of(v)
        if v["source"] is None:
            f = d / "part.py"
            if f.is_file() and not f.is_symlink():
                try:
                    con.execute("UPDATE versions SET source=? WHERE id=?", (f.read_text(), v["id"]))
                except (OSError, UnicodeDecodeError):
                    continue            # cannot preserve the source: keep the version
        con.execute("UPDATE versions SET pruned=1 WHERE id=?", (v["id"],))
        if d.is_dir() and not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
        out.append(v["num"])
    return out


def prune_all(db, vdir_of):
    n = 0
    with db() as con:
        for r in con.execute("SELECT id FROM parts").fetchall():
            n += len(prune_part(con, r["id"], vdir_of))
    if n:
        log.info("retention: pruned %d old version(s)", n)
    return n
