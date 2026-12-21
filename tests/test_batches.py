"""Contract 8: draft comments and edit batches."""
import sqlite3
import time

import pytest

from conftest import BOX, FakeClient, PNG_URL, new_user, text_msg, tool_msg


def mkproject(service, name):
    slug = service.post("/api/projects", json={"name": name}).json()["slug"]
    vid = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    return slug, vid


def draft(client, slug, vid, text, **kw):
    r = client.post(f"/api/projects/{slug}/comments",
                    json={"version_id": vid, "text": text, "selections": [{"kind": "face", "id": 1}], "draft": True,
                          "snapshot": PNG_URL, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def events(service, slug):
    return service.get(f"/api/wait?project={slug}&timeout=0").json()["events"]


def test_drafts_are_hidden_from_wait_comments_and_counts(appmod, service):
    slug, vid = mkproject(service, "Batch hidden")
    d = draft(service, slug, vid, "make it taller")
    assert d["status"] == "draft" and d["draft"] is True and d["snapshot"]
    assert events(service, slug) == []
    assert service.get(f"/api/projects/{slug}/comments").json() == []
    assert service.get(f"/api/projects/{slug}/comments?all=1&status=open").json() == []
    assert [c["id"] for c in service.get(f"/api/projects/{slug}/comments?status=draft").json()] == [d["id"]]
    # edit and delete work through the normal endpoints
    assert service.patch(f"/api/comments/{d['id']}", json={"text": "make it much taller"}).json()["text"] == "make it much taller"
    d2 = draft(service, slug, vid, "second")
    assert service.delete(f"/api/comments/{d2['id']}").status_code == 204
    assert [c["id"] for c in service.get(f"/api/projects/{slug}/comments?status=draft").json()] == [d["id"]]


def test_send_batch_one_wakeup_one_chat_message_and_subsets(appmod, service):
    slug, vid = mkproject(service, "Batch send")
    ids = [draft(service, slug, vid, f"edit {i}")["id"] for i in range(3)]
    before = len(service.get(f"/api/projects/{slug}/messages").json())
    # subset
    r = service.post(f"/api/projects/{slug}/batches/send", json={"comment_ids": ids[:1]})
    assert r.status_code == 201 and r.json()["total"] == 1
    assert service.get(f"/api/projects/{slug}/comments?status=draft").json().__len__() == 2
    first_batch = r.json()["id"]
    ev = events(service, slug)
    assert [e["type"] for e in ev] == ["batch"] and ev[0]["comment_ids"] == ids[:1]
    # the rest with a note
    r = service.post(f"/api/projects/{slug}/batches/send", json={"note": "keep it printable"})
    b = r.json()
    assert b["total"] == 2 and b["note"] == "keep it printable" and b["id"] != first_batch
    ev = events(service, slug)
    assert sorted(e["id"] for e in ev) == sorted([first_batch, b["id"]]) and all(e["type"] == "batch" for e in ev)
    msgs = service.get(f"/api/projects/{slug}/messages").json()
    assert len(msgs) - before == 2                                  # exactly one chat message per batch
    last = msgs[-1]
    assert last["text"].startswith("Sent 2 edits") and "keep it printable" in last["text"] and last["batch_id"] == b["id"]
    assert service.post(f"/api/projects/{slug}/batches/send", json={}).status_code == 400   # nothing left
    # listing and getting
    assert [x["id"] for x in service.get(f"/api/projects/{slug}/batches").json()] == [first_batch, b["id"]]
    assert service.get(f"/api/projects/{slug}/batches/{b['id']}").json()["comments"][0]["status"] == "open"
    # clad inbox / comments: batch comments are visible and open now
    assert {c["id"] for c in service.get(f"/api/projects/{slug}/comments?all=1&status=open").json()} == set(ids)


def test_batch_progress_and_completion(appmod, service):
    slug, vid = mkproject(service, "Batch progress")
    ids = [draft(service, slug, vid, f"e{i}")["id"] for i in range(2)]
    bid = service.post(f"/api/projects/{slug}/batches/send", json={}).json()["id"]
    assert service.get(f"/api/projects/{slug}/batches/{bid}").json()["done"] == 0
    service.post("/api/comments/seen", json={"ids": ids})
    assert events(service, slug) == []                              # picked up: no more wake-ups
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX.replace("20", "22"), "message": "v2", "addresses": ids[:1]})
    assert r.status_code == 201, r.text
    b = service.get(f"/api/projects/{slug}/batches/{bid}").json()
    assert (b["done"], b["total"], b["status"]) == (1, 2, "open")
    service.patch(f"/api/comments/{ids[1]}", json={"status": "resolved"})
    b = service.get(f"/api/projects/{slug}/batches/{bid}").json()
    assert (b["done"], b["total"], b["status"]) == (2, 2, "done")


def test_old_style_comment_is_immediate(appmod, service):
    slug, vid = mkproject(service, "Batch old")
    c = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "now", "selections": []}).json()
    assert c["status"] == "open" and c["batch_id"] is None
    ev = events(service, slug)
    assert [(e["type"], e["id"]) for e in ev] == [("comment", c["id"])]


def test_drafts_are_reanchored_after_a_build(appmod, service):
    slug, vid = mkproject(service, "Batch anchor")
    d = draft(service, slug, vid, "top face")
    v2 = service.post(f"/api/projects/{slug}/versions", json={"source": BOX.replace("20", "24"), "message": "v2"}).json()["version"]["id"]
    got = [c for c in service.get(f"/api/projects/{slug}/comments?status=draft&version={v2}").json() if c["id"] == d["id"]][0]
    assert got["match"] in ("exact", "moved", "weak") and got["selections"]


def test_migration_is_idempotent(appmod):
    from server import batches
    with appmod.db() as con:
        batches.migrate(con)
        batches.migrate(con)
        cols = [r[1] for r in con.execute("PRAGMA table_info(comments)")]
        assert cols.count("batch_id") == 1
        assert [r[1] for r in con.execute("PRAGMA table_info(batches)")][:6] == ["id", "project_id", "created", "sent", "note", "status"]


def test_builtin_designer_no_run_on_draft_one_run_per_batch(appmod, admin, monkeypatch):
    from server import designer, keys
    holder = {"client": FakeClient([])}
    monkeypatch.setattr(keys, "make_client", lambda key: holder["client"])
    u = new_user(appmod, f"b{int(time.time() * 1000) % 10**9}@example.com")
    assert u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "z" * 40, "model": "claude-opus-5-5"}).status_code == 200
    holder["client"] = FakeClient([tool_msg("build_part", {"part": "cube", "code": BOX, "message": "cube"}), text_msg("Built.")])
    p = u.post("/api/projects/generate", data={"prompt": "a cube"}).json()
    assert designer.wait_idle(p["id"], 120)
    slug = p["slug"]
    vid = u.get(f"/api/projects/{slug}/parts/cube").json()["latest"]["id"]
    con = sqlite3.connect(appmod.DB_PATH)
    runs = lambda: con.execute("SELECT COUNT(*) FROM designer_runs").fetchone()[0]
    base = runs()
    holder["client"] = FakeClient([text_msg("Acknowledged the batch.")])
    ids = [draft(u, slug, vid, f"edit number {i}")["id"] for i in range(3)]
    assert designer.wait_idle(p["id"], 30)
    assert runs() == base and holder["client"].calls == []          # drafts start no run
    r = u.post(f"/api/projects/{slug}/batches/send", json={"note": "general remark"})
    assert r.status_code == 201, r.text
    assert designer.wait_idle(p["id"], 60)
    assert runs() == base + 1 and len(holder["client"].calls) == 1  # exactly one run
    text = holder["client"].calls[0]["messages"][0]["content"][-1]["text"]
    assert all(f"edit number {i}" in text for i in range(3)) and "general remark" in text
    # drafts made later are not part of the context of the next run
    d = draft(u, slug, vid, "SECRET DRAFT")
    holder["client"] = FakeClient([text_msg("ok")])
    u.post(f"/api/projects/{slug}/messages", json={"text": "hello"})
    assert designer.wait_idle(p["id"], 60)
    assert "SECRET DRAFT" not in holder["client"].calls[0]["messages"][0]["content"][-1]["text"]
