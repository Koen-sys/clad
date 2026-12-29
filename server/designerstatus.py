"""Live status, token usage and plan limits pushed by the Docker designer (contract 39).

Its transcripts live in its own container, so designer/reporter.py reads them there (with this server's own resident.py
and tokens.py) and posts the result per project. A fresh report stands exactly where a local transcript would: live
status (resident.py), tokens of the versions the designer builds (tokens.py), usage robot (usagelimits.py).
Only the designer token may write, only for host projects (server/designeraccess.py). Kept in memory only.
"""
import threading
import time
from collections import OrderedDict
from typing import Annotated

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import auth, resident, tokens, usagelimits

STALE = 60.0                    # s without a report: the designer is taken as gone
MAX_BODY = 256 * 1024
MAX_USAGE = 2000
MAX_PROJECTS = 256
RATE, BURST = 1.0, 6            # reports per second and project, and how many may come at once

_lock = threading.Lock()
_reports = OrderedDict()        # project id -> (time, Report)
_buckets = {}                   # project id -> (tokens left, when)


Count = Annotated[int, Field(ge=0, le=10 ** 12)]      # a sum of 2000 still fits the database


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Action(_Model):
    text: str = Field(max_length=200)
    ts: float


class Agent(_Model):
    id: str = Field(max_length=100)
    description: str = Field(max_length=100)
    started_at: float
    action: Action | None = None


class Window(_Model):
    used_percentage: float
    resets_at: float | None = None


class Limits(_Model):
    updated: float
    windows: dict[str, Window] = Field(max_length=4)


class Report(_Model):
    turn_open: bool
    turn_ended_at: float | None = None
    action: Action | None = None
    agents: list[Agent] = Field(default=[], max_length=20)
    # [time, input, output, cache read, cache write] of every assistant message since the project's previous version
    usage: list[tuple[float, Count, Count, Count, Count]] = Field(default=[], max_length=MAX_USAGE)
    limits: Limits | None = None


def fresh(pid):
    with _lock:
        got = _reports.get(pid)
    return got[1] if got and time.time() - got[0] <= STALE else None


def _snapshot(pid):
    r = fresh(pid)
    if not r:
        return None
    return {"turn_open": r.turn_open, "turn_ended_at": r.turn_ended_at,
            "action": r.action.model_dump() if r.turn_open and r.action else None,
            "agents": [{**a.model_dump(), "prompt": ""} for a in r.agents], "own": True}


def _usage(pid):
    r = fresh(pid)
    return r.usage if r else None


def _allow(pid, now):
    with _lock:
        left, at = _buckets.get(pid, (BURST, now))
        left = min(BURST, left + (now - at) * RATE)
        _buckets[pid] = (left - 1 if left >= 1 else left, now)
        while len(_buckets) > MAX_PROJECTS:
            del _buckets[next(iter(_buckets))]
        return left >= 1


def register(app, m):
    resident.external = _snapshot
    tokens.external_usage = _usage

    @app.post("/api/projects/{ref}/designer-status")
    async def designer_status(ref: str, request: Request):
        if not (auth.current() or {}).get("designer"):
            raise HTTPException(403, "only the designer container reports here")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                raise HTTPException(413, "report too large")
        with m.db() as con:
            pid = m.project_row(con, ref)["id"]
        if not _allow(pid, time.monotonic()):
            raise HTTPException(429, "too many reports")
        try:
            report = Report.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, "bad report")
        with _lock:
            _reports[pid] = (time.time(), report)
            _reports.move_to_end(pid)
            while len(_reports) > MAX_PROJECTS:
                _reports.popitem(last=False)
        if report.limits:
            usagelimits.push(report.limits.model_dump())
        with m.db() as con:
            since = con.execute("SELECT MAX(created) FROM versions WHERE project_id=?", (pid,)).fetchone()[0]
        return {"since": since or 0}
