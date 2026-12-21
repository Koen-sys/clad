"""Whole-part selections: {kind: "part"} in comments, messages, batches and re-anchoring."""
from conftest import BOX, PNG_URL

TALL = BOX.replace("size = 20", "size = 30")


def mk(service, name):
    slug = service.post("/api/projects", json={"name": name}).json()["slug"]
    vid = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    inst = service.get(f"/api/projects/{slug}/assembly").json()["instances"]
    if not inst:
        part = service.get(f"/api/projects/{slug}").json()["parts"][0]["slug"]
        inst = [service.post(f"/api/projects/{slug}/assembly/instances", json={"part": part}).json()]
    inst = inst[0]
    return slug, vid, inst


def test_part_comment_in_part_view(service):
    slug, vid, _ = mk(service, "Partsel part view")
    r = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "rounder", "selections": [{"kind": "part"}]})
    assert r.status_code == 201, r.text
    c = r.json()
    s = c["selections"][0]
    assert s["kind"] == "part" and s["geom"]["size"] == [20, 20, 20] and s["part"] and c["match"] == "exact"
    assert c["description"][0].startswith("part: ") and "size [20, 20, 20]" in c["description"][0]
    assert "volume" in c["description"][0]


def test_part_comment_in_assembly_carries_instance(service):
    slug, vid, inst = mk(service, "Partsel asm")
    r = service.post(f"/api/projects/{slug}/comments", json={
        "version_id": vid, "text": "move", "selections": [{"kind": "part", "instance": inst["id"]}],
        "instance_id": inst["id"], "world_point": [0, 0, 20], "draft": True, "snapshot": PNG_URL})
    assert r.status_code == 201, r.text
    c = r.json()
    d = c["description"][0]
    assert f"instance #{inst['id']} {inst['name']}" in d and "world bbox" in d and "size [20, 20, 20]" in d
    # a bad instance is rejected
    bad = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "x", "selections": [{"kind": "part", "instance": 99999}]})
    assert bad.status_code == 400
    # batch items and events carry the description
    b = service.post(f"/api/projects/{slug}/batches/send", json={}).json()
    assert b["comments"][0]["description"][0] == d


def test_part_message_and_multi_select(service):
    slug, vid, inst = mk(service, "Partsel msg")
    sels = [{"kind": "part", "instance": inst["id"]}, {"kind": "face", "id": 1}]
    m = service.post(f"/api/projects/{slug}/messages", json={"text": "look", "version_id": vid, "selections": sels}).json()
    assert m["selections"][0]["kind"] == "part" and m["description"][0].startswith("part: ") and m["description"][1].startswith("face #1")


def test_part_anchor_follows_new_version(service):
    slug, vid, _ = mk(service, "Partsel reanchor")
    cid = service.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "c", "selections": [{"kind": "part"}]}).json()["id"]
    v2 = service.post(f"/api/projects/{slug}/versions", json={"source": TALL, "message": "v2"}).json()["version"]["id"]
    c = [x for x in service.get(f"/api/projects/{slug}/comments?version={v2}").json() if x["id"] == cid][0]
    assert c["match"] == "exact" and c["selections"][0]["geom"]["size"] == [30, 30, 30]
