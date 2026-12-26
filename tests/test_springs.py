"""Contract 18: springs and other flexible parts. Few builds, shared by the tests of one project."""
import gzip
import json
import shutil
import time
from pathlib import Path

import pytest

from conftest import BOX

SPRING = "part = compression_spring(od=12, wire=0.8, free=50, coils=8.5)\n"
BLOCK = "from build123d import *\npart = Box(20, 20, 5, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
TALL = "from build123d import *\npart = Box(20, 20, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
# a tube closed at z = 0..3, open above, with a lid seat: 25 mm of room for the spring
CUP = ("from build123d import *\nA = (Align.CENTER, Align.CENTER, Align.MIN)\n"
       "part = Cylinder(10, 28, align=A) - Pos(0, 0, 3) * Cylinder(7, 25, align=A)\n")
FOOT = ("from build123d import *\nh = flex(free=10, min=7, rate=5)\n"
        "part = Cylinder(6, h, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
MIN = 0.8 * 9.5          # solid length of SPRING


def build(cl, slug, part, source, ok=True):
    r = cl.post(f"/api/projects/{slug}/parts/{part}/versions", json={"source": source, "message": "v"})
    assert r.status_code == (201 if ok else 422), r.text
    return r.json()


def new_project(cl, name, parts):
    slug = cl.post("/api/projects", json={"name": name}).json()["slug"]
    for p, src in parts:
        r = cl.post(f"/api/projects/{slug}/parts", json={"name": p})
        assert r.status_code == 201, r.text
        build(cl, slug, p, src)
    return slug


def add(cl, slug, part, **kw):
    r = cl.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def insts(cl, slug):
    return {i["id"]: i for i in cl.get(f"/api/projects/{slug}/assembly").json()["instances"]}


def flex(cl, slug, iid, code=200, **body):
    r = cl.patch(f"/api/projects/{slug}/assembly/instances/{iid}/flex", json=body)
    assert r.status_code == code, r.text
    return r.json()


def face(cl, vid, z, normal_z):
    """Index of the planar face at height z with the given normal."""
    mesh = cl.get(f"/api/versions/{vid}/mesh").json()
    return next(f["id"] for f in mesh["faces"] if f["type"] == "PLANE" and abs(f["center"][2] - z) < 1e-3 and f["normal"][2] == normal_z)


@pytest.fixture(scope="module")
def rig(service):
    """A base block (top face = seat A), a spring and a second block on a slider above it (bottom face = seat B)."""
    slug = new_project(service, "Springs", [("block", BLOCK), ("spring", SPRING), ("cup", CUP)])
    a = add(service, slug, "block", at=[0, 0, 0])
    b = add(service, slug, "block", at=[0, 0, 35])
    s = add(service, slug, "spring", at=[60, 0, 0])
    vid = insts(service, slug)[a]["version_id"]
    top, bottom = f"{a}:face:{face(service, vid, 5, 1)}", f"{b}:face:{face(service, vid, 0, -1)}"
    r = service.post(f"/api/projects/{slug}/mates", json={"type": "slider", "a": top, "b": bottom, "value": 30, "limits": "0:80"})
    assert r.status_code == 201, r.text
    return {"slug": slug, "a": a, "b": b, "s": s, "top": top, "bottom": bottom, "mate": r.json()["mate"]["id"]}


def test_part_and_free_instance(service, rig):
    parts = {p["slug"]: p for p in service.get(f"/api/projects/{rig['slug']}/parts").json()}
    f = parts["spring"]["flex"]
    D = 12 - 0.8
    assert f["free"] == 50 and f["max"] == 50 and f["min"] == pytest.approx(MIN)
    assert f["rate"] == pytest.approx(79300 * 0.8 ** 4 / (8 * D ** 3 * 6.5), rel=1e-4)
    assert "flex" not in parts["block"]
    i = insts(service, rig["slug"])
    assert not {"flex", "geom_key"} & set(i[rig["a"]])
    s = i[rig["s"]]
    assert s["flex"]["mode"] == "none" and s["flex"]["status"] == "ok" and s["flex"]["length"] == 50
    assert s["mesh"] == f"/api/versions/{s['version_id']}/mesh" and s["geom_key"] == f"{s['version_id']}:50.00"
    assert s["bbox"]["max"][2] - s["bbox"]["min"][2] == pytest.approx(50, abs=0.05)


@pytest.mark.parametrize("length", [(50 + MIN) / 2, MIN])
def test_length_build_extent_and_topology(service, appmod, rig, length):
    from server import springs
    s = insts(service, rig["slug"])[rig["s"]]
    with appmod.db() as con:
        v = con.execute("SELECT * FROM versions WHERE id=?", (s["version_id"],)).fetchone()
    vd = appmod.vdir_row(v)
    d = springs.ensure(vd, round(length, 2))
    z = json.loads((d / "mesh.json").read_text())["positions"][2::3]
    assert min(z) == pytest.approx(0, abs=0.05) and max(z) == pytest.approx(length, abs=0.05)
    assert springs._counts(d) == springs._counts(vd) and not (d / "topology_differs").exists()
    from build123d import import_brep
    shape = import_brep(str(d / "part.brep"))
    assert shape.is_valid and len(shape.solids()) == 1


@pytest.mark.parametrize("source,message", [
    ("part = compression_spring(od=12, wire=0.8, free=5, coils=8.5)\n", "solid length"),
    ("part = compression_spring(od=12, wire=0.8, free=50, coils=2)\n", "active coil"),
    ("from build123d import *\nflex(free=10, min=12)\npart = Box(5, 5, 10)\n", "min <= free"),
    ("from build123d import *\nflex(free=10, min=5)\npart = Box(5, 5, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n",
     "build the geometry from the returned length"),
])
def test_bad_specs_fail_the_build(service, rig, source, message):
    service.post(f"/api/projects/{rig['slug']}/parts", json={"name": "bad"})
    assert message in build(service, rig["slug"], "bad", source, ok=False)["error"]


def test_length_mode_force_and_fit(service, rig):
    slug, s = rig["slug"], rig["s"]
    r = flex(service, slug, s, length=22)
    assert r["flex"]["length"] == 22 and r["flex"]["mode"] == "length" and r["flex"]["compression_mm"] == 28
    assert r["flex"]["force_n"] == pytest.approx(28 * r["flex"]["rate"], abs=1e-2)
    i = r["instance"]
    assert i["geom_key"].startswith(f"{i['version_id']}:22.00") and i["mesh"].endswith("?length=22.00")
    assert i["bbox"]["max"][2] - i["bbox"]["min"][2] == pytest.approx(22, abs=0.1)
    z = service.get(i["mesh"]).json()["positions"][2::3]            # exact or scaled: never waits, never the free shape
    assert max(z) == pytest.approx(22, abs=0.1)
    for _ in range(200):                                            # the background build arrives
        i = insts(service, slug)[s]
        if not i["geom_key"].endswith("~"):
            break
        time.sleep(0.2)
    assert i["geom_key"] == f"{i['version_id']}:22.00"

    force = flex(service, slug, s, force=r["flex"]["rate"] * 10)["flex"]
    assert force["length"] == pytest.approx(40, abs=0.02)
    for gap, status in ((MIN - 1, "solid"), (MIN + 1, "tight"), (30, "ok"), (55, "loose")):
        f = flex(service, slug, s, fit=gap)["flex"]
        assert f["status"] == status and f["gap"] == pytest.approx(gap, abs=0.01), f
    assert insts(service, slug)[s]["flex"]["length"] == pytest.approx(40, abs=0.02)      # fit changes nothing
    flex(service, slug, s, code=400, length=20, free=True)
    assert flex(service, slug, s, free=True)["flex"]["mode"] == "none"
    flex(service, slug, rig["a"], code=400, length=3)               # a rigid part


def test_between_follows_slider_and_rebuild(service, rig):
    slug, s, a, b = rig["slug"], rig["s"], rig["a"], rig["b"]
    r = flex(service, slug, s, between=[rig["top"], rig["bottom"]])
    assert r["flex"]["mode"] == "between" and r["flex"]["gap"] == pytest.approx(30) and r["flex"]["status"] == "ok"
    assert r["instance"]["at"] == pytest.approx([0, 0, 5])
    assert service.patch(f"/api/projects/{slug}/assembly/instances/{s}", json={"at": [1, 0, 0]}).status_code == 409
    r = service.post(f"/api/projects/{slug}/mates", json={"type": "fastened", "a": rig["top"], "b": f"{s}:frame:0,0,0"})
    assert r.status_code == 409 and "spring" in r.text

    r = service.post(f"/api/projects/{slug}/mates/drive", json={"instance": b, "target": {"tx": 0, "ty": 0, "tz": 17, "rx": 0, "ry": 0, "rz": 0}})
    assert r.status_code == 200, r.text
    moved = {i["id"]: i for i in r.json()["instances"]}
    assert moved[s]["flex"]["length"] == pytest.approx(12) and moved[s]["flex"]["status"] == "ok"
    assert moved[s]["bbox"]["max"][2] - moved[s]["bbox"]["min"][2] == pytest.approx(12, abs=0.1)

    build(service, slug, "block", TALL)                              # the seat part gets 3 mm taller
    i = insts(service, slug)
    f = i[s]["flex"]
    assert f["status"] in ("ok", "tight") and i[s]["at"][2] == pytest.approx(8)
    assert f["gap"] == pytest.approx(i[b]["at"][2] - 8, abs=0.01)
    build(service, slug, "block", BLOCK)
    assert insts(service, slug)[s]["at"][2] == pytest.approx(5)


def test_measure_exports_and_put(service, appmod, rig):
    from server import assembly
    slug, s = rig["slug"], rig["s"]
    f = insts(service, slug)[s]["flex"]
    mesh = service.get(f"/api/versions/{insts(service, slug)[s]['version_id']}/mesh").json()
    ends = [x["id"] for x in mesh["faces"] if x["type"] == "PLANE"]
    r = service.post(f"/api/projects/{slug}/assembly/measure", json={"a": {"kind": "face", "id": ends[0], "instance": s},
                                                                     "b": {"kind": "face", "id": ends[1], "instance": s}})
    assert r.status_code == 200, r.text
    assert f["length"] - 2 < abs(r.json()["delta"][2]) <= f["length"]      # closest points of the two end caps
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
        v = next(v for n, v, _ in assembly.bodies(con, p) if n.startswith("spring"))
        assert v[:, 2].max() - v[:, 2].min() == pytest.approx(f["length"], abs=0.1)
        spec = next(x for x in assembly.step_spec(con, p) if x["label"].startswith("spring"))
        assert f"flex/{f['length']:.2f}" in spec["file"]
    assert service.get(f"/api/projects/{slug}/assembly/export.stl").status_code == 200
    assert service.get(f"/api/projects/{slug}/assembly/export.step").status_code == 200

    body = [{"id": i["id"], "part": i["part"], "name": i["name"], "at": i["at"], "rot": i["rot"]} for i in insts(service, slug).values()]
    body[[x["id"] for x in body].index(s)]["at"] = [99, 0, 0]        # derived: the seats win
    r = service.put(f"/api/projects/{slug}/assembly", json=body)
    assert r.status_code == 200, r.text
    i = insts(service, slug)[s]
    assert i["flex"]["mode"] == "between" and i["at"] == pytest.approx([0, 0, 5])


def test_check_housing(service, rig):
    """The free spring (50) pierces the lid of a 25 mm deep cup; compressed it fits; below solid it does not."""
    slug = new_project(service, "Housing", [("cup", CUP), ("lid", BLOCK), ("spring", SPRING)])
    cup = add(service, slug, "cup", at=[0, 0, 0])
    lid = add(service, slug, "lid", at=[0, 0, 28])
    s = add(service, slug, "spring", at=[0, 0, 3])
    check = lambda: service.get(f"/api/projects/{slug}/assembly/check").json()
    res = check()
    assert not res["ok"] and {(h["a"], h["b"]) for h in res["interferences"]} >= {(lid, s)} and res["springs"] == []
    flex(service, slug, s, length=25)
    res = check()
    assert res["ok"] and res["interferences"] == [] and res["springs"] == [], res
    vid = insts(service, slug)[lid]["version_id"]
    floor = f"{cup}:frame:0,0,3"
    flex(service, slug, s, between=[floor, f"{lid}:face:{face(service, vid, 0, -1)}"])
    assert check()["ok"]
    assert service.patch(f"/api/projects/{slug}/assembly/instances/{lid}", json={"at": [0, 0, 8]}).status_code == 200
    res = check()
    assert not res["ok"] and res["springs"][0]["status"] == "solid" and res["springs"][0]["gap"] == pytest.approx(5)
    service.patch(f"/api/projects/{slug}/assembly/instances/{lid}", json={"at": [4, 0, 28]})
    res = check()
    assert not res["ok"] and res["springs"][0]["status"] == "misaligned"

    assert service.delete(f"/api/projects/{slug}/assembly/instances/{lid}").status_code == 204
    i = insts(service, slug)[s]
    assert i["flex"]["status"] == "broken" and i["at"] == pytest.approx([0, 0, 3])
    add(service, slug, "lid", at=[0, 0, 40])                         # ids can be reused: the spring must not latch on
    assert insts(service, slug)[s]["flex"]["status"] == "broken"
    assert not check()["ok"]


def test_other_projects_instances_are_refused(service, appmod, rig):
    from server import springs
    slug = new_project(service, "Other one", [("block", BLOCK), ("spring", SPRING)])
    blk, spr = add(service, slug, "block"), add(service, slug, "spring")
    mine = rig["slug"]
    before = insts(service, slug), insts(service, mine)
    missing = flex(service, mine, 999999, code=404, length=20)
    for iid in (spr, blk):                                           # flexible or not: the same answer as a missing id
        assert flex(service, mine, iid, code=404, length=20) == missing
        assert flex(service, mine, iid, code=404, fit=20) == missing
        assert flex(service, mine, iid, code=404, free=True) == missing
    for refs in ([f"{blk}:face:0", rig["bottom"]], [rig["top"], f"{spr}:face:0"], [rig["top"], f"{blk}:frame:0,0,0"]):
        assert flex(service, mine, rig["s"], code=404, between=refs) == missing
    flex(service, mine, rig["s"], code=404, between=[rig["top"], f"{10 ** 30}:face:0"])
    with appmod.db() as con:
        pid = appmod.project_row(con, mine)["id"]
    for args in ({"instance": spr, "length": 20}, {"instance": rig["s"], "between_a": rig["top"], "between_b": f"{blk}:face:0"},
                 {"instance": 10 ** 30, "free": True}):
        text, err = springs.run_tool(appmod, pid, args)
        assert err and text == "Spring error: no such instance in this project", text
    assert (insts(service, slug), insts(service, mine)) == before
    text, err = springs.run_tool(appmod, pid, {"instance": rig["s"], "between_a": rig["top"], "between_b": rig["bottom"]})
    assert not err and "between" in text, text


def test_users_get_403(admin, service, rig):
    slug = new_project(admin, "Mine", [("foot", FOOT)])
    f = add(admin, slug, "foot")
    assert admin.patch(f"/api/projects/{slug}/assembly/instances/{f}/flex", json={"length": 8}).status_code == 403
    r = flex(service, slug, f, force=10)["flex"]                     # plain flex() part, rate given
    assert r["length"] == 8 and r["force_n"] == 10 and r["status"] == "ok"
    assert insts(admin, slug)[f]["flex"]["length"] == 8


def test_pruning_keeps_used_and_leaves_no_orphan(service, appmod, rig):
    from server import retention, springs
    slug = new_project(service, "Feet", [("foot", FOOT)])
    f = add(service, slug, "foot")
    build(service, slug, "foot", FOOT.replace("Cylinder(6,", "Cylinder(6.5,"))    # v2: v1 is never pruned
    flex(service, slug, f, length=7.5)
    i = insts(service, slug)[f]
    with appmod.db() as con:
        v = con.execute("SELECT * FROM versions WHERE id=?", (i["version_id"],)).fetchone()
    vd = appmod.vdir_row(v)
    used = springs.ensure(vd, 7.5)
    for k in range(springs.KEEP + 3):                                # fake cached lengths, older than the used one is new
        d = vd / "flex" / f"{8 + k / 10:.2f}"
        shutil.copytree(used, d)
    springs.prune(vd)
    left = [x.name for x in (vd / "flex").iterdir()]
    assert "7.50" in left and len(left) == springs.KEEP + 1
    for n in range(4):
        build(service, slug, "foot", FOOT.replace("Cylinder(6,", f"Cylinder({7 + n},"))
    with appmod.db() as con:
        retention.prune_part(con, v["part_id"], appmod.vdir_row, keep=1)
    assert not list(Path(vd).parent.glob(f"{vd.name}*"))


def test_view_mesh_follows_the_length(service, rig):
    """mesh.bin and mesh_key per installed length: never the free or another length's shape."""
    from server import viewmesh
    slug = rig["slug"]
    ids = [add(service, slug, "spring", at=[120 + 40 * k, 0, 0]) for k in range(2)]
    vid = insts(service, slug)[ids[0]]["version_id"]
    assert service.get(f"/api/versions/{vid}/mesh.bin?length=23.4").status_code == 404      # not built, and not built by asking
    for i, L in zip(ids, (30, 20)):
        flex(service, slug, i, mode="length", length=L)
    for _ in range(240):
        ii = insts(service, slug)
        if all(not ii[i]["geom_key"].endswith("~") for i in ids):
            break
        assert all(ii[i]["mesh_key"] is None for i in ids if ii[i]["geom_key"].endswith("~"))
        time.sleep(0.5)
    keys = {ii[i]["mesh_key"] for i in ids} | {ii[rig["a"]]["mesh_key"]}
    assert len(keys) == 3 and None not in keys
    for i, L in zip(ids, (30, 20)):
        url = ii[i]["mesh"]
        r = service.get(url.replace("/mesh?", "/mesh.bin?"), headers={"accept-encoding": "identity"})
        assert r.status_code == 200 and r.headers["etag"] == f'"{ii[i]["mesh_key"]}-raw"'
        got, want = viewmesh.decode(gzip.compress(r.content)), service.get(url).json()
        z = got["positions"][2::3]
        assert abs(max(z) - min(z) - L) < 0.1
        assert got["indices"] == want["indices"] and got["faces"] == want["faces"]
        assert max(abs(a - b) for a, b in zip(got["positions"], want["positions"])) < 1e-4
    # contract 36: each length has its own content key; only the matching address may be kept by the browser
    for i, other in (ids, ids[::-1]):
        u = ii[i]["mesh"].replace("/mesh?", "/mesh.bin?")
        assert "immutable" in service.get(f"{u}&k={ii[i]['mesh_key']}").headers["cache-control"]
        assert service.get(f"{u}&k={ii[other]['mesh_key']}").headers["cache-control"] == "private, no-cache"
    block = ii[rig["a"]]["version_id"]
    assert service.get(f"/api/versions/{block}/mesh.bin?length=20").status_code == 400      # not a flexible part
    for i in ids:
        service.delete(f"/api/projects/{slug}/assembly/instances/{i}")
