"""GET /api/claude/limits: the host owner's Claude plan limits, for the robot over the chat (contract 25).

The Claude Code status line on the host writes a small JSON file (atomic replace); CLAD_USAGE_FILE names it. No default:
unset means the feature is off. Admin only, like the Designer session on this server. Anything wrong with the file means "not available".
"""
import json
import math
import os
import time

from fastapi import APIRouter, HTTPException, Request

router = APIRouter()
WINDOWS = (("five_hour", "5-hour limit"), ("seven_day", "Weekly limit"))
MAX_BYTES = 65536
OFF = {"available": False}


def _num(v):
    """A finite JSON number (not a bool), else ValueError."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError("not a number")
    return v


def read(path, now):
    try:
        if not path or not os.path.isfile(path):          # isfile: never block on a pipe
            return OFF
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return OFF
        return shape(json.loads(raw), now)
    except Exception:                                     # missing, unreadable, not JSON, wrong shape: never a 500
        return OFF


_pushed = None          # the same data, reported by the designer container (contract 39)


def push(data):
    global _pushed
    if not _pushed or data["updated"] >= _pushed["updated"]:
        _pushed = data


def current(path, now):
    """The newer of the status line's file and the designer's report."""
    local, remote = read(path, now), shape(_pushed, now) if _pushed else OFF
    if remote["available"] and (not local["available"] or remote["updated"] > local["updated"]):
        return remote
    return local


def shape(data, now):
    try:
        updated = _num(data["updated"])
        out = []
        for key, label in WINDOWS:
            try:
                w = data["windows"][key]
                used = min(100, max(0, _num(w["used_percentage"])))
                resets = w.get("resets_at")
                if resets is not None and _num(resets) <= now:        # this window has reset since the file was written
                    used, resets = 0, None
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            out.append({"key": key, "label": label, "used": used, "resets_at": resets})
    except Exception:                                     # missing, unreadable, not JSON, wrong shape: never a 500
        return OFF
    return {"available": True, "updated": updated, "now": now, "windows": out} if out else OFF


@router.get("/api/claude/limits")
def limits(request: Request):
    p = request.scope.get("clad_principal")             # anonymous requests are already 401 (auth middleware)
    if not p or not p["is_admin"]:
        raise HTTPException(403, "not allowed")
    return current(os.environ.get("CLAD_USAGE_FILE"), time.time())
