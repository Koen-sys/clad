"""One Claude session per project: state, agents, token counts and presence of each project come from its own session
(the dispatcher's sessions file). The resident session is for coding then and never counts; without the file everything is
as before."""
import json
import os
import time

import pytest

from conftest import BOX
from test_batches import mkproject
from test_one_designer import account, project as user_project
from test_resident_status import AGENT, SID, Transcript, _pid, ask, fast, iso, settled, state  # noqa: F401

from server import activity, resident, tokens


class Sessions:
    """The dispatcher's side: the sessions file and one synthetic transcript per session."""

    def __init__(self, root):
        self.root, self.file, self.entries = root, root / "sessions.json", {}
        self.old = Transcript(root)

    def add(self, slug, pid, sid):
        tr = Transcript(self.root, sid)
        self.entry(slug, pid, sid)
        return tr

    def entry(self, slug, pid, sid):
        self.entries[slug] = {"project_id": pid, "session_id": sid, "tmux": f"clad-{slug}", "last_event_at": 0.0}
        self.write(json.dumps({"version": 1, "projects": self.entries}))

    def write(self, text):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(self.file)


@pytest.fixture()
def ss(tmp_path, monkeypatch, fast):
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", SID)
    s = Sessions(tmp_path)
    monkeypatch.setenv("CLAD_PROJECT_SESSIONS_FILE", str(s.file))
    yield s
    activity._J.clear()


@pytest.fixture()
def two(appmod, service):
    out = []
    for name in ("Own One", "Own Two"):
        slug, _ = mkproject(service, name)
        out.append((slug, _pid(appmod, slug)))
    return out


def names(pid):
    return [a["description"] for a in state(pid)["agents"]]


def test_two_projects_at_once_do_not_affect_each_other(service, two, ss):
    (a, pa), (b, pb) = two
    ta, tb = ss.add(a, pa, "sess-a"), ss.add(b, pb, "sess-b")
    for t, slug, text in ((ta, a, "for a"), (tb, b, "for b")):
        t.user()
        ask(service, slug, text)
    # each agent names the OTHER project: with a session of its own there is no slug guessing
    ta.launch(("aaa", "Worker A", b))
    tb.launch(("bbb", "Worker B", a))
    ta.bash("Cutting A")
    tb.bash("Drilling B")
    assert names(pa) == ["Worker A"] and names(pb) == ["Worker B"]
    assert state(pa)["request"]["title"] == "for a" and state(pb)["request"]["title"] == "for b"
    ta.agent_bash("aaa", "Sawing")
    assert state(pa)["step"] == "Worker A: Sawing" and state(pb)["step"] == "Drilling B"
    # A finishes completely (B's turn and agent keep running); the resident being busy changes nothing for either
    ss.old.user()
    ta.notify("aaa")
    ta.user("A subagent finished")
    ta.end()
    assert settled(pa)["state"] != "working" and state(pa)["agents"] == []
    assert state(pb)["state"] == "working" and names(pb) == ["Worker B"]
    tb.end()                                                   # nothing pending: B is done too, the resident still is not
    assert settled(pb)["state"] != "working"


def test_new_job_includes_the_agents_already_running_in_the_own_session(service, two, ss):
    (a, pa), _ = two
    t = ss.add(a, pa, "sess-a")
    t.user()
    t.launch(("aaa", "Early", "nothing"))
    time.sleep(0.05)
    ask(service, a, "more")
    t.end(pending=1)
    assert settled(pa)["state"] == "working" and names(pa) == ["Early"]


def nothing(pid, slug):
    """The project has no session: not readable, an idle snapshot."""
    s = resident.snapshot(pid, slug)
    return not resident.available(pid, slug) and not s["turn_open"] and s["agents"] == [] and s["action"] is None \
        and s["turn_ended_at"] is None


def test_the_resident_session_never_counts_for_a_project(service, two, ss):
    (a, pa), _ = two
    ss.old.user()
    ss.old.launch(("ooo", "Coding", a))
    ss.old.bash("Resident at work")
    assert nothing(pa, a)
    activity.step(pa, "A clad call")                           # would open a job if the resident counted
    s = state(pa)
    assert pa not in activity._J and s["request"] is None and s["agents"] == [] and s["step"] == "A clad call"
    ask(service, a, "go")
    s = state(pa)
    assert pa not in activity._J and s["agents"] == [] and s["step"] == "Read your message"
    r = service.post(f"/api/projects/{a}/versions", json={"source": BOX, "message": "v"}, headers=AGENT)
    assert r.status_code == 201, r.text
    assert service.get(f"/api/projects/{a}/versions").json()[-1]["tokens"] is None


def test_stale_and_unusable_entries_mean_no_session(service, two, ss, monkeypatch):
    (a, pa), _ = two
    ss.old.user()
    ss.old.bash("Resident at work")
    ss.add(a, pa + 1000, "sess-a").user()                      # made for an earlier project with this slug
    assert tokens.project_session(pa, a) is None and nothing(pa, a)
    for sid in ("../x", "a/b", "", "..", None, 5):
        ss.write(json.dumps({"version": 1, "projects": {a: {"project_id": pa, "session_id": sid}}}))
        assert tokens.project_session(pa, a) is None and nothing(pa, a), sid
    for text in ("{broken", "[]", json.dumps({"version": 2, "projects": {}}), "[" * 100000, json.dumps({"version": 1, "projects": []})):
        ss.write(text)
        assert tokens.project_session(pa, a) is None and nothing(pa, a), text[:20]
    ss.file.unlink()
    assert nothing(pa, a)
    ss.entry(a, pa, "sess-a")                                  # a rewritten file is read again
    assert tokens.project_session(pa, a)[1] == "sess-a" and resident.snapshot(pa, a)["turn_open"]
    monkeypatch.delenv("CLAD_PROJECT_SESSIONS_FILE")           # not configured: the resident, as before
    s = resident.snapshot(pa, a)
    assert not s["own"] and s["turn_open"] and resident.available(pa, a)


def test_first_prompt_the_entry_is_there_before_the_transcript(service, two, ss, monkeypatch):
    (a, pa), _ = two
    monkeypatch.setattr(resident, "POLL", 60.0)
    resident._states.clear()
    ss.entry(a, pa, "sess-new")
    assert nothing(pa, a)
    activity.step(pa, "Starting")                              # a call before the session has written anything
    assert pa not in activity._J and state(pa)["state"] == "working"
    t = Transcript(ss.root, "sess-new")
    t.user()
    ask(service, a, "first prompt")                            # at once, within the poll interval
    assert activity._J[pa]["title"] == "first prompt"
    monkeypatch.setattr(resident, "POLL", 0.0)
    t.end()
    assert settled(pa)["state"] != "working" and pa not in activity._J


@pytest.mark.parametrize("change", ["new session", "new session without a transcript", "entry gone"])
def test_a_job_does_not_get_stuck_when_the_entry_changes(service, two, ss, monkeypatch, change):
    (a, pa), _ = two
    t = ss.add(a, pa, "sess-a")
    t.user()
    ask(service, a, "go")
    assert pa in activity._J
    if change == "entry gone":
        ss.write(json.dumps({"version": 1, "projects": {}}))
    elif change == "new session":
        u = ss.add(a, pa, "sess-b")
        u.user()
        assert settled(pa)["state"] == "working"
        u.end()
    else:
        ss.entry(a, pa, "sess-c")
    s = settled(pa)
    assert pa not in activity._J and s["request"] is None
    if change != "new session":                                # the old rules apply: the no-activity timeout ends it
        monkeypatch.setattr(activity, "WORK_TTL", 0.1)
        time.sleep(0.2)
    assert state(pa)["state"] != "working"


def test_tokens_come_from_the_own_session_and_its_agents(service, two, ss):
    (a, pa), (b, pb) = two
    ta, tb = ss.add(a, pa, "sess-a"), ss.add(b, pb, "sess-b")

    def use(tr, key, n, path=None):
        tr.write({"type": "assistant", "timestamp": iso(), "message": {"id": key, "content": [], "usage": {
            "input_tokens": n, "output_tokens": 10 * n, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}},
            path or tr.main)

    def build(slug):
        r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v"}, headers=AGENT)
        assert r.status_code == 201, r.text
        return service.get(f"/api/projects/{slug}/versions").json()[-1]["tokens"]

    for pid in (pa, pb):
        tokens._last_end.pop(pid, None)
    time.sleep(0.05)
    use(ta, "m1", 1)                                           # before any job of the project: still its usage
    use(ta, "s1", 2, ta.sub / "agent-aaa.jsonl")
    use(tb, "m1", 100)                                         # same message id in another session
    use(ss.old, "r1", 1000)
    got = build(a)
    assert (got["in"], got["out"]) == (3, 30)
    assert build(b)["in"] == 100
    time.sleep(0.05)
    use(ta, "m2", 5)
    assert build(a)["in"] == 5
    tokens._last_end.pop(pa)                                   # after a server restart: since the stored previous version
    time.sleep(0.05)
    use(ta, "m3", 7)
    assert build(a)["in"] == 7


def test_presence_per_project(appmod, admin, service, two, ss, monkeypatch):
    (a, pa), (b, pb) = two
    now = [1000.0]
    monkeypatch.setattr(appmod, "_clock", lambda: now[0])
    pushed = []
    monkeypatch.setattr(activity, "_presence_event", lambda pids: pushed.append(sorted(pids)))
    monkeypatch.setattr(activity, "_subs", {pa: set(), pb: set()})
    appmod.PRESENCE.update(last_seen=None, activity=None, activity_project=None, waiting=0, ready_until=0.0, reported=None)
    activity._waiting.clear()

    def report(ready, slug=None):
        r = service.post("/api/presence", json={"ready": ready, **({"project": slug} if slug else {})})
        assert r.status_code == 200, r.text

    def seen(pid):
        s = state(pid)
        return s["ready"], s["connected"] and not s["mcp"], s["state"] == "listening"

    try:
        report(True)
        assert seen(pa) == seen(pb) == (None, True, True)
        pushed.clear()
        report(False, a)                                       # blocked: only this project, the global value stays
        assert pushed == [[pa]] and seen(pa) == (False, False, False) and seen(pb) == (None, True, True)
        assert service.get("/api/presence").json()["connected"] is True
        service.post("/api/presence", json={"agent": "claude"})        # another session's call does not unblock it
        assert seen(pa)[1] is False
        report(False, a)
        assert pushed == [[pa]]                                # unchanged: nothing pushed
        report(False)
        report(True, a)
        assert seen(pa) == (True, True, True) and seen(pb) == (None, False, False)
        now[0] += 46                                           # both expire
        pushed.clear()
        appmod.expire_project_ready(a)
        assert pushed == [[pa]] and seen(pa) == (None, False, False) and a not in appmod.PROJECT_READY
        for i in range(appmod.PROJECT_READY_MAX + 20):
            report(True, f"p{i}")
        assert len(appmod.PROJECT_READY) == appmod.PROJECT_READY_MAX
        report(True, "x" * 101)
        assert "x" * 101 not in appmod.PROJECT_READY
    finally:
        for e in appmod.PROJECT_READY.values():
            e[2].cancel()
        appmod.PROJECT_READY.clear()
        if appmod._ready_timer:
            appmod._ready_timer.cancel()
        appmod.PRESENCE.update(ready_until=0.0, reported=None, last_seen=None)


def test_project_presence_stays_off_other_users_projects_and_is_service_only(appmod, admin, service, ss):
    user = account(appmod, "own-session@example.com")
    pr = user_project(user, "Not hosted")
    try:
        assert service.post("/api/presence", json={"ready": True, "project": pr["slug"]}).status_code == 200
        s = user.get(f"/api/projects/{pr['slug']}/activity").json()["state"]
        assert s["ready"] is None and s["connected"] is s["mcp"]
        assert user.post("/api/presence", json={"ready": False, "project": pr["slug"]}).status_code == 403
    finally:
        for e in appmod.PROJECT_READY.values():
            e[2].cancel()
        appmod.PROJECT_READY.clear()


def test_states_are_bounded_and_read_once_per_second(two, ss, monkeypatch):
    (a, pa), _ = two
    resident._states.clear()
    for i in range(resident.MAX_STATES + 5):
        ss.add(a, pa, f"cap-{i}").user()
        resident.snapshot(pa, a)
    assert len(resident._states) == resident.MAX_STATES
    reads = []
    real = resident._Tail.lines
    monkeypatch.setattr(resident._Tail, "lines", lambda self: reads.append(self.path.name) or real(self))
    monkeypatch.setattr(resident, "POLL", 1.0)
    time.sleep(1.05)
    for _ in range(50):
        resident.snapshot(pa, a)
        resident.available(pa, a)
    assert reads == [f"cap-{resident.MAX_STATES + 4}.jsonl"]
