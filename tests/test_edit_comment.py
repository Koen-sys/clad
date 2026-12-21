"""Editing a sent comment makes Claude read it again; editing a draft does not."""
from conftest import PNG_URL
from test_batches import draft, events, mkproject


def test_editing_a_sent_comment_is_unread_again_and_marked(appmod, service):
    slug, vid = mkproject(service, "Edit sent")
    # a draft: editing it is invisible to Claude
    d = draft(service, slug, vid, "first")
    r = service.patch(f"/api/comments/{d['id']}", json={"text": "first, better"}).json()
    assert r["edited"] is False and events(service, slug) == []
    # an old-style immediate comment, picked up by Claude
    c = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "make it taller",
                     "selections": [{"kind": "face", "id": 1}], "snapshot": PNG_URL}).json()
    assert [e["id"] for e in events(service, slug)] == [c["id"]] and "(edited)" not in events(service, slug)[0]["text"]
    assert service.post("/api/comments/seen", json={"ids": [c["id"]]}).status_code == 200
    assert events(service, slug) == []
    # same text again: nothing changes
    assert service.patch(f"/api/comments/{c['id']}", json={"text": "make it taller"}).json()["edited"] is False
    assert events(service, slug) == []
    # a real edit: unread again, marked edited, selections untouched
    r = service.patch(f"/api/comments/{c['id']}", json={"text": "make it much taller"}).json()
    assert r["edited"] is True and r["seen_by_claude"] is False and r["selections"][0]["id"] == 1
    ev = events(service, slug)
    assert [e["id"] for e in ev] == [c["id"]] and ev[0]["text"].startswith("(edited) make it much taller")
    # replies by Claude or a status change do not count as edits
    service.post("/api/comments/seen", json={"ids": [c["id"]]})
    service.patch(f"/api/comments/{c['id']}", json={"status": "resolved"})
    assert events(service, slug) == []
