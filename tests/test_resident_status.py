"""Contract 24: the live status follows the resident Claude's transcript (turns and subagents), not just `clad` calls."""
import json
import os
import time
from datetime import datetime, timezone

import pytest

from conftest import BOX
from test_batches import draft, mkproject

from server import activity, resident

SID = "sess-1"
SECRET_PROMPT, SECRET_CMD = "SECRETPROMPT", "SECRETCOMMAND"
AGENT = {"X-Clad-Agent": "claude"}


def iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat().replace("+00:00", "Z")


class Transcript:
    """A synthetic resident session: main file and agent files."""

    def __init__(self, root, sid=SID):
        self.root, self.n = root, 0
        self.main = root / f"{sid}.jsonl"
        self.sub = root / sid / "subagents"
        self.sub.mkdir(parents=True)
        self.main.touch()

    def write(self, obj, path=None, raw=None):
        with open(path or self.main, "a") as f:
            f.write(raw if raw is not None else json.dumps(obj) + "\n")

    def line(self, type_, path=None, **kw):
        self.write({"type": type_, "timestamp": iso(), **kw}, path)

    def user(self, text="[wake] new events"):
        self.line("user", message={"role": "user", "content": text})

    def tool(self, name, inp, path=None, **kw):
        self.n += 1
        tid = f"toolu_{self.n}"
        self.line("assistant", path, message={"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}, **kw)
        return tid

    def bash(self, description, path=None):
        return self.tool("Bash", {"command": SECRET_CMD, "description": description}, path)

    def end(self, pending=0):
        kw = {"pendingBackgroundAgentCount": pending} if pending else {}
        self.line("system", subtype="turn_duration", **kw)

    def launch(self, *agents):
        """launch((agentId, description, slug), ...) as the resident does: all calls, then their results."""
        tids = [self.tool("Agent", {"description": d, "prompt": f"{SECRET_PROMPT} work on {slug}/part.py"}) for _, d, slug in agents]
        for tid, (aid, d, _) in zip(tids, agents):
            self.line("user", message={"content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]},
                      toolUseResult={"status": "async_launched", "agentId": aid, "description": d})

    def agent_bash(self, aid, description):
        path = self.sub / f"agent-{aid}.jsonl"
        self.bash(description, path)

    def notify(self, aid, status="completed"):
        self.line("queue-operation", operation="enqueue",
                  content=f"<task-notification>\n<task-id>{aid}</task-id>\n<status>{status}</status>\n<result>r</result>")


@pytest.fixture()
def fast(monkeypatch):
    monkeypatch.setattr(activity, "SETTLE", 0.2)
    monkeypatch.setattr(resident, "POLL", 0.0)


@pytest.fixture()
def tr(tmp_path, monkeypatch, fast):
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", SID)
    yield Transcript(tmp_path)
    activity._J.clear()


def _pid(appmod, slug):
    with appmod.db() as con:
        return con.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()["id"]


@pytest.fixture()
def proj(appmod, service):
    slug, vid = mkproject(service, "Live Status")
    return slug, _pid(appmod, slug), vid


def ask(service, slug, text):
    """The user writes; the resident picks it up."""
    m = service.post(f"/api/projects/{slug}/messages", json={"text": text})
    assert m.status_code == 201, m.text
    mid = m.json()["id"]
    r = service.post(f"/api/projects/{slug}/messages/read", json={"upto": mid}, headers=AGENT)
    assert r.status_code < 300, r.text
    return mid


def say(service, slug, text):
    assert service.post(f"/api/projects/{slug}/messages", json={"text": text, "author": "claude"}, headers=AGENT).status_code == 201


def done(service, slug):
    assert service.post(f"/api/projects/{slug}/activity", json={"done": True}, headers=AGENT).status_code == 200


def state(pid):
    return activity.state_json(pid)


def settled(pid):
    """The state after the settle time has passed."""
    state(pid)
    time.sleep(0.35)
    return state(pid)


def test_agents_keep_it_working_through_say_done_and_build(service, proj, tr):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "Make it\ntaller " + "x" * 200)
    s = state(pid)
    assert s["state"] == "working" and s["request"]["kind"] == "message" and s["step"] == "Read your message"
    assert s["request"]["title"].startswith("Make it taller xx") and len(s["request"]["title"]) == 120
    t0 = s["started_at"]
    tr.launch(("aaa", "Lower the gantry", slug))
    tr.end(pending=1)
    say(service, slug, "On it")
    say(service, slug, "Two helpers are busy")
    done(service, slug)
    s = settled(pid)
    assert s["state"] == "working" and s["started_at"] == t0 and [a["description"] for a in s["agents"]] == ["Lower the gantry"]
    assert s["step"] == "Lower the gantry"
    tr.agent_bash("aaa", "Measuring the rails")
    assert state(pid)["step"] == "Lower the gantry: Measuring the rails"
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v2"}, headers=AGENT)
    assert r.status_code == 201, r.text
    s = state(pid)
    assert s["state"] == "working" and s["started_at"] == t0 and s["result"]["ok"] is True
    r = service.post(f"/api/projects/{slug}/versions", json={"source": "raise ValueError('no')\n", "message": "x"}, headers=AGENT)
    assert r.status_code == 422
    s = settled(pid)
    assert s["state"] == "working" and s["started_at"] == t0 and s["result"]["ok"] is False
    # the agent hands back, the closing turn follows
    tr.notify("aaa")
    tr.user("A subagent finished")
    assert settled(pid)["state"] == "working" and state(pid)["agents"] == []
    tr.bash("Writing the summary")
    assert state(pid)["step"] == "Writing the summary"
    tr.end()
    s = state(pid)
    assert s["state"] == "working" and s["step"] == "Writing the summary"      # not before the settle time, same text
    s = settled(pid)
    assert s["state"] in ("idle", "listening") and s["request"] is None and s["agents"] == []


def test_two_agents_one_ends(service, proj, tr):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "two things")
    tr.launch(("aaa", "First", slug), ("bbb", "Second", slug))
    tr.end(pending=2)
    tr.notify("aaa", "failed")
    tr.user("notification")
    tr.end(pending=1)
    s = settled(pid)
    assert s["state"] == "working" and [a["description"] for a in s["agents"]] == ["Second"]
    # resumed, then stopped
    tr.user()
    tr.tool("SendMessage", {"to": "aaa", "message": "again"})
    assert [a["description"] for a in state(pid)["agents"]] == ["First", "Second"]
    tr.tool("TaskStop", {"task_id": "aaa"})
    tr.notify("bbb", "killed")
    tr.end()
    assert settled(pid)["state"] != "working"


def test_new_message_switches_request(appmod, service, proj, tr):
    slug, pid, vid = proj
    tr.user()
    ask(service, slug, "first")
    a = state(pid)["started_at"]
    since = activity._J[pid]["since"]
    time.sleep(0.05)
    mid = ask(service, slug, "second")
    s = state(pid)
    assert s["request"]["title"] == "second" and s["request"]["message_id"] == mid == s["message_id"]
    assert s["started_at"] > a and activity._J[pid]["since"] == since
    # edits take over
    ids = [draft(service, slug, vid, f"edit {i}")["id"] for i in range(3)]
    service.post(f"/api/projects/{slug}/batches/send", json={})
    service.post("/api/comments/seen", json={"ids": ids}, headers=AGENT)
    s = state(pid)
    assert s["request"]["kind"] == "edits" and s["request"]["title"] == "3 edits" and s["comment_ids"] == sorted(ids)
    # the turn ends with the edits still open: the job ends, the batch hold keeps its own rules
    tr.end()
    s = settled(pid)
    assert s["request"] is None and s["state"] == "working" and s["hold"]["pending"] == 3
    # "Stop waiting" ends everything at once, a new job included
    tr.user()
    ask(service, slug, "third")
    batch = state(pid)["hold"]["batch_id"]
    assert service.post(f"/api/projects/{slug}/batches/{batch}/stop").status_code == 200
    s = state(pid)
    assert s["state"] != "working" and s["request"] is None


def test_agents_belong_to_the_project_named_in_their_prompt(appmod, service, proj, tr):
    slug, pid, _ = proj
    other, _ = mkproject(service, "Other Thing")
    oid = _pid(appmod, other)
    tr.user()
    ask(service, slug, "one")
    ask(service, other, "two")
    tr.launch(("aaa", "Mine", slug), ("bbb", "Theirs", other), ("ccc", "Shared", slug + "-not"))
    tr.end(pending=3)
    assert [a["description"] for a in state(pid)["agents"]] == ["Mine", "Shared"]
    assert [a["description"] for a in state(oid)["agents"]] == ["Theirs", "Shared"]
    tr.notify("bbb")
    tr.notify("ccc")
    assert settled(oid)["state"] != "working" and state(pid)["state"] == "working"


def test_zero_pending_agents_heals(service, proj, tr):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "go")
    tr.launch(("aaa", "Lost", slug))
    tr.end()                                                   # no notification ever seen
    s = settled(pid)
    assert s["state"] != "working" and s["agents"] == []


def test_interrupt_and_restart_clear(service, proj, tr):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "go")
    tr.launch(("aaa", "Old", slug))
    tr.user("You were restarted (VM boot). Carry on.")
    assert state(pid)["agents"] == []
    tr.line("user", message={"content": [{"type": "text", "text": "[Request interrupted by user]"}]})
    assert settled(pid)["state"] != "working"


def test_stale_guard_and_old_timeout(service, proj, tr, monkeypatch):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "go")
    tr.launch(("aaa", "Silent", slug))
    tr.end(pending=1)
    assert settled(pid)["state"] == "working"
    old = time.time() - resident.STALE - 5
    os.utime(tr.main, (old, old))
    s = settled(pid)
    assert s["state"] != "working" and s["agents"] == []
    # a pickup without any turn after it (stopped at a dialog): only the old no-activity timeout
    ask(service, slug, "again")
    assert settled(pid)["state"] == "working"
    monkeypatch.setattr(activity, "WORK_TTL", 0.1)
    time.sleep(0.2)
    s = state(pid)
    assert s["state"] != "working" and s["request"] is None


def test_partial_line_and_only_useful_actions(service, proj, tr):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "go")
    tr.tool("Read", {"file_path": "/home/x/secretdir/part.py"})
    assert state(pid)["step"] == "Looking at the design"
    tr.tool("Bash", {"command": SECRET_CMD})                   # no description: the previous text stays
    tr.tool("Agent", {"description": "Not a step", "prompt": SECRET_PROMPT, "run_in_background": False})
    line = json.dumps({"type": "assistant", "timestamp": iso(), "message": {"content": [
        {"type": "tool_use", "id": "t9", "name": "Bash", "input": {"description": "Checking the fit"}}]}}) + "\n"
    tr.write(None, raw=line[:40])
    assert state(pid)["step"] != "Checking the fit"
    tr.write(None, raw=line[40:])
    assert state(pid)["step"] == "Checking the fit"
    s = json.dumps(state(pid))
    assert SECRET_CMD not in s and SECRET_PROMPT not in s and "secretdir" not in s


def test_explicit_step_holds_and_auto_steps_give_way(service, proj, tr, monkeypatch):
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "go")
    service.post(f"/api/projects/{slug}/activity", json={"text": "Widening the base"}, headers=AGENT)
    tr.bash("Editing the source")
    assert state(pid)["step"] == "Widening the base"
    monkeypatch.setattr(activity, "EXPLICIT_HOLD", 0.0)
    assert state(pid)["step"] == "Editing the source"
    activity.step(pid, "Reading comments", kind="auto")
    assert state(pid)["step"] == "Editing the source"
    monkeypatch.setattr(activity, "AUTO_QUIET", 0.0)
    assert state(pid)["step"] == "Reading comments"


def test_ticker_publishes_changes(service, proj, tr, monkeypatch):
    slug, pid, _ = proj
    sent = []
    monkeypatch.setattr(activity, "publish", lambda p, t, d: sent.append(d["state"]) if p == pid and t == "activity" else None)
    tr.user()
    ask(service, slug, "go")
    time.sleep(1.3)
    del sent[:]
    time.sleep(2.2)
    assert sent == []                                          # nothing changed, only the clocks
    tr.bash("Something new")
    time.sleep(1.3)
    assert [s["step"] for s in sent] == ["Something new"]
    tr.end()
    time.sleep(2.5)
    assert sent[-1]["state"] != "working"


def test_without_a_transcript_the_old_rules_apply(service, proj, fast, monkeypatch, tmp_path):
    slug, pid, _ = proj
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path / "nowhere"))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", SID)
    assert not resident.available()
    ask(service, slug, "go")
    s = state(pid)
    assert s["state"] == "working" and s["request"] is None and s["agents"] == []
    say(service, slug, "On it")
    say(service, slug, "Finished")
    assert state(pid)["state"] != "working"


def test_replay_of_delegated_work(appmod, service, proj, tr, monkeypatch):
    """Turn ends with two agents pending, silence, an agent builds, one says --done, both hand back, closing turn."""
    slug, pid, _ = proj
    tr.user()
    ask(service, slug, "Optimize it for PCB etching")
    t0 = state(pid)["started_at"]
    tr.bash("Read inbox, acknowledge, record decision")
    say(service, slug, "On it")
    tr.launch(("aaa", "Lower gantry", slug), ("bbb", "PCB spoilboard", slug))
    tr.line("assistant", message={"content": [{"type": "text", "text": "Both are running."}]})
    tr.end(pending=2)
    # 70 s of silence, seen from the server's clock
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 70)
    s = settled(pid)
    assert s["state"] == "working" and len(s["agents"]) == 2 and s["elapsed"] >= 70
    monkeypatch.setattr(time, "time", real)
    tr.agent_bash("bbb", "Building the clamps")
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "clamps"}, headers=AGENT)
    assert r.status_code == 201, r.text
    done(service, slug)
    s = settled(pid)
    assert s["state"] == "working" and s["started_at"] == t0 and len(s["agents"]) == 2
    assert s["step"] == "PCB spoilboard: Building the clamps"
    for aid, pending in (("bbb", 1), ("aaa", 0)):
        assert state(pid)["state"] == "working"
        tr.notify(aid)
        tr.user(f"Another Claude session sent a message from {aid}")
        tr.bash("Check the result")
        assert state(pid)["step"] in ("Check the result", "Lower gantry")
        tr.end(pending=pending)
    s = settled(pid)
    assert s["state"] in ("idle", "listening") and s["request"] is None


def test_recorded_lines_do_not_open_a_turn(tr):
    tr.user()
    tr.end()
    assert resident.snapshot()["turn_open"] is False
    for text, kw in (("<command-name>/model</command-name>", {}), ("<local-command-stdout>ok</local-command-stdout>", {}),
                     ("<task-notification>\n<task-id>b1</task-id>", {"queueTranscriptOnly": True}), ("Caveat: note", {"isMeta": True}),
                     ("Summary so far", {"isCompactSummary": True})):
        tr.line("user", message={"role": "user", "content": text}, **kw)
        assert resident.snapshot()["turn_open"] is False, text
    tr.bash("Checking the part")                 # Claude answers after all
    assert resident.snapshot()["turn_open"] is True


def test_agent_launched_before_the_message_is_read_keeps_it_working(service, proj, tr):
    """Seen live: an agent is launched, the message is read some seconds later, the turn ends: it showed "Done"."""
    slug, pid, _ = proj
    tr.user()
    tr.launch(("aaa", "Early bird", slug))
    time.sleep(0.05)
    ask(service, slug, "also this")
    tr.end(pending=1)
    s = settled(pid)
    assert s["state"] == "working" and [a["description"] for a in s["agents"]] == ["Early bird"]
    tr.notify("aaa")
    tr.user("A subagent finished")
    tr.end()
    assert settled(pid)["state"] != "working"


def test_agent_launched_within_the_poll_interval_before_the_read_counts(service, proj, tr, monkeypatch):
    """The transcript is read at most once a second: an agent launched just before the read is not seen yet at that moment."""
    slug, pid, _ = proj
    monkeypatch.setattr(resident, "POLL", 1.0)
    tr.user()
    resident.available()                        # polled: the next second reads nothing
    tr.launch(("aaa", "Just started", slug))
    ask(service, slug, "and this")
    tr.end(pending=1)
    time.sleep(1.05)
    state(pid)
    time.sleep(1.05)
    assert [a["description"] for a in state(pid)["agents"]] == ["Just started"] and state(pid)["state"] == "working"


def test_file_actions_name_no_files():
    act = lambda tool, f: resident._action({"name": tool, "input": {"file_path": f}})
    assert [act("Read", "/s/shots/all.png"), act("Edit", "/w/part.py"), act("Read", "/n/Log.md"), act("Write", "/n/plan.txt")] == [
        "Looking at a picture", "Changing the design", "Reading notes", "Writing notes"]
