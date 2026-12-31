#!/usr/bin/env python3
"""Dispatcher of the designer container: one Claude Code session per Clad project, started on the first prompt.
Costs no tokens while idle.

Long-polls /api/wait as a watcher (what `clad wait --watcher` does, but read as JSON), groups the events per project and
hands each group to that project's own tmux session `clad-<slug>` (running project-run.sh). One worker thread per
project, so a busy or blocked project does not delay another. Sessions idle for a while are closed and resumed on the
next prompt. It also tells Clad whether prompts will be answered (POST /api/presence): not before Claude is logged in.
Sessions live on their own tmux socket (`tmux -L clad`).
"""
import fcntl
import http.client as http_client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from reporter import EVERY as REPORT_STATUS_EVERY, Reporter
from transcript import Transcript

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")


def env(name, default):
    return os.environ.get(name) or default


def num(name, default):
    return float(env(name, default))


CLAD_URL = env("DISPATCH_CLAD_URL", env("CLAD_URL", "http://clad:8801")).rstrip("/")
TMUX_SOCKET = env("DISPATCH_TMUX_SOCKET", "clad")
SESSIONS_FILE = env("DISPATCH_SESSIONS_FILE", f"{HOME}/state/sessions.json")
STATE_DIR = env("DISPATCH_STATE_DIR", f"{HOME}/state")
WORK = env("DISPATCH_WORK", f"{HOME}/work")            # the sessions' working directory
RUN_SH = env("DISPATCH_RUN_SH", f"{HERE}/project-run.sh")
AGENT_FILE = env("DISPATCH_AGENT_FILE", f"{HERE}/PROJECT-AGENT.md")
CLAUDE = env("DISPATCH_CLAUDE", "claude")
TRANSCRIPTS = env("DISPATCH_TRANSCRIPTS", f"{HOME}/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", WORK))
IDLE = num("DISPATCH_IDLE", 1800)               # s without anything happening before a session is closed
EVICT_IDLE = num("DISPATCH_EVICT_IDLE", 60)     # s of quiet needed before a session may make room for another
MAX_OPEN = int(num("DISPATCH_MAX_OPEN", 3))
IDLE_CHECK = num("DISPATCH_IDLE_CHECK", 30)
CHECK_EVERY = num("DISPATCH_CHECK", 5)          # s between readiness checks
REPORT_EVERY = num("DISPATCH_REPORT", 15)       # s between reports while nothing changes (Clad forgets after 45)
DIALOG_GRACE = num("DISPATCH_DIALOG_GRACE", 30)
DIALOG_POLL = num("DISPATCH_DIALOG_POLL", 2)        # s between screen checks while a dialog blocks a delivery
DIALOG_WHY = "a dialog is on screen"
START_TIMEOUT = num("DISPATCH_START_TIMEOUT", 120)
RETRY_MIN = num("DISPATCH_RETRY_MIN", 5)
RETRY_MAX = num("DISPATCH_RETRY_MAX", 300)
WAIT = min(600, int(num("DISPATCH_WAIT", 600)))   # long-poll length; Clad allows at most 600
PAUSE = num("DISPATCH_PAUSE", 5)                # s between polls while events are still unread
BUSY_STALE = num("DISPATCH_BUSY_STALE", 7200)   # an open turn without any write for this long is a dead one
EXIT_WAIT = num("DISPATCH_EXIT_WAIT", 15)       # s for /exit before the tmux session is killed
AUTH_EVERY = num("DISPATCH_AUTH_CHECK", 60)  # s a "logged in" answer is kept
ISOLATED = env("DISPATCH_ISOLATED", "/tmp/isolation-ok")     # written by entrypoint.py's check
USAGE_FILE = f"{HOME}/state/usage.json"                      # written by statusline.py
PRINT_TTL = num("DISPATCH_PRINT_TTL", 300)      # Clad waits this long for a print review
REDELIVER_MIN = num("DISPATCH_REDELIVER_MIN", 300)   # still unread and the session idle this long: wake again,
REDELIVER_MAX = num("DISPATCH_REDELIVER_MAX", 1800)  # doubling up to this

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
DIALOG = re.compile(r"Do you want|Trust this folder|enter to confirm|Esc to cancel|❯ \d\.|\(y/n\)", re.I)
TRUST = re.compile(r"Trust this folder\?", re.I)
CONFIRM = re.compile(r"enter to confirm", re.I)
WORKING = re.compile(r"esc to interrupt", re.I)
MARK = "@clad_dispatcher"                       # tmux session option "<project id>:<session id>": the session is ours


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ tmux
def tmux(*args):
    return subprocess.run(["tmux", "-u", "-L", TMUX_SOCKET, *args], capture_output=True, text=True, errors="replace", timeout=30)


def our_sessions():
    """{slug: (project id, session id, pane pid, attached clients, created)} of the sessions this dispatcher made."""
    r = tmux("list-panes", "-a", "-F", "#{session_name}|#{%s}|#{pane_pid}|#{session_attached}|#{session_created}" % MARK)
    out = {}
    for line in r.stdout.splitlines() if r.returncode == 0 else []:
        name, mark, pid, attached, created = line.rsplit("|", 4)
        project, _, sid = mark.partition(":")
        slug = name[5:]
        if name.startswith("clad-") and SLUG.fullmatch(slug) and project.isdigit() and UUID.fullmatch(sid):
            out[slug] = (int(project), sid, int(pid), int(attached), float(created))
    return out


def session_exists(slug):
    return tmux("has-session", "-t", f"=clad-{slug}").returncode == 0


def capture(slug):
    r = tmux("capture-pane", "-p", "-t", f"=clad-{slug}:")
    return r.stdout if r.returncode == 0 else None


def screen_tail(screen):
    return "\n".join([l for l in screen.splitlines() if l.strip()][-15:])


def type_line(slug, text):
    if tmux("send-keys", "-t", f"=clad-{slug}:", "-l", "--", text).returncode != 0:
        return False
    time.sleep(0.3)
    return tmux("send-keys", "-t", f"=clad-{slug}:", "Enter").returncode == 0


# ------------------------------------------------------------------ is claude there
def read_procs(root="/proc"):
    """{pid: (parent pid, state, command name, argv0)} of all processes."""
    procs = {}
    for name in os.listdir(root):
        if not name.isdigit():
            continue
        try:
            with open(f"{root}/{name}/stat", errors="replace") as f:
                stat = f.read()
            with open(f"{root}/{name}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0")[0].decode("utf-8", "replace")
            comm = stat[stat.index("(") + 1:stat.rindex(")")]
            state, ppid = stat[stat.rindex(")") + 2:].split()[:2]
            procs[int(name)] = (int(ppid), state, comm, argv0)
        except (OSError, ValueError):
            continue
    return procs


def claude_alive(pane_pid, procs):
    """A running `claude` at or below the pane's process."""
    children = {}
    for pid, p in procs.items():
        children.setdefault(p[0], []).append(pid)
    todo, done = [pane_pid], set()
    while todo:
        pid = todo.pop()
        if pid in done or pid not in procs:
            continue
        done.add(pid)
        _, state, comm, argv0 = procs[pid]
        if state not in "ZXT" and ("claude" in (comm, os.path.basename(argv0))):
            return True
        todo += children.get(pid, [])
    return False


def readiness(screen, pane_pid, procs, now, dialog_since):
    """Pure. -> (ready, why not, since when a dialog has been on screen without a break, or None)."""
    if screen is None or pane_pid is None:
        return False, "no tmux session", None
    tail = screen_tail(screen)
    since = (now if dialog_since is None else dialog_since) if DIALOG.search(tail) else None
    if not claude_alive(pane_pid, procs):
        return False, "claude is not running", since
    if TRUST.search(tail) and CONFIRM.search(tail):
        return False, "waiting at the trust prompt", since
    if since is not None and now - since >= DIALOG_GRACE:
        return False, "waiting at a dialog", since
    return True, "", since


# ------------------------------------------------------------------ Clad over HTTP
# One opener for all calls, never through the egress proxy: Clad is on the same network.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(path, body=None, timeout=10):
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer " + os.environ.get("CLAD_TOKEN", "").strip()}
    req = urllib.request.Request(CLAD_URL + path, None if body is None else json.dumps(body).encode(), headers)
    with OPENER.open(req, timeout=timeout) as f:
        return json.loads(f.read() or b"null")


# ------------------------------------------------------------------ is Claude logged in
_auth = [False, -1e9]           # answer, when asked


def logged_in():
    """`claude auth status` exits 0 once /login was done or ANTHROPIC_API_KEY is set. A "no" is asked again sooner."""
    now = time.monotonic()
    if now - _auth[1] >= (AUTH_EVERY if _auth[0] else min(10, AUTH_EVERY)):
        try:
            ok = subprocess.run([CLAUDE, "auth", "status"], capture_output=True, timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if ok != _auth[0] or _auth[1] < 0:
            log("claude: logged in" if ok else "claude: not logged in (see README, Claude in Docker)")
        _auth[:] = ok, now
    return _auth[0]


def projects():
    """{slug: {id, name, host}} or None when Clad cannot be asked."""
    try:
        return {p["slug"]: {"id": int(p["id"]), "name": str(p.get("name") or p["slug"]), "host": p.get("host", True)}
                for p in http("/api/projects?light=true")}
    except Exception as e:
        log("cannot list projects:", str(e)[:200])
        return None


def fetch_unread(slug):
    """The unread events of a project, [] when it is gone, None when unknown."""
    try:
        return http(f"/api/wait?timeout=0&watcher=true&project={urllib.parse.quote(slug)}")["events"]
    except urllib.error.HTTPError as e:
        return [] if e.code == 404 else None
    except Exception:
        return None


# ------------------------------------------------------------------ the session file (read by the Clad server)
class Sessions:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.data = {}
        try:
            with open(path) as f:
                d = json.load(f)
            for slug, e in d["projects"].items():
                if SLUG.fullmatch(slug) and UUID.fullmatch(e["session_id"]):
                    self.data[slug] = e
        except FileNotFoundError:
            pass
        except Exception as e:
            log("session file unreadable, starting empty:", str(e)[:200])
            os.replace(path, path + ".broken")

    def get(self, slug):
        with self.lock:
            e = self.data.get(slug)
            return dict(e) if e else None

    def put(self, slug, entry):
        with self.lock:
            if entry is None:
                if self.data.pop(slug, None) is None:
                    return
            else:
                self.data[slug] = entry
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"version": 1, "projects": self.data}, f, indent=1)
            os.replace(tmp, self.path)


def entry_for(slug, project_id, sid, last):
    return {"project_id": project_id, "session_id": sid, "tmux": f"clad-{slug}", "last_event_at": last}


def key(e):
    """Message ids get reused after a project is deleted (SQLite rowids), so the id alone isn't unique over time."""
    return f"{e['type']}#{e['id']}|{hash(str(e.get('text')))}"


def group(events):
    """{slug: {key: event}}. The project is the event's own field, never anything read out of its text."""
    groups = {}
    for e in events:
        slug = str(e.get("project"))
        if SLUG.fullmatch(slug):
            groups.setdefault(slug, {})[key(e)] = e
        else:
            log("ignored an event with an unacceptable project slug:", repr(slug[:80]))
    return groups


class Dispatcher:
    def __init__(self):
        self.sessions = Sessions(SESSIONS_FILE)
        self.lock = threading.Lock()           # pending, reported, workers, fails, locks
        self.open_lock = threading.Lock()      # counting and opening sessions
        self.pending = {}                      # slug -> {key: event}
        self.reported = {}                     # slug -> set of delivered keys
        self.prints = {}                       # slug -> {key: (event, until)}: Clad hands a print event out only once
        self.workers = {}                      # slug -> thread
        self.fails = {}                        # slug -> deliveries failed in a row
        self.dialog_logged = set()             # slugs whose blocking dialog was logged
        self.locks = {}                        # slug -> lock held while typing into, starting or closing it
        self.transcripts = {}                  # session id -> Transcript (open sessions only)
        self.told = {}                         # slug -> (time of the last wake, how often it was repeated)
        self.changing = set()                  # slugs being started or closed: no claude for a moment is normal
        self.healthy = False
        self.stop = threading.Event()

    def slug_lock(self, slug):
        with self.lock:
            return self.locks.setdefault(slug, threading.Lock())

    # -------------------------------------------------------------- what waits for delivery (hold self.lock)
    def keep_prints(self, slug, events):
        for e in events:
            if e["type"] == "print":
                self.prints.setdefault(slug, {})[key(e)] = (e, time.monotonic() + PRINT_TTL)

    def waiting(self, slug):
        """{key: event} of a project that were not delivered yet."""
        now = time.monotonic()
        kept = {k: v for k, v in self.prints.get(slug, {}).items() if v[1] > now}
        if kept:
            self.prints[slug] = kept
        else:
            self.prints.pop(slug, None)
        every = {**self.pending.get(slug, {}), **{k: v[0] for k, v in kept.items()}}
        done = self.reported.get(slug, set())
        return {k: v for k, v in every.items() if k not in done}

    def ensure_worker(self, slug):
        if slug not in self.workers and self.waiting(slug):
            t = threading.Thread(target=self.work, args=(slug,), daemon=True, name=f"clad-{slug}")
            self.workers[slug] = t
            t.start()

    def unread(self, slug):
        """Number of unread events (0: none or the project is gone, None: unknown). Asking takes print events off
        Clad's list, so they are kept for delivery here."""
        events = fetch_unread(slug)
        if events is None:
            return None
        with self.lock:
            self.keep_prints(slug, events)
            self.ensure_worker(slug)
            return len(events) + len(self.prints.get(slug, {}))

    # -------------------------------------------------------------- polling
    def long_poll(self):
        """GET /api/wait as `clad wait --watcher` does it: a restarting server is waited out. -> (events, seconds taken)"""
        start = time.monotonic()
        while True:
            try:
                events = http(f"/api/wait?watcher=true&timeout={WAIT}", timeout=WAIT + 30)["events"]
                return events, time.monotonic() - start
            except urllib.error.HTTPError:
                raise
            except (OSError, http_client.HTTPException):
                if time.monotonic() - start >= WAIT:
                    raise
                time.sleep(3)

    def poll(self):
        """One long-poll. Returns the seconds to pause before the next one."""
        try:
            events, took = self.long_poll()
        except Exception as e:
            self.healthy = False
            log("waiting for events failed:", f"{type(e).__name__}: {e}"[:200])
            return min(30, RETRY_MAX)
        self.healthy = True
        if not events:
            if took < WAIT - 1:                # a server that is shutting down answers at once: nothing was learned
                return min(PAUSE, 3)
            with self.lock:                    # timeout, nothing is unread
                self.pending.clear()
                self.reported.clear()
                self.told.clear()
            return 0.2
        self.dispatch(group(events))
        return PAUSE

    def dispatch(self, groups):
        running = our_sessions()
        with self.lock:
            self.pending = groups
            for slug, ev in groups.items():
                self.keep_prints(slug, ev.values())
            for slug in list(self.reported):
                if slug in groups:
                    self.reported[slug] &= set(groups[slug])
                if slug not in groups or not self.reported[slug]:       # read: the pauses start over
                    del self.reported[slug]
                    self.told.pop(slug, None)
                elif slug not in running:                                # its session is gone: tell again
                    del self.reported[slug]
            for slug in list(self.fails):
                if slug not in groups and slug not in self.prints:
                    del self.fails[slug]
        for slug in groups:
            if slug in running:
                self.redeliver(slug, running[slug])
        with self.lock:
            for slug in set(groups) | set(self.prints):
                self.ensure_worker(slug)

    def redeliver(self, slug, running):
        """A wake can be used up without the events being read (usage limit, API error). Tell again once the session
        has done nothing for a while: REDELIVER_MIN after the first time, then doubling up to REDELIVER_MAX."""
        with self.lock:
            if not self.reported.get(slug) or slug not in self.told:
                return
            at, again = self.told[slug]
        pause = min(REDELIVER_MAX, REDELIVER_MIN * 2 ** min(again, 16))
        if time.time() - at < pause:
            return
        lock = self.slug_lock(slug)
        if not lock.acquire(blocking=False):
            return
        try:
            t = self.transcript(running[1])
            if os.path.exists(t.path) and (t.busy(BUSY_STALE) or time.time() - t.turn_at < pause):
                return
            screen = capture(slug)
            if screen is None or DIALOG.search(screen_tail(screen)) or WORKING.search(screen_tail(screen)):
                return
        finally:
            lock.release()
        with self.lock:
            if self.reported.pop(slug, None):
                self.told[slug] = (at, again + 1)
                log(f"{slug}: events still unread {time.time() - at:.0f}s after the wake, telling again")

    def transcript(self, sid):
        return self.transcripts.setdefault(sid, Transcript(TRANSCRIPTS, sid))

    # -------------------------------------------------------------- one worker per project with something to deliver
    def work(self, slug):
        try:
            while not self.stop.is_set():
                with self.lock:
                    new = self.waiting(slug)
                    if not new:
                        del self.workers[slug]
                        return
                try:
                    with self.slug_lock(slug):
                        why = self.deliver(slug, list(new.values()))
                except Exception as e:
                    why = f"{type(e).__name__}: {e}"
                with self.lock:
                    if why is None:
                        self.reported.setdefault(slug, set()).update(new)
                        self.told[slug] = (time.time(), self.told.get(slug, (0, 0))[1])
                        for k in new:
                            self.prints.get(slug, {}).pop(k, None)
                        self.fails.pop(slug, None)
                        self.dialog_logged.discard(slug)
                        continue
                    dialog = why == DIALOG_WHY
                    n = self.fails[slug] = self.fails.get(slug, 0) + (0 if dialog else 1)
                if dialog:          # the user answers it on the screen: deliver as soon as it is gone, no growing wait
                    pause = DIALOG_POLL
                    if slug not in self.dialog_logged:
                        self.dialog_logged.add(slug)
                        log(f"{slug}: not delivered ({why}), delivering as soon as it is answered")
                else:
                    self.dialog_logged.discard(slug)
                    pause = min(RETRY_MAX, RETRY_MIN * 2 ** min(max(n, 1) - 1, 16))
                    log(f"{slug}: not delivered ({why[:200]}), try {n}, again in {pause:g}s")
                self.stop.wait(pause)
                if self.unread(slug) == 0:     # read by someone else, or the project is gone
                    with self.lock:
                        self.pending.pop(slug, None)
                        self.reported.pop(slug, None)
                        self.told.pop(slug, None)
                        self.fails.pop(slug, None)
        finally:
            with self.lock:
                if self.workers.get(slug) is threading.current_thread():
                    del self.workers[slug]

    def deliver(self, slug, events):
        """None when delivered (or nothing to deliver to), else why not. The caller holds the project's lock."""
        if not os.path.exists(ISOLATED):
            return "the isolation check has not passed"
        if not logged_in():
            return "Claude is not logged in"
        known = projects()
        if known is None:
            return "Clad cannot be asked"
        p = known.get(slug)
        if not p or not p["host"]:
            with self.lock:
                self.prints.pop(slug, None)
            log(f"{slug}: no such host project, events dropped")
            return None
        entry = self.sessions.get(slug)
        if entry and entry.get("project_id") != p["id"]:
            entry = None                       # project deleted and the slug used again
        running = our_sessions().get(slug)
        if running and running[0] != p["id"]:
            log(f"{slug}: closing the session of a deleted project with the same slug")
            self.kill(slug)
            running = None
        if not running:
            if session_exists(slug):
                return f"a tmux session clad-{slug} exists that the dispatcher did not make"
            self.changing.add(slug)
            try:
                return self.start(slug, p, entry)
            finally:
                self.changing.discard(slug)
        _, sid, pane_pid, _, _ = running
        screen = capture(slug)
        if screen is None:
            return "the session just ended"
        if DIALOG.search(screen_tail(screen)):
            return DIALOG_WHY
        if not claude_alive(pane_pid, read_procs()):
            return "claude is not running"
        text = (f"[wake] Clad: {len(events)} new event(s) in {slug}. "
                f"Run `clad inbox {slug}` and handle them as {AGENT_FILE} says (read it if you have not).")
        self.sessions.put(slug, entry_for(slug, p["id"], sid, time.time()))     # before typing: the server must know
        if not type_line(slug, text):
            return "tmux did not take the keys"
        log(f"{slug}: woke ({len(events)} event(s))")
        return None

    def start(self, slug, p, entry):
        sid = entry["session_id"] if entry else str(uuid.uuid4())
        path = os.path.join(TRANSCRIPTS, f"{sid}.jsonl")
        with self.open_lock:
            if len(our_sessions()) >= MAX_OPEN and not self.make_room(slug):
                return f"{MAX_OPEN} sessions are open and none is idle"
            try:
                before = os.path.getsize(path)
            except OSError:
                before = 0
            self.unmark(slug)
            self.sessions.put(slug, entry_for(slug, p["id"], sid, time.time()))
            name = re.sub(r"[\x00-\x1f\x7f;]+", " ", p["name"]).strip()[:80] or slug     # ";" separates tmux commands
            passed = {"PATH": os.environ.get("PATH", ""), "DISPATCH_CLAUDE": CLAUDE, "DISPATCH_TRANSCRIPTS": TRANSCRIPTS,
                      "DISPATCH_AGENT_FILE": AGENT_FILE, "DISPATCH_STATE_DIR": STATE_DIR, "DISPATCH_WORK": WORK}
            passed.update({k: v for k, v in os.environ.items() if k.startswith("PROJECT_RESTART_")})
            args = ["new-session", "-d", "-s", f"clad-{slug}", "-x", "220", "-y", "50", "-c", WORK]
            for k, v in passed.items():
                args += ["-e", f"{k}={v}"]
            # several arguments: tmux runs them directly, no shell reads them
            args += [RUN_SH, slug, sid, name, ";", "set-option", "-t", f"=clad-{slug}:", MARK, f"{p['id']}:{sid}"]
            r = tmux(*args)
            if r.returncode != 0:
                return "tmux new-session failed: " + r.stderr.strip()
        log(f"{slug}: {'resuming' if before else 'starting'} session {sid}")
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end and not self.stop.is_set():
            if prompted(path, before):
                log(f"{slug}: session has its first prompt")
                return None
            if not session_exists(slug):
                return "the session ended at start"
            time.sleep(0.5)
        return f"claude took no prompt within {START_TIMEOUT:g}s"

    # -------------------------------------------------------------- closing
    def quiet_since(self, slug, running, min_idle):
        """Last activity of a session that may be closed now, else None. When in doubt: None."""
        _, sid, _, attached, created = running
        if attached:
            return None
        entry = self.sessions.get(slug) or {}
        t = self.transcript(sid)
        if t.busy(BUSY_STALE):
            return None
        last = max(t.last_write(), created, entry.get("last_event_at") or 0)
        if time.time() - last < min_idle:
            return None
        screen = capture(slug)
        if screen is None:
            return None
        tail = screen_tail(screen)
        if DIALOG.search(tail) or WORKING.search(tail):
            return None
        return last if self.unread(slug) == 0 else None

    def make_room(self, wanted):
        """Close the longest idle session. The caller holds open_lock."""
        idle = []
        for slug, running in our_sessions().items():
            if slug != wanted:
                lock = self.slug_lock(slug)
                if lock.acquire(blocking=False):
                    try:
                        last = self.quiet_since(slug, running, EVICT_IDLE)
                    finally:
                        lock.release()
                    if last is not None:
                        idle.append((last, slug))
        for _, slug in sorted(idle):
            lock = self.slug_lock(slug)
            if lock.acquire(blocking=False):
                try:
                    running = our_sessions().get(slug)
                    if running and self.quiet_since(slug, running, EVICT_IDLE) is not None:
                        self.close(slug, "making room")
                        return True
                finally:
                    lock.release()
        return False

    def unmark(self, slug):
        try:
            os.unlink(os.path.join(STATE_DIR, "close", slug))
        except FileNotFoundError:
            pass

    def kill(self, slug):
        self.mark_closing(slug)
        tmux("kill-session", "-t", f"=clad-{slug}")

    def mark_closing(self, slug):
        """Tells project-run.sh that the exit is wanted."""
        os.makedirs(os.path.join(STATE_DIR, "close"), exist_ok=True)
        open(os.path.join(STATE_DIR, "close", slug), "w").close()

    def close(self, slug, why):
        log(f"{slug}: closing the session ({why})")
        self.changing.add(slug)
        self.mark_closing(slug)
        running = our_sessions().get(slug)
        if running and claude_alive(running[2], read_procs()):
            type_line(slug, "/exit")
            end = time.monotonic() + EXIT_WAIT
            while time.monotonic() < end and session_exists(slug):
                time.sleep(0.3)
        if session_exists(slug):
            tmux("kill-session", "-t", f"=clad-{slug}")
        self.changing.discard(slug)

    def close_idle(self):
        open_now = our_sessions()
        for sid in set(self.transcripts) - {r[1] for r in open_now.values()}:
            self.transcripts.pop(sid, None)
        if not open_now:
            return
        known = projects()
        if known is None:
            return
        for slug, running in open_now.items():
            gone = slug not in known or known[slug]["id"] != running[0]
            lock = self.slug_lock(slug)
            if not lock.acquire(blocking=False):
                continue
            try:
                running = our_sessions().get(slug)
                if running and self.quiet_since(slug, running, EVICT_IDLE if gone else IDLE) is not None:
                    self.close(slug, "project deleted" if gone else "idle")
                    if gone and slug not in known:
                        self.sessions.put(slug, None)
            finally:
                lock.release()

    def idle_forever(self):
        while not self.stop.wait(IDLE_CHECK):
            try:
                self.close_idle()
            except Exception as e:
                log("idle check failed:", f"{type(e).__name__}: {e}"[:200])

    # -------------------------------------------------------------- readiness reports
    def report_forever(self):
        sent, since = {}, {}                   # project or None -> (ready, when), slug -> dialog since
        error = None
        while not self.stop.is_set():
            try:
                self.report(sent, since)
                if error:
                    log("readiness reports work again")
                    error = None
            except Exception as e:             # nothing may end this thread
                if type(e).__name__ != error:
                    error = type(e).__name__
                    log("readiness report failed:", str(e)[:200])
            self.stop.wait(CHECK_EVERY)

    def report(self, sent, since):
        ok = self.healthy and bool(shutil.which("tmux")) and logged_in()
        now, states = time.monotonic(), {None: (ok, "" if ok else "dispatcher cannot work")}
        open_now = our_sessions()
        procs = read_procs() if open_now else {}
        for slug, running in open_now.items():
            ready, why, since[slug] = readiness(capture(slug), running[2], procs, now, since.get(slug))
            states[slug] = (ok, "") if slug in self.changing else (ready and ok, why)
        with self.lock:
            stuck = [s for s, n in self.fails.items() if n >= 3]
        for slug in stuck:
            states[slug] = (False, "delivery keeps failing")
        for slug in [s for s in sent if s not in states]:
            since.pop(slug, None)
            if sent[slug][0]:
                del sent[slug]                  # runs out by itself; no session is "ready"
            else:
                states[slug] = (ok, "")
        for slug, (ready, why) in states.items():
            old = sent.get(slug)
            if old and old[0] == ready and now - old[1] < REPORT_EVERY - 0.5:
                continue
            body = {"ready": ready}
            if slug:
                body["project"] = slug
            http("/api/presence", body)
            if not old or old[0] != ready:
                log(f"{slug or 'dispatcher'}: {'ready' if ready else 'not ready: ' + why}")
            sent[slug] = (ready, now)

    # -------------------------------------------------------------- live status and tokens for Clad
    def status_forever(self):
        reporter = Reporter(http, SESSIONS_FILE, TRANSCRIPTS, USAGE_FILE)
        error = None
        while not self.stop.wait(REPORT_STATUS_EVERY):
            try:
                last = reporter.tick({slug: r[0] for slug, r in our_sessions().items()})
            except Exception as e:             # nothing may end this thread
                last = f"{type(e).__name__}: {e}"[:200]
            if last != error:
                error = last
                log("status report failed: " + last if last else "status reports work again")

    # -------------------------------------------------------------- main
    def run(self):
        for _ in range(60):                    # Clad may still be starting: don't stay "not ready" until the first long poll ends
            try:
                http("/api/wait?timeout=0&watcher=true")
                self.healthy = True
                break
            except Exception:
                time.sleep(3)
        threading.Thread(target=self.report_forever, daemon=True, name="ready").start()
        threading.Thread(target=self.idle_forever, daemon=True, name="idle").start()
        threading.Thread(target=self.status_forever, daemon=True, name="status").start()
        while True:
            try:
                pause = self.poll()
            except Exception as e:
                self.healthy = False
                log("poll failed:", f"{type(e).__name__}: {e}"[:200])
                pause = 30
            time.sleep(pause)


def main():
    if not os.path.exists(ISOLATED):
        sys.exit("the isolation check has not passed (entrypoint.py): no session is started")
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(WORK, exist_ok=True)
    while not os.environ.get("CLAD_TOKEN", "").strip():          # not a crash loop: the container stays up for the login
        log("no designer token: set CLAD_DESIGNER_TOKEN to the content of /data/designer.token in the clad container")
        time.sleep(300)
    lock = open(os.path.join(STATE_DIR, "dispatcher.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another dispatcher is running")
    d = Dispatcher()

    def stop(*_):                              # sessions stay open; the exception ends a long-poll at once
        d.stop.set()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log(f"dispatcher: up to {MAX_OPEN} sessions on tmux -L {TMUX_SOCKET}, idle close after {IDLE:g}s")
    d.run()


def prompted(path, offset):
    """A user line was written to the transcript after `offset`: claude took the prompt."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            for line in f:
                if b'"user"' in line and line.endswith(b"\n"):
                    try:
                        if json.loads(line).get("type") == "user":
                            return True
                    except ValueError:
                        pass
    except OSError:
        pass
    return False


if __name__ == "__main__":
    main()
