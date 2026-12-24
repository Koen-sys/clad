"""Contract 22: cosmetic threads (worker side: parser, face matching, mesh.json). Few builds, shared by the tests."""
import copy
import gzip
import runpy

import pytest

from server import anchors, library_seed, threads_runtime, viewmesh

HEAD = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
ROD = HEAD + "part = Cylinder(4, 30, align=MIN)\n"
PLATE = HEAD + "part = Box(30, 30, 12, align=MIN) - Pos(0, 0, 2) * Cylinder(2.1, 10, align=MIN)\n"


@pytest.fixture(scope="module")
def build(service):
    slug = service.post("/api/projects", json={"name": "Threads"}).json()["slug"]
    n = 0

    def go(source, ok=True):
        nonlocal n
        n += 1
        part = f"p{n}"
        assert service.post(f"/api/projects/{slug}/parts", json={"name": part}).status_code == 201
        r = service.post(f"/api/projects/{slug}/parts/{part}/versions", json={"source": source, "message": "v"})
        assert r.status_code == (201 if ok else 422), r.text
        if not ok:
            return r.text
        vid = r.json()["version"]["id"]
        return vid, service.get(f"/api/versions/{vid}/mesh").json()
    return go


def threaded(mesh):
    return [f for f in mesh["faces"] if "thread" in f]


@pytest.mark.parametrize("size, kw, want", [
    ("M5", {}, ("M", 5, 0.8)), ("m1.6", {}, ("M", 1.6, 0.35)), ("M5x0.5", {}, ("M", 5, 0.5)), ("M5x0.5", {"pitch": 1}, ("M", 5, 1)),
    ("Tr8x2", {}, ("Tr", 8, 2)), ("tr 8 × 1.5", {}, ("Tr", 8, 1.5)), (7.5, {"pitch": 1}, ("", 7.5, 1))])
def test_parse(size, kw, want):
    assert threads_runtime.parse_size(size, **kw) == want


@pytest.mark.parametrize("args, kw, message", [
    (("5 mm",), {}, "size must be like"), ((None,), {}, "size must be like"), ((8,), {}, "give pitch"), (("Tr8",), {}, "give pitch"),
    (("M9",), {}, "give pitch"), (("M5",), {"pitch": 0}, "pitch must be"), (("M5",), {"starts": 1.5}, "starts must be"),
    (("M5",), {"length": -1}, "length must be"), (("M5",), {"dir": (0, 0, 0)}, "dir must not"), (("M5",), {"at": (0, 0)}, "at must be")])
def test_bad_input(args, kw, message):
    with pytest.raises(ValueError, match=message):
        threads_runtime.Threads().cosmetic_thread(*args, **kw)


def test_external_and_geometry_unchanged(service, build):
    _, plain = build(ROD)
    vid, mesh = build(ROD + 'cosmetic_thread("M8")\n')
    (f,) = threaded(mesh)
    assert f["type"] == "CYLINDER"
    assert f["thread"] == {"label": "M8x1.25", "d": 8, "pitch": 1.25, "starts": 1, "left": False, "internal": False,
                           "origin": [0, 0, 0], "dir": [0, 0, 1], "from": 0, "to": 30}
    assert not threaded(plain)
    bare = copy.deepcopy(mesh)
    for x in bare["faces"]:
        x.pop("thread", None)
    assert bare == plain
    # view.bin.gz carries it as it is
    r = service.get(f"/api/versions/{vid}/mesh.bin")
    assert r.status_code == 200
    raw = r.content if r.content[:2] == b"\x1f\x8b" else gzip.compress(r.content)
    assert viewmesh.decode(raw)["faces"] == mesh["faces"]
    m = service.post(f"/api/versions/{vid}/measure", json={"a": {"kind": "face", "id": f["id"]}}).json()
    assert m["a"]["thread"] == "M8x1.25 external" and m["a"]["diameter"] == 8
    assert "external thread M8x1.25" in anchors.describe({"kind": "face", "id": f["id"], "geom": f})


def test_tapped_blind_hole_shorter_thread(build):
    _, mesh = build(PLATE + 'cosmetic_thread("M5", at=(0, 0, 12), dir=(0, 0, -1), length=7)\n')
    (f,) = threaded(mesh)
    t = f["thread"]
    assert (t["internal"], t["label"], t["from"], t["to"]) == (True, "M5x0.8", 0, 7) and t["dir"] == [0, 0, -1]


def test_starts_left_tilted_axis_and_two_ends(build):
    src = HEAD + ("part = Cylinder(4, 40, align=MIN) + Pos(30, 0, 5) * Rot(0, 90, 0) * Cylinder(5, 20)\n"
                  'cosmetic_thread("Tr8x2", starts=4, left=True)\n'
                  'cosmetic_thread("M10", at=(20, 0, 5), dir=(1, 0, 0), length=5)\n'
                  'cosmetic_thread("M10", at=(40, 0, 5), dir=(-1, 0, 0), length=6)\n')
    _, mesh = build(src)
    a, b = sorted((f["thread"] for f in threaded(mesh)), key=lambda t: t["d"])
    assert (a["label"], a["starts"], a["left"], a["from"], a["to"]) == ("Tr8x2, 4 starts LH", 4, True, 0, 40)
    assert (b["from"], b["to"], b["more"]) == (0, 5, [[14, 20]])


def test_slotted_cylinder_and_tapping_size(build):
    src = HEAD + ("part = Cylinder(5, 20, align=MIN) - Box(2, 20, 8, align=MIN) - Cylinder(1.25, 20, align=MIN)\n"
                  'cosmetic_thread("M10")\ncosmetic_thread("M3", length=12)\n')
    _, mesh = build(src)
    out = [f["thread"] for f in threaded(mesh) if not f["thread"]["internal"]]
    inner = [f["thread"] for f in threaded(mesh) if f["thread"]["internal"]]
    assert out and all(t["label"] == "M10x1.5" for t in out)
    assert inner and all(t["label"] == "M3x0.5" and t["to"] <= 12 for t in inner)


@pytest.mark.parametrize("call, message", [
    ('cosmetic_thread("M5")', "has a diameter of 3.75 to 5.25 mm (nearest coaxial cylinder: 8 mm)"),
    ('cosmetic_thread("M8", at=(1, 0, 0))', "no coaxial cylinder at all"),
    ('cosmetic_thread("M8", at=(0, 0, 40), length=5)', "do not reach into the 5 mm"),
    ('cosmetic_thread("M8"); cosmetic_thread("M8x1")', "one cylindrical face can carry one thread size"),
    ('cosmetic_thread("M9")', "give pitch=")])
def test_no_match_fails_the_build(build, call, message):
    assert message in build(ROD + call + "\n", ok=False)


@pytest.mark.parametrize("slug, count, internal", [
    ("m3-socket-head-screw-20", 1, False), ("m5-hex-nut", 1, True), ("nema-23", 4, True), ("mgn12h-carriage", 4, True),
    ("gt2-pulley-20t", 1, True)])
def test_seed_scripts(tmp_path, slug, count, internal):
    """The starter-set scripts: their threads find their faces (run here, in process: our own code)."""
    from server import worker
    entry = next(e for e in library_seed.SEED if e["slug"] == slug)
    p = tmp_path / "part.py"
    p.write_text(library_seed.source(entry))
    threads = threads_runtime.Threads()
    ns = runpy.run_path(str(p), init_globals=threads.globals())
    _, mesh = worker.tessellate(ns["part"])
    threads.apply(mesh)
    found = threaded(mesh)
    assert len(found) == count and all(f["thread"]["internal"] == internal for f in found)
