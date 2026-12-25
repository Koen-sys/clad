"""Token accounting per version (contract 9).

* Built-in designer: server/designer.py registers the run's live usage dict (`run_started`) and ends it
  (`run_finished`). Each build in the run gets the usage accumulated since the previous build of that run (the model
  call that produced the build included); usage after the last build (the closing answer) is added to the last build.
* Resident Claude Code: the session transcript (JSONL, `message.usage` + `timestamp` on assistant lines, main file plus
  `<session>/subagents/*.jsonl`) is summed over the window (work_started, build_finished]. work_started is the start of
  the current work state in server/activity.py, or the end of the previous build of that project, whichever is later.
  This is an approximation: when the resident works on several projects at once, its usage is counted by time, not by
  project. Only numbers and timestamps are read; message contents are never kept or logged.
  Disabled (tokens = null) when the transcript is missing or unreadable (Docker).
* Transcripts are parsed incrementally (file offset per file); lines of the same message id keep the last usage.
"""
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

KEYS = ("in", "out", "cr", "cw")
COLS = ("tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write")
_lock = threading.RLock()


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


# ------------------------------------------------------------------ built-in designer runs
_RUN = {}            # project id -> {"tot": live usage dict, "mark": dict, "last": version id | None}


def run_started(pid, tot):
    with _lock:
        _RUN[pid] = {"tot": tot, "mark": zero(), "last": None}


def run_finished(pid, con_factory):
    """End of a run: usage after the last build goes to that last version."""
    with _lock:
        r = _RUN.pop(pid, None)
    if not r or r["last"] is None:
        return
    rest = {k: r["tot"][k] - r["mark"][k] for k in KEYS}
    if not any(rest.values()):
        return
    with con_factory() as con:
        con.execute("UPDATE versions SET tokens_in=COALESCE(tokens_in,0)+?, tokens_out=COALESCE(tokens_out,0)+?,"
                    " tokens_cache_read=COALESCE(tokens_cache_read,0)+?, tokens_cache_write=COALESCE(tokens_cache_write,0)+?"
                    " WHERE id=?", (*[rest[k] for k in KEYS], r["last"]))


def _designer_delta(pid):
    with _lock:
        r = _RUN.get(pid)
        if not r:
            return None
        d = {k: r["tot"][k] - r["mark"][k] for k in KEYS}
        r["mark"] = dict(r["tot"])
        return d


def note_version(pid, vid):
    with _lock:
        if pid in _RUN:
            _RUN[pid]["last"] = vid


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


def transcript_files():
    loc = transcript_location()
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


def _scan(path):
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
        _T["msgs"][key] = (ts, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                           int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0))
    st[0] += end


def transcript_sum(t0, t1):
    """Usage of all assistant messages with t0 < timestamp <= t1, or None when no transcript is readable."""
    with _lock:
        files = transcript_files()
        if not files:
            return None
        try:
            for f in files:
                _scan(f)
        except OSError:
            return None
        tot = zero()
        for ts, i, o, cr, cw in _T["msgs"].values():
            if t0 < ts <= t1:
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


# ------------------------------------------------------------------ entry point for a build
def for_build(pid, assistant, work_started):
    """Usage tuple (in, out, cr, cw) for the version being committed, or four Nones."""
    try:
        from . import auth
        if assistant == "own" or (auth.current() or {}).get("mcp"):
            return (None,) * 4                      # a user's own Claude: its usage is not visible here
        if assistant == "builtin":
            return _db_vals(_designer_delta(pid))
        return _db_vals(resident_delta(pid, work_started))
    except Exception:
        return (None,) * 4
