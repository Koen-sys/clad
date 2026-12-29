"""Is a Claude Code session busy? Read from its transcript (JSONL), the same signals as Clad's server/resident.py:
turn open / ended, running subagents and, on top of that, background tasks. Used to decide about closing a session,
so every doubt (no file, unreadable) counts as busy. Only flags and ids are kept, never any content.
"""
import json
import os
import re
import time
from datetime import datetime

MAIN_TAIL = 4 * 1024 * 1024
INTERRUPTED = "[Request interrupted by user"
NOT_A_TURN = ("isMeta", "queueTranscriptOnly", "isCompactSummary")
LOCAL = ("<command-", "<local-command-", "<bash-")
FINISHED = re.compile(r"<status>(completed|failed|killed|stopped)</status>")


def _ts(d):
    try:
        return datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


class Transcript:
    def __init__(self, root, sid):
        self.path = os.path.join(root, f"{sid}.jsonl")
        self.sub = os.path.join(root, sid, "subagents")
        self._reset()

    def _reset(self):
        self.offset, self.ino, self.skip = None, None, False
        self.turn_open = False
        self.turn_at = 0.0    # time of the newest user or assistant line
        self.agents = {}      # tool_use id -> agent id or None (running ones only)
        self.tasks = set()    # ids of background shell tasks still running

    def _lines(self):
        st = os.stat(self.path)
        if self.offset is not None and (st.st_ino != self.ino or st.st_size < self.offset):
            self._reset()
        if self.offset is None:
            self.offset, self.ino = max(0, st.st_size - MAIN_TAIL), st.st_ino
            self.skip = self.offset > 0
        if st.st_size <= self.offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            left = st.st_size - self.offset
            rest = b""
            while left > 0:
                chunk = f.read(min(left, 256 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
                parts = (rest + chunk).split(b"\n")
                rest = parts.pop()
                for line in parts:
                    self.offset += len(line) + 1
                    if self.skip:
                        self.skip = False
                        continue
                    yield line

    def last_write(self):
        """Newest mtime of the transcript and its subagents' files, 0 when there is none."""
        newest = 0.0
        try:
            newest = os.stat(self.path).st_mtime
        except OSError:
            pass
        try:
            with os.scandir(self.sub) as it:
                for e in it:
                    newest = max(newest, e.stat().st_mtime)
        except OSError:
            pass
        return newest

    def busy(self, stale):
        """True while a turn, a subagent or a background task runs, or when that cannot be told."""
        try:
            for line in self._lines():
                try:
                    d = json.loads(line)
                    if isinstance(d, dict):
                        self._line(d)
                except Exception:
                    pass
        except OSError:
            return True
        if not (self.turn_open or self.agents or self.tasks):
            return False
        return time.time() - self.last_write() <= stale      # silent for that long: it died mid-turn

    def _line(self, d):
        if d.get("isSidechain"):
            return
        kind = d.get("type")
        m = d.get("message")
        c = m.get("content") if isinstance(m, dict) else None
        if kind in ("user", "assistant"):
            self.turn_at = max(self.turn_at, _ts(d))
        if kind == "assistant" and (d.get("isApiErrorMessage") or d.get("error") == "rate_limit"):
            # Usage limit or API error: Claude Code writes its own reply and often no turn_duration. With stop_reason
            # "tool_use" the reply was cut off but the tools still run, so that turn goes on.
            self.turn_open = not (isinstance(m, dict) and m.get("stop_reason") != "tool_use")
        elif kind == "assistant":
            self.turn_open = True
            for b in c if isinstance(c, list) else []:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                if b.get("name") == "Agent" and b.get("id"):
                    self.agents[b["id"]] = None
                elif b.get("name") == "SendMessage" and isinstance(inp.get("to"), str):
                    self.agents.setdefault("msg:" + inp["to"], inp["to"])
                elif b.get("name") == "TaskStop":
                    self._ended(inp.get("task_id"))
        elif kind == "user":
            texts = [c] if isinstance(c, str) else [b.get("text") for b in c or [] if isinstance(b, dict) and b.get("type") == "text"]
            if any(isinstance(t, str) and t.startswith(INTERRUPTED) for t in texts):
                self.turn_open = False
            elif isinstance(c, str):
                if any(d.get(k) for k in NOT_A_TURN) or c.lstrip().startswith(LOCAL):
                    return
                if c.startswith("You were restarted"):
                    self.agents, self.tasks = {}, set()
                self.turn_open = True
                self._notification(c)
            else:
                for b in c or []:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        self._result(b.get("tool_use_id"), d.get("toolUseResult"))
        elif kind == "system" and d.get("subtype") == "turn_duration":
            self.turn_open = False
            if not d.get("pendingBackgroundAgentCount"):
                self.agents = {}
        elif kind == "queue-operation" and d.get("operation") == "enqueue":
            self._notification(d.get("content"))

    def _result(self, tool_use_id, res):
        res = res if isinstance(res, dict) else {}
        if res.get("backgroundTaskId"):
            self.tasks.add(str(res["backgroundTaskId"]))
        if tool_use_id in self.agents:
            if res.get("agentId") and res.get("status") == "async_launched":
                self.agents[tool_use_id] = str(res["agentId"])
            else:
                del self.agents[tool_use_id]

    def _notification(self, c):
        if isinstance(c, str) and c.startswith("<task-notification>"):
            head = c.split("<result>", 1)[0]
            tid = re.search(r"<task-id>([^<]+)</task-id>", head)
            if tid and FINISHED.search(head):
                self._ended(tid.group(1))

    def _ended(self, tid):
        self.tasks.discard(tid)
        for k in [k for k, v in self.agents.items() if v == tid]:
            del self.agents[k]
