"""Questions from Claude to the user, asked inside the project's chat (all Clad agents: host session via `clad ask`, MCP via ask_user).

A question is a chat message with author 'claude' and kind 'question' (columns: kind, options JSON, comment_id, ask_part).
The user's answer is a normal user message with `reply_to` = the question id (an option click, or a typed message without
a selection while a question is open: it links to the most recent open question). A message with a selection is an ordinary
message unless it names reply_to. A question is open while no message has reply_to = its id.
"""
import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()
_app = None
MAX_QUESTION = 600           # concise (about 400) but never cut mid-way by accident
MAX_OPTIONS, MAX_OPTION_LEN = 6, 80


def migrate(con):
    """Additive and idempotent."""
    have = [r[1] for r in con.execute("PRAGMA table_info(messages)")]
    for col, typ in (("kind", "TEXT"), ("options", "TEXT"), ("comment_id", "INTEGER"), ("ask_part", "TEXT"), ("reply_to", "INTEGER")):
        if col not in have:
            con.execute(f"ALTER TABLE messages ADD COLUMN {col} {typ}")


def open_question(con, pid):
    """The most recent question of the project nobody answered yet (row id) or None."""
    r = con.execute("SELECT q.id FROM messages q WHERE q.project_id=? AND q.kind='question' AND "
                    "NOT EXISTS (SELECT 1 FROM messages a WHERE a.reply_to=q.id) ORDER BY q.id DESC LIMIT 1", (pid,)).fetchone()
    return r[0] if r else None


def check(con, pid, question, options, comment_id, part):
    """-> (clean question, options, comment_id, part) or raises ValueError with a message for the agent."""
    question = str(question or "").strip()
    if not question:
        raise ValueError("the question is empty")
    if len(question) > MAX_QUESTION:
        raise ValueError(f"the question is too long ({len(question)} characters, max {MAX_QUESTION}): ask one concise question")
    opts = []
    for o in options or []:
        o = str(o).strip()
        if o:
            opts.append(o[:MAX_OPTION_LEN])
    if opts and not 2 <= len(opts) <= MAX_OPTIONS:
        raise ValueError(f"give 2 to {MAX_OPTIONS} options (or none)")
    if len(set(opts)) != len(opts):
        raise ValueError("options must be different")
    if comment_id is not None:
        try:
            comment_id = int(comment_id)
        except (TypeError, ValueError):
            raise ValueError("bad comment id")
        if not con.execute("SELECT 1 FROM comments WHERE id=? AND project_id=?", (comment_id, pid)).fetchone():
            raise ValueError(f"no comment #{comment_id} in this project")
    part = (str(part).strip() or None) if part else None
    if part and not con.execute("SELECT 1 FROM parts WHERE project_id=? AND slug=?", (pid, part)).fetchone():
        raise ValueError(f"no part {part!r} in this project")
    return question, opts, comment_id, part


def post_question(pid, question, options=None, comment_id=None, part=None):
    """Insert the question and tell the open viewers. Returns the message json. Raises ValueError on bad input."""
    with _app.db() as con:
        question, opts, comment_id, part = check(con, pid, question, options, comment_id, part)
        cur = con.execute("""INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created,
                             kind, options, comment_id, ask_part) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                          (pid, "claude", question, "[]", None, 1, time.time(), "question",
                           json.dumps(opts) if opts else None, comment_id, part))
        msg = _app.message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone())
    try:
        from . import activity
        activity.publish(pid, "message", {"message": msg})
        if comment_id:
            activity.publish(pid, "comments", {})
        activity.on_say(pid)                       # a question is an answer-sized message: it ends the working state
    except Exception:
        pass
    return msg


class AskIn(BaseModel):
    question: str
    options: list[str] | None = None
    comment_id: int | None = None
    part: str | None = None


@router.post("/api/projects/{ref}/ask", status_code=201)
def ask(ref: str, body: AskIn):
    from . import auth
    p = auth.current()
    if not (p and p.get("service")):
        raise HTTPException(403, "only Claude asks questions")
    with _app.db() as con:
        pid = _app.project_row(con, ref)["id"]
    try:
        return post_question(pid, body.question, body.options, body.comment_id, body.part)
    except ValueError as ex:
        raise HTTPException(400, str(ex))


@router.post("/api/messages/{mid}/read")
def read_one(mid: int):
    """CLI: mark one user message read (an answer `clad ask --wait` already printed) without touching the others."""
    with _app.db() as con:
        m = con.execute("SELECT project_id FROM messages WHERE id=?", (mid,)).fetchone()
        if not m:
            raise HTTPException(404, "message not found")
        con.execute("UPDATE messages SET read_by_claude=1 WHERE id=? AND author='user'", (mid,))
        pid = m["project_id"]
    try:
        from . import activity
        activity.mark_seen(pid, message_ids=[mid])
    except Exception:
        pass
    return {"ok": True}


def register(app, appmod):
    global _app
    _app = appmod
    with appmod.db() as con:
        migrate(con)
    app.include_router(router)
