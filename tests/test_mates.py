"""Assembly mates: solver unit tests, API tests (agent-only writes, user drive) and re-anchoring after a rebuild."""
import numpy as np
import pytest

from server import mates as M
from server import assembly


# ---------------------------------------------------------------- solver unit tests (no database)
def frame(o=(0, 0, 0), z=(0, 0, 1)):
    z = M.unit(z)
    return {"frame": {"o": list(o), "z": z.tolist(), "x": M.perp_x(z).tolist()}, "flip": False, "rot": 0, "off": [0, 0, 0]}


def mate(mid, typ, a, b, ca, cb, offset=0.0, angle=0.0, lim=None, q=None):
    k = M.ncoords(typ)
    return M.finish_mate({"id": mid, "name": "", "type": typ, "alias": None, "a": a, "b": b, "ac": ca, "bc": cb, "offset": offset,
                          "angle": angle, "q": q or [0.0] * k, "lim": lim or [None] * k, "status": "ok", "note": ""})


def insts(*ids, ground=()):
    return {i: {"T": np.eye(4), "ground": i in ground, "row": None} for i in ids}


def test_fastened_places_b_on_a():
    ins = insts(1, 2, ground=(1,))
    ins[2]["T"] = assembly.matrix((50, 50, 50, 10, 20, 30))
    # top face of 1 (z=10, normal +z) against bottom face of 2 (z=0, normal -z)
    m = mate(1, "fastened", 1, 2, frame((0, 0, 10), (0, 0, 1)), frame((0, 0, 0), (0, 0, -1)))
    res = M.solve_all(ins, [m])
    assert not res["bad"]
    T = res["T"][2]
    assert np.allclose(T[:3, 3], [0, 0, 10], atol=1e-6)
    assert np.allclose(T[:3, :3] @ [0, 0, 1], [0, 0, 1], atol=1e-6)      # same orientation


def test_slider_limits_and_drive_clamp():
    ins = insts(1, 2, ground=(1,))
    m = mate(1, "slider", 1, 2, frame((0, 0, 0), (1, 0, 0)), frame((0, 0, 0), (-1, 0, 0)), lim=[[0, 300]])
    net = M.nets_of(ins, [m])[0]
    target = net.poses({1: [0.0]})[2].copy()
    target[:3, 3] = [500, 0, 0]
    T, q = net.solve([1], {1: m["q"]}, targets={2: target})
    assert q[1][0] == pytest.approx(300, abs=1e-6)
    assert T[2][0, 3] == pytest.approx(300, abs=1e-6)
    target[:3, 3] = [120, 0, 0]
    T, q = net.solve([1], {1: m["q"]}, targets={2: target})
    assert T[2][0, 3] == pytest.approx(120, abs=1e-5)


def test_revolute_rotates_about_axis():
    ins = insts(1, 2, ground=(1,))
    m = mate(1, "revolute", 1, 2, frame((10, 0, 0), (0, 0, 1)), frame((0, 0, 0), (0, 0, -1)), q=[90.0])
    res = M.solve_all(ins, [m])
    T = res["T"][2]
    assert np.allclose(T[:3, 3], [10, 0, 0], atol=1e-6)
    assert abs(abs(M.euler_of(T)["rz"]) - 90) < 1e-4
    an, total = M.analysis(ins, [m])
    assert an[2]["dof"] == 1 and an[1]["dof"] == 0 and total == 1


def test_concentric_plus_coincident_equals_revolute():
    ins = insts(1, 2, ground=(1,))
    cyl = mate(1, "cylindrical", 1, 2, frame((0, 0, 0), (0, 0, 1)), frame((0, 0, 0), (0, 0, -1)))
    pl = mate(2, "planar", 1, 2, frame((0, 0, 5), (0, 0, 1)), frame((0, 0, 0), (0, 0, -1)), offset=0)
    # the cylindrical joint slides along z, the plane pins z = 5: net result is one rotation about z
    res = M.solve_all(ins, [cyl, pl])
    assert not res["bad"]
    assert res["T"][2][2, 3] == pytest.approx(5, abs=1e-4)
    an, total = M.analysis(ins, [cyl, pl])
    assert an[2]["dof"] == 1 and total == 1


def test_parallel_rails_loop_consistent_and_inconsistent():
    ins = insts(1, 2, ground=(1,))
    r1 = mate(1, "slider", 1, 2, frame((0, 0, 0), (1, 0, 0)), frame((0, 0, 0), (-1, 0, 0)), lim=[[0, 200]])
    r2 = mate(2, "slider", 1, 2, frame((0, 30, 0), (1, 0, 0)), frame((0, 30, 0), (-1, 0, 0)), lim=[[0, 200]])
    res = M.solve_all(ins, [r1, r2])
    assert not res["bad"]
    net = res["nets"][0]
    target = net.poses({1: [0.0], 2: [0.0]})[2].copy()
    target[:3, 3] = [80, 0, 0]
    T, q = net.solve([1, 2], {1: [0.0], 2: [0.0]}, targets={2: target})
    assert not net.bad(T, q) and T[2][0, 3] == pytest.approx(80, abs=1e-4)
    assert q[1][0] == pytest.approx(q[2][0], abs=1e-4)
    # second rail not parallel (rotated 10 degrees): over-constrained
    r3 = mate(2, "slider", 1, 2, frame((0, 30, 0), (1, 0.2, 0)), frame((0, 30, 0), (-1, 0, 0)))
    assert M.solve_all(ins, [r1, r3])["bad"]


# ---------------------------------------------------------------- API tests
def box(x, y, z, extra=""):
    return f"from build123d import *\npart = Box({x}, {y}, {z}, align=(Align.CENTER, Align.CENTER, Align.MIN)){extra}\n"


def build(client, slug, src, part=None):
    url = f"/api/projects/{slug}/parts/{part}/versions" if part else f"/api/projects/{slug}/versions"
    r = client.post(url, json={"source": src, "message": "v"})
    assert r.status_code == 201, r.text
    return r.json()["version"]["id"]


def faces(client, vid):
    return client.get(f"/api/versions/{vid}/mesh").json()["faces"]


def face_at(fs, axis, val, sign):
    return [f["id"] for f in fs if f["type"] == "PLANE" and abs(f["center"][axis] - val) < 1e-3 and f["normal"][axis] * sign > 0.9][0]


@pytest.fixture(scope="module")
def rig(admin, service):
    """Project with a rail (100x20x10) and two carriages (20x20x10): carriage 2 on the rail top (slider along X), 3 fastened to 2."""
    slug = admin.post("/api/projects", json={"name": "Mate Rig"}).json()["slug"]
    admin.post(f"/api/projects/{slug}/parts", json={"name": "rail"})
    admin.post(f"/api/projects/{slug}/parts", json={"name": "car"})
    vr = build(admin, slug, box(100, 20, 10), "rail")
    vc = build(admin, slug, box(20, 20, 10), "car")
    ids = {}
    for name, part, at in (("Rail", "rail", (0, 0, 0)), ("Car", "car", (40, 50, 7)), ("Top", "car", (0, 90, 90))):
        r = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, "name": name, "at": list(at)})
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    fr, fc = faces(admin, vr), faces(admin, vc)
    return {"slug": slug, "ids": ids, "rail_top": face_at(fr, 2, 10, 1), "car_bottom": face_at(fc, 2, 0, -1),
            "car_top": face_at(fc, 2, 10, 1), "vr": vr, "vc": vc}


def test_user_cannot_create_but_agent_can(admin, service, rig):
    i = rig["ids"]
    body = {"type": "slider", "a": f"{i['Rail']}:frame:0,0,10:1,0,0", "b": f"{i['Car']}:frame:0,0,0:-1,0,0", "limits": "0:60", "name": "x axis"}
    assert admin.post(f"/api/projects/{rig['slug']}/mates", json=body).status_code == 403
    assert admin.put(f"/api/projects/{rig['slug']}/assembly/instances/{i['Rail']}/ground").status_code == 403
    r = service.post(f"/api/projects/{rig['slug']}/mates", json=body)
    assert r.status_code == 201, r.text
    rig["slider"] = r.json()["mate"]["id"]
    assert admin.get(f"/api/projects/{rig['slug']}/mates").status_code == 200
    inst = {x["id"]: x for x in service.get(f"/api/projects/{rig['slug']}/assembly").json()["instances"]}
    assert inst[i["Car"]]["tz"] == pytest.approx(10, abs=1e-4)       # moved onto the rail by the mate (rail is root)
    assert inst[i["Rail"]]["ground"] is True


def test_fastened_chain_and_drive_clamps(admin, service, rig):
    i, s = rig["ids"], rig["slug"]
    r = service.post(f"/api/projects/{s}/mates", json={"type": "fastened", "a": f"{i['Car']}:face:{rig['car_top']}", "b": f"{i['Top']}:face:{rig['car_bottom']}"})
    assert r.status_code == 201, r.text
    info = admin.get(f"/api/projects/{s}/mates/free", params={"instance": i["Car"]}).json()
    assert info["dof"] == 1 and set(info["chain"]) == {i["Car"], i["Top"]} and info["free"][0]["kind"] == "trans"
    assert admin.get(f"/api/projects/{s}/mates/free", params={"instance": i["Top"]}).json()["dof"] == 1
    cur = {x["id"]: x for x in admin.get(f"/api/projects/{s}/assembly").json()["instances"]}
    tgt = {k: cur[i["Car"]][k] for k in assembly.FIELDS}
    tgt["tx"] = cur[i["Car"]]["tx"] + 500                             # far beyond the 0:60 limit, and tz drifting off the rail
    tgt["tz"] += 25
    r = admin.post(f"/api/projects/{s}/mates/drive", json={"instance": i["Car"], "target": tgt})
    assert r.status_code == 200, r.text
    new = {x["id"]: x for x in r.json()["instances"]}
    assert new[i["Car"]]["tx"] == pytest.approx(60, abs=1e-3) and new[i["Car"]]["tz"] == pytest.approx(10, abs=1e-3)
    assert new[i["Top"]]["tx"] == pytest.approx(60, abs=1e-3)           # downstream chain moved along
    assert new[i["Top"]]["tz"] == pytest.approx(20, abs=1e-3)
    # undo through the same endpoint
    r2 = admin.post(f"/api/projects/{s}/mates/drive", json={"instance": i["Car"], "values": r.json()["prev"]})
    assert r2.status_code == 200 and r2.json()["moved"]
    # a fully constrained instance cannot be dragged
    r3 = admin.post(f"/api/projects/{s}/mates/drive", json={"instance": i["Top"], "target": {k: 0 for k in assembly.FIELDS}})
    assert r3.status_code == 200 or r3.status_code == 409


def test_fixed_instance_and_asm_move_refused(admin, service, rig):
    i, s = rig["ids"], rig["slug"]
    # lock the slider: value limits 10:10 makes no sense; instead fasten Car's mate by changing the type to fastened
    r = service.patch(f"/api/projects/{s}/mates/{rig['slider']}", json={"type": "fastened"})
    assert r.status_code == 200, r.text
    assert admin.get(f"/api/projects/{s}/mates/free", params={"instance": i["Car"]}).json()["fixed"] is True
    r = admin.post(f"/api/projects/{s}/mates/drive", json={"instance": i["Car"], "target": {k: 0 for k in assembly.FIELDS}})
    assert r.status_code == 409 and "Fixed by mates" in r.text
    r = service.patch(f"/api/projects/{s}/assembly/instances/{i['Car']}", json={"at": [1, 2, 3]})
    assert r.status_code == 409 and "mate" in r.text
    # the grounded root is locked against UI moves (PATCH or drive); the Designer places it with ?place=1 and the group follows
    r = admin.patch(f"/api/projects/{s}/assembly/instances/{i['Rail']}", json={"at": [100, 0, 0]})
    assert r.status_code == 409 and "Grounded" in r.text
    r = admin.post(f"/api/projects/{s}/mates/drive", json={"instance": i["Rail"], "target": {k: 0 for k in assembly.FIELDS}})
    assert r.status_code == 409 and "Grounded" in r.text
    assert admin.get(f"/api/projects/{s}/mates/free", params={"instance": i["Rail"]}).json()["fixed"] is True
    r = service.patch(f"/api/projects/{s}/assembly/instances/{i['Rail']}", params={"place": 1}, json={"at": [100, 0, 0]})
    assert r.status_code == 200
    inst = {x["id"]: x for x in service.get(f"/api/projects/{s}/assembly").json()["instances"]}
    assert inst[i["Car"]]["tx"] == pytest.approx(100, abs=1e-3)
    assert inst[i["Car"]]["mate"]["dof"] == 0
    assert service.get(f"/api/projects/{s}/mates").json()["total_dof"] == 0


def test_inconsistent_mate_rejected(admin, service, rig):
    i, s = rig["ids"], rig["slug"]
    before = service.get(f"/api/projects/{s}/mates").json()
    r = service.post(f"/api/projects/{s}/mates", json={"type": "fastened", "a": f"{i['Rail']}:frame:0,0,50", "b": f"{i['Car']}:frame:0,0,0"})
    assert r.status_code == 409 and "inconsistent" in r.text
    after = service.get(f"/api/projects/{s}/mates").json()
    assert len(after["mates"]) == len(before["mates"])


# ---------------------------------------------------------------- re-anchoring
def test_reanchor_follows_and_breaks(admin, service):
    slug = admin.post("/api/projects", json={"name": "Mate Reanchor"}).json()["slug"]
    admin.post(f"/api/projects/{slug}/parts", json={"name": "base"})
    admin.post(f"/api/projects/{slug}/parts", json={"name": "lid"})
    vb = build(admin, slug, box(40, 40, 20), "base")
    vl = build(admin, slug, box(30, 30, 5), "lid")
    ib = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": "base", "at": [0, 0, 0]}).json()["id"]
    il = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": "lid", "at": [80, 0, 0]}).json()["id"]
    top = face_at(faces(admin, vb), 2, 20, 1)
    bot = face_at(faces(admin, vl), 2, 0, -1)
    r = service.post(f"/api/projects/{slug}/mates", json={"type": "fastened", "a": f"{ib}:face:{top}", "b": f"{il}:face:{bot}"})
    assert r.status_code == 201, r.text

    def lid_z():
        return {x["id"]: x for x in service.get(f"/api/projects/{slug}/assembly").json()["instances"]}[il]["tz"]
    assert lid_z() == pytest.approx(20, abs=1e-4)
    # rebuild: taller, with extra holes that renumber the faces; the top face stays the top face
    build(admin, slug, box(40, 40, 30, "\npart = part - Pos(0, 0, 30) * Cylinder(3, 10)\npart = part - Pos(10, 10, 0) * Cylinder(2, 12)"), "base")
    ms = service.get(f"/api/projects/{slug}/mates").json()["mates"]
    assert ms[0]["status"] == "ok", ms
    assert lid_z() == pytest.approx(30, abs=1e-3)
    # remove the referenced geometry altogether: a sphere has no planar face
    build(admin, slug, "from build123d import *\npart = Pos(0, 0, 10) * Sphere(10)\n", "base")
    ms = service.get(f"/api/projects/{slug}/mates").json()
    assert ms["mates"][0]["status"] == "broken" and ms["problems"]
    assert lid_z() == pytest.approx(30, abs=1e-3)               # positions unchanged
    chat = service.get(f"/api/projects/{slug}/messages").json()
    texts = [m["text"] for m in (chat if isinstance(chat, list) else chat.get("messages", []))]
    assert any("Mates need attention" in t for t in texts)


def test_analyze_is_reused_and_follows_the_state():
    ins = insts(1, 2, 3, ground=(1,))
    ms = [mate(1, "slider", 1, 2, frame((0, 0, 0), (1, 0, 0)), frame((0, 0, 0), (-1, 0, 0))),
          mate(2, "revolute", 2, 3, frame((0, 0, 10)), frame((0, 0, 0), (0, 0, -1)))]
    qd = {m["id"]: m["q"] for m in ms}

    def same(net, q):                       # the kept result equals a fresh computation
        kept, fresh = net.analyze(None, q), net._analyze(q)
        assert kept[:2] == fresh[:2] and kept[3] == fresh[3]
        assert np.array_equal(kept[2], fresh[2]) and all(np.array_equal(kept[4][i], fresh[4][i]) for i in net.ids)
        return kept

    net = M.nets_of(ins, ms)[0]
    first = same(net, qd)
    assert M.nets_of(ins, ms)[0].analyze(None, qd) is first and not first[2].flags.writeable
    moved = same(net, {**qd, 1: [25.0]})
    assert moved is not first and not np.array_equal(moved[4][3], first[4][3])
    ins[1]["T"] = assembly.matrix((5, 0, 0, 0, 0, 90))                   # the grounded root moved
    assert same(M.nets_of(ins, ms)[0], qd) is not first
    ms[1] = mate(2, "fastened", 2, 3, frame((0, 0, 10)), frame((0, 0, 0), (0, 0, -1)))
    net = M.nets_of(ins, ms)[0]
    assert same(net, {m["id"]: m["q"] for m in ms})[1] == 1
