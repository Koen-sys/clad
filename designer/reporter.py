"""Tells Clad what each open project session is doing and what it used, so the viewer shows it as for a session on the
server itself: live step, subagents, tokens per version, usage robot.

The transcripts are read with Clad's own server/resident.py and server/tokens.py (copied into the image as
`cladreader`), so the result is the same by construction. Only those short texts and numbers leave the container, to
the Clad server: no prompts, commands or file contents.
"""
import json
import os
import time

try:
    from cladreader import resident, tokens        # the image
except ImportError:
    from server import resident, tokens            # the repository (tests)

EVERY = 2.0             # s between looks
HEARTBEAT = 15.0        # s after which an unchanged report is sent again (Clad forgets after 60)
MAX_USAGE = 2000
MAX_AGENTS = 20


def _action(a):
    return {"text": a["text"][:200], "ts": a["ts"]} if a else None


def compact(entries):
    """At most MAX_USAGE entries: the oldest are added up into one, so no token is lost."""
    if len(entries) <= MAX_USAGE:
        return entries
    old, new = entries[:-MAX_USAGE + 1], entries[-MAX_USAGE + 1:]
    return [[old[-1][0], *map(sum, zip(*(e[1:] for e in old)))]] + new


class Reporter:
    def __init__(self, post, sessions_file, transcripts, usage_file):
        """post(path, body) -> the answer; raises when the server refuses or cannot be reached."""
        self.post, self.usage_file = post, usage_file
        os.environ["CLAD_PROJECT_SESSIONS_FILE"] = sessions_file
        os.environ["CLAD_CLAUDE_TRANSCRIPTS"] = transcripts
        self.since = {}             # slug -> time of the project's previous version, as the server last said
        self.sent = {}              # slug -> (report as text, when, report)

    def limits(self):
        try:
            with open(self.usage_file, "rb") as f:
                d = json.loads(f.read(65536))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def report(self, slug, pid):
        """The report of one open session, or None while it has no transcript."""
        loc = tokens.project_session(pid, slug)
        if not loc or not resident.available(pid, slug):
            return None
        s = resident.snapshot(pid, slug)
        usage = tokens.usage_since(loc, self.since.get(slug, 0))
        out = {"turn_open": s["turn_open"], "turn_ended_at": s["turn_ended_at"], "action": _action(s["action"]),
               "agents": [{"id": str(a["id"])[:100], "description": a["description"][:100], "started_at": a["started_at"],
                           "action": _action(a["action"])} for a in s["agents"][:MAX_AGENTS]],
               "usage": compact(usage or [])}
        limits = self.limits()
        if limits:
            out["limits"] = limits
        return out

    def send(self, slug, report, now):
        text = json.dumps(report, sort_keys=True)
        old = self.sent.get(slug)
        if old and old[0] == text and now - old[1] < HEARTBEAT:
            return
        answer = self.post(f"/api/projects/{slug}/designer-status", report)
        self.sent[slug] = (text, now, report)
        since = answer.get("since", 0)
        if since != self.since.get(slug, 0):
            self.since[slug] = since
            self.sent[slug] = ("", now, report)         # the window moved: send again at the next look

    def tick(self, open_sessions, now=None):
        """open_sessions: {slug: project id} of the sessions that run now. -> the last error or None."""
        now = time.monotonic() if now is None else now
        error = None
        for slug, pid in open_sessions.items():
            try:
                report = self.report(slug, pid)
                if report:
                    self.send(slug, report, now)
            except Exception as e:                      # one project must not stop the others
                error = f"{slug}: {type(e).__name__}: {e}"[:200]
        for slug in [s for s in self.sent if s not in open_sessions]:
            last = self.sent.pop(slug)[2]
            self.since.pop(slug, None)
            try:                                        # closed: say so at once instead of going stale
                self.post(f"/api/projects/{slug}/designer-status", {**last, "turn_open": False, "action": None, "agents": []})
            except Exception as e:
                error = f"{slug}: {type(e).__name__}: {e}"[:200]
        return error
