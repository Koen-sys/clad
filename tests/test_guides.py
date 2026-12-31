"""Contract 50: assembly guides (server/guides.py)."""
import json

import numpy as np
import pytest
from starlette.testclient import TestClient

from conftest import new_user
from server import designeraccess, guides
from test_mates import build, faces, face_at

H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {
    "base": H + "part = Box(60, 60, 10, align=MIN) - Cylinder(1.5, 10, align=MIN)\n",
    "screw": H + "part = Cylinder(1.5, 10, align=MIN) + Pos(0, 0, 10) * Cylinder(3, 3, align=MIN)\n",
    "lid": H + "part = Box(30, 30, 4, align=MIN)\n",
    "block": H + "part = Box(6, 6, 6, align=MIN)\n",
    "wall": H + "part = Box(2, 20, 20, align=MIN)\n",
}
AT = {"Base": ("base", (0, 0, 0)), "Screw": ("screw", (0, 0, 0)), "Lid": ("lid", (0, 0, 30)),
      "Block": ("block", (10, 20, 10)), "Wall": ("wall", (20, 20, 10))}


@pytest.fixture(scope="module")
def rig(admin, service):
    slug = admin.post("/api/projects", json={"name": "Guide Rig"}).json()["slug"]
    vids = {}
    for part, src in PARTS.items():
        admin.post(f"/api/projects/{slug}/parts", json={"name": part})
        vids[part] = build(admin, slug, src, part)
    ids = {}
    for name, (part, at) in AT.items():
        r = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, "name": name, "at": list(at)})
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    fb, fs = faces(admin, vids["base"]), faces(admin, vids["screw"])
    r = service.post(f"/api/projects/{slug}/mates", json={           # the screw's head sits on the base: comes from +Z
        "type": "fastened", "a": f"{ids['Base']}:face:{face_at(fb, 2, 10, 1)}", "b": f"{ids['Screw']}:face:{face_at(fs, 2, 10, -1)}",
        "flip": False})
    assert r.status_code == 201, r.text
    at = {i["id"]: i["at"] for i in admin.get(f"/api/projects/{slug}/assembly").json()["instances"]}
    assert at[ids["Screw"]] == pytest.approx([0, 0, 0], abs=1e-3)
    return {"slug": slug, "ids": ids, "base": f"/api/projects/{slug}/guides", "mate": r.json()["mate"]["id"]}


def steps_of(rig):
    i = rig["ids"]
    return [{"text": "Start with the base and its wall", "add": [i["Base"], i["Wall"]]},
            {"text": "Put the lid on", "add": [i["Lid"]], "move": {"from": [0, 0, 40]}},
            {"text": "Fit the screw", "fasteners": [{"inst": i["Screw"], "tool": "2.5 mm hex key", "torque": "1.2 Nm"}]},
            {"text": "Push the block to the wall side", "add": [i["Block"]], "move": {"from": [30, 0, 0]}}]


@pytest.fixture(scope="module")
def guide(service, rig):
    r = service.post(rig["base"], json={"title": "Put it together", "steps": steps_of(rig)})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_posts_a_card(admin, rig, guide):
    assert guide["steps"] == 4 and guide["instances"] == 5
    msgs = admin.get(f"/api/projects/{rig['slug']}/messages").json()
    card = [m for m in msgs if m["kind"] == "guide"]
    assert len(card) == 1 and card[0]["text"] == "Put it together" and card[0]["guide"] == {"id": guide["id"], "steps": 4}
    assert card[0]["id"] == guide["message_id"]
    assert admin.get(rig["base"]).json()[0]["title"] == "Put it together"


def test_resolved_steps_and_auto_direction(admin, rig, guide):
    i = rig["ids"]
    g = admin.get(f"{rig['base']}/{guide['id']}").json()
    assert [s["add"] for s in g["steps"]] == [[i["Base"], i["Wall"]], [i["Lid"]], [i["Screw"]], [i["Block"]]]
    screw = g["steps"][2]["moves"][0]
    assert screw["inst"] == i["Screw"] and screw["offset"][:2] == pytest.approx([0, 0], abs=1e-3) and screw["offset"][2] >= 30
    assert g["steps"][1]["moves"][0]["offset"] == [0, 0, 40]
    wall = g["steps"][0]["moves"][1]                              # no mate: away from what is there, along one axis
    assert wall["inst"] == i["Wall"] and sorted(map(abs, wall["offset"]))[:2] == [0, 0]
    assert g["steps"][3]["moves"][0]["offset"] == [30, 0, 0]
    assert g["context"] == [] and g["steps"][2]["fasteners"][0]["tool"] == "2.5 mm hex key"


def test_direction_from_slider_concentric_and_along(admin, service):
    slug = admin.post("/api/projects", json={"name": "Guide Axes"}).json()["slug"]
    vids = {}
    for part, src in (("rail", H + "part = Box(100, 10, 10, align=MIN)\n"), ("car", H + "part = Box(20, 20, 10, align=MIN)\n"),
                      ("pin", H + "part = Cylinder(3, 20, align=MIN)\n")):
        admin.post(f"/api/projects/{slug}/parts", json={"name": part})
        vids[part] = build(admin, slug, src, part)
    ids = [admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": p, "at": at}).json()["id"]
           for p, at in (("rail", [0, 0, 0]), ("car", [20, 0, 10]), ("pin", [0, 60, 0]))]
    rail, car, pin = ids
    r = service.post(f"/api/projects/{slug}/mates", json={"type": "slider", "a": f"{rail}:frame:0,0,10:1,0,0",
                                                          "b": f"{car}:frame:0,0,0:-1,0,0", "value": "20"})
    assert r.status_code == 201, r.text
    side = face_at(faces(admin, vids["rail"]), 0, 50, 1)
    url = f"/api/projects/{slug}/guides"
    r = service.post(url, json={"title": "Axes", "instances": ids, "steps": [
        {"text": "Slide on", "add": [car]},
        {"text": "Pin from the end", "add": [pin], "move": {"along": f"inst:{rail} face:{side}", "distance": 25}}]})
    assert r.status_code == 201, r.text
    g = admin.get(f"{url}/{r.json()['id']}").json()
    off = g["steps"][0]["moves"][0]["offset"]                      # along the rail, off the nearer end, clear of it
    assert off[1:] == pytest.approx([0, 0], abs=1e-3) and off[0] >= 40
    assert g["steps"][1]["moves"][0]["offset"] == pytest.approx([25, 0, 0], abs=1e-3)
    # the context of a guide about the carriage alone is the rail it is mounted on
    r = service.post(url, json={"title": "Car", "steps": [{"text": "Slide on", "add": [car]}]})
    g = admin.get(f"{url}/{r.json()['id']}").json()
    assert g["instances"] == [car] and g["context"] == [rail]


def test_from_message(admin, service, rig):
    i, s = rig["ids"], rig["slug"]
    mid = admin.post(f"/api/projects/{s}/messages", json={"text": "how do I assemble these?"}).json()["id"]
    r = service.post(rig["base"], json={"title": "x", "from_message": mid, "steps": [{"text": "a"}]})
    assert r.status_code == 400 and "no selection" in r.text
    with __import__("server.app").app.db() as con:
        con.execute("UPDATE messages SET selections=? WHERE id=?",
                    (json.dumps([{"kind": "part", "instance": i["Lid"]}]), mid))
    r = service.post(rig["base"], json={"title": "From message", "from_message": mid, "steps": [{"text": "a", "add": [i["Lid"]]}]})
    assert r.status_code == 201 and r.json()["instances"] == 1, r.text
    assert service.delete(f"{rig['base']}/{r.json()['id']}").status_code == 204


@pytest.mark.parametrize("change,words", [
    (lambda st, i: st[0].update(add=[999999]), "999999"),
    (lambda st, i: st[1].update(add=[i["Base"]]), "added twice"),
    (lambda st, i: st[0].update(colour="red"), "unknown field colour"),
    (lambda st, i: st[0].pop("text"), "text needed"),
    (lambda st, i: st[1].update(move={"from": [1, 0, 0], "mate": 1}), "only one of"),
    (lambda st, i: st[1].update(move={"mate": 999999}), "no mate #999999"),
    (lambda st, i: st[1].update(move={"along": f"inst:{i['Base']} face:999"}), "move.along"),
])
def test_validation(service, rig, change, words):
    st = steps_of(rig)
    change(st, rig["ids"])
    r = service.post(rig["base"], json={"title": "bad", "steps": st})
    assert r.status_code == 400 and words in r.text, r.text
    assert len(r.text) < 1700


def test_outside_the_guide_is_refused(service, rig):
    i = rig["ids"]
    r = service.post(rig["base"], json={"title": "bad", "instances": [i["Base"]], "steps": [{"text": "a", "add": [i["Lid"]]}]})
    assert r.status_code == 400 and "not among" in r.text


def test_check_reports_blocked_path_and_unreachable_screw(service, rig, guide):
    i = rig["ids"]
    out = service.get(f"{rig['base']}/{guide['id']}/check").json()["text"]
    assert f"#{i['Block']} Block collides with #{i['Wall']} Wall" in out, out
    assert f"screw #{i['Screw']} Screw not reachable from +Z (blocked by #{i['Lid']} Lid)" in out, out
    assert len(out) <= 1500
    # without the lid and the wall in the way there is nothing to report
    r = service.post(rig["base"], json={"title": "fine", "instances": [i["Base"], i["Screw"]],
                                        "steps": [{"text": "screw", "fasteners": [{"inst": i["Screw"], "tool": "key"}]}]})
    out = service.get(f"{rig['base']}/{r.json()['id']}/check").json()["text"]
    assert out.endswith("no problems found"), out
    service.delete(f"{rig['base']}/{r.json()['id']}")


def test_parts_moving_together_do_not_collide(admin, service, rig):
    s = rig["slug"]
    two = [admin.post(f"/api/projects/{s}/assembly/instances", json={"part": "block", "name": n, "at": [x, -20, 10]}).json()["id"]
           for n, x in (("T1", -20), ("T2", -12))]
    g = service.post(rig["base"], json={"title": "pair", "steps": [{"text": "a", "add": two, "move": {"from": [20, 0, 0]}}]}).json()
    out = service.get(f"{rig['base']}/{g['id']}/check").json()["text"]
    assert out.endswith("no problems found"), out
    service.delete(f"{rig['base']}/{g['id']}")
    for n in two:
        admin.delete(f"/api/projects/{s}/assembly/instances/{n}")


def test_reach_is_a_straight_line():
    screw = np.array([[x, y, z] for x in (-3, 3) for y in (-3, 3) for z in (0, 3)], float)
    plate = lambda z, x=0.0: np.array([[[x - 5, -5, z], [x + 5, -5, z], [x + 5, 5, z]],     # noqa: E731
                                       [[x - 5, -5, z], [x + 5, 5, z], [x - 5, 5, z]]], float)
    up = np.array([0, 0, 1.0])
    assert guides.reach(screw, up, [(1, plate(20))]) == 1
    assert guides.reach(screw, up, [(1, plate(20, x=20))]) is None
    assert guides.reach(screw, up, [(1, plate(-5))]) is None            # behind the screw
    assert guides.reach(screw, up, [(1, plate(200))]) is None           # beyond the tool


def test_update_missing_part_and_delete(admin, service, rig):
    i, s = rig["ids"], rig["slug"]
    extra = admin.post(f"/api/projects/{s}/assembly/instances", json={"part": "block", "name": "Extra", "at": [-20, -20, 10]}).json()["id"]
    g = service.post(rig["base"], json={"title": "t", "steps": [{"text": "a", "add": [extra]}]}).json()
    url = f"{rig['base']}/{g['id']}"
    r = service.patch(url, json={"title": "new title", "steps": [{"text": "a", "add": [extra]}, {"text": "b", "add": [i["Lid"]]}]})
    assert r.status_code == 200 and r.json()["steps"] == 2 and r.json()["instances"] == 2, r.text
    card = [m for m in admin.get(f"/api/projects/{s}/messages").json() if m["id"] == g["message_id"]][0]
    assert card["text"] == "new title" and card["guide"]["steps"] == 2
    admin.delete(f"/api/projects/{s}/assembly/instances/{extra}")
    res = admin.get(url).json()
    assert res["steps"][0]["missing"] == [extra] and res["steps"][0]["moves"] == [] and res["instances"] == [i["Lid"]]
    assert "missing" in service.get(url + "/check").json()["text"]
    assert admin.delete(url).status_code == 204                      # the user may delete
    assert admin.get(url).status_code == 404
    assert not [m for m in admin.get(f"/api/projects/{s}/messages").json() if m["id"] == g["message_id"]]


def test_access(appmod, admin, rig, guide):
    url = f"{rig['base']}/{guide['id']}"
    assert admin.post(rig["base"], json={"title": "t", "steps": [{"text": "a"}]}).status_code == 403
    assert admin.patch(url, json={"title": "x"}).status_code == 403
    other = new_user(appmod, "guide-other@example.com")
    for method, path in (("get", rig["base"]), ("get", url), ("get", url + "/check"), ("delete", url)):
        assert getattr(other, method)(path).status_code == 404, path
    assert TestClient(appmod.app).get(url).status_code == 401
    # a guide of another project is not reachable through my own
    mine = other.post("/api/projects", json={"name": "Mine"}).json()["slug"]
    assert other.get(f"/api/projects/{mine}/guides/{guide['id']}").status_code == 404
    assert other.delete(f"/api/projects/{mine}/guides/{guide['id']}").status_code == 404
    # the designer container: host projects only
    designer = TestClient(appmod.app, headers={"Authorization": "Bearer " + (appmod.DATA / "designer.token").read_text().strip()})
    assert designer.get(url).status_code == 200
    assert designer.get(f"/api/projects/{mine}/guides").status_code == 404
    assert designeraccess.match("DELETE", url) is not None


def test_export_import_remaps_ids(admin, service, rig, guide):
    i = rig["ids"]
    st = steps_of(rig)
    st[1] = {"text": "Put the lid on", "add": [i["Lid"]], "move": {"along": f"inst:{i['Base']} face:0"},
             "camera": {"view": "top", "target": [i["Lid"]]}}
    st[2]["move"] = {"mate": rig["mate"]}
    g = service.post(rig["base"], json={"title": "To travel", "steps": st}).json()
    data = admin.get(f"/api/projects/{rig['slug']}/export").content
    r = admin.post("/api/projects/import", content=data, headers={"content-type": "application/zip"})
    assert r.status_code in (200, 201), r.text
    slug = r.json()["project"]["slug"]
    mine = [x for x in admin.get(f"/api/projects/{slug}/guides").json() if x["title"] == "To travel"][0]
    a = admin.get(f"{rig['base']}/{g['id']}").json()
    b = admin.get(f"/api/projects/{slug}/guides/{mine['id']}").json()

    def named(x):
        return [([x["names"][str(n)] for n in s["add"]], [(x["names"][str(m["inst"])], m["offset"]) for m in s["moves"]],
                 [x["names"][str(n)] for n in s["camera"]["target"]], s["missing"]) for s in x["steps"]]

    assert named(a) == named(b) and set(a["instances"]).isdisjoint(b["instances"])
    raw = admin.get(f"/api/projects/{slug}/guides/{mine['id']}?raw=1").json()
    new = {v: int(k) for k, v in b["names"].items()}
    assert raw["steps"][1]["move"]["along"] == f"inst:{new['Base']} face:0"
    mates_ = admin.get(f"/api/projects/{slug}/mates").json()["mates"]
    assert raw["steps"][2]["move"]["mate"] == mates_[0]["id"] != rig["mate"]
    card = [m for m in admin.get(f"/api/projects/{slug}/messages").json() if m["id"] == mine["message_id"]][0]
    assert card["kind"] == "guide" and card["guide"]["id"] == mine["id"]
    admin.delete(f"/api/projects/{slug}")


def test_designer_tools(appmod, rig):
    from server import designer
    with appmod.db() as con:
        pid = appmod.project_row(con, rig["slug"])["id"]
    i = rig["ids"]
    text, err = designer.run_tool(pid, "guide_create", {"title": "Tool made", "steps": [{"text": "a", "add": [i["Lid"]]}]})
    assert not err and "guide_check" in text, text
    gid = int(text.split("#")[1].split()[0])
    assert "Tool made" in designer.run_tool(pid, "guide_list", {})[0]
    assert json.loads(designer.run_tool(pid, "guide_get", {"id": gid})[0])["instances"] == [i["Lid"]]
    assert not designer.run_tool(pid, "guide_update", {"id": gid, "title": "Renamed"})[1]
    assert "checked" in designer.run_tool(pid, "guide_check", {"id": gid})[0]
    assert not designer.run_tool(pid, "guide_delete", {"id": gid})[1]
    text, err = designer.run_tool(pid, "guide_get", {"id": gid})
    assert err and "no guide" in text
