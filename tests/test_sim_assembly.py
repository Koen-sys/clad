"""Contract 12, step 2: bonded assemblies (bodies = assembly instances, contacts, floating/interference checks, per-body results)."""
import numpy as np
import pytest

from test_sim import build, needs_solver, wait_run

E_STEEL = 210000.0
pytestmark = needs_solver


def block(length, h=4.0):
    return f"from build123d import *\npart = Box({length}, {h}, {h}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"


def new_project(admin, name):
    return admin.post("/api/projects", json={"name": name}).json()["slug"]


def add_part(admin, slug, name, src):
    admin.post(f"/api/projects/{slug}/parts", json={"name": name})
    vid = build(admin, slug, src, part=name)
    return vid


def add_inst(admin, slug, part, at, name=None):
    r = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, "at": list(at), **({"name": name} if name else {})})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def faces_of(admin, vid):
    return admin.get(f"/api/versions/{vid}/mesh").json()["faces"]


def end_face(faces, x, sign=None):
    return [f["id"] for f in faces if abs(f["center"][0] - x) < 1e-6 and abs(f["normal"][0]) > 0.9][0]


def two_blocks(admin, name, la=30.0, lb=30.0, gap=0.0, mat="S235"):
    """Two bonded blocks end to end along x: A at 0..la, B at la+gap..la+gap+lb. Returns ids and the study creator."""
    slug = new_project(admin, name)
    va = add_part(admin, slug, "blk-a", block(la))
    vb = add_part(admin, slug, "blk-b", block(lb))
    ia = add_inst(admin, slug, "blk-a", (0, 0, 0), "A")
    ib = add_inst(admin, slug, "blk-b", (la + gap, 0, 0), "B")
    fa, fb = faces_of(admin, va), faces_of(admin, vb)
    ctx = {"slug": slug, "va": va, "vb": vb, "ia": ia, "ib": ib, "wallA": end_face(fa, 0), "tipB": end_face(fb, lb), "la": la, "lb": lb}
    return ctx


def make_study(admin, ctx, kind="static", force=100.0, direction=(1, 0, 0), mat="S235", mesh="coarse", extra=None, bodies=None):
    sid = admin.post(f"/api/projects/{ctx['slug']}/sims", json={"name": "asm study", "type": kind,
                                                               "config": {"bodies": bodies or [
                                                                   {"instance": ctx["ia"], "material": {"key": mat}},
                                                                   {"instance": ctx["ib"], "material": {"key": mat}}]}}).json()["id"]
    bcs = [{"id": "fix", "kind": "fixed", "name": "Wall", "body": "b1", "face_ids": [ctx["wallA"]], "version_id": ctx["va"]}]
    if kind == "static":
        bcs.append({"id": "pull", "kind": "force", "name": "Pull", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"],
                    "magnitude": force, "dir": {"mode": "vector", "vec": list(direction)}})
    r = admin.patch(f"/api/sims/{sid}", json={"bcs": bcs, "mesh": {"level": mesh, "size": None}, **(extra or {})})
    assert r.status_code == 200, r.text
    return sid


def run(admin, sid, timeout=240):
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 202, r.text
    res = wait_run(admin, sid, r.json()["n"], timeout=timeout)
    assert res["status"] == "done", (res["error"], res.get("log", "")[-800:])
    return res


def test_two_bonded_blocks_in_tension_equal_one_block(admin):
    ctx = two_blocks(admin, "Asm Tension")
    sid = make_study(admin, ctx)
    s = admin.get(f"/api/sims/{sid}").json()
    assert len(s["bodies"]) == 2 and [c["enabled"] for c in s["contacts"]] == [True]
    assert s["contacts"][0]["area"] == pytest.approx(16.0, rel=0.05) and not s["floating"] and not s["checks"]
    res = run(admin, sid)
    summ = res["summary"]
    # one 60 mm block, same load: delta = P L / (A E)
    slug1 = new_project(admin, "Asm Tension One")
    v1 = build(admin, slug1, block(60.0))
    f1 = faces_of(admin, v1)
    sid1 = admin.post(f"/api/projects/{slug1}/sims", json={"name": "one"}).json()["id"]
    admin.patch(f"/api/sims/{sid1}", json={"bodies": [{"part": slug1, "material": {"key": "S235"}}],
                                           "bcs": [{"id": "f", "kind": "fixed", "face_ids": [end_face(f1, 0)], "version_id": v1},
                                                   {"id": "l", "kind": "force", "face_ids": [end_face(f1, 60)], "version_id": v1,
                                                    "magnitude": 100, "dir": {"mode": "vector", "vec": [1, 0, 0]}}],
                                           "mesh": {"level": "coarse", "size": None}})
    one = run(admin, sid1)["summary"]
    exact = 100 * 60 / (16 * E_STEEL)
    print(f"\nVALIDATION bonded tension: two blocks {summ['max_disp']['value']:.6f} mm, one block {one['max_disp']['value']:.6f} mm, "
          f"PL/AE {exact:.6f} mm")
    assert summ["max_disp"]["value"] == pytest.approx(one["max_disp"]["value"], rel=0.02)
    assert summ["max_disp"]["value"] == pytest.approx(exact, rel=0.03)
    assert summ["mesh"]["mode"] == "fragment"
    assert summ["reaction"]["error_pct"] < 0.5
    assert len(summ["bodies"]) == 2 and {b["name"] for b in summ["bodies"]} == {"A", "B"}
    # the surface has one set of vertices per body, so bodies can be hidden and exploded
    lay = admin.get(f"/api/sims/{sid}/runs/{res['n']}/results").json()["layout"]
    assert lay["bodies"] == 2 and lay["has_body"]


def test_two_part_cantilever_equals_one_part(admin):
    L, h, P = 80.0, 4.0, 100.0
    ctx = two_blocks(admin, "Asm Cantilever", 40.0, 40.0)
    sid = make_study(admin, ctx, force=P, direction=(0, 0, -1), mesh="medium")
    two = run(admin, sid)["summary"]
    tip = P * L ** 3 / (3 * E_STEEL * h ** 4 / 12)
    slug1 = new_project(admin, "Asm Cantilever One")
    v1 = build(admin, slug1, block(L))
    f1 = faces_of(admin, v1)
    sid1 = admin.post(f"/api/projects/{slug1}/sims", json={"name": "one"}).json()["id"]
    admin.patch(f"/api/sims/{sid1}", json={"bodies": [{"part": slug1, "material": {"key": "S235"}}],
                                           "bcs": [{"id": "f", "kind": "fixed", "face_ids": [end_face(f1, 0)], "version_id": v1},
                                                   {"id": "l", "kind": "force", "face_ids": [end_face(f1, L)], "version_id": v1,
                                                    "magnitude": P, "dir": {"mode": "vector", "vec": [0, 0, -1]}}],
                                           "mesh": {"level": "medium", "size": None}})
    one = run(admin, sid1)["summary"]
    print(f"\nVALIDATION two-part cantilever: {two['max_disp']['value']:.4f} mm, one part {one['max_disp']['value']:.4f} mm, "
          f"PL^3/3EI {tip:.4f} mm; root stress {two['max_vm']['value']:.1f} vs {one['max_vm']['value']:.1f} MPa")
    assert two["max_disp"]["value"] == pytest.approx(one["max_disp"]["value"], rel=0.02)
    assert two["max_disp"]["value"] == pytest.approx(tip, rel=0.05)
    assert two["max_vm"]["value"] == pytest.approx(one["max_vm"]["value"], rel=0.06)


def test_floating_body_and_contact_toggle(admin):
    ctx = two_blocks(admin, "Asm Floating")
    vc = add_part(admin, ctx["slug"], "blk-c", block(20.0))
    ic = add_inst(admin, ctx["slug"], "blk-c", (100, 0, 0), "Far")
    sid = make_study(admin, ctx, bodies=[{"instance": ctx["ia"]}, {"instance": ctx["ib"]}, {"instance": ic}])
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["floating"] == ["b3"] and any("Far" in c and "rigid-body" in c for c in s["checks"])
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 409 and "no connection to a fixture" in r.json()["detail"] and "Far" in r.json()["detail"]
    # without the far body: fine. Switching the one contact off leaves B floating
    admin.patch(f"/api/sims/{sid}", json={"bodies": [{"instance": ctx["ia"]}, {"instance": ctx["ib"]}]})
    s = admin.get(f"/api/sims/{sid}").json()
    assert not s["floating"] and len(s["contacts"]) == 1
    off = s["contacts"][0]["id"]
    s = admin.patch(f"/api/sims/{sid}", json={"contacts": {"off": [off]}}).json()
    assert s["floating"] == ["b2"] and s["contacts"][0]["enabled"] is False
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 409 and "B" in r.json()["detail"] and "no connection" in r.json()["detail"]


def test_interference_is_refused_unless_allowed(admin):
    ctx = two_blocks(admin, "Asm Interference")
    vc = add_part(admin, ctx["slug"], "blk-c", block(50.0))
    ic = add_inst(admin, ctx["slug"], "blk-c", (20, 0, 0), "Overlap")        # 20..70: overlaps A (0..30) and B (30..60), sticks out
    sid = make_study(admin, ctx, bodies=[{"instance": ctx["ia"]}, {"instance": ctx["ib"]}, {"instance": ic}])
    s = admin.get(f"/api/sims/{sid}").json()
    assert {tuple(sorted((x["a"], x["b"]))) for x in s["interference"]} == {("b1", "b3"), ("b2", "b3")}
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 409 and "overlap" in r.json()["detail"].lower() and "inst:" in r.json()["detail"]
    admin.patch(f"/api/sims/{sid}", json={"contacts": {"allow_interference": True}})
    res = run(admin, sid)
    assert res["summary"]["mesh"]["mode"] in ("fragment", "tie")


def test_tie_mode_and_automatic_fallback_for_small_gaps(admin):
    ctx = two_blocks(admin, "Asm Tie")
    sid = make_study(admin, ctx)
    bonded = run(admin, sid)["summary"]["max_disp"]["value"]
    admin.patch(f"/api/sims/{sid}", json={"contacts": {"fragment": False}})
    tied = run(admin, sid)["summary"]
    print(f"\nVALIDATION *TIE: tied {tied['max_disp']['value']:.6f} mm vs fused {bonded:.6f} mm, mode {tied['mesh']['mode']}")
    assert tied["mesh"]["mode"] == "tie" and tied["max_disp"]["value"] == pytest.approx(bonded, rel=0.03)
    # 0.03 mm gap (inside the 0.05 contact tolerance): the faces do not fuse, the contact falls back to *TIE by itself
    ctx2 = two_blocks(admin, "Asm Gap", gap=0.03)
    sid2 = make_study(admin, ctx2)
    assert len(admin.get(f"/api/sims/{sid2}").json()["contacts"]) == 1
    g = run(admin, sid2)["summary"]
    assert g["mesh"]["mode"] == "tie" and "tied" in g["mesh"]["fallback"]
    assert g["max_disp"]["value"] == pytest.approx(bonded, rel=0.05)


def test_per_body_results_weakest_body_and_mesh_cache(admin):
    ctx = two_blocks(admin, "Asm Weakest")
    sid = make_study(admin, ctx, bodies=[{"instance": ctx["ia"], "material": {"key": "S235"}},
                                         {"instance": ctx["ib"], "material": {"key": "PLA", "knockdown": 0.5}}], force=50)
    r1 = run(admin, sid)
    s = r1["summary"]
    assert s["weakest"]["name"] == "B" and s["weakest"]["material"].startswith("PLA")
    byname = {b["name"]: b for b in s["bodies"]}
    assert byname["A"]["safety_factor"] > byname["B"]["safety_factor"] and s["safety_factor"] == byname["B"]["safety_factor"]
    assert byname["B"]["max_disp"]["value"] > byname["A"]["max_disp"]["value"] * 0.5
    assert r1["timings"].get("mesh_cached") is None
    # only the load changes: the mesh is reused
    bcs = admin.get(f"/api/sims/{sid}").json()["bcs"]
    bcs = [{**b, **({"magnitude": 20} if b["kind"] == "force" else {})} for b in bcs]
    admin.patch(f"/api/sims/{sid}", json={"bcs": bcs})
    r2 = run(admin, sid)
    assert r2["timings"]["mesh_cached"] is True and r2["timings"]["mesh_s"] == 0
    assert r2["summary"]["max_disp"]["value"] == pytest.approx(r1["summary"]["max_disp"]["value"] * 20 / 50, rel=0.02)
    # a different mesh setting re-meshes
    admin.patch(f"/api/sims/{sid}", json={"mesh": {"level": "medium", "size": None}})
    r3 = run(admin, sid)
    assert not r3["timings"].get("mesh_cached")


def test_whole_part_gravity_load_and_rejections(admin):
    ctx = two_blocks(admin, "Asm Gravity")
    sid = make_study(admin, ctx)
    bcs = admin.get(f"/api/sims/{sid}").json()["bcs"]
    keep = [{**b} for b in bcs if b["kind"] == "fixed"]
    r = admin.patch(f"/api/sims/{sid}", json={"bcs": keep + [{"id": "gB", "kind": "gravity", "name": "Weight of B", "body": "b2",
                                                              "dir": {"mode": "vector", "vec": [0, 0, -1]}}]})
    assert r.status_code == 200, r.text
    res = run(admin, sid)
    w = 16 * 30 * 7.85e-9 * 9810           # N, the weight of the 30 mm block B
    assert abs(res["summary"]["reaction"]["applied"][2]) == pytest.approx(w, rel=0.01)
    assert res["summary"]["reaction"]["error_pct"] < 1
    # a fixed/force/pressure bc with no faces is blocked, not silently ignored
    r = admin.patch(f"/api/sims/{sid}", json={"bcs": keep + [{"id": "x", "kind": "force", "body": "b2", "magnitude": 5}]})
    assert r.status_code == 200
    assert admin.post(f"/api/sims/{sid}/run").status_code == 409


def test_contact_analysis_runs_in_the_sandbox_and_is_cached(appmod, admin, monkeypatch):
    from server import sandbox
    from server.sim import multibody, store
    ctx = two_blocks(admin, "Asm Cache")
    sid = make_study(admin, ctx)
    calls = []
    real = sandbox.run

    def spy(args, **kw):
        calls.append(args[0])
        return real(args, **kw)
    monkeypatch.setattr(sandbox, "run", spy)
    multibody._contact_cache.clear()
    for _ in range(3):
        s = admin.get(f"/api/sims/{sid}").json()
        assert len(s["contacts"]) == 1
    assert calls == ["server.sim.contactworker"]           # geometry is analysed in the sandbox, once for an unchanged assembly
    # a moved instance changes the geometry key: analysed again
    admin.patch(f"/api/projects/{ctx['slug']}/assembly/instances/{ctx['ib']}", json={"at": [30.0, 0, 0.01]})
    admin.get(f"/api/sims/{sid}")
    assert calls.count("server.sim.contactworker") == 2
