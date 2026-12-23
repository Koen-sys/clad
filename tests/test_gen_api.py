"""Contract 19, stage 1: generative studies (config, anchors, isolation), runs (queue shared with sim, cancel, restart,
auto_adjust, clean-up), CLI, brief, and the L-bracket end to end. Real sandboxed solves on small grids."""
import importlib.machinery
import importlib.util
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from conftest import ROOT, new_user
from test_accounts import _free_port

BOXY = "from build123d import *\npart = Box(%s, %s, %s, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
SPHERE = "from build123d import *\npart = Sphere(10)\n"
FINAL = ("done", "failed", "cancelled")
FAKE_SNAPSHOT = json.dumps({"design": {"version_id": 1, "version_num": 1}, "settings": {"quality": "draft"}, "cases": []})


@pytest.fixture(scope="module", autouse=True)
def voxel_checks():
    """These tests are about the studies and runs, and their figures are those of the quick voxel check (the CalculiX check has
    its own tests). The bracket acceptance test goes back to the preferred method."""
    from server.gen import check
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(check.METHODS, "ccx", check.METHODS["voxel"])
        yield


def build(client, slug, src, part=None):
    url = f"/api/projects/{slug}/versions" if not part else f"/api/projects/{slug}/parts/{part}/versions"
    r = client.post(url, json={"source": src, "message": "v"})
    assert r.status_code == 201, r.text
    return r.json()["version"]["id"]


def project(client, name, src=BOXY % (40, 20, 10)):
    r = client.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    vid = build(client, slug, src)
    part = client.get(f"/api/projects/{slug}/parts").json()
    part = (part["parts"] if isinstance(part, dict) else part)[0]["slug"]
    return {"slug": slug, "vid": vid, "part": part}


def faces_of(client, vid):
    return client.get(f"/api/versions/{vid}/mesh").json()["faces"]


def end_faces(client, vid):
    faces = faces_of(client, vid)
    x0 = next(f["id"] for f in faces if f["normal"][0] < -0.9)
    x1 = next(f["id"] for f in faces if f["normal"][0] > 0.9)
    return x0, x1


# 1,000 cells of 2 mm: a run takes a few seconds, most of it starting the sandboxed processes
SMALL = {"cell": 2.0, "min_member": 4.0, "pad": 2.0, "max_iter": 12, "auto_adjust": False, "material": {"key": "S235"}}


def make_study(client, pr, name="Study", settings=None):
    x0, x1 = end_faces(client, pr["vid"])
    r = client.post(f"/api/projects/{pr['slug']}/gens", json={"name": name})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    cfg = {"supports": [{"id": "wall", "name": "Wall", "face_ids": [x0], "version_id": pr["vid"]}],
           "cases": [{"id": "c1", "name": "Tip", "loads": [{"id": "tip", "kind": "force", "name": "Tip load", "face_ids": [x1],
                                                          "version_id": pr["vid"], "magnitude": 100,
                                                          "dir": {"mode": "vector", "vec": [0, 0, -1]}}]}],
           "settings": {**SMALL, **(settings or {})}}
    r = client.patch(f"/api/gens/{sid}", json=cfg)
    assert r.status_code == 200, r.text
    return r.json()


def start(client, sid):
    r = client.post(f"/api/gens/{sid}/run")
    assert r.status_code == 202, r.text
    return r.json()["n"]


def run_of(client, sid, n):
    r = client.get(f"/api/gens/{sid}/runs/{n}")
    assert r.status_code == 200, r.text
    return r.json()


def wait(client, sid, n, until=FINAL, timeout=170):
    end = time.time() + timeout
    while time.time() < end:
        r = run_of(client, sid, n)
        if r["status"] in until:
            return r
        time.sleep(0.2)
    raise AssertionError(f"run {n} still {r['status']}")


def idle(timeout=60):
    """Wait until the runner is between runs (its clean-up after a cancel or delete is then over)."""
    from server.gen import routes
    end = time.time() + timeout
    while time.time() < end:
        if routes.RUNNER.current is None:
            return
        time.sleep(0.1)
    raise AssertionError("the runner is still busy")


def gdir(appmod, slug, sid):
    with appmod.db() as con:
        pid = appmod.project_row(con, slug)["id"]
    return appmod.DATA / "projects" / str(pid) / "gens" / str(sid)


def rows(appmod, table, sid):
    with appmod.db() as con:
        key = "id" if table == "gen_studies" else "study_id"
        return con.execute(f"SELECT COUNT(*) FROM {table} WHERE {key}=?", (sid,)).fetchone()[0]


@pytest.fixture(scope="module")
def box(appmod, admin):
    return project(admin, "Gen Box")


@pytest.fixture(scope="module")
def done_run(admin, box):
    s = make_study(admin, box, name="Done study")
    n = start(admin, s["id"])
    r = wait(admin, s["id"], n)
    assert r["status"] == "done", (r["error"], r["log"])
    return {"sid": s["id"], "n": n, "run": r}


# ---------------------------------------------------------------- config
def test_status_and_new_study(admin, box):
    st = admin.get("/api/gen-status").json()
    assert st["engine"]["name"] == "simp" and st["engine"]["available"], st
    assert st["limits"]["mem_mb"] > 0 and "ccx_available" in st
    r = admin.post(f"/api/projects/{box['slug']}/gens", json={})
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["config"]["design"] == {"part": box["part"], "version": "latest"}
    assert s["config"]["settings"]["quality"] == "normal" and s["config"]["settings"]["safety_factor"] == 2.0
    assert "engine" not in s["config"]["settings"]
    assert any("support" in p for p in s["problems"]) and any("load" in p for p in s["problems"]), s["problems"]
    assert s["design_info"]["volume_mm3"] == pytest.approx(8000, rel=1e-3) and s["design_info"]["mesh"].endswith("/mesh")
    assert s["estimate"]["cells"] == pytest.approx(90000, rel=0.02)
    r = admin.post(f"/api/gens/{s['id']}/run")
    assert r.status_code == 409 and "support" in r.text, r.text


BAD = [
    ({"settings": {"nonsense": 1}}, "unknown setting"),
    ({"settings": {"engine": "simp"}}, "unknown setting engine"),
    ({"settings": {"quality": "ultra"}}, "quality"),
    ({"settings": {"safety_factor": 0}}, "safety factor"),
    ({"settings": {"print_dir": "up"}}, "print direction"),
    ({"settings": {"max_iter": 5000}}, "max_iter"),
    ({"settings": {"auto_adjust": "yes"}}, "auto_adjust"),
    ({"settings": {"material": {"key": "WOOD"}}}, "unknown material"),
    ({"settings": {"target": {"mode": "mass"}}}, "mass_g"),
    ({"settings": {"target": {"mode": "fraction", "fraction": 0.99}}}, "fraction"),
    ({"cases": []}, "load cases"),
    ({"cases": [{"loads": [{"kind": "magic"}]}]}, "load kind"),
    ({"cases": [{"weight": -1, "loads": []}]}, "weight"),
    ({"cases": [{"loads": [{"kind": "force", "magnitude": "lots"}]}]}, "force"),
    ({"cases": [{"loads": [{"kind": "force", "face_ids": [999]}]}]}, "face 999"),
    ({"cases": [{"loads": [{"kind": "mass", "kg": 1}]}]}, "centre of gravity"),
    ({"cases": [{"loads": [{"kind": "torque", "magnitude": 0}]}]}, "zero"),
    ({"regions": [{"kind": "hole"}]}, "region"),
    ({"regions": [{"kind": "keep", "source": "part", "part": "nope"}]}, "no longer exists"),
    ({"supports": "all"}, "valid list"),            # refused by the request model (422)
    ({"design": {"part": "nope"}}, "no longer exists"),
    ({"design": {"part": None}}, "design needs a part"),
]


def test_config_validation(admin, box):
    s = make_study(admin, box, name="Validation")
    for patch, word in BAD:
        r = admin.patch(f"/api/gens/{s['id']}", json=patch)
        assert r.status_code == (422 if "list" == word[-4:] else 400) and word in r.text, (patch, r.status_code, r.text)
    after = admin.get(f"/api/gens/{s['id']}").json()
    assert after["config"] == s["config"]                       # nothing was half saved
    # settings merge key by key; a config sent back as it came keeps its anchors
    r = admin.patch(f"/api/gens/{s['id']}", json={"settings": {"quality": "fine"}, "name": "Renamed"})
    assert r.status_code == 200 and r.json()["config"]["settings"]["cell"] == 2.0 and r.json()["name"] == "Renamed"
    cfg = r.json()["config"]
    r = admin.patch(f"/api/gens/{s['id']}", json={k: cfg[k] for k in ("supports", "cases", "regions")})
    assert r.status_code == 200 and r.json()["config"]["supports"] == cfg["supports"] and r.json()["config"]["cases"] == cfg["cases"]


def test_problems_before_a_run(admin, box):
    x0, x1 = end_faces(admin, box["vid"])
    s = make_study(admin, box, name="Problems")
    sid = s["id"]
    assert s["problems"] == [], s["problems"]

    def problems(**patch):
        r = admin.patch(f"/api/gens/{sid}", json=patch)
        assert r.status_code == 200, r.text
        return " | ".join(r.json()["problems"])

    assert "below 2 cells" in problems(settings={"min_member": 3.0})
    assert "Too big" in problems(settings={"min_member": 4.0, "cell": 0.2})
    assert "Target mass" in problems(settings={"cell": 2.0, "target": {"mode": "mass", "mass_g": 500}})
    load = {"id": "tip", "kind": "force", "face_ids": [x0], "version_id": box["vid"]}
    assert "also supported" in problems(settings={"target": {"mode": "fraction", "fraction": 0.3}},
                                        cases=[{"id": "c1", "loads": [load]}])
    assert "weight 0" in problems(cases=[{"id": "c1", "weight": 0, "loads": [{**load, "face_ids": [x1]}]}])


def test_owner_isolation(appmod, admin, done_run, box):
    other = new_user(appmod, "gen-other@example.com")
    sid, n = done_run["sid"], done_run["n"]
    base = f"/api/gens/{sid}"
    calls = [("get", base), ("patch", base), ("delete", base), ("post", base + "/duplicate"), ("post", base + "/run"),
             ("get", base + "/runs"), ("get", f"{base}/runs/{n}"), ("post", f"{base}/runs/{n}/cancel"),
             ("delete", f"{base}/runs/{n}"), ("get", f"{base}/runs/{n}/preview"), ("get", f"{base}/runs/{n}/stl"),
             ("get", f"{base}/runs/{n}/results"), ("get", f"{base}/runs/{n}/case/0"), ("get", f"{base}/runs/{n}/sections"),
             ("get", base + "/brief"), ("post", base + "/verify"), ("get", f"/api/projects/{box['slug']}/gens"),
             ("post", f"/api/projects/{box['slug']}/gens"), ("post", f"/api/projects/{box['slug']}/gens/setup")]
    for method, url in calls:
        kw = {"json": {"spec": {}} if url.endswith("setup") else {}} if method in ("post", "patch") else {}
        r = getattr(other, method)(url, **kw)
        assert r.status_code == 404, (method, url, r.status_code, r.text)
    assert other.get("/api/gens/abc").status_code == 404
    assert admin.get(base).status_code == 200


# ---------------------------------------------------------------- a finished run
def test_run_results_and_files(appmod, admin, box, done_run):
    sid, n, run = done_run["sid"], done_run["n"], done_run["run"]
    s = run["summary"]
    assert s["method"] == "voxel" and s["approximate"] is True and s["safety_factor"] > 0
    assert s["cases"][0]["reaction"]["error_pct"] < 0.5, s["cases"][0]["reaction"]
    assert s["cases"][0]["reaction"]["applied"][2] == pytest.approx(-100, rel=1e-3)
    assert s["mass_g"] == pytest.approx(s["volume_mm3"] * 7.85 / 1000, rel=1e-3)
    assert s["laps"] and s["best_lap"] == 1 and run["progress"]["stage"] == "done"
    d = gdir(appmod, box["slug"], sid) / "runs" / str(n)
    assert sorted(f.name for f in d.iterdir()) == ["case_0.bin", "density.npz", "preview.bin", "result.npz", "result.stl",
                                                  "results.json"]
    base = f"/api/gens/{sid}/runs/{n}"
    res = admin.get(base + "/results").json()
    V, T = res["layout"]["vertices"], res["layout"]["triangles"]
    assert len(admin.get(base + "/case/0").content) == V * 4 * 8 + T * 4 * 5
    pv = admin.get(base + "/preview").content
    nv, nt = struct.unpack("<II", pv[:8])
    assert len(pv) == 8 + 12 * nv + 12 * nt
    assert admin.get(base + "/case/1").status_code == 404 and admin.get(base + "/case/99").status_code == 404
    r = admin.get(base + "/stl")
    assert r.status_code == 200 and "gen-box-Done-study.stl" in r.headers["content-disposition"]
    import trimesh
    mesh = trimesh.load(io.BytesIO(r.content), file_type="stl")
    assert mesh.is_watertight and len(mesh.split(only_watertight=False)) == 1
    assert admin.post(f"/api/gens/{sid}/verify", json={}).status_code == 422          # no part named


def test_brief_is_short(appmod, admin, done_run):
    text = admin.get(f"/api/gens/{done_run['sid']}/brief").json()["text"]
    assert len(text) <= 1200 and "safety factor" in text and "APPROXIMATE" in text and "Tip" in text, text
    from server.gen import agent
    s = done_run["run"]["summary"]
    big = {**s, "cases": [{**s["cases"][0], "id": f"c{i}", "name": "A rather long load case name " + str(i)} for i in range(8)],
           "warnings": ["a long warning " * 10] * 4}
    r = {"n": 1, "summary": json.dumps(big), "snapshot": json.dumps(done_run["run"]["snapshot"])}
    assert len(agent.compact({"id": 1, "name": "x" * 80}, r)) <= 1200
    assert len(agent.compact({"id": 1, "name": "x"}, r, detail=True)) <= 3600


def test_symlinked_result_is_not_served(appmod, admin, box):
    s = make_study(admin, box, name="Symlink")
    with appmod.db() as con:
        pid = appmod.project_row(con, box["slug"])["id"]
        con.execute("INSERT INTO gen_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,1,'done',?,0)",
                    (s["id"], pid, FAKE_SNAPSHOT))
    d = gdir(appmod, box["slug"], s["id"]) / "runs" / "1"
    d.mkdir(parents=True)
    (d / "result.stl").symlink_to("/etc/hostname")
    assert admin.get(f"/api/gens/{s['id']}/runs/1/stl").status_code == 404


# ---------------------------------------------------------------- the check
def test_check_balances_forces_and_moments(appmod, admin, box):
    """What the check applies and reacts must be the resultants of the loads on the design faces (voxel.resultant)."""
    import numpy as np
    from server.gen import store, voxel
    x0, x1 = end_faces(admin, box["vid"])
    s = make_study(admin, box, name="Balance")
    on = {"face_ids": [x1], "version_id": box["vid"]}
    cases = [{"id": "c1", "name": "Twist", "loads": [{"id": "t", "kind": "torque", "magnitude": 3, **on}]},
             {"id": "c2", "name": "Mass", "loads": [{"id": "m", "kind": "mass", "kg": 2, "point": [60, 5, 12], **on},
                                                    {"id": "p", "kind": "pressure", "magnitude": 0.2, **on}]}]
    assert admin.patch(f"/api/gens/{s['id']}", json={"cases": cases}).status_code == 200
    n = start(admin, s["id"])
    r = wait(admin, s["id"], n)
    assert r["status"] == "done", (r["error"], r["log"])
    mesh = admin.get(f"/api/versions/{box['vid']}/mesh").json()
    V, T, F = store.mesh_arrays(mesh)
    V, T, F = voxel.weld(V, T, F)
    for case, got in zip(cases, r["summary"]["cases"]):
        force, moment = np.zeros(3), np.zeros(3)
        for ld in case["loads"]:
            f, m, about = voxel.resultant({**ld, "faces": [x1]}, V, T, F, mesh["faces"])
            force, moment = force + f, moment + m + np.cross(about, f)
        rc = got["reaction"]
        size = max(np.linalg.norm(moment), 40 * np.linalg.norm(force))
        assert np.allclose(rc["applied"], force, atol=1e-3 * size / 40), (case["name"], rc, force)
        assert np.allclose(rc["applied_moment"], moment, atol=1e-3 * size), (case["name"], rc, moment)
        assert rc["error_pct"] < 0.5 and rc["moment_error_pct"] < 0.5, (case["name"], rc)


def test_closed_cavities_are_counted():
    import manifold3d as m3
    from server.gen import check, voxel
    solid = m3.Manifold.cube([10, 10, 10]) - m3.Manifold.cube([2, 2, 2]).translate([4, 4, 4])
    V, T = voxel.mesh_of(solid)
    assert check.cavities(V, T) == (1, pytest.approx(8.0))
    V, T = voxel.mesh_of(m3.Manifold.cube([10, 10, 10]))
    assert check.cavities(V, T) == (0, 0.0)


# ---------------------------------------------------------------- anchors
def test_anchors_after_a_rebuild(appmod, admin):
    pr = project(admin, "Gen Anchors")
    s = make_study(admin, pr, name="Anchors")
    sid = s["id"]
    old = s["config"]["supports"][0]
    v2 = build(admin, pr["slug"], BOXY % (44, 20, 10), part=pr["part"])
    s2 = admin.get(f"/api/gens/{sid}").json()
    sup, ld = s2["config"]["supports"][0], s2["config"]["cases"][0]["loads"][0]
    assert sup["status"] in ("exact", "moved") and ld["status"] in ("exact", "moved"), (sup, ld)
    assert sup["version_id"] == old["version_id"] and s2["design_info"]["version_id"] == v2
    assert faces_of(admin, v2)[ld["face_ids_now"][0]]["center"][0] == pytest.approx(44)
    n = start(admin, sid)                                       # the run keeps the re-matched anchors
    r = run_of(admin, sid, n)
    admin.post(f"/api/gens/{sid}/runs/{n}/cancel")
    assert r["version_id"] == v2
    assert admin.get(f"/api/gens/{sid}").json()["config"]["supports"][0]["version_id"] == v2
    idle()
    build(admin, pr["slug"], SPHERE, part=pr["part"])
    s3 = admin.get(f"/api/gens/{sid}").json()
    assert s3["config"]["supports"][0]["status"] in ("weak", "lost")
    assert any("Pick the faces again" in p for p in s3["problems"]), s3["problems"]
    assert admin.post(f"/api/gens/{sid}/run").status_code == 409


# ---------------------------------------------------------------- queue, cancel, restart
def test_lock_order_and_cancel():
    from server import heavy
    order, stop = [], threading.Event()

    def job(name, cancelled=lambda: False):
        with heavy.slot(cancelled, poll=0.02) as ok:
            order.append((name, ok))

    with heavy.slot() as ok:
        assert ok
        a = threading.Thread(target=job, args=("a",))
        b = threading.Thread(target=job, args=("b", stop.is_set))
        c = threading.Thread(target=job, args=("c",))
        for t in (a, b, c):
            t.start()
            time.sleep(0.1)
        stop.set()
        b.join(5)
        assert order == [("b", False)]
    a.join(5)
    c.join(5)
    assert order == [("b", False), ("a", True), ("c", True)] and not heavy.busy()


def test_queued_behind_the_shared_lock(admin, box):
    from server import heavy
    a, b = make_study(admin, box, name="Queue A"), make_study(admin, box, name="Queue B")
    idle()
    with heavy.slot():
        na, nb = start(admin, a["id"]), start(admin, b["id"])
        time.sleep(1.0)
        assert run_of(admin, a["id"], na)["status"] == "queued" and run_of(admin, b["id"], nb)["status"] == "queued"
        assert admin.delete(f"/api/gens/{a['id']}/runs/{na}").status_code == 409
        assert admin.post(f"/api/gens/{a['id']}/runs/{na}/cancel").json() == {"cancelled": True}
        r = run_of(admin, a["id"], na)
        assert r["status"] == "cancelled" and r["started"] is None
    assert wait(admin, b["id"], nb)["status"] == "done"
    assert run_of(admin, a["id"], na)["status"] == "cancelled"
    assert admin.post(f"/api/gens/{a['id']}/runs/{na}/cancel").json() == {"cancelled": False}
    assert admin.delete(f"/api/gens/{a['id']}/runs/{na}").status_code == 204


def test_simulation_waits_for_the_same_lock(admin, box):
    from server import heavy
    from server.sim.solvers import available
    if not available()[0]:
        pytest.skip("CalculiX missing")
    x0, x1 = end_faces(admin, box["vid"])
    sim = admin.post(f"/api/projects/{box['slug']}/sims", json={"name": "Waits"}).json()["id"]
    r = admin.patch(f"/api/sims/{sim}", json={
        "bcs": [{"id": "f", "kind": "fixed", "name": "Wall", "face_ids": [x0], "version_id": box["vid"]},
                {"id": "l", "kind": "force", "name": "Tip", "face_ids": [x1], "version_id": box["vid"], "magnitude": 10}],
        "mesh": {"level": "coarse", "size": None}})
    assert r.status_code == 200, r.text
    with heavy.slot():
        n = admin.post(f"/api/sims/{sim}/run").json()["n"]
        time.sleep(1.0)
        assert admin.get(f"/api/sims/{sim}/runs/{n}").json()["status"] == "queued"
    end = time.time() + 90
    while admin.get(f"/api/sims/{sim}/runs/{n}").json()["status"] not in FINAL and time.time() < end:
        time.sleep(0.3)
    assert admin.get(f"/api/sims/{sim}/runs/{n}").json()["status"] == "done"


@pytest.mark.parametrize("first", ["vibration", "generative"])
def test_vibration_and_generative_runs_take_turns(admin, box, monkeypatch, first):
    from server import heavy
    from server.gen import routes as genroutes
    from server.sim import routes as simroutes
    from server.sim.solvers import available
    if not available()[0]:
        pytest.skip("CalculiX missing")
    x0, x1 = end_faces(admin, box["vid"])
    vib = admin.post(f"/api/projects/{box['slug']}/sims", json={"name": f"Shake {first}", "type": "vibration", "config": {
        "bodies": [{"part": box["part"], "version": "latest", "material": {"key": "S235"}}]}}).json()["id"]
    r = admin.patch(f"/api/sims/{vib}", json={
        "bcs": [{"id": "f", "kind": "fixed", "name": "Wall", "face_ids": [x0], "version_id": box["vid"]},
                {"id": "l", "kind": "force", "name": "Tip", "face_ids": [x1], "version_id": box["vid"], "magnitude": 10}],
        "vib": {"modes": 4, "speeds": [{"name": "spindle", "min_rpm": 6000}],
                "outputs": [{"id": "tip", "name": "tip", "body": "b1", "face_ids": [x1], "version_id": box["vid"]}]},
        "mesh": {"level": "coarse", "size": None}})
    assert r.status_code == 200, r.text
    gen = make_study(admin, box, name=f"Turns {first}")["id"]
    idle()
    spans = []
    for name, runner in (("vibration", simroutes.RUNNER), ("generative", genroutes.RUNNER)):
        def timed(run_id, name=name, real=runner._execute):
            t = time.time()
            try:
                real(run_id)
            finally:
                spans.append((name, t, time.time()))
        monkeypatch.setattr(runner, "_execute", timed)

    def status(name):
        url = f"/api/sims/{vib}" if name == "vibration" else f"/api/gens/{gen}"
        return admin.get(f"{url}/runs/{runs[name]}").json()

    runs = {}
    with heavy.slot():
        for name in (first, "generative" if first == "vibration" else "vibration"):
            r = admin.post(f"/api/sims/{vib}/run" if name == "vibration" else f"/api/gens/{gen}/run")
            assert r.status_code == 202, r.text
            runs[name] = r.json()["n"]
            time.sleep(0.7)                              # it is in the queue of the lock before the next one comes
        assert [status(n)["status"] for n in runs] == ["queued", "queued"]
    end = time.time() + 170
    while len(spans) < 2 and time.time() < end:
        time.sleep(0.2)
    assert [s[0] for s in spans] == list(runs), spans     # in the order they were started
    assert spans[0][2] <= spans[1][1], spans              # and never at the same time
    assert [status(n)["status"] for n in runs] == ["done", "done"], [status(n).get("error") for n in runs]


@pytest.mark.parametrize("stage", ["preparing", "optimizing", "checking"])
def test_cancel_while_running(appmod, admin, box, stage):
    s = make_study(admin, box, name=f"Cancel {stage}", settings={"cell": 0.8, "min_member": 2.4, "pad": 2.0, "max_iter": 300
                                                                if stage == "optimizing" else 15})
    idle()
    n = start(admin, s["id"])
    wait(admin, s["id"], n, until=(stage,) + FINAL)
    assert run_of(admin, s["id"], n)["status"] == stage
    t0 = time.time()
    assert admin.post(f"/api/gens/{s['id']}/runs/{n}/cancel").json() == {"cancelled": True}
    r = wait(admin, s["id"], n, timeout=30)
    assert r["status"] == "cancelled" and time.time() - t0 < 15, r
    idle()
    d = gdir(appmod, box["slug"], s["id"]) / "runs" / str(n)
    assert not any(f.name.endswith(".npz") and f.name.startswith(("design", "region")) for f in d.iterdir())
    assert not (d / "job.json").exists() and not (d / "tmp").exists()
    assert admin.get(f"/api/gens/{s['id']}/runs/{n}/stl").status_code == 409


# ---------------------------------------------------------------- feasibility, sections, verify (a small beam with a pin hole)
HOLED = ("from build123d import *\n"
         "part = Box(40, 20, 10, align=(Align.MIN, Align.CENTER, Align.MIN)) - Pos(8, 0, 5) * Cylinder(2.5, 30, rotation=(90, 0, 0))\n")


@pytest.fixture(scope="module")
def beam(appmod, admin):
    """A study that cannot reach its target (safety factor 100) and its finished run."""
    pr = project(admin, "Gen Beam", HOLED)
    x0, x1 = end_faces(admin, pr["vid"])
    pr["hole"] = next(f["id"] for f in faces_of(admin, pr["vid"]) if f["type"] == "CYLINDER")
    r = admin.post(f"/api/projects/{pr['slug']}/gens", json={"name": "Beam"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    r = admin.patch(f"/api/gens/{sid}", json={
        "supports": [{"id": "wall", "name": "Wall", "face_ids": [x0], "version_id": pr["vid"]},
                     {"id": "pin", "name": "Pin", "face_ids": [pr["hole"]], "version_id": pr["vid"]}],
        "cases": [{"id": "c1", "name": "Tip", "loads": [{"id": "tip", "kind": "force", "name": "Tip load", "face_ids": [x1],
                                                       "version_id": pr["vid"], "magnitude": 100,
                                                       "dir": {"mode": "vector", "vec": [0, 0, -1]}}]}],
        "settings": {**SMALL, "auto_adjust": True, "safety_factor": 100, "material": {"key": "PLA"},
                     "target": {"mode": "fraction", "fraction": 0.3}}})
    assert r.status_code == 200, r.text
    n = start(admin, sid)
    run = wait(admin, sid, n)
    assert run["status"] == "done", (run["error"], run["log"])
    return {**pr, "sid": sid, "n": n, "run": run}


def test_an_unreachable_target_stops_early(admin, beam):
    sid, n = beam["sid"], beam["n"]
    sm = beam["run"]["summary"]
    laps, full = sm["laps"], sm["full_design_safety_factor"]
    print(f"\nlaps {[(x['volume_fraction'], x['safety_factor']) for x in laps]}, full design {full}")
    assert 0 < full < 100 and not sm["meets_target"]              # the real full-design factor, nothing faked
    assert sm["full_design_method"] == "voxel", sm
    stronger = full >= 1.25 * laps[0]["safety_factor"]
    assert len(laps) == (2 if stronger else 1), laps                     # never three laps towards a hopeless target
    if stronger:
        assert laps[1]["volume_fraction"] == pytest.approx(0.9, abs=0.01)
    best = max(laps, key=lambda x: x["safety_factor"])
    assert sm["best_lap"] == best["lap"] and sm["safety_factor"] == best["safety_factor"]
    note = f"Even the full design space only reaches safety factor {full:.2f} for load case Tip"
    assert any(w.startswith(note) for w in sm["warnings"]), sm["warnings"]
    brief = admin.get(f"/api/gens/{sid}/brief").json()["text"]
    assert brief.count(note) == 1, brief
    import trimesh
    mesh = trimesh.load(io.BytesIO(admin.get(f"/api/gens/{sid}/runs/{n}/stl").content), file_type="stl")
    assert abs(mesh.volume) == pytest.approx(sm["volume_mm3"], rel=1e-3)         # the files are those of the lap it reports
    res = admin.get(f"/api/gens/{sid}/runs/{n}/results").json()
    assert res["summary"]["best_lap"] == best["lap"] and res["layout"]["triangles"] > 0


@pytest.mark.parametrize("k, count", [(1.2, 1), (1.3, 2)])
def test_a_last_lap_only_when_the_full_design_is_clearly_stronger(admin, beam, monkeypatch, k, count):
    """A hopeless target: the full design check is made to report k times what lap 1 got. Below 1.25 there is no second lap."""
    from server.gen import check
    real, first = check.METHODS["voxel"], []

    def fake(rundir, *a):
        out = real(rundir, *a)
        if rundir.name == "full":
            out["safety_factor"] = round(k * first[0], 4)
        else:
            first.append(out["safety_factor"])
        return out

    monkeypatch.setitem(check.METHODS, "voxel", fake)
    monkeypatch.setitem(check.METHODS, "ccx", fake)
    _set(admin, beam["sid"], safety_factor=100, auto_adjust=True, target={"mode": "fraction", "fraction": 0.3})
    r = _finish(admin, beam["sid"], start(admin, beam["sid"]))
    sm = r["summary"]
    assert len(sm["laps"]) == count and not sm["meets_target"], (sm["laps"], r["log"])
    assert sm["full_design_safety_factor"] == round(k * sm["laps"][0]["safety_factor"], 4)
    if count == 2:
        assert sm["laps"][1]["volume_fraction"] == pytest.approx(0.9, abs=0.01)


def test_lost_supports_and_pads_are_said_first(admin, beam):
    """In the warnings and in the brief (what `clad gen results` prints), ahead of everything the length limit could cut."""
    from server.gen import agent, runner
    lost = ["the support 'Wall' is not held: the finished shape does not reach it, so the part hangs on fewer points than you marked",
            "the pad behind support 'Wall' was dropped as a loose island: it is not in the finished shape"]
    sm = beam["run"]["summary"]
    row, r = {"id": 1, "name": "n"}, {"n": 1, "snapshot": json.dumps({"design": {"part": "p", "version_num": 1},
                                                                      "settings": {"quality": "draft"}})}
    r["summary"] = json.dumps({**sm, "warnings": ["x" * 3000, *lost]})
    text = agent.compact(row, r)
    assert all(f"warning: {w}" in text[:agent.BRIEF_LIMIT] and text.count(w) == 1 for w in lost), text
    stub = runner.Job.__new__(runner.Job)
    stub.snap = {"design": {"volume": 8000}, "settings": {"safety_factor": 2}, "material": {"density": 1.24, "strength": 50}}
    stub.timings, stub.t0, stub.rdir = {}, time.time(), Path(tempfile.mkdtemp())
    note = "Support 'Pin' holds nothing: the shape does not reach it."
    out = stub.finish_summary({"notes": [note, "Support 'Wall' holds nothing: the shape does not reach it."], "mass_g": 1},
                              {"warnings": ["something else", *lost]})
    shutil.rmtree(stub.rdir)
    assert out["warnings"] == [*lost, note, "something else"] and out["notes"] == [], out


def test_next_fraction_interpolates():
    from server.gen.runner import next_fraction
    assert next_fraction([(0.3, 1.0), (1.0, 3.0)], 2.0) == pytest.approx(0.3 + 0.7 * 1.1 / 2.0)
    assert next_fraction([(0.3, 1.0), (0.6, 2.5), (1.0, 3.0)], 2.0) == pytest.approx(0.3 + 0.3 * 1.1 / 1.5)
    assert next_fraction([(0.3, 1.9), (1.0, 30.0)], 2.0) == pytest.approx(0.35)          # at least a step of 0.05
    assert next_fraction([(0.5, 1.0), (1.0, 2.0)], 2.0) == pytest.approx(0.9)            # never above FRAC_MAX
    assert next_fraction([(0.3, 2.5), (1.0, 3.0)], 2.0) is None and next_fraction([(0.3, 1.0), (1.0, 1.5)], 2.0) is None
    assert next_fraction([(0.3, None), (1.0, 3.0)], 2.0) is None


def test_a_reachable_target_uses_the_full_design(admin, beam):
    from server.gen.runner import next_fraction
    sm = beam["run"]["summary"]
    first, full = sm["laps"][0], sm["full_design_safety_factor"]
    assert full > 1.2 * first["safety_factor"], (first, full)
    target = round((first["safety_factor"] + full) / 2, 3)
    r = admin.patch(f"/api/gens/{beam['sid']}", json={"settings": {"safety_factor": target,
                                                                   "target": {"mode": "fraction", "fraction": 0.3}}})
    assert r.status_code == 200, r.text
    n = start(admin, beam["sid"])
    r = wait(admin, beam["sid"], n)
    laps = r["summary"]["laps"]
    assert len(laps) >= 2 and r["summary"]["full_design_safety_factor"] == pytest.approx(full, rel=0.02), r["log"]
    want = next_fraction([(laps[0]["volume_fraction"], laps[0]["safety_factor"]), (1.0, full)], target)
    assert laps[1]["volume_fraction"] == pytest.approx(want, abs=0.01), (laps, want)
    assert "Even the full design space" not in " ".join(r["summary"]["warnings"])


def test_sections(appmod, admin, beam):
    base = f"/api/gens/{beam['sid']}/runs/{beam['n']}/sections"
    r = admin.get(base + "?axis=x&count=4")
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["axis"], d["u"], d["v"]) == ("x", "y", "z") and len(d["sections"]) == 4
    assert 0 <= d["range"][0] < d["range"][1] == pytest.approx(40, abs=0.1)        # this shape need not reach the wall
    for s in d["sections"]:
        assert 0 < s["area"] <= 200.5 and any(not o["hole"] for o in s["outlines"]), s
        assert all(-10.01 <= u <= 10.01 and -0.01 <= v <= 10.01 for o in s["outlines"] for u, v in o["points"])
    cache = gdir(appmod, beam["slug"], beam["sid"]) / "runs" / str(beam["n"]) / "sections"
    assert len(list(cache.iterdir())) == 1
    assert admin.get(base + "?axis=x&count=4").json() == d and len(list(cache.iterdir())) == 1
    s = admin.get(base + "?axis=y&at=0").json()["sections"][0]
    assert s["at"] == 0 and s["area"] < 400 - 3.1416 * 2.5 ** 2 + 1, s                    # at least the pin hole is empty
    assert not list(cache.parent.glob("cut-*"))
    for bad in ("?axis=q", "?axis=z&at=abc", "?axis=z&count=0", "?axis=z&at=nan"):
        assert admin.get(base + bad).status_code == 400, bad


def test_verify(appmod, admin, beam):
    slug, sid = beam["slug"], beam["sid"]
    for name, src in (("Remodel", HOLED), ("No hole", BOXY % (40, 20, 10))):
        other = admin.post(f"/api/projects/{slug}/parts", json={"name": name}).json()
        build(admin, slug, src, part=other.get("slug") or other["part"]["slug"])
    before = admin.get(f"/api/gens/{sid}").json()["last_run"]

    r = admin.post(f"/api/gens/{sid}/verify", json={"part": "no-hole"})
    assert r.status_code == 409, r.text
    assert "Pin, design face" in r.json()["detail"] and "not found" in r.json()["detail"], r.text
    assert "Wall" not in r.json()["detail"] and "Tip load" not in r.json()["detail"], r.text
    assert admin.post(f"/api/gens/{sid}/verify", json={"part": "nothing"}).status_code in (404, 409)

    r = admin.post(f"/api/gens/{sid}/verify", json={"part": "remodel"})
    assert r.status_code == 202, r.text
    n = r.json()["n"]
    run = wait(admin, sid, n)
    assert run["status"] == "done", (run["error"], run["log"])
    sm, full = run["summary"], beam["run"]["summary"]["full_design_safety_factor"]
    print(f"\nverify SF {sm['safety_factor']} against full design {full}")
    assert run["kind"] == sm["kind"] == "verify" and sm["safety_factor"] == pytest.approx(full, rel=0.02)
    assert sm["cases"][0]["reaction"]["error_pct"] < 0.5
    assert sm["cases"][0]["reaction"]["applied"][2] == pytest.approx(-100, rel=1e-3)
    assert sm["volume_mm3"] == pytest.approx(beam["run"]["snapshot"]["design"]["volume"], rel=0.01)

    st = admin.get(f"/api/gens/{sid}").json()
    assert st["last_run"] == before and st["last_done"]["kind"] == "design" and st["last_verify"]["n"] == n
    text = admin.get(f"/api/gens/{sid}/brief?run={n}").json()["text"]
    assert "CHECK of re-modelled remodel v1" in text and f"design run {sm['design_run']['n']}: mass" in text, text
    assert "CHECK" not in admin.get(f"/api/gens/{sid}/brief").json()["text"]
    assert admin.get(f"/api/gens/{sid}/runs/{n}/case/0").status_code == 200
    assert admin.get(f"/api/gens/{sid}/runs/{n}/stl").status_code == 200
    assert not (gdir(appmod, slug, sid) / "runs" / str(n) / "part.npz").exists()


def test_a_failing_run_says_why(admin, box):
    s = make_study(admin, box, name="Too solid", settings={"pad": 15.0, "target": {"mode": "fraction", "fraction": 0.1}})
    n = start(admin, s["id"])
    r = wait(admin, s["id"], n)
    assert r["status"] == "failed" and "volume target" in r["error"], r


def test_restart_marks_runs_failed(appmod, admin, box):
    from server.gen import routes
    s = make_study(admin, box, name="Restart")
    idle()
    with appmod.db() as con:
        pid = appmod.project_row(con, box["slug"])["id"]
        for n, status in enumerate(("queued", "optimizing", "checking", "done"), 1):
            con.execute("INSERT INTO gen_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,?,?,?,0)",
                        (s["id"], pid, n, status, FAKE_SNAPSHOT))
    routes.RUNNER.startup()
    got = {r["n"]: r for r in admin.get(f"/api/gens/{s['id']}/runs").json()}
    assert [got[n]["status"] for n in (1, 2, 3, 4)] == ["failed", "failed", "failed", "done"]
    assert "restarted" in got[2]["error"]


def test_only_ten_runs_are_kept(appmod, admin, box):
    from server.gen import routes
    s = make_study(admin, box, name="Prune")
    with appmod.db() as con:
        pid = appmod.project_row(con, box["slug"])["id"]
        for n in range(1, 14):
            con.execute("INSERT INTO gen_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,?,'done',?,0)",
                        (s["id"], pid, n, FAKE_SNAPSHOT))
    d = gdir(appmod, box["slug"], s["id"]) / "runs" / "1"
    d.mkdir(parents=True)
    routes.RUNNER._prune(s["id"])
    assert rows(appmod, "gen_runs", s["id"]) == 10 and not d.exists()


# ---------------------------------------------------------------- clean-up
def test_delete_study_while_running(appmod, admin, box):
    s = make_study(admin, box, name="Delete me", settings={"cell": 0.8, "min_member": 2.4, "max_iter": 300})
    idle()
    n = start(admin, s["id"])
    wait(admin, s["id"], n, until=("optimizing",) + FINAL)
    d = gdir(appmod, box["slug"], s["id"])
    assert d.is_dir()
    assert admin.delete(f"/api/gens/{s['id']}").status_code == 204
    idle(30)
    assert not d.exists() and rows(appmod, "gen_studies", s["id"]) == 0 and rows(appmod, "gen_runs", s["id"]) == 0


def test_delete_part_and_project(appmod, admin):
    pr = project(admin, "Gen Delete")
    other = admin.post(f"/api/projects/{pr['slug']}/parts", json={"name": "Rib"}).json()
    other = other.get("slug") or other["part"]["slug"]
    build(admin, pr["slug"], BOXY % (5, 5, 5), part=other)
    s = make_study_for(admin, pr, "Design is box")
    s2 = make_study_for(admin, pr, "Keeps rib")
    r = admin.patch(f"/api/gens/{s2['id']}", json={"regions": [{"kind": "keep", "source": "part", "part": other}]})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/projects/{pr['slug']}/gens", json={"name": "Design is rib", "part": other})
    s3 = r.json()
    d3 = gdir(appmod, pr["slug"], s3["id"])
    (d3 / "runs").mkdir(parents=True)
    assert admin.delete(f"/api/projects/{pr['slug']}/parts/{other}").status_code == 204
    assert rows(appmod, "gen_studies", s3["id"]) == 0 and not d3.exists()
    assert any("no longer exists" in p for p in admin.get(f"/api/gens/{s2['id']}").json()["problems"])
    idle()
    n = start(admin, s["id"])
    wait(admin, s["id"], n, until=("preparing", "optimizing", "smoothing", "checking") + FINAL)
    d = gdir(appmod, pr["slug"], s["id"]).parent.parent
    assert admin.delete(f"/api/projects/{pr['slug']}").status_code == 204
    idle(30)
    assert rows(appmod, "gen_studies", s["id"]) == 0 and rows(appmod, "gen_runs", s["id"]) == 0 and not d.exists()


def make_study_for(client, pr, name):
    x0, x1 = end_faces(client, pr["vid"])
    r = client.post(f"/api/projects/{pr['slug']}/gens", json={"name": name, "part": pr["part"]})
    assert r.status_code == 201, r.text
    r = client.patch(f"/api/gens/{r.json()['id']}", json={
        "supports": [{"face_ids": [x0], "version_id": pr["vid"]}],
        "cases": [{"loads": [{"kind": "force", "face_ids": [x1], "version_id": pr["vid"], "magnitude": 10}]}], "settings": SMALL})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- CLI
def load_cli():
    loader = importlib.machinery.SourceFileLoader("clad_cli", str(ROOT / "bin/clad"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("clad_cli", loader))
    loader.exec_module(mod)
    return mod


def test_cli_parsing(monkeypatch, capsys):
    cli = load_cli()
    sent = []
    monkeypatch.setattr(cli, "heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(cli, "call", lambda method, path, body=None, timeout=300: sent.append(body) or
                        {"result": {"study": 1, "name": "n", "ready": True}})
    monkeypatch.setattr(sys, "argv", [
        "clad", "gen", "new", "proj", "--part", "arm", "--fix", "face:6,face:7", "--force", "face:1 5N -Z",
        "--case", "Lift:2", "--force", "face:9 200N -Z", "--torque", "face:4 2Nm axis 0,0,1", "--case", "Side",
        "--mass", "face:2 0.4kg at 10,0,55", "--weight", "-Z", "--pressure", "face:3 0.5MPa", "--mass-target", "45g",
        "--print-dir", "-Z", "--sf", "3", "--keep", "part:boss", "--keepout", "face:8 clearance 2 length 20"])
    cli.main()
    spec = sent[0]["spec"]
    assert [c["name"] for c in spec["cases"]] == ["Load case 1", "Lift", "Side"]
    assert [c.get("weight") for c in spec["cases"]] == [None, 2.0, None]
    assert [[x["kind"] for x in c["loads"]] for c in spec["cases"]] == [["force"], ["force", "torque"],
                                                                       ["mass", "weight", "pressure"]]
    assert spec["cases"][2]["loads"][1]["text"] == "-Z" and spec["print_dir"] == "-Z" and spec["mass_g"] == 45
    assert spec["fix"] == ["face:6,face:7"] and spec["keep"] == ["part:boss"] and spec["safety_factor"] == 3


@pytest.fixture(scope="module")
def cli_server(appmod, admin, box):
    import os
    import urllib.request
    idle()                                              # a starting server marks unfinished runs as failed
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(150):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield port
    proc.terminate()
    proc.wait(15)


def run_cli(port, *args):
    import os
    e = {**os.environ, "CLAD_URL": f"http://127.0.0.1:{port}"}
    e.pop("CLAD_TOKEN", None)
    return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], capture_output=True, text=True, env=e, timeout=180)


def test_cli_end_to_end(cli_server, admin, box, tmp_path):
    x0, x1 = end_faces(admin, box["vid"])
    slug = box["slug"]
    r = run_cli(cli_server, "gen", "new", slug, "--part", box["part"], "--name", "From CLI", "--fix", f"face:{x0}",
                "--case", "Down", "--force", f"face:{x1} 100N -Z", "--case", "Side:0.5", "--force", f"face:{x1} 20N +Y",
                "--material", "S235", "--quality", "draft", "--member", "3")
    assert r.returncode == 0 and "READY" in r.stdout and "NOT READY" not in r.stdout, r.stdout + r.stderr
    assert "Down (weight 1): force 100N -Z" in r.stdout and "Side (weight 0.5): force 20N +Y" in r.stdout, r.stdout
    r = run_cli(cli_server, "gen", "set", slug, "From CLI", "--sf", "1.5", "--fraction", "0.4")
    assert r.returncode == 0 and "target 40% of the volume, safety factor 1.5" in r.stdout and "Side" in r.stdout, r.stdout
    sid = next(s["id"] for s in admin.get(f"/api/projects/{slug}/gens").json() if s["name"] == "From CLI")
    assert admin.patch(f"/api/gens/{sid}", json={"settings": {**SMALL}}).status_code == 200
    r = run_cli(cli_server, "gen", "run", slug, "From CLI", "--wait")
    assert r.returncode == 0 and "safety factor" in r.stdout, r.stdout + r.stderr
    r = run_cli(cli_server, "gen", "results", slug, str(sid))
    assert r.returncode == 0 and "Down" in r.stdout and "Side" in r.stdout, r.stdout
    assert json.loads(run_cli(cli_server, "gen", "results", slug, str(sid), "--json").stdout)["summary"]["mass_g"] > 0
    out = tmp_path / "part.stl"
    r = run_cli(cli_server, "gen", "stl", slug, str(sid), "-o", str(out))
    assert r.returncode == 0 and out.stat().st_size > 84, r.stdout + r.stderr
    r = run_cli(cli_server, "gen", "show", slug, str(sid))
    assert r.returncode == 0 and "support" in r.stdout and "gen.html#" in r.stdout, r.stdout
    assert "From CLI" in run_cli(cli_server, "gen", "list", slug).stdout
    r = run_cli(cli_server, "gen", "sections", slug, str(sid), "--axis", "x", "--count", "2")
    assert r.returncode == 0 and "u = y, v = z" in r.stdout and "outer area" in r.stdout, r.stdout + r.stderr
    r = run_cli(cli_server, "gen", "sections", slug, str(sid), "--axis", "z", "--at", "2,5", "--json")
    assert [x["at"] for x in json.loads(r.stdout)["sections"]] == [2, 5], r.stdout + r.stderr
    r = run_cli(cli_server, "gen", "verify", slug, str(sid), "--part", box["part"], "--version", "1", "--wait")
    assert r.returncode == 0 and "CHECK of re-modelled" in r.stdout and "design run 1: mass" in r.stdout, r.stdout + r.stderr
    assert "check of " in run_cli(cli_server, "gen", "show", slug, str(sid)).stdout
    r = run_cli(cli_server, "gen", "cancel", slug, str(sid))
    assert r.returncode != 0 and "nothing to cancel" in r.stderr
    r = run_cli(cli_server, "gen", "new", slug, "--part", box["part"], "--force", "face:99 1N")
    assert r.returncode != 0 and "does not exist" in r.stderr + r.stdout, r.stdout + r.stderr


def test_ccx_is_preferred_and_voxel_is_the_fallback(tmp_path, monkeypatch):
    from server.gen import check, runner
    from server.gen.voxel import GenError
    seen, said = [], []

    def voxel(rundir, *a):
        seen.append(sorted(f.name for f in rundir.iterdir()))
        return {"method": "voxel", "notes": ["v"]}

    def boom(ex):
        def method(rundir, *a):
            (rundir / "results.json").write_text("{}")
            (rundir / "case_0.bin").write_bytes(b"x")
            raise ex
        return method

    monkeypatch.setitem(check.METHODS, "voxel", voxel)
    for ex in (GenError("no usable mesh"), runner.RunError("ran out of memory"), check.Unavailable("no ccx")):
        monkeypatch.setitem(check.METHODS, "ccx", boom(ex))
        r = check.run_check(tmp_path, {}, None, None, None, log=said.append)
        assert r["method"] == "voxel" and len(r["notes"]) == 2 and "CalculiX" in r["notes"][0], r
        assert str(ex) in said[-1]
        if not isinstance(ex, check.Unavailable):                    # an unavailable method has written nothing
            assert seen[-1] == []
        for f in tmp_path.iterdir():
            f.unlink()
    monkeypatch.setitem(check.METHODS, "ccx", boom(runner.Cancelled()))
    with pytest.raises(runner.Cancelled):
        check.run_check(tmp_path, {}, None, None, None, log=said.append)
    monkeypatch.setitem(check.METHODS, "ccx", lambda *a: {"method": "ccx", "notes": []})
    assert check.run_check(tmp_path, {}, None, None, None)["method"] == "ccx"
    n = len(seen)
    assert check.run_check(tmp_path, {}, None, None, None, prefer="voxel")["method"] == "voxel" and len(seen) == n + 1


def _need_ccx():
    from server.sim.solvers import available
    if not available()[0]:
        pytest.skip("CalculiX is not installed")


def _set(admin, sid, **settings):
    r = admin.patch(f"/api/gens/{sid}", json={"settings": settings})
    assert r.status_code == 200, r.text


def _finish(admin, sid, n):
    r = wait(admin, sid, n)
    assert r["status"] == "done", (r["error"], r["log"])
    return r


def test_verify_matches_the_full_design_with_ccx(admin, beam, monkeypatch):
    """The real CalculiX check: the design space part itself must verify as the full design check of a design run does."""
    from server.gen import check
    _need_ccx()
    monkeypatch.setitem(check.METHODS, "ccx", check._ccx)
    slug = beam["slug"]
    sid = make_study(admin, beam, name="Ccx", settings={"auto_adjust": True, "safety_factor": 100, "material": {"key": "PLA"},
                                                        "target": {"mode": "fraction", "fraction": 0.9}, "quality": "draft",
                                                        "cell": None, "min_member": None, "pad": None})["id"]
    r = _finish(admin, sid, start(admin, sid))
    full = r["summary"]["full_design_safety_factor"]
    assert [x["method"] for x in r["summary"]["laps"]] == ["ccx"] and r["summary"]["full_design_method"] == "ccx", r["log"]
    n = admin.post(f"/api/gens/{sid}/verify", json={"part": beam["part"]}).json()["n"]
    v = _finish(admin, sid, n)
    sm = v["summary"]
    print(f"\nccx: verify SF {sm['safety_factor']} against full design {full}")
    assert sm["method"] == "ccx", v["log"]
    assert sm["safety_factor"] == pytest.approx(full, rel=0.02)
    assert sm["comparison"] == {"method": "ccx", "design_run": r["summary"]["safety_factor"], "this": sm["safety_factor"],
                                "recomputed": False}


def test_mixed_methods_are_compared_by_voxel(admin, beam, monkeypatch):
    """A stand-in for CalculiX that reports half the voxel figure and fails from the second lap on."""
    from server.gen import check
    from server.gen.voxel import GenError
    voxel, calls, broken = check.METHODS["voxel"], [], []

    def fake(rundir, *a):
        if rundir.name != "full":
            calls.append(rundir.name)
        if broken or len(calls) > 1:
            raise GenError("no usable mesh")
        summ = voxel(rundir, *a)
        summ.update(method="ccx", safety_factor=round(summ["safety_factor"] / 2, 4))
        return summ

    monkeypatch.setitem(check.METHODS, "ccx", fake)
    slug, sid = beam["slug"], beam["sid"]
    _set(admin, sid, safety_factor=100, target={"mode": "fraction", "fraction": 0.3})
    r = _finish(admin, sid, start(admin, sid))
    sm = r["summary"]
    laps = sm["laps"]
    assert [x["method"] for x in laps] == ["ccx", "voxel"] and sm["full_design_method"] == "ccx", (laps, r["log"])
    assert any("ranked by the voxel check" in x for x in sm["notes"]), sm["notes"]
    assert sm["best_lap"] == 2 and sm["method"] == "voxel" and r["log"].count("to compare like with like") == 1, r["log"]

    broken.clear()
    calls.clear()
    _set(admin, sid, auto_adjust=False)
    r = _finish(admin, sid, start(admin, sid))
    design = r["summary"]
    assert design["method"] == "ccx"
    broken.append(True)
    n = admin.post(f"/api/gens/{sid}/verify", json={"part": beam["part"]}).json()["n"]
    v = _finish(admin, sid, n)["summary"]
    c = v["comparison"]
    assert v["method"] == "voxel" and c["method"] == "voxel" and c["recomputed"] and c["this"] == v["safety_factor"], c
    assert c["design_run"] == pytest.approx(2 * design["safety_factor"], rel=0.02), (c, design["safety_factor"])
    assert v["design_run"]["safety_factor"] == design["safety_factor"] and v["design_run"]["method"] == "ccx"
    text = admin.get(f"/api/gens/{sid}/brief?run={n}").json()["text"]
    assert "both by the voxel check" in text, text
    _set(admin, sid, auto_adjust=True)


def test_no_safety_factor_is_never_a_met_target(admin, monkeypatch):
    """Shapes too thin for the check: no factor anywhere, the target not met, fuller laps, no crash."""
    from server.gen import check
    real = check.METHODS["voxel"]

    def thin(*args):
        out = real(*args)
        for c in out["cases"]:
            c.update(safety_factor=None, reliable=False)
        out.update(safety_factor=None, reliable=False, min_wall_mm=0.21, min_wall_point=[1, 2, 3],
                   notes=[check.UNRELIABLE, *out["notes"]])
        return out

    monkeypatch.setitem(check.METHODS, "voxel", thin)
    monkeypatch.setitem(check.METHODS, "ccx", thin)
    pr = project(admin, "Gen Thin")
    sid = make_study(admin, pr, settings={"auto_adjust": True, "safety_factor": 2.0, "material": {"key": "PLA"},
                                          "target": {"mode": "fraction", "fraction": 0.5}})["id"]
    n = start(admin, sid)
    run = wait(admin, sid, n)
    assert run["status"] == "done", (run["error"], run["log"])
    s = run["summary"]
    assert s["safety_factor"] is None and s["meets_target"] is False and len(s["laps"]) >= 2
    assert s["laps"][1]["volume_fraction"] > s["laps"][0]["volume_fraction"] and s["best_lap"] == len(s["laps"])
    assert check.UNRELIABLE in s["warnings"] and check.UNRELIABLE not in s["notes"]
    assert any(w.startswith("Thinnest wall 0.21 mm at (1, 2, 3)") for w in s["warnings"])
    text = admin.get(f"/api/gens/{sid}/brief").json()["text"]
    assert "none (too thin to check)" in text and "NOT MET" in text and "SF None" not in text


# ---------------------------------------------------------------- stage 1 acceptance
def test_l_bracket_end_to_end(admin, monkeypatch):
    """examples/bracket.py: the vertical leg's back face and hole fixed, 40 N down on the shelf, draft quality, one lap."""
    from server.gen import check
    monkeypatch.setitem(check.METHODS, "ccx", check._ccx)
    pr = project(admin, "Gen Bracket", (ROOT / "examples/bracket.py").read_text())
    faces = faces_of(admin, pr["vid"])
    back = next(f["id"] for f in faces if f["type"] == "PLANE" and f["normal"][0] < -0.9 and abs(f["center"][0]) < 0.1)
    hole = next(f["id"] for f in faces if f["type"] == "CYLINDER" and abs(f["center"][2] - 30) < 0.5)
    shelf = next(f["id"] for f in faces if f["type"] == "PLANE" and f["normal"][2] > 0.9 and abs(f["center"][2] - 4) < 0.1)
    r = admin.post(f"/api/projects/{pr['slug']}/gens/setup", json={"spec": {
        "name": "Bracket", "fix": [f"face:{back},{hole}"], "quality": "draft", "fraction": 0.4,
        "cases": [{"name": "Shelf", "loads": [{"kind": "force", "text": f"face:{shelf} 40N -Z"}]}]}})
    assert r.status_code == 200 and r.json()["result"]["ready"], r.text
    sid = r.json()["result"]["study"]
    r = admin.patch(f"/api/gens/{sid}", json={"settings": {"auto_adjust": False}})           # one lap
    assert r.status_code == 200, r.text
    t0 = time.time()
    n = start(admin, sid)
    run = wait(admin, sid, n)
    wall = time.time() - t0
    assert run["status"] == "done", (run["error"], run["log"])
    s = run["summary"]
    from server.sim.solvers import available
    assert s["method"] == ("ccx" if available()[0] else "voxel"), (s["method"], s["notes"])
    assert s["safety_factor"] > 0 and len(s["laps"]) == 1, s["laps"]
    assert s["cases"][0]["reaction"]["error_pct"] < 0.5
    assert s["cases"][0]["reaction"]["applied"][2] == pytest.approx(-40, rel=1e-3)
    assert 0 < s["mass_g"] < s["design_mass_g"]
    import trimesh
    mesh = trimesh.load(io.BytesIO(admin.get(f"/api/gens/{sid}/runs/{n}/stl").content), file_type="stl")
    shells = [x.volume for x in mesh.split(only_watertight=False)]          # one body; inward shells are its closed cavities
    assert mesh.is_watertight and mesh.volume > 0 and sum(v > 0 for v in shells) == 1, shells
    assert sum(v < 0 for v in shells) == s["cavities"]["count"], (shells, s["cavities"])
    print(f"\nbracket draft ({s['method']}): {wall:.1f} s, {s['cells']} cells, {s['mass_g']} g of {s['design_mass_g']} g, SF {s['safety_factor']}, "
          f"laps {[(x['volume_fraction'], x['safety_factor']) for x in s['laps']]}\n"
          + "\n".join(x for x in run["log"].splitlines() if "peak memory" in x))


# ---------------------------------------------------------------- automatic sizes
def test_automatic_sizes_follow_the_real_grid(admin, box):
    """No warning about a smallest member the user never set; the worker takes member and pad from its own cell size."""
    s = make_study(admin, box, name="Auto sizes", settings={"min_member": None, "pad": None, "cell": None, "quality": "draft",
                                                           "max_iter": 10})
    assert s["warnings"] == [] and s["problems"] == [], (s["warnings"], s["problems"])
    n = start(admin, s["id"])
    r = wait(admin, s["id"], n)
    assert r["status"] == "done", (r["error"], r["log"])
    sm, st = r["summary"], r["snapshot"]["settings"]
    assert st["min_member"] is None and st["pad"] is None and st["nozzle"] == 0.4
    assert sm["min_member_mm"] == pytest.approx(3 * sm["cell_mm"], abs=1e-3), sm
    assert sm["pad_mm"] == pytest.approx(1.25 * sm["cell_mm"], abs=1e-3), sm
    assert not any("smallest member" in w.lower() for w in sm["warnings"]), sm["warnings"]
    r = admin.patch(f"/api/gens/{s['id']}", json={"settings": {"min_member": 2.5 * s["estimate"]["cell_mm"]}})
    assert any("below 3 cells" in w for w in r.json()["warnings"]), r.json()["warnings"]


def test_ids_are_never_reused_after_a_delete(appmod, admin):
    """A part with a finished run is deleted: a new study and run must not inherit its ids, nor its cancel flag."""
    pr = project(admin, "Gen Ids")
    sid = make_study(admin, pr)["id"]
    n = start(admin, sid)
    assert wait(admin, sid, n)["status"] == "done"
    idle()
    with appmod.db() as con:
        old = con.execute("SELECT id FROM gen_runs WHERE study_id=?", (sid,)).fetchone()[0]
    r = admin.delete(f"/api/projects/{pr['slug']}/parts/{pr['part']}")
    assert r.status_code in (200, 204), r.text
    pr2 = project(admin, "Gen Ids Two")
    sid2 = make_study(admin, pr2)["id"]
    n2 = start(admin, sid2)
    with appmod.db() as con:
        new = con.execute("SELECT id FROM gen_runs WHERE study_id=?", (sid2,)).fetchone()[0]
    r2 = wait(admin, sid2, n2)
    assert r2["status"] == "done", (r2["status"], r2["error"], old, new)
    assert sid2 > sid and new > old
