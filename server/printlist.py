"""Printlist (contract 33): which instances of an assembly have been printed, and which parts are not meant to be.
A view filter in the browser only: a mark creates no version, chat message or event.
instances.printed = time of the mark or NULL. parts.print_override = 1 print it, 0 don't, NULL the Print window's rule."""
import time

from .print import store


def migrate(con):
    if "printed" not in [r[1] for r in con.execute("PRAGMA table_info(instances)")]:
        con.execute("ALTER TABLE instances ADD COLUMN printed REAL")
    if "print_override" not in [r[1] for r in con.execute("PRAGMA table_info(parts)")]:
        con.execute("ALTER TABLE parts ADD COLUMN print_override INTEGER")


def not_printed(kind, slug, override, version):
    """The override, else why_excluded() of the Print window (its saved include ticks are for one print job only)."""
    if override is not None:
        return not override
    return store.why_excluded({"kind": kind, "slug": slug}, version, [], False)[0] is not None


def register(app, m):
    from fastapi import HTTPException
    from pydantic import BaseModel

    from . import assembly

    class Mark(BaseModel):
        printed: bool

    class Override(BaseModel):
        print: bool

    @app.put("/api/projects/{ref}/printlist/instances/{iid}")
    def mark(ref: str, iid: int, body: Mark):
        with m.db() as con:
            p = m.project_row(con, ref)
            cur = con.execute("UPDATE instances SET printed=? WHERE id=? AND project_id=?",
                              (time.time() if body.printed else None, iid, p["id"]))
            if not cur.rowcount:
                raise HTTPException(404, f"instance {iid} not found in project {p['slug']!r}")
        return {"id": iid, "printed": body.printed}

    @app.put("/api/projects/{ref}/printlist/parts/{part}")
    def override(ref: str, part: str, body: Override):
        with m.db() as con:
            p = m.project_row(con, ref)
            pt = m.part_row(con, p, part)
            v, _ = assembly.version_dir(con, pt["id"])
            rule = not not_printed(pt["kind"], pt["slug"], None, v)
            con.execute("UPDATE parts SET print_override=? WHERE id=?",
                        (None if body.print == rule else int(body.print), pt["id"]))
        return {"part": pt["slug"], "not_printed": not body.print}
