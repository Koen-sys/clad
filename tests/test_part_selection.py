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


CYL = "from build123d import *\nr = 5\npart = Cylinder(r, 40, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"


def two_parts(service, name):
    slug, vid, box = mk(service, name)
    boxpart = service.get(f"/api/projects/{slug}").json()["parts"][0]["slug"]
    cyl = service.post(f"/api/projects/{slug}/parts", json={"name": "Rod"}).json()["slug"]
    cvid = service.post(f"/api/projects/{slug}/parts/{cyl}/versions", json={"source": CYL, "message": "v1"}).json()["version"]["id"]
    insts = service.get(f"/api/projects/{slug}/assembly").json()["instances"]
    rod = next((i for i in insts if i["part"] == cyl), None) or \
        service.post(f"/api/projects/{slug}/assembly/instances", json={"part": cyl}).json()
    faces = service.get(f"/api/versions/{cvid}/mesh").json()["faces"]
    side = next(f["id"] for f in faces if f["type"] == "CYLINDER")
    return slug, vid, box, boxpart, cyl, cvid, rod, side


def rebuild(service, slug, part, source):
    r = service.post(f"/api/projects/{slug}/parts/{part}/versions", json={"source": source, "message": "v"})
    assert r.status_code == 201, r.text
    return r.json()


def comment(service, slug, boxpart, cid):
    return [x for x in service.get(f"/api/projects/{slug}/parts/{boxpart}/comments").json() if x["id"] == cid][0]


def mixed(service, slug, vid, box, rod, side, sels=None):
    r = service.post(f"/api/projects/{slug}/comments", json={
        "version_id": vid, "text": "fit these", "instance_id": box["id"],
        "selections": sels or [{"kind": "face", "id": 1, "instance": box["id"]}, {"kind": "face", "id": side, "instance": rod["id"]},
                               {"kind": "part", "instance": rod["id"]}]})
    assert r.status_code == 201, r.text
    return r.json()


def test_mixed_comment_uses_each_parts_geometry(service):
    slug, vid, box, boxpart, cyl, cvid, rod, side = two_parts(service, "Mixed create")
    c = mixed(service, slug, vid, box, rod, side)
    home, far, whole = c["selections"]
    assert "instance" not in home and "part" not in home and home["geom"]["type"] == "PLANE"
    assert far["geom"]["type"] == "CYLINDER" and far["geom"]["radius"] == 5 and far["part"] == cyl and far["partName"] == "Rod"
    assert far["instance"] == rod["id"] and far["instanceName"] == rod["name"] and "version_id" not in far
    assert whole["geom"]["size"][2] == 40 and c["match"] == "exact"
    assert c["description"][1].startswith(f"on Rod (instance #{rod['id']} {rod['name']}): face #{side} cylinder")
    for bad in ({"instance": 99999, "id": 0}, {"instance": rod["id"], "id": -1}, {"instance": rod["id"], "id": 999}):
        r = service.post(f"/api/projects/{slug}/comments",
                         json={"version_id": vid, "text": "x", "instance_id": box["id"], "selections": [{"kind": "face", **bad}]})
        assert r.status_code == 400, (bad, r.text)


def test_mixed_comment_follows_rebuilds(service):
    slug, vid, box, boxpart, cyl, cvid, rod, side = two_parts(service, "Mixed rebuild")
    cid = mixed(service, slug, vid, box, rod, side)["id"]
    built = rebuild(service, slug, cyl, CYL.replace("r = 5", "r = 5.5"))      # the foreign part: its pick follows
    assert str(cid) in built["anchors"]
    c = comment(service, slug, boxpart, cid)
    home, far, whole = c["selections"]
    assert far["geom"]["radius"] == 5.5 and far["anchor"] == c["match"] != "lost" and home["geom"]["type"] == "PLANE"
    rebuild(service, slug, boxpart, TALL)                                      # the home part: the foreign pick is left alone
    c = comment(service, slug, boxpart, cid)
    assert c["selections"][1] == far and c["selections"][0]["geom"]["type"] == "PLANE"
    # the foreign face disappears: last geometry is kept, and rebuilding the home part does not forget the loss
    rebuild(service, slug, cyl, BOX.replace("size = 20", "size = 200"))
    assert comment(service, slug, boxpart, cid)["match"] == "lost"
    rebuild(service, slug, boxpart, BOX)
    c = comment(service, slug, boxpart, cid)
    home, far, whole = c["selections"]
    assert c["match"] == "lost" and far["lostFrom"] == side and far["geom"]["radius"] == 5.5
    assert home["id"] is not None and "lostFrom" not in whole


def test_patch_and_message_with_foreign_pick(service):
    slug, vid, box, boxpart, cyl, cvid, rod, side = two_parts(service, "Mixed patch")
    c = mixed(service, slug, vid, box, rod, side, [{"kind": "face", "id": 1}])
    pick = {"kind": "face", "id": side, "instance": rod["id"], "version_id": cvid}
    r = service.patch(f"/api/comments/{c['id']}", json={"selections": c["selections"] + [pick]})
    assert r.status_code == 200, r.text
    far = r.json()["selections"][1]
    assert far["geom"]["type"] == "CYLINDER" and far["part"] == cyl and "version_id" not in far
    r = service.patch(f"/api/comments/{c['id']}", json={"selections": r.json()["selections"]})
    assert r.json()["selections"][1] == far
    # picked on an older version of the foreign part: carried to its latest mesh
    rebuild(service, slug, cyl, CYL.replace("r = 5", "r = 5.5"))
    r = service.post(f"/api/projects/{slug}/messages", json={"text": "look", "version_id": vid,
                     "selections": [{"kind": "face", "id": 1}, pick, {"kind": "point", "id": side, "point": [5, 0, 20], "instance": rod["id"]}]})
    assert r.status_code == 201, r.text
    home, far, point = r.json()["selections"]
    assert home["geom"]["type"] == "PLANE" and far["geom"]["radius"] == 5.5 and "version_id" not in far
    assert point["geom"]["type"] == "CYLINDER" and r.json()["description"][2].startswith("on Rod (instance #")
