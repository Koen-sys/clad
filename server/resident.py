"""What the resident Claude Code session is doing right now (contract 24), read from its transcript (JSONL).

Main file `<root>/<sid>.jsonl`, subagents `<root>/<sid>/subagents/agent-<id>.jsonl` (the files of server/tokens.py),
tailed by offset (complete lines only), polled at most once per second. Kept: whether a turn is open and when the last
one ended, which subagents run, and a short text for the newest tool call of each. Commands and file contents are never
kept; agent prompts only serve to tell which project an agent works on and never leave the server.
Not configured or unreadable: available() is False and server/activity.py behaves as without this module.

With one session per project (CLAD_PROJECT_SESSIONS_FILE) a project's state is that of its own session alone; the
resident session is never read, and a project without a usable entry has no session. Otherwise every project reads the
resident's session. One state per session, read only when asked for.
"""
import json
import os
import re
import threading
import time
from collections import OrderedDict

from . import tokens

STALE = float(os.environ.get("CLAD_RESIDENT_STALE", "900"))       # nothing written for this long = not busy
POLL = 1.0
MAX_STATES = 16                                                   # sessions kept; the least recently asked for goes first
MAIN_TAIL = 2 * 1024 * 1024                                       # the main file is huge: start this far before its end
AGENT_TAIL = 256 * 1024
# the user reads these: what is done to the design, never a file name
VERBS = {"Read": "Looking at", "Edit": "Changing", "Write": "Changing"}
IMAGES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
INTERRUPTED = "[Request interrupted by user"
NOT_A_TURN = ("isMeta", "queueTranscriptOnly", "isCompactSummary")  # user lines the session only records
LOCAL = ("<command-", "<local-command-", "<bash-")               # slash commands and `!` commands

_lock = threading.RLock()
external = None          # pid -> snapshot() of a session that reports from elsewhere (contract 39), or None


def _reported(pid):
    return external(pid) if external and pid is not None else None


class _Tail:
    """New complete lines of a growing file."""

    def __init__(self, path, back):
        self.path, self.back = path, back
        self.offset, self.ino, self.mtime, self.skip = None, None, 0.0, False

    def replaced(self, st):
        return self.offset is not None and (st.st_ino != self.ino or st.st_size < self.offset)

    def lines(self):
        st = os.stat(self.path)
        if self.offset is None or self.replaced(st):
            self.offset, self.ino = max(0, st.st_size - self.back), st.st_ino
            self.skip = self.offset > 0                          # started in the middle of a line
        self.mtime = st.st_mtime
        if st.st_size <= self.offset:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read(st.st_size - self.offset)
        end = data.rfind(b"\n") + 1
        if not end:
            return []
        self.offset += end
        out = data[:end].split(b"\n")[:-1]
        if self.skip:
            out, self.skip = out[1:], False
        return out


def _fresh(path):
    return {"tail": _Tail(path, MAIN_TAIL), "turn_open": False, "turn_ended_at": None, "action": None,
            "agents": {}, "polled": 0.0, "ok": False}


_states = OrderedDict()                                           # main transcript path -> state


def _clip(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _action(block):
    """Short text for a tool_use block, or None. Never the command, prompt or file contents."""
    name, inp = block.get("name"), block.get("input")
    if name == "Agent" or not isinstance(inp, dict):
        return None
    d = inp.get("description")
    if isinstance(d, str) and d.strip():
        return _clip(d, 120)
    f = inp.get("file_path")
    if name in VERBS and isinstance(f, str) and os.path.basename(f):
        base = os.path.basename(f).lower()
        if base.endswith(IMAGES):
            return "Looking at a picture"
        if base.endswith(".py"):
            return f"{VERBS[name]} the design"
        return "Reading notes" if name == "Read" else "Writing notes"
    return None


def _blocks(d):
    m = d.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    return c


def _agent(key, ts, inp):
    return {"id": key, "agent_id": None, "tool_use_id": key, "running": True, "started_at": ts, "tail": None, "action": None,
            "description": _clip(inp.get("description") or "Agent", 80), "prompt": str(inp.get("prompt") or "")}


def _by_agent_id(S, aid):
    return next((a for a in S["agents"].values() if a["agent_id"] == aid), None)


def _turn_end(S, ts):
    S.update(turn_open=False, turn_ended_at=ts, action=None)


def _stop_all(S):
    for a in S["agents"].values():
        a["running"] = False


def _line(S, d):
    """One line of the main transcript."""
    if d.get("isSidechain"):
        return
    kind, ts = d.get("type"), tokens._ts(d.get("timestamp") or "") or time.time()
    if kind == "assistant":
        S["turn_open"] = True
        for b in _blocks(d) or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            if b.get("name") == "Agent" and b.get("id"):
                S["agents"][b["id"]] = _agent(b["id"], ts, inp)
            elif b.get("name") == "SendMessage":
                a = _by_agent_id(S, inp.get("to"))
                if a and not a["running"]:
                    a.update(running=True, started_at=ts, action=None)
            elif b.get("name") == "TaskStop":
                a = _by_agent_id(S, inp.get("task_id"))
                if a:
                    a["running"] = False
            text = _action(b)
            if text:
                S["action"] = {"text": text, "ts": ts}
    elif kind == "user":
        c = _blocks(d)
        texts = [c] if isinstance(c, str) else [b.get("text") for b in c or [] if isinstance(b, dict) and b.get("type") == "text"]
        if any(isinstance(t, str) and t.startswith(INTERRUPTED) for t in texts):
            _turn_end(S, ts)
        elif isinstance(c, str):
            if any(d.get(k) for k in NOT_A_TURN) or c.lstrip().startswith(LOCAL):
                return                                              # if Claude does answer, its own lines open the turn
            if c.startswith("You were restarted"):
                S.update(agents={}, action=None)
            S["turn_open"] = True
        else:
            for b in c or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    _result(S, b.get("tool_use_id"), d.get("toolUseResult"))
    elif kind == "system" and d.get("subtype") == "turn_duration":
        _turn_end(S, ts)
        if not d.get("pendingBackgroundAgentCount"):
            _stop_all(S)
    elif kind == "queue-operation" and d.get("operation") == "enqueue":
        c = d.get("content")
        if isinstance(c, str) and c.startswith("<task-notification>"):
            head = c.split("<result>", 1)[0]                       # the report itself may quote these tags
            tid = re.search(r"<task-id>([^<]+)</task-id>", head)
            if tid and re.search(r"<status>(completed|failed|killed|stopped)</status>", head):
                a = _by_agent_id(S, tid.group(1))
                if a:
                    a["running"] = False


def _result(S, tool_use_id, res):
    """Result of an Agent call: a background agent keeps running, anything else ended it."""
    a = S["agents"].get(tool_use_id)
    if not a or a["agent_id"]:
        return
    aid = res.get("agentId") if isinstance(res, dict) else None
    if aid:
        a["agent_id"] = a["id"] = str(aid)
    if not (aid and res.get("status") == "async_launched"):
        a["running"] = False


def _parse(line):
    try:
        d = json.loads(line)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _agent_file(sub, a):
    aid = a["agent_id"]
    if aid:
        return sub / f"agent-{aid}.jsonl" if re.fullmatch(r"[\w-]+", aid) else None
    for meta in sub.glob("agent-*.meta.json"):                      # a foreground agent: its id is only in the meta file
        try:
            if json.loads(meta.read_text()).get("toolUseId") == a["tool_use_id"]:
                return meta.with_name(meta.name[:-len(".meta.json")] + ".jsonl")
        except Exception:
            pass
    return None


def _scan_agent(sub, a):
    try:
        if a["tail"] is None:
            path = _agent_file(sub, a)
            if path is None or not path.is_file():
                return
            a["tail"] = _Tail(path, AGENT_TAIL)
        for line in a["tail"].lines():
            d = _parse(line)
            if not d or d.get("type") != "assistant":
                continue
            ts = tokens._ts(d.get("timestamp") or "") or time.time()
            for b in _blocks(d) or []:
                text = _action(b) if isinstance(b, dict) and b.get("type") == "tool_use" else None
                if text and ts >= a["started_at"]:
                    a["action"] = {"text": text, "ts": ts}
    except Exception:
        pass


def _poll(loc):
    """The state of one session, at most POLL seconds old."""
    base, sid = loc
    path = base / f"{sid}.jsonl"
    key, now = str(path), time.monotonic()
    S = _states.get(key)
    if S is None:
        S = _states[key] = _fresh(path)
        while len(_states) > MAX_STATES:
            _states.popitem(last=False)
    else:
        _states.move_to_end(key)
        # a project's new session has no transcript yet: look again at once, its first call must not meet an old "no"
        if now - S["polled"] < POLL and (S["ok"] or not tokens.per_project()):
            return S
    try:
        S["polled"] = now
        try:
            if S["tail"].replaced(os.stat(path)):                     # truncated or replaced: start over
                S = _states[key] = _fresh(path)
                S["polled"] = now
            lines = S["tail"].lines()
        except OSError:
            S["ok"] = False
            return S
        for line in lines:
            d = _parse(line)
            if d:
                try:
                    _line(S, d)
                except Exception:
                    pass
        S["ok"] = True
        for a in list(S["agents"].values()):
            if a["running"]:
                _scan_agent(base / sid / "subagents", a)
    except Exception:
        S["ok"] = False
    return S


def _location(pid, slug):
    return tokens.project_session(pid, slug) if tokens.per_project() else tokens.transcript_location()


def _view(loc):
    """(state or None, running agents, stale) of one session."""
    if not loc:
        return None, [], True
    S = _poll(loc)
    running = [a for a in S["agents"].values() if a["running"]] if S["ok"] else []
    written = max([S["tail"].mtime] + [a["tail"].mtime for a in running if a["tail"]])
    stale = not S["ok"] or time.time() - written > STALE
    return S, [] if stale else running, stale


def available(pid=None, slug=None):
    """Can the session that works on this project be read?"""
    if _reported(pid):
        return True
    with _lock:
        try:
            S = _view(_location(pid, slug))[0]
            return bool(S and S["ok"])
        except Exception:
            return False


def snapshot(pid=None, slug=None):
    """{turn_open, turn_ended_at, action: {text, ts}|None, agents: [{id, description, prompt, started_at, action}], own}
    of the session that works on the project. `own`: it is the project's alone, every agent in it belongs to it."""
    reported = _reported(pid)
    if reported:
        return reported
    with _lock:
        S, running, stale = _view(_location(pid, slug))
        turn = bool(S and S["turn_open"]) and not stale
        return {"turn_open": turn, "turn_ended_at": S["turn_ended_at"] if S else None,
                "action": S["action"] if turn else None,
                "agents": [{k: a[k] for k in ("id", "description", "prompt", "started_at", "action")} for a in running],
                "own": tokens.per_project()}
