"""Contract 12 phase 2: simulations read the mates (fastened = bonded, moving mates = joints with free directions)."""
import pytest

from test_sim import needs_solver
from test_sim_assembly import faces_of, make_study, run, two_blocks

pytestmark = needs_solver


def mate(service, ctx, typ, **kw):
    fa, fb = faces_of(service, ctx["va"]), faces_of(service, ctx["vb"])
    tip_a = [f["id"] for f in fa if abs(f["center"][0] - ctx["la"]) < 1e-6 and abs(f["normal"][0]) > 0.9][0]
    root_b = [f["id"] for f in fb if abs(f["center"][0]) < 1e-6 and abs(f["normal"][0]) > 0.9][0]
    r = service.post(f"/api/projects/{ctx['slug']}/mates", json={"type": typ, "a": f"{ctx['ia']}:face:{tip_a}",
                                                                  "b": f"{ctx['ib']}:face:{root_b}", **kw})
    assert r.status_code in (200, 201), r.text
    return r.json()["mate"]["id"] if "mate" in r.json() else r.json()["id"]


def disp(res):
    return res["summary"]["max_disp"]["value"]


def test_fastened_mate_equals_bonded_and_moving_mates(admin, service):
    ctx = two_blocks(admin, "Mate Sim")
    sid0 = make_study(admin, ctx, direction=(0, 1, 0))
    base = disp(run(admin, sid0))
    # fastened mate: bonded exactly like no mate
    mf = mate(service, ctx, "fastened")
    sid1 = make_study(admin, ctx, direction=(0, 1, 0))
    s = admin.get(f"/api/sims/{sid1}").json()
    assert s["contacts"][0]["mate"]["effect"] == "bonded"
    d1 = disp(run(admin, sid1))
    assert d1 == pytest.approx(base, rel=0.01)
    # turn it into a slider along X (connector Z = face normal = X)
    r = service.patch(f"/api/projects/{ctx['slug']}/mates/{mf}", json={"type": "slider", "limits": "0:20"})
    assert r.status_code == 200, r.text
    # a load across the rail is carried by the joint
    sid2 = make_study(admin, ctx, direction=(0, 1, 0))
    s = admin.get(f"/api/sims/{sid2}").json()
    assert s["contacts"][0]["mate"]["joint"] is True and not s["checks"], s["checks"]
    res = run(admin, sid2)
    assert disp(res) == pytest.approx(base, rel=0.1)
    assert res["summary"]["joints"]["pinned"] >= 1                 # the unloaded sliding motion is pinned (and said so)
    # a load along the free direction without a stop: a mechanism, reported before running
    sid3 = make_study(admin, ctx, direction=(1, 0, 0))
    s = admin.get(f"/api/sims/{sid3}").json()
    assert any("slide along X" in c for c in s["checks"]), s["checks"]
    r = admin.post(f"/api/sims/{sid3}/run")
    assert r.status_code == 409 and "slide along X" in r.text
    # locked for this study: solvable, same as bonded
    admin.patch(f"/api/sims/{sid3}", json={"mates": {str(mf): "locked"}})
    s = admin.get(f"/api/sims/{sid3}").json()
    assert not s["checks"] and s["contacts"][0]["mate"]["effect"] == "bonded"
    assert disp(run(admin, sid3)) > 0


def test_revolute_modal_skips_mechanism_mode(admin, service):
    ctx = two_blocks(admin, "Mate Modal")
    mate(service, ctx, "revolute")
    sid = make_study(admin, ctx, kind="modal")
    res = run(admin, sid)
    sm = res["summary"]
    assert sm["mechanism_modes_skipped"] == 1 and "mechanism" in sm["rigid_note"]
    assert all(m["freq"] > 1.0 for m in sm["modes"])
