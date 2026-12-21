"""Contract 14: batch-driven working state, Stop waiting, and editable comment selections."""
import time

from conftest import BOX, PNG_URL
from test_batches import draft, events, mkproject

from server import activity

TALL = BOX.replace("size = 20", "size = 30")


def _pid(appmod, slug):
    with appmod.db() as con:
        return con.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()["id"]


def _send(service, slug, vid, n):
    ids = [draft(service, slug, vid, f"edit {i}")["id"] for i in range(n)]
    b = service.post(f"/api/projects/{slug}/batches/send", json={}).json()
    return ids, b


def test_batch_stays_working_past_ack_grace_and_ends_on_last_addressed(appmod, service, monkeypatch):
    monkeypatch.setattr(activity, "ACK_GRACE", 0.2)
    slug, vid = mkproject(service, "Hold grace")
    pid = _pid(appmod, slug)
    ids, b = _send(service, slug, vid, 2)
    assert [e["type"] for e in events(service, slug)] == ["batch"]            # Claude reads the batch
    st = activity.state_json(pid)
    assert st["state"] == "working" and sorted(st["comment_ids"]) == sorted(ids) and st["hold"]["pending"] == 2
    # the acknowledgment, then silence (subagents) for longer than ACK_GRACE
    service.post(f"/api/projects/{slug}/messages", json={"text": "On it", "author": "claude"})
    time.sleep(0.6)
    st = activity.state_json(pid)
    assert st["state"] == "working" and sorted(st["comment_ids"]) == sorted(ids)
    # even a final say does not end it while edits are pending
    service.post(f"/api/projects/{slug}/messages", json={"text": "Done?", "author": "claude"})
    assert activity.state_json(pid)["state"] == "working"
    # first edit addressed: still working on the second
    r = service.post(f"/api/projects/{slug}/versions", json={"source": TALL, "message": "v2", "addresses": ids[:1]})
    assert r.status_code == 201, r.text
    st = activity.state_json(pid)
    assert st["state"] == "working" and st["comment_ids"] == ids[1:] and st["hold"]["pending"] == 1
    assert service.get(f"/api/projects/{slug}/batches/{b['id']}").json()["status"] == "open"
    # the last one: working ends
    service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v3", "addresses": ids[1:]})
    st = activity.state_json(pid)
    assert st["state"] in ("idle", "listening") and st["hold"] is None
    assert service.get(f"/api/projects/{slug}/batches/{b['id']}").json()["status"] == "done"


def test_reply_settles_an_edit(appmod, service):
    slug, vid = mkproject(service, "Hold reply")
    pid = _pid(appmod, slug)
    ids, b = _send(service, slug, vid, 2)
    events(service, slug)
    assert activity.state_json(pid)["hold"]["pending"] == 2
    service.post(f"/api/comments/{ids[0]}/replies", json={"text": "Which radius?", "author": "claude"})
    assert activity.state_json(pid)["hold"]["pending"] == 1
    bj = service.get(f"/api/projects/{slug}/batches/{b['id']}").json()
    assert bj["asked"] == 1 and bj["status"] == "open"
    service.post(f"/api/comments/{ids[1]}/replies", json={"text": "Not possible", "author": "claude"})
    assert service.get(f"/api/projects/{slug}/batches/{b['id']}").json()["status"] == "done"
    assert activity.state_json(pid)["hold"] is None


def test_stuck_after_ttl_and_any_clad_call_refreshes(appmod, service, monkeypatch):
    monkeypatch.setattr(activity, "BATCH_TTL", 0.4)
    slug, vid = mkproject(service, "Hold stuck")
    pid = _pid(appmod, slug)
    _send(service, slug, vid, 1)
    events(service, slug)
    assert activity.state_json(pid)["state"] == "working"
    time.sleep(0.25)
    service.get(f"/api/projects/{slug}/parts", headers={"X-Clad-Agent": "claude"})          # a subagent's clad call
    time.sleep(0.25)
    assert activity.state_json(pid)["state"] == "working" and not activity.state_json(pid)["hold"]["stuck"]
    time.sleep(0.5)
    st = activity.state_json(pid)
    assert st["hold"]["stuck"] is True and st["state"] != "working" and "stuck" in st["step"]
    service.get(f"/api/projects/{slug}/parts", headers={"X-Clad-Agent": "claude"})          # activity wakes it again
    assert activity.state_json(pid)["state"] == "working"


def test_stop_waiting_ends_the_batch_and_the_state(appmod, service):
    slug, vid = mkproject(service, "Hold stop")
    pid = _pid(appmod, slug)
    ids, b = _send(service, slug, vid, 2)
    events(service, slug)
    assert activity.state_json(pid)["state"] == "working"
    r = service.post(f"/api/projects/{slug}/batches/{b['id']}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    st = activity.state_json(pid)
    assert st["state"] in ("idle", "listening") and st["hold"] is None
    assert service.get(f"/api/projects/{slug}/batches/{b['id']}").json()["status"] == "stopped"
    assert service.post(f"/api/projects/{slug}/batches/9999/stop").status_code == 404


def test_reopen_notifies_claude_again(appmod, service):
    slug, vid = mkproject(service, "Reopen")
    ids, b = _send(service, slug, vid, 1)
    events(service, slug)
    service.post(f"/api/projects/{slug}/versions", json={"source": TALL, "message": "v2", "addresses": ids})
    assert events(service, slug) == []
    service.patch(f"/api/comments/{ids[0]}", json={"status": "open"})
    assert [e["type"] for e in events(service, slug)] == ["batch"]


# ---------------------------------------------------------------- selections
def test_patch_selections_add_remove_edited_and_reanchor(appmod, service):
    slug, vid = mkproject(service, "Sel edit")
    d = draft(service, slug, vid, "a")
    assert len(d["selections"]) == 1 and d["selections"][0]["id"] == 1
    # draft: add a new pick (no geom) and an edge: fingerprinted, not "edited", Claude sees nothing
    keep = d["selections"][0]
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [keep, {"kind": "face", "id": 3}, {"kind": "edge", "id": 2}]})
    assert r.status_code == 200, r.text
    sels = r.json()["selections"]
    assert [s["kind"] for s in sels] == ["face", "face", "edge"] and sels[1]["geom"]["area"] > 0 and r.json()["edited"] is False
    assert events(service, slug) == []
    # remove one
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [sels[1], sels[2]]}).json()
    assert [s["id"] for s in r["selections"]] == [3, 2]
    # empty list = whole part
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": []}).json()
    assert r["selections"] == [] and r["description"] == ["general comment (no selection)"]
    # send it, Claude reads it, the user then edits the selection: unread + edited again
    service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "face", "id": 2}]})
    service.post(f"/api/projects/{slug}/batches/send", json={})
    assert [e["type"] for e in events(service, slug)] == ["batch"]
    service.post("/api/comments/seen", json={"ids": [d["id"]]})
    assert events(service, slug) == []
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "face", "id": 2}]}).json()
    assert r["edited"] is False                      # identical selection: nothing changed
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "face", "id": 2}, {"kind": "face", "id": 4}]}).json()
    assert r["edited"] is True and r["seen_by_claude"] is False
    assert [e["type"] for e in events(service, slug)] == ["batch"]
    # a bad pick is a 400
    assert service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "face", "id": 9999}]}).status_code == 400
    assert service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "part", "instance": 99999}]}).status_code == 400
    # rebuild: the edited selections are re-anchored
    r = service.post(f"/api/projects/{slug}/versions", json={"source": TALL, "message": "v2"})
    v2 = r.json()["version"]["id"]
    c = [x for x in service.get(f"/api/projects/{slug}/parts/{service.get(f'/api/projects/{slug}').json()['parts'][0]['slug']}/comments?version={v2}&status=open").json() if x["id"] == d["id"]][0]
    assert len(c["selections"]) == 2 and c["match"] in ("exact", "moved", "weak")
    # the unversioned view (assembly) also returns the newest anchors
    c2 = [x for x in service.get(f"/api/projects/{slug}/comments?all=1&status=open").json() if x["id"] == d["id"]][0]
    assert len(c2["selections"]) == 2


def test_patch_part_and_instance_selections(appmod, service):
    slug, vid = mkproject(service, "Sel parts")
    part = service.get(f"/api/projects/{slug}").json()["parts"][0]["slug"]
    insts = service.get(f"/api/projects/{slug}/assembly").json()["instances"]
    if not insts:
        insts = [service.post(f"/api/projects/{slug}/assembly/instances", json={"part": part}).json()]
    other = service.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, "name": "Second"}).json()
    d = draft(service, slug, vid, "asm", instance_id=insts[0]["id"], world_point=[0, 0, 20])
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [d["selections"][0], {"kind": "part", "instance": other["id"]}]})
    assert r.status_code == 200, r.text
    s = r.json()["selections"]
    assert s[1]["kind"] == "part" and s[1]["instance"] == other["id"] and s[1]["instanceName"] == other["name"] and s[1]["geom"]["size"] == [20, 20, 20]
    r = service.patch(f"/api/comments/{d['id']}", json={"selections": [{"kind": "part"}]})
    assert r.status_code == 200 and r.json()["selections"][0]["kind"] == "part"
    # only the user's own comments can get new selections
    cl = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "x", "author": "claude", "selections": []}).json()
    assert service.patch(f"/api/comments/{cl['id']}", json={"selections": []}).status_code == 400
