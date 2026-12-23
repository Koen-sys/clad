"""Springs and flexible parts as bodies of a simulation: the solver gets the installed length, not the free one."""
import pytest

from test_sim import needs_solver
from test_sim_assembly import run
from test_springs import BLOCK, add, build, face, flex, insts, new_project

pytestmark = needs_solver
PAD = "from build123d import *\nh = flex(free=30, min=15)\npart = Box(10, 10, h, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
COIL = "part = compression_spring(od=12, wire=1.5, free=30, coils=5, ends='ground')\n"


def study(cl, slug, bodies, bcs, **extra):
    r = cl.post(f"/api/projects/{slug}/sims", json={"name": "s", "config": {"bodies": bodies}, **extra})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    r = cl.patch(f"/api/sims/{sid}", json={"bcs": bcs, "mesh": {"level": "coarse", "size": None}})
    assert r.status_code == 200, r.text
    return sid


def test_a_pad_is_solved_at_its_installed_length(service):
    slug = new_project(service, "Pad sim", [("pad", PAD)])
    i = add(service, slug, "pad", at=[0, 0, 0])
    vid = insts(service, slug)[i]["version_id"]
    bot, top = face(service, vid, 0, -1), face(service, vid, 30, 1)
    bcs = [{"id": "w", "kind": "fixed", "name": "floor", "body": "b1", "face_ids": [bot], "version_id": vid},
           {"id": "f", "kind": "force", "name": "push", "body": "b1", "face_ids": [top], "version_id": vid, "magnitude": 1000,
            "dir": {"mode": "vector", "vec": [0, 0, -1]}}]
    sid = study(service, slug, [{"instance": i, "material": {"key": "S235"}}], bcs)
    for length in (30, 20):                                    # the same study again after the pad is compressed: no old mesh
        if length != 30:
            flex(service, slug, i, length=length)
        d = run(service, sid)["summary"]["max_disp"]["value"]
        assert d == pytest.approx(1000 * length / (210000 * 100), rel=0.08), length


def test_a_compressed_coil_between_two_blocks(service):
    slug = new_project(service, "Coil sim", [("block", BLOCK), ("coil", COIL)])
    a, b, c = (add(service, slug, p, at=at) for p, at in (("block", [0, 0, 0]), ("block", [0, 0, 27]), ("coil", [60, 0, 0])))
    vid = insts(service, slug)[a]["version_id"]
    top, bot = face(service, vid, 5, 1), face(service, vid, 0, -1)
    st = flex(service, slug, c, between=[f"{a}:face:{top}", f"{b}:face:{bot}"])["flex"]
    assert st["length"] == pytest.approx(22)
    bcs = [{"id": "w", "kind": "fixed", "name": "floor", "body": "b1", "face_ids": [bot], "version_id": vid},
           {"id": "f", "kind": "force", "name": "push", "body": "b2", "face_ids": [top], "version_id": vid, "magnitude": 1,
            "dir": {"mode": "vector", "vec": [0, 0, -1]}}]
    sid = study(service, slug, [{"instance": i, "material": {"key": "S235"}} for i in (a, b, c)], bcs)
    s = service.get(f"/api/sims/{sid}").json()
    assert not s["checks"], s["checks"]                        # the coil reaches both blocks: nothing floats, nothing overlaps
    out = run(service, sid)["summary"]
    # the largest movement is at a corner of the upper block: the coil's own compression plus the tilt of its one-sided ends
    assert 0.8 / st["rate"] < out["max_disp"]["value"] < 3 / st["rate"], (out["max_disp"], st["rate"])
