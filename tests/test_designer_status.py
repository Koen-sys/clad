"""Contract 39: live status, tokens and plan limits the designer container reports, and its reporter (fake transcripts)."""
import io
import json
import sys
import time
from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from conftest import BOX, ROOT
from server import designerstatus, resident, usagelimits

sys.path.insert(0, str(ROOT / "designer"))
import reporter  # noqa: E402
import statusline  # noqa: E402


@pytest.fixture(scope="module")
def designer(appmod):
    token = (appmod.DATA / "designer.token").read_text().strip()
    return TestClient(appmod.app, client=("10.9.0.2", 40000), headers={"Authorization": "Bearer " + token})


@pytest.fixture(scope="module")
def project(service, appmod):
    return service.post("/api/projects", json={"name": "Reported"}).json()["slug"]


@pytest.fixture(autouse=True)
def clean():
    designerstatus._reports.clear()
    designerstatus._buckets.clear()
    yield
    designerstatus._reports.clear()
    usagelimits._pushed = None


def report(**kw):
    return {"turn_open": True, "turn_ended_at": None, "action": None, "agents": [], "usage": [], **kw}


def url(slug):
    return f"/api/projects/{slug}/designer-status"


def test_only_the_designer_writes(designer, service, admin, second, project):
    assert designer.post(url(project), json=report()).status_code == 200
    assert service.post(url(project), json=report()).status_code == 403
    assert admin.post(url(project), json=report()).status_code == 403
    theirs = second.post("/api/projects", json={"name": "Not reported"}).json()["slug"]
    assert designer.post(url(theirs), json=report()).status_code == 404
    assert second.post(url(theirs), json=report()).status_code == 403
    assert designer.post(url("no-such"), json=report()).status_code == 404


def test_size_shape_and_rate(designer, project):
    assert designer.post(url(project), content=b"x" * (designerstatus.MAX_BODY + 1)).status_code == 413
    now = time.time()
    for bad in (report(extra=1), report(usage=[[now, -1, 0, 0, 0]]), report(usage=[[now, 10 ** 20, 0, 0, 0]]),
                report(usage=[[now, 1, 0, 0, 0]] * 2001), report(action={"text": "x" * 500, "ts": 1}), {"turn_open": "maybe"}):
        designerstatus._buckets.clear()
        assert designer.post(url(project), json=bad).status_code == 422, str(bad)[:80]
    assert designerstatus._reports == {}
    designerstatus._buckets.clear()
    codes = [designer.post(url(project), json=report()).status_code for _ in range(12)]
    assert codes[:6] == [200] * 6 and 429 in codes


def test_live_status_as_with_a_local_session(designer, project):
    now = time.time()
    agent = {"id": "a1", "description": "Build the bracket", "started_at": now, "action": {"text": "Editing part.py", "ts": now}}
    assert designer.post(url(project), json=report(agents=[agent], action={"text": "Planning", "ts": now})).status_code == 200
    designer.post(f"/api/projects/{project}/activity", json={"text": "Working on it"})
    state = designer.get(f"/api/projects/{project}/activity").json()["state"]
    assert state["state"] == "working"
    assert [(a["description"], a["action"]) for a in state["agents"]] == [("Build the bracket", "Editing part.py")]


def test_stale_report_counts_for_nothing(appmod, designer, project, monkeypatch):
    designer.post(url(project), json=report())
    with appmod.db() as con:
        pid = appmod.project_row(con, project)["id"]
    assert resident.available(pid, project) and resident.snapshot(pid, project)["turn_open"]
    monkeypatch.setattr(designerstatus, "STALE", -1)
    assert not resident.available(pid, project) and not resident.snapshot(pid, project)["turn_open"]


def test_tokens_per_version(designer, project):
    def build(size):
        r = designer.post(f"/api/projects/{project}/versions", json={"source": BOX.replace("20", str(size)), "message": "v"})
        assert r.status_code == 201, r.text
        return designer.get(f"/api/versions/{r.json()['version']['id']}").json()["tokens"]
    now = time.time()
    assert build(21) is None                                        # nothing reported
    since = designer.post(url(project), json=report(usage=[[now - 3600, 9, 9, 9, 9]])).json()["since"]
    assert since > 0
    designer.post(url(project), json=report(usage=[[since - 1, 500, 0, 0, 0], [time.time(), 10, 20, 30, 40],
                                                   [time.time(), 1, 2, 3, 4]]))
    assert build(22) == {"in": 11, "out": 22, "cache_read": 33, "cache_write": 44, "total": 110}
    assert build(23)["total"] == 0                                  # nothing new since the previous version


def test_usage_robot(designer, admin, second, monkeypatch):
    monkeypatch.delenv("CLAD_USAGE_FILE", raising=False)
    assert admin.get("/api/claude/limits").json() == {"available": False}
    slug = designer.get("/api/projects").json()[0]["slug"]
    limits = {"updated": time.time(), "windows": {"five_hour": {"used_percentage": 42, "resets_at": time.time() + 999}}}
    assert designer.post(url(slug), json=report(limits=limits)).status_code == 200
    got = admin.get("/api/claude/limits").json()
    assert got["available"] and got["windows"][0]["used"] == 42
    assert second.get("/api/claude/limits").status_code == 403
    assert designer.get("/api/claude/limits").status_code == 403


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def assistant(t, mid, content, usage):
    return {"type": "assistant", "timestamp": iso(t), "message": {"id": mid, "content": content, "usage": {
        "input_tokens": usage, "output_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4}}}


def test_reporter_reads_fake_transcripts(appmod, designer, project, tmp_path, monkeypatch):
    with appmod.db() as con:
        pid = appmod.project_row(con, project)["id"]
    sid, now = "0d9f1c1e-0000-4000-8000-000000000001", time.time()
    sessions, root = tmp_path / "sessions.json", tmp_path / "transcripts"
    sessions.write_text(json.dumps({"version": 1, "projects": {project: {"project_id": pid, "session_id": sid}}}))
    (root / sid / "subagents").mkdir(parents=True)
    lines = [{"type": "user", "timestamp": iso(now - 5), "message": {"content": "SECRET user text"}},
             assistant(now - 4, "m1", [{"type": "tool_use", "id": "t1", "name": "Agent",
                                        "input": {"description": "Make the lid", "prompt": "SECRET prompt"}}], 100),
             {"type": "user", "timestamp": iso(now - 3), "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]},
              "toolUseResult": {"agentId": "abc", "status": "async_launched"}},
             assistant(now - 2, "m2", [{"type": "tool_use", "id": "t2", "name": "Bash",
                                        "input": {"description": "Building the lid", "command": "SECRET command"}}], 200)]
    (root / f"{sid}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    edit = {"type": "tool_use", "id": "u1", "name": "Edit", "input": {"file_path": "/w/part.py", "new_string": "SECRET"}}
    (root / sid / "subagents" / "agent-abc.jsonl").write_text(json.dumps(assistant(now - 1, "s1", [edit], 7)) + "\n")
    monkeypatch.setenv("CLAD_PROJECT_SESSIONS_FILE", "")
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", "")
    usage_file = tmp_path / "usage.json"
    sent = []

    def post(path, body):
        sent.append((path, json.loads(json.dumps(body))))
        return {"since": 0}
    rep = reporter.Reporter(post, str(sessions), str(root), str(usage_file))
    with monkeypatch.context() as m:
        m.setattr(resident, "external", None)                   # as in the container: it reads the transcript
        assert rep.tick({project: pid}, now=100) is None
        path, body = sent[0]
        assert path == url(project) and body["turn_open"] and body["action"]["text"] == "Building the lid"
        assert [(a["description"], a["action"]["text"]) for a in body["agents"]] == [("Make the lid", "Changing the design")]
        assert [u[1] for u in body["usage"]] == [100, 200, 7] and "SECRET" not in json.dumps(body)
        rep.tick({project: pid}, now=102)
        assert len(sent) == 1                                   # unchanged: nothing sent until the heartbeat
        rep.tick({project: pid}, now=100 + reporter.HEARTBEAT)
        assert len(sent) == 2
        status = {"rate_limits": {"seven_day": {"used_percentage": 5, "resets_at": now + 100}, "five_hour": {}}}
        m.setattr(sys, "stdin", io.StringIO(json.dumps(status)))
        statusline.main(str(usage_file))
        rep.tick({project: pid}, now=120)
        assert sent[-1][1]["limits"]["windows"] == {"seven_day": {"used_percentage": 5, "resets_at": now + 100}}
        rep.tick({}, now=121)                                   # the session was closed
        assert sent[-1][1]["turn_open"] is False and sent[-1][1]["agents"] == []
    r = designer.post(url(project), json=body)                  # the server takes what the reporter builds
    assert r.status_code == 200, r.text
    assert resident.snapshot(pid, project)["agents"][0]["description"] == "Make the lid"


def test_reporter_moves_its_window(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAD_PROJECT_SESSIONS_FILE", "")
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", "")
    rep = reporter.Reporter(lambda p, b: {"since": 50.0}, str(tmp_path / "s"), str(tmp_path), str(tmp_path / "u"))
    rep.send("x", report(), now=1)
    assert rep.since["x"] == 50.0 and rep.sent["x"][0] == ""    # sent again at the next look
    big = [[float(i), 1, 1, 1, 1] for i in range(reporter.MAX_USAGE + 500)]
    small = reporter.compact(big)
    assert len(small) == reporter.MAX_USAGE and sum(e[1] for e in small) == len(big)
