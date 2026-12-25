"""What the resident Claude Code session is doing right now (contract 24), read from its transcript (JSONL).

Main file `<root>/<sid>.jsonl`, subagents `<root>/<sid>/subagents/agent-<id>.jsonl` (the files of server/tokens.py),
tailed by offset (complete lines only), polled at most once per second. Kept: whether a turn is open and when the last
one ended, which subagents run, and a short text for the newest tool call of each. Commands and file contents are never
kept; agent prompts only serve to tell which project an agent works on and never leave the server.
Not configured or unreadable: available() is False and server/activity.py behaves as without this module.
"""
import json
import os
import re
import threading
import time

from . import tokens

STALE = float(os.environ.get("CLAD_RESIDENT_STALE", "900"))       # nothing written for this long = not busy
POLL = 1.0
MAIN_TAIL = 2 * 1024 * 1024                                       # the main file is huge: start this far before its end
AGENT_TAIL = 256 * 1024
VERBS = {"Read": "Reading", "Edit": "Editing", "Write": "Writing"}
INTERRUPTED = "[Request interrupted by user"
NOT_A_TURN = ("isMeta", "queueTranscriptOnly", "isCompactSummary")  # user lines the session only records
LOCAL = ("<command-", "<local-command-", "<bash-")               # slash commands and `!` commands

_lock = threading.RLock()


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


def _fresh(path=None):
    return {"tail": _Tail(path, MAIN_TAIL) if path else None, "turn_open": False, "turn_ended_at": None, "action": None,
            "agents": {}, "polled": 0.0, "ok": False}


_R = _fresh()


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
        return _clip(f"{VERBS[name]} {os.path.basename(f)}", 120)
    return None


def _blocks(d):
    m = d.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    return c


def _agent(key, ts, inp):
    return {"id": key, "agent_id": None, "tool_use_id": key, "running": True, "started_at": ts, "tail": None, "action": None,
            "description": _clip(inp.get("description") or "Agent", 80), "prompt": str(inp.get("prompt") or "")}


def _by_agent_id(aid):
    return next((a for a in _R["agents"].values() if a["agent_id"] == aid), None)


def _turn_end(ts):
    _R.update(turn_open=False, turn_ended_at=ts, action=None)


def _stop_all():
    for a in _R["agents"].values():
        a["running"] = False


def _line(d):
    """One line of the main transcript."""
    if d.get("isSidechain"):
        return
    kind, ts = d.get("type"), tokens._ts(d.get("timestamp") or "") or time.time()
    if kind == "assistant":
        _R["turn_open"] = True
        for b in _blocks(d) or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            if b.get("name") == "Agent" and b.get("id"):
                _R["agents"][b["id"]] = _agent(b["id"], ts, inp)
            elif b.get("name") == "SendMessage":
                a = _by_agent_id(inp.get("to"))
                if a and not a["running"]:
                    a.update(running=True, started_at=ts, action=None)
            elif b.get("name") == "TaskStop":
                a = _by_agent_id(inp.get("task_id"))
                if a:
                    a["running"] = False
            text = _action(b)
            if text:
                _R["action"] = {"text": text, "ts": ts}
    elif kind == "user":
        c = _blocks(d)
        texts = [c] if isinstance(c, str) else [b.get("text") for b in c or [] if isinstance(b, dict) and b.get("type") == "text"]
        if any(isinstance(t, str) and t.startswith(INTERRUPTED) for t in texts):
            _turn_end(ts)
        elif isinstance(c, str):
            if any(d.get(k) for k in NOT_A_TURN) or c.lstrip().startswith(LOCAL):
                return                                              # if Claude does answer, its own lines open the turn
            if c.startswith("You were restarted"):
                _R.update(agents={}, action=None)
            _R["turn_open"] = True
        else:
            for b in c or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    _result(b.get("tool_use_id"), d.get("toolUseResult"))
    elif kind == "system" and d.get("subtype") == "turn_duration":
        _turn_end(ts)
        if not d.get("pendingBackgroundAgentCount"):
            _stop_all()
    elif kind == "queue-operation" and d.get("operation") == "enqueue":
        c = d.get("content")
        if isinstance(c, str) and c.startswith("<task-notification>"):
            head = c.split("<result>", 1)[0]                       # the report itself may quote these tags
            tid = re.search(r"<task-id>([^<]+)</task-id>", head)
            if tid and re.search(r"<status>(completed|failed|killed|stopped)</status>", head):
                a = _by_agent_id(tid.group(1))
                if a:
                    a["running"] = False


def _result(tool_use_id, res):
    """Result of an Agent call: a background agent keeps running, anything else ended it."""
    a = _R["agents"].get(tool_use_id)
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


def _poll():
    global _R
    now = time.monotonic()
    loc = tokens.transcript_location()
    if not loc:
        _R = _fresh()
        return
    base, sid = loc
    path = base / f"{sid}.jsonl"
    if _R["tail"] is None or _R["tail"].path != path:                # first use or another session
        _R = _fresh(path)
    elif now - _R["polled"] < POLL:
        return
    _R["polled"] = now
    try:
        if _R["tail"].replaced(os.stat(path)):                        # truncated or replaced: start over
            _R = _fresh(path)
            _R["polled"] = now
        lines = _R["tail"].lines()
    except OSError:
        _R["ok"] = False
        return
    for line in lines:
        d = _parse(line)
        if d:
            try:
                _line(d)
            except Exception:
                pass
    _R["ok"] = True
    for a in list(_R["agents"].values()):
        if a["running"]:
            _scan_agent(base / sid / "subagents", a)


def _safe_poll():
    try:
        _poll()
    except Exception:
        _R["ok"] = False


def available():
    with _lock:
        _safe_poll()
        return _R["ok"]


def snapshot():
    """{turn_open, turn_ended_at, action: {text, ts}|None, agents: [{id, description, prompt, started_at, action}]}"""
    with _lock:
        _safe_poll()
        running = [a for a in _R["agents"].values() if a["running"]] if _R["ok"] else []
        written = max([_R["tail"].mtime if _R["tail"] else 0] + [a["tail"].mtime for a in running if a["tail"]])
        stale = not _R["ok"] or time.time() - written > STALE
        return {"turn_open": _R["turn_open"] and not stale, "turn_ended_at": _R["turn_ended_at"],
                "action": None if stale or not _R["turn_open"] else _R["action"],
                "agents": [] if stale else [{k: a[k] for k in ("id", "description", "prompt", "started_at", "action")} for a in running]}
