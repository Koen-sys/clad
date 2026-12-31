"""Live activity (contract 6): shows, live, that Claude is working on a part.

* a per-project step stream (table `activity`) plus an in-memory "current work" state
  (idle | listening | working | building),
* steps are derived automatically from the requests the `clad` CLI makes (it sends `X-Clad-Agent: claude`),
  from `clad activity` and from the build pipeline (stages parsed from the worker's `@@stage` stdout lines),
* read receipts (`seen_by_claude_at` on messages and comments),
* for host projects (auth.is_host) worked on by the Claude Code session on this server, a job per request that stays "working" until its transcript
  (server/resident.py) says the turn and the subagents are finished (contract 24),
* GET /api/projects/{ref}/events (Server-Sent Events), GET/POST /api/projects/{ref}/activity,
  GET .../versions/{n}/diff (unified diff of part.py + changed named constants).
Everything is in-process; the only shared state is this module's dicts, guarded by one lock.
"""
import ast
import asyncio
import difflib
import json
import os
import re
import sqlite3
import threading
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import auth, resident

WORK_TTL = float(os.environ.get("CLAD_WORK_TTL", "600"))          # working times out after this many s without a call
ACK_GRACE = float(os.environ.get("CLAD_ACK_GRACE", "90"))         # after the first `clad say` (the acknowledgment)
BATCH_TTL = float(os.environ.get("CLAD_BATCH_TTL", "2700"))       # batch-driven working: stuck after this long without ANY clad call
KEEPALIVE = float(os.environ.get("CLAD_SSE_KEEPALIVE", "15"))
SETTLE = float(os.environ.get("CLAD_SETTLE", "3"))                # a job ends when the resident has been done this long
EXPLICIT_HOLD = 10.0                                              # a `clad activity` text stays at least this long
AUTO_QUIET = 60.0                                                 # automatic steps only count without a live action this long
TICK = 1.0
QUEUE_MAX = 200
KEEP_ROWS = 500

STAGES = ["queued", "running", "exporting", "checks", "anchoring"]      # the 5 segments of the build indicator
STAGE_IDX = {"queued": 0, "running": 1, "exporting": 2, "meshing": 2, "checks": 3, "anchoring": 4}
STAGE_TEXT = {"queued": "Build queued", "running": "Running part.py", "exporting": "Exporting STEP/STL/3MF",
              "meshing": "Meshing the faces", "checks": "Running print checks", "anchoring": "Re-anchoring comments"}

router = APIRouter()
SHUTDOWN = threading.Event()     # set by server.serve on SIGTERM/SIGINT: SSE streams end, normal requests keep draining
SSE_POLL = 0.5                   # how often a waiting SSE generator re-checks SHUTDOWN
_app = None                      # the server.app module (db(), PRESENCE, ...)
_lock = threading.RLock()
_S = {}                          # project id -> state dict
_subs = {}                       # project id -> {(loop, queue)}
_waiting = {}                    # project id (or "*") -> number of `clad wait` calls in flight
_wait_gen = 0                    # raised by drop_waits: calls from before it are no longer counted
_meta = {}                       # project id -> slug
_J = {}                          # project id -> job of the current request, host session only (contract 24)
_H = {}                          # project id -> batch hold {"ids": set, "batch_id", "started_at", "touched", "stuck", "step", "part"} (contract 14)

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  part_id INTEGER, ts REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, ref TEXT, active INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_activity_project ON activity(project_id, id);
"""


def migrate(db_path):
    con = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        con.executescript(SCHEMA)
        for table in ("messages", "comments"):
            if "seen_by_claude_at" not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
                con.execute(f"ALTER TABLE {table} ADD COLUMN seen_by_claude_at REAL")
                if table == "messages":      # history: what Claude already read counts as seen
                    con.execute("UPDATE messages SET seen_by_claude_at=created WHERE author='user' AND read_by_claude=1")
                else:
                    con.execute("UPDATE comments SET seen_by_claude_at=created WHERE author='user' AND seen_by_claude=1")
    finally:
        con.close()


# ------------------------------------------------------------------ who works on a project
def _owner(pid):
    """(owner id or None, host project?). A missing project is not a host project."""
    try:
        with _app.db() as con:
            r = con.execute("SELECT owner_id FROM projects WHERE id=?", (pid,)).fetchone()
            return (r["owner_id"], auth.is_host(con, r)) if r else (None, False)
    except Exception:
        return None, False


def _is_host(pid):
    return _owner(pid)[1]


def _over_mcp():
    """This code runs for an MCP tool call (the owner's Claude), not for the host session."""
    return bool((auth.current() or {}).get("mcp"))


# ------------------------------------------------------------------ jobs: the host session's current request (contract 24)
def _resident(pid):
    """True when a session on this server may handle the project and its transcript can be read."""
    return _is_host(pid) and resident.available(pid, _slug(pid))


def _snap(pid):
    return resident.snapshot(pid, _slug(pid))


def _mentions(prompt, pid):
    slug = _slug(pid)
    return bool(slug) and re.search(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", prompt) is not None


def _project_agents(pid, snap):
    """Running agents of this project. In a session of its own: all of them. In the shared one: its slug is in the
    prompt, or no slug of a project with an open job is."""
    if snap["own"]:
        return list(snap["agents"])
    others = [p for p in list(_J) if p != pid]
    return [a for a in snap["agents"] if _mentions(a["prompt"], pid) or not any(_mentions(a["prompt"], p) for p in others)]


def _agents(pid, job, snap):
    return [a for a in _project_agents(pid, snap) if a["started_at"] >= job["since"]]


def _busy(pid, job, snap=None):
    snap = snap or _snap(pid)
    return snap["turn_open"] or bool(_agents(pid, job, snap))


def _new_job(since, started_at):
    return {"since": since, "started_at": started_at, "message_id": None, "comment_ids": [], "title": None, "kind": None,
            "explicit": None, "note": None, "auto": None, "quiet_since": None, "last": None}


def _ensure_job(pid, started_at=None):
    """The open job, or a new one (no title) when the resident is busy right now. None otherwise."""
    if _over_mcp():                      # MCP work neither opens nor feeds the host session's job
        return None
    if pid in _J:
        return _J[pid]
    if not _resident(pid):
        return None
    snap = _snap(pid)
    agents = _project_agents(pid, snap)
    if not (snap["turn_open"] or agents):
        return None
    now = started_at or time.time()
    with _lock:
        return _J.setdefault(pid, _new_job(min([now] + [a["started_at"] for a in agents]), now))


def _one_line(text, n=120):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _pickup(pid, mids, cids):
    """Claude picked up messages/comments: they are the job's current request from now on."""
    if not (mids or cids) or _over_mcp() or not _resident(pid):
        return
    with _app.db() as con:
        if cids:
            r = con.execute("SELECT text FROM comments WHERE id=?", (cids[0],)).fetchone() if len(cids) == 1 else None
            title = _one_line(r["text"]) if r else f"{len(cids)} edits"
        else:
            r = con.execute("SELECT text FROM messages WHERE id=?", (max(mids),)).fetchone()
            title = _one_line(r["text"]) if r else None
    now = time.time()
    # a new job takes in the agents already running; one launched since the last (at most 1/s) read is not seen yet
    agents = [] if pid in _J else _project_agents(pid, _snap(pid))
    with _lock:
        j = _J.get(pid) or _J.setdefault(pid, _new_job(min([now - 2 * resident.POLL] + [a["started_at"] for a in agents]), now))
        j.update(started_at=now, title=title or None, kind="edits" if cids else "message",
                 message_id=None if cids else max(mids), comment_ids=list(cids or []),
                 explicit=None, note=None, auto=None, quiet_since=None, last=None)


def _check_job(pid):
    """Ends the job once a turn has ended after the request and nothing has been busy for SETTLE seconds."""
    job = _J.get(pid)
    if not job:
        return
    if not _resident(pid):                       # transcript gone or no longer a host project: the old rules apply again
        _J.pop(pid, None)
        return
    snap, now = _snap(pid), time.time()
    ended = (snap["turn_ended_at"] or 0) > job["started_at"]
    with _lock:
        h = _H.get(pid)
        if _busy(pid, job, snap) or _st(pid)["state"] == "building" or not (ended or (h and h["stuck"])):
            job["quiet_since"] = None
            return
        job["quiet_since"] = job["quiet_since"] or now
        if now - job["quiet_since"] < SETTLE or _J.pop(pid, None) is None:
            return
    end_work(pid, "Done")


def _now_step(job, snap, agents, now):
    """What happens right now: the newest of the `clad activity` text, the picked-up note and the live actions."""
    live = []                                    # (ts, text, is an action)
    if snap["turn_open"] and snap["action"]:
        live.append((snap["action"]["ts"], snap["action"]["text"], True))
    for a in agents:
        act = a["action"]
        live.append((act["ts"], f"{a['description']}: {act['text']}", True) if act else (a["started_at"], a["description"], False))
    ex = job["explicit"]
    idle = not (snap["turn_open"] or agents)
    if idle and job["last"] and not (ex and ex[0] > job["last"][0]):
        return job["last"][1]                    # settling: keep the last thing shown, not an older note
    if ex and now - ex[0] < EXPLICIT_HOLD:
        return ex[1]
    cand = [(ts, text) for ts, text, _ in live] + [x for x in (ex, job["note"]) if x]
    if job["auto"] and not any(is_act and now - ts < AUTO_QUIET for ts, _, is_act in live):
        cand.append(job["auto"])
    return max(cand, key=lambda c: c[0])[1] if cand else None


# ------------------------------------------------------------------ state
def _new_state():
    return {"state": "idle", "step": None, "part": None, "part_name": None, "started_at": None, "touched": 0.0,
            "comment_ids": [], "message_id": None, "acked": True, "soft_until": None, "stage": None,
            "build": None, "result": None}


def _st(pid):
    return _S.setdefault(pid, _new_state())


def _slug(pid):
    if pid not in _meta:
        with _app.db() as con:
            r = con.execute("SELECT slug FROM projects WHERE id=?", (pid,)).fetchone()
        _meta[pid] = r["slug"] if r else None
    return _meta[pid]


def _part_info(pid, slug):
    if not slug:
        return None, None
    with _app.db() as con:
        r = con.execute("SELECT slug, name FROM parts WHERE project_id=? AND slug=?", (pid, slug)).fetchone()
    return (r["slug"], r["name"]) if r else (None, None)


def _ready_report(pid):
    """What the dispatcher says about this project's own session: True, False (blocked) or None (nothing: the global
    presence counts)."""
    return _app.project_ready(_slug(pid)) if _app.PROJECT_READY else None


def _host_waiting(pid):
    ready = _ready_report(pid)
    if ready is not None:
        return ready
    return _waiting.get(pid, 0) + _waiting.get("*", 0) > 0 or _app.designer_ready()


def drop_waits():
    """The session on this server is gone: its `clad wait` calls still in flight say nothing any more."""
    global _wait_gen
    _wait_gen += 1
    _waiting.clear()


def listening(pid):
    """A wait_for_work of the owner's MCP connection, or (host projects only) a `clad wait`."""
    from . import mcp_server
    owner, host = _owner(pid)
    return (owner is not None and mcp_server.waiting(owner, pid)) or (host and _host_waiting(pid))


def _expire_locked(pid, st, now):
    """Timeouts. Returns a row to announce or None."""
    job = _J.get(pid)
    if job and st["state"] != "building":
        snap = _snap(pid)
        if _busy(pid, job, snap) or (snap["turn_ended_at"] or 0) > job["started_at"]:
            return None                  # busy, or about to end (_check_job)
        # no turn since the pickup (stopped at a dialog): only the old no-activity timeout
        return "Timed out (no activity)" if now - st["touched"] > WORK_TTL else None
    if st["state"] == "working" and pid in _H:
        return None                      # a sent batch keeps the working state; _check_hold decides about stuck / done
    if st["state"] == "working":
        if now - st["touched"] > WORK_TTL:
            return "Timed out (no activity)"
        if st["soft_until"] and now > st["soft_until"]:
            return "Done"
    elif st["state"] == "building" and now - st["touched"] > _app.BUILD_TIMEOUT + 60:
        return "Build lost"
    return None


def hold_pending(pid):
    """Ids of the held comments Claude has not settled yet: still open and without a reply from Claude."""
    with _lock:
        h = _H.get(pid)
        ids = sorted(h["ids"]) if h else []
    if not ids:
        return []
    with _app.db() as con:
        rows = con.execute("SELECT c.id, c.status, c.batch_id, (SELECT COUNT(*) FROM replies r WHERE r.comment_id=c.id AND r.author!='user' AND r.created>=c.updated) AS n "
                           "FROM comments c WHERE c.id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall()
    return [r["id"] for r in rows if r["status"] == "open" and not r["n"]]


def _check_hold(pid):
    """Ends the batch hold when every held edit is settled; flags it stuck after BATCH_TTL without a clad call."""
    with _lock:
        h = _H.get(pid)
    if not h:
        return
    pend = hold_pending(pid)
    if not pend:
        with _lock:
            _H.pop(pid, None)
        end_work(pid, "Done")
        return
    with _lock:
        h["pending"] = pend
        if not h["stuck"] and time.time() - h["touched"] > BATCH_TTL and not (pid in _J and _busy(pid, _J[pid])):
            h["stuck"] = True
            flag = True
        else:
            flag = False
    if flag:
        with _lock:
            st = _st(pid)
            if st["state"] == "working":
                st.update(state="idle", step=None, started_at=None, comment_ids=[], soft_until=None)
        publish(pid, "activity", {"step": None, "state": state_json(pid)})


def hold_add(pid, cids):
    """Claude picked up these comments: keep the project 'working' on them until they are addressed, replied to or stopped."""
    if not cids:
        return
    now = time.time()
    with _app.db() as con:
        bid = con.execute("SELECT batch_id FROM comments WHERE id=?", (cids[0],)).fetchone()
        r = con.execute("SELECT pt.slug FROM comments c JOIN versions v ON v.id=c.version_id JOIN parts pt ON pt.id=v.part_id WHERE c.id=?",
                        (cids[0],)).fetchone()
    with _lock:
        h = _H.setdefault(pid, {"ids": set(), "batch_id": None, "started_at": now, "touched": now, "stuck": False,
                                "step": None, "part": None, "pending": []})
        h["ids"].update(cids)
        h["touched"], h["stuck"] = now, False
        if bid and bid[0]:
            h["batch_id"] = bid[0]
        if r and not h["part"]:
            h["part"] = r["slug"]


def hold_touch(pid):
    with _lock:
        h = _H.get(pid)
        if h:
            was = h["stuck"]
            h["touched"], h["stuck"] = time.time(), False
        else:
            was = False
    if was:
        publish(pid, "activity", {"step": None, "state": state_json(pid)})


def hold_stop(pid, text="Stopped waiting"):
    """The user pressed 'Stop waiting'."""
    with _lock:
        had = _H.pop(pid, None)
        job = _J.pop(pid, None)
    if had or job:
        end_work(pid, text)
    return bool(had)


def _mcp_connected(pid):
    from . import mcp_server
    owner = _owner(pid)[0]
    return owner is not None and mcp_server.connected(owner)


def _connected(pid):
    """The owner's MCP connection, or (host projects only) the session on this server. Its presence is never shown
    on another user's project."""
    if _mcp_connected(pid):
        return True
    if not _is_host(pid):
        return False
    ready = _ready_report(pid)             # blocked: calls of other sessions do not make this project connected
    return ready if ready is not None else (_host_waiting(pid) or _app.presence_json()["connected"])


def busy():
    """Is the Designer at work on any project? For the start page's robot (the global presence only knows `clad activity`)."""
    with _lock:
        pids = [p for p, st in _S.items() if st["state"] != "idle" or p in _J or p in _H]
    return any(state_json(p)["state"] in ("working", "building") for p in pids)      # state_json expires what is over


def state_json(pid):
    _check_hold(pid)
    _check_job(pid)
    note = None
    with _lock:
        st = _st(pid)
        now = time.time()
        note = _expire_locked(pid, st, now)
    if note:
        end_work(pid, note, force=True)
    job = _J.get(pid)
    snap = _snap(pid) if job else None
    agents = _agents(pid, job, snap) if job else []
    with _lock:
        st = _st(pid)
        now = time.time()
        s = st["state"]
        h = _H.get(pid)
        hold = None
        started, step_txt, part, part_name = st["started_at"], st["step"], st["part"], st["part_name"]
        cids = list(st["comment_ids"])
        if h:
            pend = list(h.get("pending") or sorted(h["ids"]))
            hold = {"batch_id": h["batch_id"], "pending": len(pend), "total": len(h["ids"]), "stuck": h["stuck"],
                    "idle_for": round(now - h["touched"], 1), "ttl": BATCH_TTL}
            if s == "idle" and not h["stuck"]:
                s, started = "working", h["started_at"]
                step_txt = h["step"] or "Working on your edits"
                part = h["part"]
                part_name = (_part_info(pid, part)[1] if part else None)
            if s != "idle":
                cids = sorted(set(cids) | set(pend))
            elif h["stuck"]:
                step_txt = "The Designer seems stuck. Stop waiting?"
        mid, request = st["message_id"], None
        if job:
            if s != "building":
                s = "working"
                step_txt = _now_step(job, snap, agents, now) or "Working…"
                if snap["turn_open"] or agents:
                    job["last"] = (now, step_txt)
            started, mid = job["started_at"], job["message_id"]
            cids = sorted(set(cids) | set(job["comment_ids"]))
            request = {k: job[k] for k in ("kind", "title", "started_at", "message_id", "comment_ids")}
        if s == "idle" and listening(pid):
            s = "listening"
        b = st["build"]
        return {"state": s, "step": step_txt, "part": part, "part_name": part_name, "hold": hold,
                "started_at": started, "elapsed": round(now - started, 1) if started and s not in ("idle", "listening") else None,
                "comment_ids": cids, "message_id": mid, "request": request,
                "agents": [{"description": a["description"], "action": a["action"]["text"] if a["action"] else None,
                            "elapsed": round(now - a["started_at"], 1)} for a in agents],
                "stage": st["stage"], "stage_idx": STAGE_IDX.get(st["stage"], -1) if st["state"] == "building" else -1,
                "stages": STAGES,
                "build": ({"num": b["num"], "part": b["part"], "started_at": b["t0"], "elapsed": round(now - b["t0"], 1)}
                          if b and st["state"] == "building" else None),
                "ready": _ready_report(pid) if _app.PROJECT_READY and _is_host(pid) else None,
                "result": st["result"], "connected": _connected(pid), "mcp": _mcp_connected(pid), "now": now, "import": _import_json(pid, now)}


def _row_json(r):
    return {"id": r["id"], "ts": r["ts"], "kind": r["kind"], "text": r["text"], "ref": r["ref"],
            "part": r["pslug"], "active": bool(r["active"])}


def _insert(pid, kind, text, part=None, ref=None, active=1):
    with _app.db() as con:
        pr = con.execute("SELECT id, slug FROM parts WHERE project_id=? AND slug=?", (pid, part)).fetchone() if part else None
        if active:
            con.execute("UPDATE activity SET active=0 WHERE project_id=? AND active=1", (pid,))
        cur = con.execute("INSERT INTO activity(project_id, part_id, ts, kind, text, ref, active) VALUES(?,?,?,?,?,?,?)",
                          (pid, pr["id"] if pr else None, time.time(), kind, text[:300], ref, 1 if active else 0))
        rid = cur.lastrowid
        if rid % 50 == 0:
            con.execute("DELETE FROM activity WHERE project_id=? AND id < ?", (pid, rid - KEEP_ROWS))
        r = con.execute("SELECT a.*, p.slug AS pslug FROM activity a LEFT JOIN parts p ON p.id=a.part_id WHERE a.id=?",
                        (rid,)).fetchone()
        return _row_json(r)


def _set_presence(pid, text):
    p = auth.current()                  # no principal: the server's own threads, following the host session's calls
    if _over_mcp() or not _is_host(pid) or (p and not p["service"]):     # the global presence card is the host session's
        return
    try:
        _app.PRESENCE.update(last_seen=time.time(), activity=text, activity_project=_slug(pid), activity_at=time.time())
    except Exception:
        pass


def step(pid, text, part=None, comments=None, kind="step", ref=None):
    """Record a step and make sure the project is in the working state (unless a build is running)."""
    pslug, pname = _part_info(pid, part)
    job = _ensure_job(pid)
    now = time.time()
    with _lock:
        st = _st(pid)
        if job:
            job[{"auto": "auto", "read": "note"}.get(kind, "explicit")] = (now, text)
        if st["state"] != "building":
            if st["state"] != "working":
                st.update(state="working", started_at=now, comment_ids=[], message_id=None, acked=True)
            st["step"] = text
        st["touched"], st["soft_until"], st["result"] = now, None, None
        if pslug:
            st["part"], st["part_name"] = pslug, pname
        for c in comments or []:
            if c not in st["comment_ids"]:
                st["comment_ids"].append(c)
        h = _H.get(pid)
        if h:
            h["touched"], h["stuck"], h["step"] = now, False, text
            if pslug:
                h["part"] = pslug
    row = _insert(pid, kind, text, pslug, ref)
    _set_presence(pid, text)
    publish(pid, "activity", {"step": row, "state": state_json(pid)})
    return row


def end_work(pid, text="Done", force=False, kind="done"):
    """With an open job only a forced end counts: `clad say`, `--done` and builds do not know about running subagents."""
    with _lock:
        st = _st(pid)
        if force:
            _J.pop(pid, None)
        elif st["state"] == "building" or pid in _J:
            return None
        was = st["state"] != "idle"
        part = st["part"]
        st.update(state="idle", step=None, started_at=None, comment_ids=[], message_id=None, soft_until=None,
                  stage=None, build=None, acked=True)
    row = None
    if was:
        row = _insert(pid, kind, text, part, None, active=0)
        with _app.db() as con:
            con.execute("UPDATE activity SET active=0 WHERE project_id=? AND active=1", (pid,))
    try:
        if _app.PRESENCE.get("activity_project") == _slug(pid):
            _app.PRESENCE.update(activity=None, activity_project=None)
    except Exception:
        pass
    publish(pid, "activity", {"step": row, "state": state_json(pid)})
    return row


# ------------------------------------------------------------------ SSE plumbing
def publish(pid, etype, data):
    payload = f"event: {etype}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"
    for loop, q in list(_subs.get(pid, ())):
        try:
            loop.call_soon_threadsafe(_offer, q, payload)
        except RuntimeError:
            pass


def _offer(q, payload):
    try:
        q.put_nowait(payload)
    except asyncio.QueueFull:
        pass


def subscriber_count(pid=None):
    return sum(len(v) for k, v in _subs.items() if pid is None or k == pid)


def _presence_event(pids):
    for pid in pids:
        publish(pid, "presence", {"state": state_json(pid)})


def presence_changed(slug=None):
    """The host session's readiness changed: tell every open project, or the one with this slug."""
    _presence_event([p for p in list(_subs) if slug is None or _slug(p) == slug])


# ------------------------------------------------------------------ read receipts and reading steps
def mark_seen(pid, message_ids=None, upto=None, comment_ids=None):
    """Set seen_by_claude_at on user messages / comments that don't have it yet. Returns (new message ids, new comment ids)."""
    now = time.time()
    with _app.db() as con:
        mids, cids = [], []
        if message_ids or upto is not None:
            q = "SELECT id FROM messages WHERE project_id=? AND author='user' AND seen_by_claude_at IS NULL AND "
            rows = (con.execute(q + "id<=?", (pid, upto)) if upto is not None else
                    con.execute(q + "id IN (%s)" % ",".join("?" * len(message_ids)), (pid, *message_ids))).fetchall()
            mids = [r[0] for r in rows]
            for i in mids:
                con.execute("UPDATE messages SET seen_by_claude_at=? WHERE id=?", (now, i))
        if comment_ids:
            rows = con.execute("SELECT id FROM comments WHERE project_id=? AND author='user' AND seen_by_claude_at IS NULL "
                               "AND id IN (%s)" % ",".join("?" * len(comment_ids)), (pid, *comment_ids)).fetchall()
            cids = [r[0] for r in rows]
            for i in cids:
                con.execute("UPDATE comments SET seen_by_claude_at=? WHERE id=?", (now, i))
    if mids or cids:
        publish(pid, "receipt", {"message_ids": mids, "comment_ids": cids, "at": now})
    return mids, cids


def read_steps(pid, mids, cids):
    """Claude picked up messages/comments: start working and say so."""
    _pickup(pid, mids, cids)
    if mids:
        step(pid, "Read your message" if len(mids) == 1 else f"Read your {len(mids)} messages", kind="read",
             ref=f"message:{max(mids)}")
        with _lock:
            st = _st(pid)
            st["message_id"], st["acked"] = max(mids), False
    if cids:
        with _app.db() as con:
            r = con.execute("SELECT pt.slug FROM comments c JOIN versions v ON v.id=c.version_id JOIN parts pt ON pt.id=v.part_id "
                            "WHERE c.id=?", (cids[0],)).fetchone()
        txt = f"Read comment #{cids[0]}" if len(cids) == 1 else "Read comments " + ", ".join(f"#{c}" for c in cids)
        hold_add(pid, cids)
        step(pid, txt, part=r["slug"] if r else None, comments=cids, kind="read", ref=f"comment:{cids[0]}")


def on_say(pid):
    """`clad say` by Claude. The first one after picking something up is the acknowledgment: working continues for a
    grace period. Any later one is the answer and ends the working state (unless a build runs)."""
    with _lock:
        st = _st(pid)
        if st["state"] != "working" or pid in _J:
            return
        if not st["acked"]:
            st["acked"], st["soft_until"] = True, time.time() + ACK_GRACE
            return
    end_work(pid, "Answered")


# ------------------------------------------------------------------ builds
class Build:
    """Stage reporting around run_build. Every method swallows its own errors: a build must never fail because of this."""

    def __init__(self, pid, part_slug, part_name):
        self.pid, self.part, self.name, self.num = pid, part_slug, part_name, None
        self.t0 = time.time()
        p = auth.current()          # asked now: later stages come from the sandbox's reader thread, which has no request
        self.browser = bool(p and not p["service"])
        self.stage_name = None
        self.closed = False          # set once done/fail ran: the state can no longer get stuck on this build
        with _lock:                  # when the resident picked the work up (start of the token window), None if idle
            st = _S.get(pid) or {}
            self.prior_start = st.get("started_at") if st.get("state") == "working" else None

    def _stage(self, name, extra=""):
        try:
            self.stage_name = name
            t = time.time() - self.t0
            label = STAGE_TEXT.get(name, name)
            text = f"{label}{' ' + extra if extra else ''} ({t:.1f}s)"
            if name == "queued":
                _ensure_job(self.pid, self.t0)
            with _lock:
                st = _st(self.pid)
                st.update(state="building", stage=name, step=f"{label}" + (f" v{self.num}" if self.num else ""), touched=time.time(),
                          part=self.part, part_name=self.name, soft_until=None, result=None,
                          build={"num": self.num, "part": self.part, "t0": self.t0})
                if st["started_at"] is None or st["started_at"] > self.t0:
                    st["started_at"] = self.t0
                h = _H.get(self.pid)
                if h:
                    h["touched"], h["stuck"] = time.time(), False
            row = _insert(self.pid, "build", (f"v{self.num}: " if self.num else "") + text, self.part, f"stage:{name}")
            if not self.browser:
                _set_presence(self.pid, row["text"])
            publish(self.pid, "activity", {"step": row, "state": state_json(self.pid)})
        except Exception:
            pass

    def queued(self):
        self._stage("queued")
        return self

    def begin(self, num):
        self.num, self.t0 = num, time.time() if self.stage_name is None else self.t0
        self._stage("running")

    def stage(self, name):
        self._stage(name)

    def on_line(self, line):
        if line.startswith("@@stage "):
            name = line[8:].strip()[:20]
            if name in STAGE_IDX and name != self.stage_name:
                self._stage(name)

    def fail(self, res):
        try:
            err = (res.get("error") or "build failed").strip()
            lines = [ln for ln in err.splitlines() if ln.strip()]
            first = (lines[-1] if lines else err)[:240]
            result = {"ok": False, "part": self.part, "part_name": self.name, "error": first, "ts": time.time(),
                      "text": f"Build failed: {first}"}
            self._finish(result, f"Build failed after {time.time() - self.t0:.1f}s: {first}", "build_failed")
        except Exception:
            pass

    def done(self, num, vid, message=""):
        try:
            result = {"ok": True, "part": self.part, "part_name": self.name, "version": num, "version_id": vid,
                      "ts": time.time(), "text": f"v{num} built" + (f": {message}" if message else ""),
                      "seconds": round(time.time() - self.t0, 1)}
            with _lock:
                addressed = list(_st(self.pid)["comment_ids"])
            result["comment_ids"] = addressed
            self._finish(result, f"v{num} built in {time.time() - self.t0:.1f}s" + (f": {message}" if message else ""), "build_done")
            publish(self.pid, "version", {"part": self.part, "num": num, "version_id": vid, "message": message,
                                          "part_name": self.name})
        except Exception:
            pass

    def abort(self, why="build ended without a result"):
        """Safety net for create_version: an exception or early return after begin() must end the building state now."""
        if self.closed:
            return
        try:
            if isinstance(why, BaseException):
                why = getattr(why, "detail", None) or str(why) or type(why).__name__
            self.fail({"error": str(why)})
        except Exception:
            pass
        if not self.closed:                  # fail() itself broke: still force the state back to idle
            try:
                end_work(self.pid, "Build aborted", force=True)
            except Exception:
                pass
            self.closed = True

    def _finish(self, result, text, kind):
        self.closed = True
        with _lock:
            st = _st(self.pid)
            st.update(state="idle", step=None, started_at=None, stage=None, build=None, comment_ids=[], message_id=None,
                      soft_until=None, acked=True, result=result)
            job = _J.get(self.pid)
            if job:                              # the resident is not finished just because a build is
                st.update(state="working", started_at=job["started_at"], comment_ids=list(job["comment_ids"]),
                          message_id=job["message_id"], touched=time.time())
        row = _insert(self.pid, kind, text, self.part, f"v{result.get('version')}" if result.get("ok") else None, active=0)
        with _app.db() as con:
            con.execute("UPDATE activity SET active=0 WHERE project_id=? AND active=1", (self.pid,))
        try:
            if _app.PRESENCE.get("activity_project") == _slug(self.pid):
                _app.PRESENCE.update(activity=None, activity_project=None)
        except Exception:
            pass
        publish(self.pid, "activity", {"step": row, "state": state_json(self.pid)})


# ------------------------------------------------------------------ STEP import progress
# Imports are started by the user, not by Claude: they get their own state (`import` in state_json), never touch the
# working/building state or the presence, and are shown as "Importing <file> · part i of n" in the banner.
_imp = {}                        # project id -> import state dict
IMPORT_KEEP_OK, IMPORT_KEEP_FAIL, IMPORT_MAX = 30.0, 300.0, 1800.0


def _import_json(pid, now=None):
    now = now or time.time()
    with _lock:
        d = _imp.get(pid)
        if not d:
            return None
        age = now - d["ts"]
        if (d["active"] and age > IMPORT_MAX) or (d["ok"] is True and age > IMPORT_KEEP_OK) or (d["ok"] is False and age > IMPORT_KEEP_FAIL):
            _imp.pop(pid, None)
            return None
        return {k: d[k] for k in ("active", "ok", "file", "label", "detail", "i", "n", "text", "error", "ts", "t0")} | {"elapsed": round(now - d["t0"], 1)}


class Import:
    """Progress of one STEP import. Every method swallows its own errors: an import must never fail because of this.
    For a new project the project does not exist yet: attach(pid) is called once it does."""

    def __init__(self, files=()):
        self.pid, self.closed, self.t0 = None, False, time.time()
        self.d = {"active": True, "ok": None, "file": self._name(files), "label": "Starting", "detail": "", "i": 0, "n": 0,
                  "text": "", "error": None, "ts": self.t0, "t0": self.t0}

    @staticmethod
    def _name(files):
        files = [f for f in files if f]
        return files[0] if len(files) == 1 else (f"{len(files)} files" if files else "STEP file")

    def attach(self, pid):
        if self.pid == pid:
            return
        self.pid = pid
        self._emit(self.d["text"] or "Importing", row=bool(self.d["text"]))

    def _emit(self, text, row=True, kind="import"):
        if self.pid is None:
            return
        try:
            self.d["ts"] = time.time()
            with _lock:
                _imp[self.pid] = dict(self.d)
            r = _insert(self.pid, kind, text, None, "import", active=0) if row else None
            publish(self.pid, "activity", {"step": r, "state": state_json(self.pid)})
        except Exception:
            pass

    def stage(self, text, label=None, detail="", i=None, n=None, file=None):
        if self.closed:
            return
        self.d.update(text=text, label=label or text, detail=detail)
        if i is not None:
            self.d["i"] = i
        if n is not None:
            self.d["n"] = n
        if file:
            self.d["file"] = file
        self._emit(text)

    def on_line(self, line):
        """Lines of the build subprocess (`@@stage name`) of the part being built."""
        if not line.startswith("@@stage ") or self.closed:
            return
        name = line[8:].strip()[:20]
        if name in STAGE_IDX and name != "queued" and STAGE_TEXT.get(name) != self.d["detail"]:
            self.d["detail"] = STAGE_TEXT[name]
            self.d["text"] = f"Part {self.d['i']} of {self.d['n']}: {STAGE_TEXT[name]}"
            self._emit(self.d["text"])

    def done(self, text):
        if self.closed:
            return
        self.closed = True
        self.d.update(active=False, ok=True, label="done", detail="", text=text)
        self._emit(text, kind="import_done")

    def fail(self, err):
        if self.closed:
            return
        self.closed = True
        err = (getattr(err, "detail", None) or str(err) or type(err).__name__)
        err = str(err).strip().splitlines()[-1][:240] if str(err).strip() else "import failed"
        self.d.update(active=False, ok=False, error=err, text=f"Import failed: {err}")
        self._emit(self.d["text"], kind="import_failed")

    def abort(self):
        """Called from a `finally`: whatever happened, the import never stays active."""
        if not self.closed:
            self.fail("import ended without a result")


def import_started(ref, filenames):
    """Called by import_into. For an existing project the progress is attached at once; a new project attaches later."""
    try:
        imp = Import([f for f in filenames if f])
        if ref is not None:
            with _app.db() as con:
                imp.attach(_app.project_row(con, ref)["id"])
        return imp
    except Exception:
        return _NoImport()


class _NoImport:
    def __getattr__(self, name):
        return lambda *a, **k: self


class _NoBuild:
    def __getattr__(self, name):
        return lambda *a, **k: self


def build_queued(ref, part=None):
    """Called by create_version before the build lock: resolves ids itself, returns a Build (or a no-op)."""
    try:
        with _app.db() as con:
            p = _app.project_row(con, ref)
            pts = _app.part_rows(con, p["id"])
            pt = next((x for x in pts if x["slug"] == part or str(x["id"]) == str(part)), None) if part else (pts[0] if pts else None)
            slug = pt["slug"] if pt else (part or p["slug"])
            name = pt["name"] if pt else (part or p["name"])
            return Build(p["id"], slug, name).queued()
    except Exception:
        return _NoBuild()


# ------------------------------------------------------------------ diff of part.py between versions
def _consts(src):
    out = {}
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for n in tree.body:
        tg, val = None, None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            tg, val = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            tg, val = n.target.id, n.value
        if tg and not tg.startswith("_") and not any(isinstance(x, (ast.Call, ast.Lambda)) for x in ast.walk(val)):
            out[tg] = ast.unparse(val)
    return out


def version_diff(old_src, new_src, old_label, new_label):
    a, b = _consts(old_src), _consts(new_src)
    params = [{"name": k, "old": a.get(k), "new": b.get(k)} for k in dict.fromkeys([*a, *b]) if a.get(k) != b.get(k)]
    diff = list(difflib.unified_diff(old_src.splitlines(), new_src.splitlines(), old_label, new_label, lineterm="", n=3))
    added = sum(1 for ln in diff if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff if ln.startswith("-") and not ln.startswith("---"))
    return {"params": params, "diff": "\n".join(diff), "added": added, "removed": removed}


def _read_src(v):
    if v["source"] is not None:             # pruned versions keep only their source text (in the DB)
        return v["source"]
    f = _app.vdir_row(v) / "part.py"
    return f.read_text() if f.is_file() and not f.is_symlink() else ""



def _diff_response(ref, part, num, against):
    with _app.db() as con:
        p = _app.project_row(con, ref)
        pt = _app.part_row(con, p, part)
        new = con.execute("SELECT * FROM versions WHERE part_id=? AND num=?", (pt["id"], num)).fetchone()
        if not new:
            raise HTTPException(404, f"no version v{num}")
        if against is None:
            old = con.execute("SELECT * FROM versions WHERE part_id=? AND num<? ORDER BY num DESC LIMIT 1",
                              (pt["id"], num)).fetchone()
        else:
            old = con.execute("SELECT * FROM versions WHERE part_id=? AND num=?", (pt["id"], against)).fetchone()
            if not old:
                raise HTTPException(404, f"no version v{against}")
    old_src = _read_src(old) if old else ""
    out = version_diff(old_src, _read_src(new), f"{pt['slug']}/part.py v{old['num']}" if old else "(none)",
                       f"{pt['slug']}/part.py v{new['num']}")
    return {"part": pt["slug"], "from": old["num"] if old else None, "to": new["num"], "message": new["message"],
            "from_message": old["message"] if old else None, **out}


def _num(s):
    m = re.fullmatch(r"v?(\d+)", str(s))
    if not m:
        raise HTTPException(400, "version must be a number like 2 or v2")
    return int(m.group(1))


@router.get("/api/projects/{ref}/parts/{part}/versions/{num}/diff")
def diff_part(ref: str, part: str, num: str, against: str | None = None):
    return _diff_response(ref, part, _num(num), _num(against) if against else None)


@router.get("/api/projects/{ref}/versions/{num}/diff")
def diff_default(ref: str, num: str, against: str | None = None):
    return _diff_response(ref, None, _num(num), _num(against) if against else None)


# ------------------------------------------------------------------ routes: activity and events
class ActivityIn(BaseModel):
    text: str | None = None
    part: str | None = None
    comments: list[int] = []
    done: bool = False


def _pid(ref):
    with _app.db() as con:
        return _app.project_row(con, ref)["id"]


def _recent(pid, since=0, limit=50):
    with _app.db() as con:
        if since:
            rows = con.execute("SELECT a.*, p.slug AS pslug FROM activity a LEFT JOIN parts p ON p.id=a.part_id "
                               "WHERE a.project_id=? AND a.id>? ORDER BY a.id LIMIT ?", (pid, since, limit)).fetchall()
        else:
            rows = con.execute("SELECT a.*, p.slug AS pslug FROM activity a LEFT JOIN parts p ON p.id=a.part_id "
                               "WHERE a.project_id=? ORDER BY a.id DESC LIMIT ?", (pid, limit)).fetchall()[::-1]
    return [_row_json(r) for r in rows]


@router.get("/api/projects/{ref}/activity")
def get_activity(ref: str, since: int = 0):
    pid = _pid(ref)
    steps = _recent(pid, since)
    return {"state": state_json(pid), "steps": steps, "last_id": steps[-1]["id"] if steps else since}


@router.post("/api/projects/{ref}/activity")
def post_activity(ref: str, body: ActivityIn):
    pid = _pid(ref)
    if (auth.current() or {}).get("service") and not _is_host(pid):      # never the host session's presence there
        return {"state": state_json(pid)}
    if body.part and not _part_info(pid, body.part)[0]:
        raise HTTPException(404, f"part {body.part!r} not found")
    if body.done or not (body.text or "").strip():
        end_work(pid, "Done")
    else:
        step(pid, body.text.strip(), part=body.part, comments=body.comments)
    return {"state": state_json(pid)}


@router.get("/api/projects/{ref}/events/stats")
def events_stats(ref: str):
    pid = _pid(ref)
    return {"subscribers": subscriber_count(pid), "total": subscriber_count()}


def _sse(etype, data):
    return f"event: {etype}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


@router.get("/api/projects/{ref}/events")
async def events(ref: str, request: Request):
    pid = await asyncio.to_thread(_pid, ref)
    loop = asyncio.get_running_loop()
    sub = (loop, asyncio.Queue(maxsize=QUEUE_MAX))
    _subs.setdefault(pid, set()).add(sub)

    async def gen():
        try:
            state = await asyncio.to_thread(state_json, pid)
            steps = await asyncio.to_thread(_recent, pid, 0, 30)
            yield _sse("hello", {"state": state, "steps": steps, "keepalive": KEEPALIVE})
            last = time.monotonic()
            while not SHUTDOWN.is_set():
                try:
                    yield await asyncio.wait_for(sub[1].get(), min(SSE_POLL, KEEPALIVE))
                    last = time.monotonic()
                except asyncio.TimeoutError:
                    if SHUTDOWN.is_set():
                        break
                    if time.monotonic() - last >= KEEPALIVE:
                        last = time.monotonic()
                        yield _sse("ping", {"t": time.time()})
        finally:
            _subs.get(pid, set()).discard(sub)
            if not _subs.get(pid):
                _subs.pop(pid, None)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


# ------------------------------------------------------------------ automatic steps: ASGI middleware
def _resolve(path):
    """-> (project id, part slug or None, version row or None) for the project-scoped paths; (None, None, None) otherwise."""
    seg = [s for s in path.split("/") if s]
    if len(seg) < 3 or seg[0] != "api":
        return None, None, None
    area, key = seg[1], seg[2]
    try:
        with _app.db() as con:
            if area == "projects":
                r = con.execute("SELECT id FROM projects WHERE id=? OR slug=?",
                                (int(key) if key.isdigit() else -1, key)).fetchone()
                part = seg[4] if len(seg) > 4 and seg[3] == "parts" else None
                return (r["id"] if r else None), part, None
            if area == "versions" and key.isdigit():
                r = con.execute("SELECT v.project_id, v.num, pt.slug FROM versions v JOIN parts pt ON pt.id=v.part_id WHERE v.id=?",
                                (int(key),)).fetchone()
                return (r["project_id"] if r else None), (r["slug"] if r else None), r
            if area == "comments" and key.isdigit():
                r = con.execute("SELECT c.project_id, pt.slug FROM comments c JOIN versions v ON v.id=c.version_id "
                                "JOIN parts pt ON pt.id=v.part_id WHERE c.id=?", (int(key),)).fetchone()
                return (r["project_id"] if r else None), (r["slug"] if r else None), None
            if area == "messages" and key.isdigit():
                r = con.execute("SELECT project_id FROM messages WHERE id=?", (int(key),)).fetchone()
                return (r["project_id"] if r else None), None, None
    except Exception:
        pass
    return None, None, None


def _pick(s):
    if not isinstance(s, dict):
        return "?"
    k = s.get("kind", "?")
    base = f"{k} {s['id']}" if k in ("face", "edge", "vertex") and s.get("id") is not None else k
    return (f"#{s['instance']} " if s.get("instance") is not None else "") + base


def _json(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _after(method, path, query, agent, body, resp, pre):
    """Runs in a worker thread after a successful (status < 400) /api request."""
    pid, part, vrow = pre
    seg = [s for s in path.split("/") if s]
    b = _json(body)
    if agent and pid is not None and not _is_host(pid):
        agent = False                    # the CLI on another user's project: no steps, receipts or keep-alive
    if agent and pid is not None:
        hold_touch(pid)                  # any clad call (also from subagents) keeps a batch hold alive
    if path == "/api/wait":
        ev = (_json(resp) or {}).get("events", [])
        by = {}
        for e in ev:
            with _app.db() as con:
                r = con.execute("SELECT id FROM projects WHERE slug=?", (e.get("project"),)).fetchone()
            if r:
                d = by.setdefault(r["id"], {"m": [], "c": []})
                if e.get("type") == "message":
                    d["m"].append(e["id"])
                else:
                    d["c"].extend(e.get("comment_ids") or [e["id"]])      # a batch event carries its comment ids
        for ppid, d in by.items():
            mids, cids = mark_seen(ppid, message_ids=d["m"], comment_ids=d["c"])
            read_steps(ppid, mids, cids)
        return
    if path == "/api/comments/seen" and method == "POST" and agent:
        ids = (b or {}).get("ids", [])
        with _app.db() as con:
            groups = {}
            for r in con.execute("SELECT id, project_id FROM comments WHERE id IN (%s)" % ",".join("?" * len(ids)), ids) if ids else []:
                groups.setdefault(r["project_id"], []).append(r["id"])
        for ppid, cids in groups.items():
            if not _is_host(ppid):
                continue
            mids, new_c = mark_seen(ppid, comment_ids=cids)
            read_steps(ppid, mids, new_c)
        return
    if pid is None:
        return
    rest = seg[3:] if seg[1] == "projects" else []
    if seg[1] == "projects" and rest[:2] == ["messages", "read"] and agent:
        mids, _ = mark_seen(pid, upto=(b or {}).get("upto", 0))
        read_steps(pid, mids, [])
        return
    if seg[1] == "projects" and rest == ["messages"] and method == "POST":
        m = _json(resp)
        if m:
            publish(pid, "message", {"message": m})
            if m.get("author") == "claude":
                on_say(pid)
        return
    if agent and method == "GET":
        if seg[1] == "projects" and rest[-1:] == ["comments"] and "all=1" not in query:
            step(pid, "Reading comments", part=part, kind="auto")
        elif seg[1] == "versions" and seg[-2:-1] == ["files"] and seg[-1] == "part.py" and vrow:
            step(pid, f"Opened {vrow['slug']}/part.py", part=vrow["slug"], kind="auto")
        elif seg[1] == "projects" and rest[-2:] == ["assembly", "check"]:
            step(pid, "Checking assembly", kind="auto")
        return
    if agent and method == "POST" and (seg[-1] == "measure"):
        if rest[-2:] == ["assembly", "measure"]:
            what = "Measuring in the assembly: "
        else:
            what = "Measuring "
        a, bb = (b or {}).get("a"), (b or {}).get("b")
        step(pid, what + _pick(a) + (f" ↔ {_pick(bb)}" if bb else ""), part=part, kind="auto")
        return
    if agent and seg[1] == "projects" and rest[:1] == ["mates"] and method != "GET":
        step(pid, "Setting mates" if method != "DELETE" else "Removing a mate", kind="auto")
    if agent and seg[1] == "projects" and rest[:1] == ["assembly"] and method != "GET":
        text = None
        if method == "PATCH" and rest[1:2] == ["instances"] and len(rest) > 2:
            name = None
            with _app.db() as con:
                r = con.execute("SELECT name FROM instances WHERE id=?", (int(rest[2]) if rest[2].isdigit() else -1,)).fetchone()
                name = r["name"] if r else f"#{rest[2]}"
            text = f"Setting the spring {name}" if rest[-1] == "flex" else f"Moving {name}"
        elif method == "POST" and rest[1:2] == ["instances"]:
            text = "Adding an instance to the assembly"
        elif method == "DELETE" and rest[1:2] == ["instances"]:
            text = "Removing an instance from the assembly"
        elif method == "PUT":
            text = "Updating the assembly"
        if text:
            step(pid, text, kind="auto")
    # change notifications for open viewers
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        if rest[:1] == ["printlist"]:
            publish(pid, "assembly", {})          # other tabs repaint; not a step, message or wait event
        elif seg[1] == "comments" or rest[:1] == ["comments"] or rest[-1:] == ["comments"]:
            publish(pid, "comments", {})
        elif rest[:1] in (["assembly"], ["mates"]):
            publish(pid, "assembly", {})
        elif rest[:1] in (["parts"], ["import"]) and rest[-1:] != ["versions"]:
            publish(pid, "project", {})
        elif seg[1] == "projects" and not rest:
            publish(pid, "project", {})


class Middleware:
    """Pure ASGI (no response buffering, so SSE streams untouched). Only requests that matter are inspected:
    anything non-GET, anything from the CLI (X-Clad-Agent), and /api/wait. A watcher's wait is left alone: it delivers
    events without counting as presence, reading or working."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        method, path = scope["method"], scope["path"]
        headers = {k: v for k, v in scope.get("headers", [])}
        agent = headers.get(b"x-clad-agent", b"").lower() == b"claude" \
            and not auth._cookie_of(scope.get("headers", []))        # a browser session is never the host session
        is_wait = path == "/api/wait"
        if is_wait and re.search(rb"(?:^|&)watcher=(1|true|yes|on)(?:&|$)", scope.get("query_string", b""), re.I):
            return await self.app(scope, receive, send)
        if not (is_wait or method in ("POST", "PUT", "PATCH", "DELETE") or (agent and method == "GET")) \
                or path.endswith(("/events", "/activity", "/designer-status")):
            return await self.app(scope, receive, send)
        query = scope.get("query_string", b"").decode("latin-1")
        pre = await asyncio.to_thread(_resolve, path)
        wkeys = None
        if is_wait:
            proj = (re.search(r"(?:^|&)project=([^&]*)", query) or [None, None])[1]
            wkeys = "*"
            if proj:
                from urllib.parse import unquote
                wkeys = (await asyncio.to_thread(_resolve, f"/api/projects/{unquote(proj)}/x"))[0] or "*"
            gen = _wait_gen
            _waiting[wkeys] = _waiting.get(wkeys, 0) + 1
            await asyncio.to_thread(_presence_event, [wkeys] if wkeys != "*" else list(_subs))
        buf = {"req": b"", "resp": b"", "status": 0}

        async def recv():
            msg = await receive()
            if msg["type"] == "http.request" and len(buf["req"]) < 262144:
                buf["req"] += msg.get("body", b"")
            return msg

        async def snd(msg):
            if msg["type"] == "http.response.start":
                buf["status"] = msg["status"]
            elif msg["type"] == "http.response.body" and len(buf["resp"]) < 262144:
                buf["resp"] += msg.get("body", b"")
            await send(msg)

        try:
            await self.app(scope, recv, snd)
        finally:
            if is_wait:
                if gen == _wait_gen:
                    _waiting[wkeys] = max(0, _waiting.get(wkeys, 1) - 1)
                    if not _waiting[wkeys]:
                        _waiting.pop(wkeys, None)
                try:
                    await asyncio.shield(asyncio.to_thread(_presence_event, [wkeys] if wkeys != "*" else list(_subs)))
                except BaseException:
                    pass
        if 0 < buf["status"] < 400:
            try:
                await asyncio.to_thread(_after, method, path, query, agent, buf["req"].decode("utf-8", "replace"),
                                        buf["resp"].decode("utf-8", "replace"), pre)
            except Exception:
                import logging
                logging.getLogger("clad.activity").exception("activity hook failed for %s %s", method, path)


def forget_project(pid):
    """Drop the in-memory state of a deleted project (rows go with the project through ON DELETE CASCADE)."""
    with _lock:
        _S.pop(pid, None)
        _J.pop(pid, None)
        _imp.pop(pid, None)
        _H.pop(pid, None)
        _meta.pop(pid, None)
        _waiting.pop(pid, None)
    _subs.pop(pid, None)


def _signature(s):
    """What the UI shows of a state, without the running clocks."""
    return json.dumps([s["state"], s["step"], s["stage"], s["comment_ids"], (s["hold"] or {}).get("pending"),
                       (s["hold"] or {}).get("stuck"), s["request"], [(a["description"], a["action"]) for a in s["agents"]]],
                      default=str)


def _ticker():
    sent = {}                                    # project id -> signature of the last published job state
    while True:
        time.sleep(TICK)
        try:
            for pid in list(_S.keys() | _H.keys() | _J.keys()):
                if pid in _H or pid in _J or _S.get(pid, {}).get("state", "idle") != "idle":
                    state = state_json(pid)      # applies timeouts and pushes the end of work
                    if pid in _J:
                        sig = _signature(state)
                        if sent.get(pid) != sig:
                            sent[pid] = sig
                            publish(pid, "activity", {"step": None, "state": state})
                    else:
                        sent.pop(pid, None)
        except Exception:
            pass


def register(app, appmod):
    global _app
    _app = appmod
    migrate(appmod.DB_PATH)
    app.include_router(router)
    app.add_middleware(Middleware)
    threading.Thread(target=_ticker, daemon=True, name="clad-activity-ticker").start()
