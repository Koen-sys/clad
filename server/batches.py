"""Edit batches (contract 8): draft comments are collected and sent to Claude together as one batch."""
import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()
_app = None


def migrate(con):
    """Additive and idempotent."""
    con.execute("""CREATE TABLE IF NOT EXISTS batches(
      id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
      created REAL NOT NULL, sent REAL, note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open')""")
    for table in ("comments", "messages"):
        if "batch_id" not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN batch_id INTEGER")


def batch_json(con, b, full=True):
    cs = con.execute("SELECT * FROM comments WHERE batch_id=? ORDER BY id", (b["id"],)).fetchall()
    done = sum(1 for c in cs if c["status"] in ("addressed", "resolved"))
    asked = sum(1 for c in cs if c["status"] == "open" and con.execute(
        "SELECT 1 FROM replies WHERE comment_id=? AND author!='user' AND created>=? LIMIT 1", (c["id"], c["updated"])).fetchone()
        or con.execute("SELECT 1 FROM messages WHERE comment_id=? AND kind='question' AND created>=? LIMIT 1",
                       (c["id"], c["updated"])).fetchone())   # `clad ask --comment` counts like a reply
    # finished (contract 14): every edit addressed / resolved / answered by Claude, or the user stopped waiting
    state = "stopped" if b["status"] == "stopped" else "done" if not cs or done + asked == len(cs) else "open"
    if state != b["status"]:
        con.execute("UPDATE batches SET status=? WHERE id=?", (state, b["id"]))
    out = {"id": b["id"], "project_id": b["project_id"], "created": b["created"], "sent": b["sent"], "note": b["note"],
           "status": state, "total": len(cs), "done": done, "asked": asked}
    if full:
        items = []
        for c in cs:
            cj = _app.comment_json(con, c)
            items.append({"id": c["id"], "text": c["text"], "status": c["status"], "part": cj["part"],
                          "instance_id": cj["instance_id"], "instance_name": cj["instance_name"],
                          "description": cj["description"], "match": cj["match"], "snapshot": cj["snapshot"],
                          "snapshot_path": cj["snapshot_path"], "images": cj["images"],
                          "image_paths": cj["image_paths"], "seen_by_claude": cj["seen_by_claude"], "edited": cj["edited"],
                          "version_num": cj["version_num"], "replies": cj["replies"],
                          "addressed_version": cj["addressed_version"], "created": cj["created"]})
        out["comments"] = items
    return out


class SendIn(BaseModel):
    comment_ids: list[int] | None = None
    note: str | None = None


@router.post("/api/projects/{ref}/batches/send", status_code=201)
def send_batch(ref: str, body: SendIn):
    with _app.db() as con:
        p = _app.project_row(con, ref)
        q = "SELECT id FROM comments WHERE project_id=? AND status='draft' AND author='user'"
        args = [p["id"]]
        if body.comment_ids is not None:
            q += " AND id IN (%s)" % ",".join("?" * len(body.comment_ids))
            args += body.comment_ids
        ids = [r[0] for r in con.execute(q + " ORDER BY id", args)]
        if not ids:
            raise HTTPException(400, "no draft edits to send")
        now = time.time()
        note = (body.note or "").strip()
        cur = con.execute("INSERT INTO batches(project_id, created, sent, note, status) VALUES(?,?,?,?, 'open')",
                          (p["id"], now, now, note))
        bid = cur.lastrowid
        con.execute("UPDATE comments SET status='open', batch_id=?, updated=? WHERE id IN (%s)" % ",".join("?" * len(ids)),
                    (bid, now, *ids))
        text = f"Sent {len(ids)} edit{'s' if len(ids) != 1 else ''}" + (f"\n{note}" if note else "")
        # resident Claude is woken by the batch event, not by this message; the built-in designer reads it as context
        con.execute("""INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created, batch_id)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (p["id"], "user", text, "[]", None, 1 if p["assistant"] in ("resident", "own") else 0, now, bid))
        mid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        msg = _app.message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone())
        res = batch_json(con, con.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone())
        res["message_id"] = mid
        pid = p["id"]
    try:
        from . import activity
        activity.publish(pid, "message", {"message": msg})
        activity.publish(pid, "comments", {})
    except Exception:
        pass
    return res


@router.post("/api/projects/{ref}/batches/{bid}/stop")
def stop_batch(ref: str, bid: int):
    """'Stop waiting': the batch counts as finished and the working state ends (a stuck batch must never lock the UI)."""
    with _app.db() as con:
        p = _app.project_row(con, ref)
        b = con.execute("SELECT * FROM batches WHERE id=? AND project_id=?", (bid, p["id"])).fetchone()
        if not b:
            raise HTTPException(404, "batch not found")
        if b["status"] != "done":
            con.execute("UPDATE batches SET status='stopped' WHERE id=?", (bid,))
        pid = p["id"]
        res = batch_json(con, con.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone())
    try:
        from . import activity
        activity.hold_stop(pid)
        activity.publish(pid, "comments", {})
    except Exception:
        pass
    return res


@router.get("/api/projects/{ref}/batches")
def list_batches(ref: str):
    with _app.db() as con:
        p = _app.project_row(con, ref)
        return [batch_json(con, b) for b in
                con.execute("SELECT * FROM batches WHERE project_id=? ORDER BY id", (p["id"],)).fetchall()]


@router.get("/api/projects/{ref}/batches/{bid}")
def get_batch(ref: str, bid: int):
    with _app.db() as con:
        p = _app.project_row(con, ref)
        b = con.execute("SELECT * FROM batches WHERE id=? AND project_id=?", (bid, p["id"])).fetchone()
        if not b:
            raise HTTPException(404, "batch not found")
        return batch_json(con, b)


def pending_events(con, pid, assistant_resident_sql):
    """One 'batch' event per batch that still has comments Claude has not picked up."""
    q = ("SELECT b.id, b.note, b.project_id, p.slug, COUNT(c.id) AS n FROM batches b JOIN projects p ON p.id=b.project_id "
         "JOIN comments c ON c.batch_id=b.id AND c.status='open' AND c.seen_by_claude=0 "
         "WHERE p.assistant='resident'" + (" AND b.project_id=?" if pid else "") + " GROUP BY b.id ORDER BY b.id")
    ev = []
    for r in con.execute(q, (pid,) if pid else ()).fetchall():
        ids = [x[0] for x in con.execute("SELECT id FROM comments WHERE batch_id=? AND status='open' AND seen_by_claude=0 ORDER BY id",
                                         (r["id"],))]
        ev.append({"type": "batch", "project": r["slug"], "id": r["id"], "comment_ids": ids,
                   "text": f"{r['n']} edit{'s' if r['n'] != 1 else ''}" + (f", note: {r['note']}" if r["note"] else "")})
    return ev


def register(app, appmod):
    global _app
    _app = appmod
    with appmod.db() as con:
        migrate(con)
    app.include_router(router)
