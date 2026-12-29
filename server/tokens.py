"""Token accounting per version (contract 9).

* Only the Claude Code session on this server can be counted: its transcript (JSONL, `message.usage` +
  `timestamp` on assistant lines, main file plus
  `<session>/subagents/*.jsonl`) is summed over the window (work_started, build_finished]. work_started is the start of
  the current work state in server/activity.py, or the end of the previous build of that project, whichever is later.
  This is an approximation: when the resident works on several projects at once, its usage is counted by time, not by
  project. With one session per project (CLAD_PROJECT_SESSIONS_FILE, written by the dispatcher) only the project's own
  session and its subagents count, everything since the project's previous version; the resident session is for coding
  then and never counts (no entry: tokens = null). Only numbers and timestamps are read; message contents are never kept or logged.
  Disabled (tokens = null) when the transcript is missing or unreadable (Docker), for work done over MCP and for
  projects the session does not handle (not a host project).
* Transcripts are parsed incrementally (file offset per file); lines of the same message id keep the last usage.
"""
import json
import os
import re
import stat
import threading
import time
from datetime import datetime
from pathlib import Path

KEYS = ("in", "out", "cr", "cw")
COLS = ("tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write")
_lock = threading.RLock()
external_usage = None    # pid -> [(ts, in, out, cr, cw)] the designer container reported (contract 39), or None


def zero():
    return {k: 0 for k in KEYS}


def migrate(con):
    cols = [r[1] for r in con.execute("PRAGMA table_info(versions)")]
    for c in COLS:
        if c not in cols:
            con.execute(f"ALTER TABLE versions ADD COLUMN {c} INTEGER")


def row_tokens(v):
    """Tokens of a version row as {in,out,cache_read,cache_write,total} or None."""
    vals = [v[c] for c in COLS]
    if all(x is None for x in vals):
        return None
    return _json(*[x or 0 for x in vals])


def _json(i, o, cr, cw):
    return {"in": i, "out": o, "cache_read": cr, "cache_write": cw, "total": i + o + cr + cw}


def sum_tokens(rows):
    """Total over version rows (pruned ones included); None when no row has data."""
    got = [r for r in rows if any(r[c] is not None for c in COLS)]
    if not got:
        return None
    return _json(*[sum(r[c] or 0 for r in got) for c in COLS])


def _db_vals(t):
    return tuple(t[k] for k in KEYS) if t else (None,) * 4


# ------------------------------------------------------------------ resident transcript
_T = {"files": {}, "msgs": {}}      # path -> [offset, inode]; message id -> (ts, in, out, cr, cw)
_last_end = {}                      # project id -> end of its previous build (resident)


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def transcript_location():
    """(transcripts root, session id) of the resident Claude, or None when not configured."""
    root = os.environ.get("CLAD_CLAUDE_TRANSCRIPTS")
    if not root:
        return None
    sid = os.environ.get("CLAD_RESIDENT_SESSION")
    if not sid:
        f = os.environ.get("CLAD_RESIDENT_SESSION_FILE")
        if not f:
            return None
        try:
            sid = Path(f).read_text().strip()
        except (OSError, UnicodeDecodeError):
            return None
    if not sid or "/" in sid or ".." in sid:
        return None
    return Path(root), sid


# ------------------------------------------------------------------ one session per project
SESSIONS_MAX_BYTES = 1 << 20
_sessions = {"sig": None, "projects": {}}           # the parsed sessions file; read again only when the file changes


def _project_entries():
    f = os.environ.get("CLAD_PROJECT_SESSIONS_FILE")
    if not f:
        return {}
    try:
        st = os.stat(f)
        if not stat.S_ISREG(st.st_mode) or st.st_size > SESSIONS_MAX_BYTES:       # never block on a pipe
            return {}
        sig = (f, st.st_mtime_ns, st.st_ino, st.st_size)
        with _lock:
            if _sessions["sig"] != sig:
                with open(f, "rb") as fh:
                    data = json.loads(fh.read(SESSIONS_MAX_BYTES))
                ok = isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("projects"), dict)
                _sessions.update(sig=sig, projects=data["projects"] if ok else {})
            return _sessions["projects"]
    except (OSError, ValueError, RecursionError):
        return {}


def per_project():
    """One session per project is configured: the resident session never counts for a project then."""
    return bool(os.environ.get("CLAD_PROJECT_SESSIONS_FILE"))


def project_session(pid, slug):
    """(transcripts root, session id) of the project's own session, or None. An entry made for another project id is
    stale (the project was deleted and the slug used again)."""
    root = os.environ.get("CLAD_CLAUDE_TRANSCRIPTS")
    e = _project_entries().get(slug) if root and slug else None
    if not isinstance(e, dict) or type(e.get("project_id")) is not int or e["project_id"] != pid:
        return None
    sid = e.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][\w-]{0,99}", sid):
        return None
    return Path(root), sid


def transcript_files(loc=None):
    loc = loc or transcript_location()
    if not loc:
        return []
    base, sid = loc
    out = []
    main = base / f"{sid}.jsonl"
    if main.is_file():
        out.append(main)
    sub = base / sid
    if sub.is_dir():
        out += sorted(p for p in sub.rglob("*.jsonl") if p.is_file())
    return out


def _scan(path, sid):
    st = _T["files"].setdefault(str(path), [0, None])
    try:
        size = path.stat().st_size
        ino = path.stat().st_ino
    except OSError:
        return
    if st[1] != ino or size < st[0]:
        st[0], st[1] = 0, ino
    if size == st[0]:
        return
    with open(path, "rb") as f:
        f.seek(st[0])
        data = f.read()
    end = data.rfind(b"\n") + 1               # only complete lines; the rest is read next time
    for line in data[:end].splitlines():
        if b'"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") if isinstance(d, dict) else None
        u = m.get("usage") if isinstance(m, dict) else None
        if d.get("type") != "assistant" or not isinstance(u, dict):
            continue
        ts = _ts(d.get("timestamp") or "")
        if ts is None:
            continue
        key = (m.get("id") or d.get("uuid") or f"{path}:{st[0]}") + "|" + str(d.get("requestId") or "")
        _T["msgs"][(sid, key)] = (ts, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                           int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0))
    st[0] += end


def transcript_sum(t0, t1, loc=None):
    """Usage of one session's assistant messages with t0 < timestamp <= t1 (default: the resident's), or None when
    its transcript is not readable."""
    with _lock:
        loc = loc or transcript_location()
        files = transcript_files(loc) if loc else []
        if not files:
            return None
        try:
            for f in files:
                _scan(f, loc[1])
        except OSError:
            return None
        tot = zero()
        for (sid, _), (ts, i, o, cr, cw) in _T["msgs"].items():
            if sid == loc[1] and t0 < ts <= t1:
                tot["in"] += i
                tot["out"] += o
                tot["cr"] += cr
                tot["cw"] += cw
        return tot


def resident_delta(pid, work_started, now=None):
    now = now or time.time()
    with _lock:
        start = max(work_started or 0, _last_end.get(pid, 0))
        _last_end[pid] = now
    if not start:
        return None
    try:
        return transcript_sum(start, now)
    except Exception:
        return None


def session_delta(pid, loc, last_version, now=None):
    """Usage of the project's own session since its previous version (`last_version`: when that one was stored)."""
    now = now or time.time()
    with _lock:
        start = max(last_version or 0, _last_end.get(pid, 0))
        _last_end[pid] = now
    try:
        return transcript_sum(start, now, loc)
    except Exception:
        return None


# ------------------------------------------------------------------ the designer container (contract 39)
def usage_since(loc, since):
    """[[ts, in, out, cr, cw]] of one session's assistant messages after `since`, oldest first, or None when its
    transcript is not readable. Older ones are forgotten (the reporter runs for weeks)."""
    with _lock:
        files = transcript_files(loc)
        if not files:
            return None
        try:
            for f in files:
                _scan(f, loc[1])
        except OSError:
            return None
        for k in [k for k, v in _T["msgs"].items() if k[0] == loc[1] and v[0] <= since]:
            del _T["msgs"][k]
        return sorted(list(v) for k, v in _T["msgs"].items() if k[0] == loc[1])


def reported_delta(pid, last_version, now=None):
    """session_delta() for the designer container: the same window over the messages it reported."""
    entries = external_usage(pid) if external_usage else None
    if entries is None:
        return None
    now = now or time.time()
    with _lock:
        start = max(last_version or 0, _last_end.get(pid, 0))
        _last_end[pid] = now
    tot = zero()
    for ts, *vals in entries:
        if start < ts <= now:
            for k, v in zip(KEYS, vals):
                tot[k] += v
    return tot


# ------------------------------------------------------------------ entry point for a build
def for_build(pid, project, work_started):
    """Usage tuple (in, out, cr, cw) for the version being committed, or four Nones. `project`: its row."""
    try:
        from . import app, auth
        if (auth.current() or {}).get("mcp"):
            return (None,) * 4                      # the owner's Claude over MCP: its usage is not visible here
        with app.db() as con:
            if not auth.is_host(con, project):
                return (None,) * 4
            designer = (auth.current() or {}).get("designer")
            own = None if designer else project_session(pid, project["slug"])
            last = con.execute("SELECT MAX(created) FROM versions WHERE project_id=?", (pid,)).fetchone()[0] \
                if own or designer else None
        if designer:
            return _db_vals(reported_delta(pid, last))
        if per_project():
            return _db_vals(session_delta(pid, own, last) if own else None)
        return _db_vals(resident_delta(pid, work_started))
    except Exception:
        return (None,) * 4
