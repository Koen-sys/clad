"""The watcher that wakes the host session: its polling is not presence; it reports whether the session is ready."""
import asyncio

import pytest

from test_one_designer import account, live_server, project, run_cli, say  # noqa: F401

from server import activity

AGENT = {"X-Clad-Agent": "claude"}

EMPTY = {"last_seen": None, "activity": None, "activity_project": None, "activity_at": 0.0, "waiting": 0,
         "ready_until": 0.0, "reported": None}


@pytest.fixture()
def clock(appmod, monkeypatch):
    """A fresh presence, a clock for the readiness TTL that only the test moves, and a record of the SSE pushes."""
    now = [1000.0]
    monkeypatch.setattr(appmod, "_clock", lambda: now[0])
    pushes = []
    monkeypatch.setattr(activity, "_presence_event", lambda pids: pushes.append(list(pids)))
    appmod.PRESENCE.update(EMPTY)
    activity._waiting.clear()
    now.append(pushes)
    yield now
    if appmod._ready_timer:
        appmod._ready_timer.cancel()
    appmod.PRESENCE.update(EMPTY)


def state(service, slug):
    s = service.get(f"/api/projects/{slug}/activity").json()["state"]
    # other tests leave the shared admin's MCP connection behind; only the host session's presence matters here
    s["connected"] = s["connected"] and not s["mcp"]
    return s


def pres(service):
    return service.get("/api/presence").json()


def report(service, ready):
    r = service.post("/api/presence", json={"ready": ready})
    assert r.status_code == 200, r.text
    return r.json()


def wait(service, slug, **params):
    r = service.get("/api/wait", params={"project": slug, "timeout": 0, **params}, headers=AGENT)
    assert r.status_code == 200, r.text
    return r.json()["events"]


def test_watcher_wait_delivers_but_leaves_no_trace(appmod, admin, service, clock, monkeypatch):
    slug = project(admin, "Watched")["slug"]
    say(admin, slug, "wake up")
    during, real = [], appmod.pending_events
    monkeypatch.setattr(appmod, "pending_events",
                        lambda p: during.append((dict(appmod.PRESENCE), dict(activity._waiting))) or real(p))
    before = state(service, slug)
    clock[1].clear()
    assert [e["text"] for e in wait(service, slug, watcher=1)] == ["wake up"]
    assert during[0][0]["waiting"] == 0 and during[0][0]["last_seen"] is None and during[0][1] == {}
    p = pres(service)
    assert p["connected"] is False and p["waiting"] is False and p["last_seen"] is None
    after = state(service, slug)
    assert after["state"] == before["state"] == "idle" and after["connected"] is False
    assert clock[1] == []
    msg = service.get(f"/api/projects/{slug}/messages").json()[0]
    assert not msg["seen_by_claude_at"] and not msg["read_by_claude"]
    assert service.get(f"/api/projects/{slug}/activity").json()["steps"] == []


def test_plain_wait_is_unchanged(appmod, admin, service, clock):
    slug = project(admin, "Plainly waited")["slug"]
    say(admin, slug, "hello")
    clock[1].clear()
    assert [e["text"] for e in wait(service, slug)] == ["hello"]
    assert pres(service)["connected"] is True and appmod.PRESENCE["last_seen"]
    assert len(clock[1]) >= 2                                      # the wait began and ended
    assert service.get(f"/api/projects/{slug}/messages").json()[0]["seen_by_claude_at"]
    assert state(service, slug)["state"] == "working"


def test_ready_true_false_and_expiry(appmod, admin, service, clock):
    slug = project(admin, "Ready or not")["slug"]
    p = report(service, True)
    assert p["connected"] and p["waiting"] and p["last_seen"] is None
    s = state(service, slug)
    assert s["state"] == "listening" and (s["connected"] or s["mcp"])
    clock[0] += 44
    assert pres(service)["connected"] is True
    clock[0] += 2                                                  # the watcher stopped reporting
    p = pres(service)
    assert p["connected"] is False and p["waiting"] is False
    assert state(service, slug)["state"] == "idle"

    service.post("/api/presence", json={"agent": "claude", "project": slug, "activity": "thinking"})
    report(service, True)
    p = report(service, False)
    assert p == {"connected": False, "last_seen": None, "seconds_ago": None, "waiting": False,
                 "activity": None, "activity_project": None}
    assert state(service, slug)["connected"] is False
    assert service.post("/api/presence", json={"agent": "claude"}).json()["connected"] is True     # a real call
    assert report(service, False)["connected"] is True             # no news: the heartbeat stays


def test_not_ready_drops_waits_in_flight(appmod, admin, service, clock, monkeypatch):
    slug = project(admin, "Stale wait")["slug"]
    seen = []

    def pending(_project):
        appmod.report_ready(False)
        seen.append((appmod.presence_json()["connected"], dict(activity._waiting)))
        return [{"type": "x", "project": "none", "id": 1, "text": "t"}]

    monkeypatch.setattr(appmod, "pending_events", pending)
    wait(service, slug)
    assert seen == [(False, {})]
    assert appmod.PRESENCE["waiting"] == 0 and appmod.PRESENCE["last_seen"] is None and activity._waiting == {}


def test_pushes_only_on_change(appmod, service, clock, monkeypatch):
    pushes = clock[1]
    monkeypatch.setitem(activity._subs, -1, set())
    for ready, count in ((True, 1), (True, 1), (False, 2), (False, 2), (True, 3)):
        report(service, ready)
        assert len(pushes) == count, (ready, pushes)
    assert -1 in pushes[-1]                                        # every subscribed project
    appmod.expire_ready()                                          # not expired yet
    assert len(pushes) == 3
    clock[0] += 46
    appmod.expire_ready()
    appmod.expire_ready()
    assert len(pushes) == 4
    report(service, True)
    assert len(pushes) == 5
    clock[0] += 46                                                 # expired before the timer ran
    report(service, True)
    assert len(pushes) == 6


def test_browsers_may_not_report(appmod, admin, clock):
    for who in (admin, account(appmod, "noreport@example.com")):
        assert who.post("/api/presence", json={"ready": True}).status_code == 403
        assert who.get("/api/wait", params={"timeout": 0, "watcher": 1}).status_code == 403
    assert appmod.designer_ready() is False and clock[1] == []


def test_cli_watcher_wait(live_server, appmod, admin, service):  # noqa: F811
    slug = project(admin, "Cli watcher")["slug"]
    say(admin, slug, "from the cli")
    r = run_cli(live_server, "wait", "--watcher", "-p", slug, "-t", "1")
    assert r.returncode == 0 and "from the cli" in r.stdout, r.stdout + r.stderr
    assert not service.get(f"/api/projects/{slug}/messages").json()[0]["seen_by_claude_at"]
