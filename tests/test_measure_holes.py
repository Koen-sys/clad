"""Centre-to-centre distance between two holes (server/measure.py), on real BREPs."""
import json
import math

import pytest

from server import measure as M
from server import worker

HEAD = "from build123d import *\nfrom build123d.topology import SkipClean\n"
PARTS = {
    # two through holes 40 apart (d6), one blind d10 hole of depth 4 at y=25, two bosses, a plate 80 x 70 x 10
    "plate": "p = Box(80, 70, 10)\n"
             "p -= Pos(-20, 0, 0) * Cylinder(3, 10)\n"
             "p -= Pos(20, 0, 0) * Cylinder(3, 10)\n"
             "p -= Pos(-20, 25, 3) * Cylinder(5, 4)\n"
             "p += Pos(10, -22, 10) * Cylinder(4, 10)\n"
             "p += Pos(30, -22, 10) * Cylinder(4, 10)\n",
    # pocket with rounded inside corners: four 90 degree concave faces
    "pocket": "b = Box(60, 40, 10)\n"
              "c = Box(40, 20, 6)\n"
              "c = fillet(c.edges().filter_by(Axis.Z), 4)\n"
              "p = b - Pos(0, 0, 2) * c\n",
    # a hole modelled as two half cylinders (as STEP import often gives), and a plain one 30 away
    "halves": "h = Cylinder(4, 10)\n"
              "half = h & Pos(0, 5, 0) * Box(20, 10, 20)\n"
              "other = h & Pos(0, -5, 0) * Box(20, 10, 20)\n"
              "with SkipClean():\n"
              "    p = Box(80, 30, 10) - Pos(-15, 0, 0) * half - Pos(-15, 0, 0) * other - Pos(15, 0, 0) * h\n",
    # slot with round ends (centres 20 apart) and a hole
    "slot": "p = Box(100, 40, 10) - extrude(SlotCenterToCenter(20, 8), 10, both=True) - Pos(35, 0, 0) * Cylinder(2, 10)\n",
    # perpendicular holes: along Z at (-10, 0, z=0) and along X at (x=15, y=0, z=0)
    "cross": "b = Box(60, 30, 30)\n"
             "p = b - Pos(-10, 0, 0) * Cylinder(3, 30) - Pos(15, 0, 0) * Rot(0, 90, 0) * Cylinder(4, 30)\n",
    # hole with a rounded mouth and a countersunk one, 30 apart
    "mouth": "p = Box(60, 30, 10) - Pos(-15, 0, 0) * Cylinder(3, 10) - Pos(15, 0, 0) * Cylinder(3, 10)\n"
             "p = fillet(p.edges().filter_by(GeomType.CIRCLE).group_by(Axis.Z)[-1].filter_by(lambda e: e.center().X < 0), 1.5)\n"
             "p = chamfer(p.edges().filter_by(GeomType.CIRCLE).group_by(Axis.Z)[-1].filter_by(lambda e: e.center().X > 0), 1)\n",
    # two quarter-round inside corners on one axis at different heights must not add up to a half circle
    "quarters": "c = Cylinder(5, 4)\n"
                "p = Box(40, 40, 20)\n"
                "p -= Pos(0, 0, 6) * (c & Pos(5, 5, 0) * Box(10, 10, 10))\n"
                "p -= Pos(0, 0, -6) * (c & Pos(-5, -5, 0) * Box(10, 10, 10))\n"
                "p -= Pos(12, 12, 0) * Cylinder(2, 20)\n",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = {}

    def go(name):
        if name not in out:
            from build123d import export_brep
            ns = {}
            exec(HEAD + PARTS[name], ns)
            d = tmp_path_factory.mktemp(name)
            export_brep(ns["p"], str(d / "part.brep"))
            (d / "mesh.json").write_text(json.dumps(worker.tessellate(M_import(d))[1]))
            out[name] = str(d)
        return out[name]
    return go


def M_import(d):
    from build123d import import_brep
    return import_brep(str(d / "part.brep"))


def near(a, b, tol=1e-3):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def faces(d, type="CYLINDER", **where):
    """Face picks by type, filtered on centre x/y/z (within 6 mm) or radius."""
    out = []
    for f in json.loads(open(d + "/mesh.json").read())["faces"]:
        bb = f["bbox"]
        mid = [(bb[0][i] + bb[1][i]) / 2 for i in range(3)]
        if f["type"] != type or any(k in where and abs(mid[i] - where[k]) > 6 for i, k in enumerate("xyz")):
            continue
        if "r" in where and abs(f.get("radius", -1) - where["r"]) > 1e-3:
            continue
        out.append({"kind": "face", "id": f["id"]})
    return out


def rims(d, **where):
    """Circle / arc edge picks, filtered on centre (x, y, z) and radius r."""
    return [{"kind": "edge", "id": e["id"]} for e in json.loads(open(d + "/mesh.json").read())["edges"]
            if e["type"] == "CIRCLE" and all(abs(e["center"][i] - where[k]) < 0.01 for i, k in enumerate("xyz") if k in where)
            and ("r" not in where or abs(e["radius"] - where["r"]) < 1e-3)]


def run(d, a, b):
    res = M.measure(d, {"a": a, "b": b})
    assert res["distance"] is not None
    return res


def none(res):
    return all(res[k] is None for k in ("center_distance", "center_a", "center_b", "center_delta", "axis_angle_deg"))


def test_two_through_holes(built):
    d = built("plate")
    (fa,), (fb,) = faces(d, x=-20, y=0, r=3), faces(d, x=20, y=0, r=3)
    ea, eb = rims(d, x=-20, y=0, z=5)[0], rims(d, x=20, y=0, z=-5)[0]          # rims at different heights
    for a, b in ((fa, fb), (ea, eb), (fa, eb), (ea, fb)):
        r = run(d, a, b)
        assert r["center_distance"] == 40 and r["axis_angle_deg"] == 0, (a, b, r)
        assert near(r["center_delta"], [40, 0, 0]) and near(r["center_a"][:2], [-20, 0]) and near(r["center_b"][:2], [20, 0])
        assert r["center_b"][2] == r["center_a"][2]
    assert run(d, fa, fb)["distance"] == 34          # the closest distance is unchanged


def test_different_diameters_and_depths(built):
    d = built("plate")
    (fa,), (fb,) = faces(d, x=-20, y=25, r=5), faces(d, x=20, y=0, r=3)
    r = run(d, fa, fb)
    assert r["center_distance"] == pytest.approx(math.hypot(40, 25), abs=1e-3)
    assert near(r["center_a"], [-20, 25, 3]) and near(r["center_b"], [20, 0, 3])          # at a's height


def test_same_hole_top_and_bottom_rim(built):
    d = built("plate")
    r = run(d, rims(d, x=-20, y=0, z=5)[0], rims(d, x=-20, y=0, z=-5)[0])
    assert none(r) and r["distance"] == 10


def test_not_holes(built):
    d = built("plate")
    (hole,) = faces(d, x=20, y=0, r=3)
    top = [f for f in faces(d, "PLANE", z=5) if M.measure(d, {"a": f})["a"]["area"] > 3000]
    assert top and none(run(d, hole, top[0]))
    bosses = faces(d, r=4)
    assert len(bosses) == 2 and none(run(d, *bosses)) and none(run(d, bosses[0], hole))
    ra, rb = rims(d, x=10, y=-22, z=15)[0], rims(d, x=30, y=-22, z=15)[0]
    assert none(run(d, ra, rb))
    assert none(run(d, rims(d, x=10, y=-22, z=5)[0], rims(d, x=20, y=0, z=5)[0]))          # boss foot


def test_inside_corner_fillets(built):
    d = built("pocket")
    corners = faces(d, r=4)
    assert len(corners) == 4
    assert none(run(d, corners[0], corners[1]))
    assert none(run(d, rims(d, r=4)[0], rims(d, r=4)[-1]))
    q = built("quarters")
    a, b = faces(q, r=5)
    (hole,) = faces(q, r=2)
    assert none(run(q, a, hole)) and none(run(q, b, hole))


def test_split_hole(built):
    d = built("halves")
    halves = faces(d, x=-15)
    assert len(halves) == 2
    (hole,) = faces(d, x=15)
    for h in halves:
        assert run(d, h, hole)["center_distance"] == 30
    assert none(run(d, *halves))
    arc = rims(d, x=-15, y=0, z=5)[0]
    assert run(d, arc, hole)["center_distance"] == 30


def test_slot_end(built):
    d = built("slot")
    (end,), (hole,) = faces(d, x=12, r=4), faces(d, x=35, r=2)
    r = run(d, end, hole)
    assert r["center_distance"] == 25 and near(r["center_a"], [10, 0, 0])
    assert run(d, rims(d, x=-10, y=0, z=5)[0], rims(d, x=10, y=0, z=5)[0])["center_distance"] == 20


def test_perpendicular_holes(built):
    d = built("cross")
    (a,), (b,) = faces(d, r=3), faces(d, r=4)
    r = run(d, a, b)
    assert r["axis_angle_deg"] == 90
    assert near(r["center_a"], [-10, 0, 0]) and near(r["center_b"], [15, 0, 0]) and r["center_distance"] == 25


def test_rounded_and_countersunk_mouth(built):
    d = built("mouth")
    wide = sorted(rims(d, z=5, r=4.5), key=lambda s: s["id"]) + rims(d, z=5, r=4)          # fillet r1.5, chamfer 1
    assert len(wide) == 2, wide
    assert run(d, *wide)["center_distance"] == 30
    (cone,), bore = faces(d, "CONE"), faces(d, x=-15, r=3)[0]
    assert run(d, cone, bore)["center_distance"] == 30


def test_assembly_world(built):
    d = built("plate")
    identity = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    moved = [[0, -1, 0, 100], [1, 0, 0, 50], [0, 0, 1, 7], [0, 0, 0, 1]]          # 90 degrees about Z, then translated
    (fa,), (fb,) = faces(d, x=-20, y=0, r=3), faces(d, x=20, y=0, r=3)
    for a, b in ((fa, fb), (rims(d, x=-20, y=0, z=5)[0], rims(d, x=20, y=0, z=5)[0])):
        r = M.measure_world({"a": {**a, "vdir": d, "matrix": identity}, "b": {**b, "vdir": d, "matrix": moved}})
        # b's centre (20, 0) lands on (100, 70)
        assert r["center_distance"] == pytest.approx(math.hypot(120, 70), abs=1e-3), r
        assert near(r["center_b"][:2], [100, 70]) and r["center_b"][2] == r["center_a"][2]
    tipped = [[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]]          # 90 degrees about X
    r = M.measure_world({"a": {**fa, "vdir": d, "matrix": identity}, "b": {**fb, "vdir": d, "matrix": tipped}})
    assert r["axis_angle_deg"] == 90 and near(r["center_b"], [20, 0, 0]) and r["center_distance"] == 40
