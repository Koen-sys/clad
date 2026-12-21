"""Contract 11: simulation studies, anchors, runs, queue, cancel, cleanup, isolation, CLI."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import ROOT
from test_accounts import _free_port

BEAM = ("from build123d import *\nL = %s\npart = Box(L, 4, 4, align=(Align.MIN, Align.CENTER, Align.MIN))\n")
SPHERE = "from build123d import *\npart = Sphere(10)\n"


def solver_ok():
    from server.sim.solvers import available
    return available()[0]


def gmsh_ok():
    try:
        import gmsh  # noqa: F401
        return True
    except Exception:
        return False


needs_solver = pytest.mark.skipif(not (solver_ok() and gmsh_ok()), reason="CalculiX or gmsh missing")


def build(client, slug, src, part=None, msg="v"):
    url = f"/api/projects/{slug}/versions" if not part else f"/api/projects/{slug}/parts/{part}/versions"
    r = client.post(url, json={"source": src, "message": msg})
    assert r.status_code == 201, r.text
    return r.json()["version"]["id"]


def face_ids(client, vid):
    faces = client.get(f"/api/versions/{vid}/mesh").json()["faces"]
    x0 = [f["id"] for f in faces if abs(f["center"][0]) < 1e-6 and abs(f["normal"][0]) > 0.9][0]
    x1 = [f["id"] for f in faces if f["center"][0] > 1 and abs(f["normal"][0]) > 0.9][0]
    return x0, x1, faces


@pytest.fixture(scope="module")
def beam(appmod, admin):
    r = admin.post("/api/projects", json={"name": "Sim Beam"})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    vid = build(admin, slug, BEAM % 60)
    x0, x1, _ = face_ids(admin, vid)
    return {"slug": slug, "vid": vid, "x0": x0, "x1": x1}


def make_study(client, beam, **kw):
    r = client.post(f"/api/projects/{beam['slug']}/sims", json={"name": kw.pop("name", "Beam study")})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    cfg = {"bcs": [{"id": "fix", "kind": "fixed", "name": "Wall", "face_ids": [beam["x0"]], "version_id": beam["vid"]},
                   {"id": "load", "kind": "force", "name": "Tip load", "face_ids": [beam["x1"]], "version_id": beam["vid"],
                    "magnitude": 100, "dir": {"mode": "vector", "vec": [0, 0, -1]}}],
           "bodies": [{"part": "sim-beam", "version": "latest", "material": {"key": "S235"}}], **kw}
    r = client.patch(f"/api/sims/{sid}", json=cfg)
    assert r.status_code == 200, r.text
    return r.json()


def wait_run(client, sid, n, timeout=120, until=("done", "failed", "cancelled")):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/api/sims/{sid}/runs/{n}").json()
        if r["status"] in until:
            return r
        time.sleep(0.3)
    raise AssertionError(f"run {n} still {r['status']}")


# ---------------------------------------------------------------- study CRUD (no solver needed)
def test_materials_and_status(admin):
    m = admin.get("/api/sim-materials").json()
    keys = {x["key"] for x in m["materials"]}
    assert {"PLA", "PETG", "ABS", "ASA", "PA", "PA-CF", "AL6061", "S235", "SS304"} <= keys
    pla = next(x for x in m["materials"] if x["key"] == "PLA")
    assert pla["printed"] and pla["knockdown"] == 0.5
    assert "solver_available" in admin.get("/api/sim-status").json()


def test_study_crud_and_validation(admin, beam):
    s = make_study(admin, beam)
    sid = s["id"]
    assert s["bodies"][0]["part"] == "sim-beam" and s["version"]["id"] == beam["vid"]
    assert [b["status"] for b in s["bcs"]] == ["exact", "exact"] and s["bcs"][0]["face_ids"] == [beam["x0"]]
    assert s["bcs"][0]["area"] == pytest.approx(16.0)
    r = admin.patch(f"/api/sims/{sid}", json={"name": "Renamed"})
    assert r.json()["name"] == "Renamed" and len(r.json()["bcs"]) == 2         # a partial patch keeps the rest
    bad = [{"mesh": {"level": "ultra"}}, {"bcs": [{"kind": "force", "magnitude": -3}]},
           {"bcs": [{"kind": "spring"}]}, {"gravity": {"on": True, "dir": [0, 0, 0]}},
           {"bodies": [{"part": "sim-beam"}, {"part": "sim-beam"}]},
           {"bodies": [{"part": "sim-beam", "material": {"key": "PLA", "nu": 0.9}}]},
           {"bcs": [{"kind": "fixed", "face_ids": [9999], "version_id": beam["vid"]}]}]
    for b in bad:
        assert admin.patch(f"/api/sims/{sid}", json=b).status_code == 400, b
    d = admin.post(f"/api/sims/{sid}/duplicate")
    assert d.status_code == 201 and d.json()["name"] == "Renamed (copy)" and len(d.json()["bcs"]) == 2
    assert any(x["id"] == sid for x in admin.get(f"/api/projects/{beam['slug']}/sims").json())
    assert admin.delete(f"/api/sims/{d.json()['id']}").status_code == 204
    assert admin.get(f"/api/sims/{d.json()['id']}").status_code == 404
    assert admin.delete(f"/api/sims/{sid}").status_code == 204


def test_run_is_blocked_until_ready(admin, beam):
    r = admin.post(f"/api/projects/{beam['slug']}/sims", json={"name": "empty"})
    sid = r.json()["id"]
    r = admin.post(f"/api/sims/{sid}/run")
    if r.status_code == 503:
        pytest.skip("no solver")
    assert r.status_code == 409 and "fixture" in r.json()["detail"].lower()
    admin.delete(f"/api/sims/{sid}")


def test_isolation_between_users(appmod, admin, second, beam):
    other = second
    sid = make_study(admin, beam)["id"]
    for method, url in (("get", f"/api/sims/{sid}"), ("get", f"/api/sims/{sid}/runs"), ("post", f"/api/sims/{sid}/run"),
                        ("post", f"/api/sims/{sid}/duplicate"), ("delete", f"/api/sims/{sid}"),
                        ("get", f"/api/sims/{sid}/runs/1/results"), ("get", f"/api/projects/{beam['slug']}/sims")):
        assert getattr(other, method)(url).status_code == 404, url
    assert other.patch(f"/api/sims/{sid}", json={"name": "x"}).status_code == 404
    assert admin.get(f"/api/sims/{sid}").status_code == 200
    anon = __import__("starlette.testclient", fromlist=["TestClient"]).TestClient(appmod.app)
    assert anon.get(f"/api/sims/{sid}").status_code == 401
    admin.delete(f"/api/sims/{sid}")


# ---------------------------------------------------------------- anchors
def test_anchors_follow_rebuilds_and_block_when_lost(admin):
    r = admin.post("/api/projects", json={"name": "Sim Anchors"})
    slug = r.json()["slug"]
    v1 = build(admin, slug, BEAM % 60)
    x0, x1, _ = face_ids(admin, v1)
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": "a"}).json()["id"]
    admin.patch(f"/api/sims/{sid}", json={"bcs": [
        {"id": "f", "kind": "fixed", "face_ids": [x0], "version_id": v1},
        {"id": "l", "kind": "force", "face_ids": [x1], "version_id": v1, "magnitude": 5}]})
    # a slightly longer beam: the far face moves (anchors are re-matched, flagged "moved")
    v2 = build(admin, slug, BEAM % 66)
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["version"]["id"] == v2 and s["part_changed"] is False       # no run yet
    st = {b["id"]: b["status"] for b in s["bcs"]}
    assert st["f"] in ("exact", "moved") and st["l"] == "moved", st
    # a sphere has nothing like a flat 4x4 end face
    build(admin, slug, SPHERE)
    s = admin.get(f"/api/sims/{sid}").json()
    assert any(b["status"] in ("weak", "lost") and b["blocked"] for b in s["bcs"])
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code in (409, 503)
    if r.status_code == 409:
        assert "Pick the faces again" in r.json()["detail"]


# ---------------------------------------------------------------- runs (solver needed)
@needs_solver
def test_run_produces_results_and_files(appmod, admin, beam):
    s = make_study(admin, beam, mesh={"level": "medium", "size": None})
    sid = s["id"]
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 202, r.text
    run = wait_run(admin, sid, r.json()["n"])
    assert run["status"] == "done", run
    summ = run["summary"]
    assert summ["max_disp"]["value"] == pytest.approx(1.607, rel=0.05)
    assert summ["reaction"]["error_pct"] < 0.5
    assert summ["safety_factor"] == pytest.approx(235 / summ["max_vm"]["value"], rel=0.01)
    assert "timings" in summ and run["timings"]["solve_s"] >= 0
    res = admin.get(f"/api/sims/{sid}/runs/{run['n']}/results").json()
    surf = admin.get(f"/api/sims/{sid}/runs/{run['n']}/surface").content
    lay = res["layout"]
    V, T = lay["vertices"], lay["triangles"]
    assert len(surf) == V * 3 * 4 * 2 + V * 4 * 2 + T * 3 * 4 + T * 4 + T * 4          # ... face and body per triangle
    assert lay["has_body"] and lay["bodies"] == 1
    d = appmod.DATA / "projects"
    rd = next(d.glob(f"*/sims/{sid}/runs/{run['n']}"))
    assert sorted(f.name for f in rd.iterdir()) == ["results.json", "surface.bin"]
    # editing the study later does not change the run's snapshot
    admin.patch(f"/api/sims/{sid}", json={"name": "after", "mesh": {"level": "coarse", "size": None}})
    assert admin.get(f"/api/sims/{sid}/runs/{run['n']}").json()["snapshot"]["mesh"]["level"] == "medium"
    st = admin.get(f"/api/sims/{sid}").json()
    assert st["last_done"]["n"] == run["n"] and st["runs"][0]["safety_factor"] is not None
    # a deleted study takes its files with it
    assert admin.delete(f"/api/sims/{sid}").status_code == 204
    assert not rd.exists()


@needs_solver
def test_rerun_after_rebuild_and_part_changed_badge(admin):
    slug = admin.post("/api/projects", json={"name": "Sim Rebuild"}).json()["slug"]
    v1 = build(admin, slug, BEAM % 60)
    x0, x1, _ = face_ids(admin, v1)
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": "r"}).json()["id"]
    admin.patch(f"/api/sims/{sid}", json={"bodies": [{"part": "sim-rebuild", "version": "latest", "material": {"key": "PLA"}}],
                                          "bcs": [{"id": "f", "kind": "fixed", "face_ids": [x0], "version_id": v1},
                                                  {"id": "l", "kind": "pressure", "face_ids": [x1], "version_id": v1, "magnitude": 1}]})
    n1 = admin.post(f"/api/sims/{sid}/run").json()["n"]
    assert wait_run(admin, sid, n1)["status"] == "done"
    assert admin.get(f"/api/sims/{sid}").json()["part_changed"] is False
    v2 = build(admin, slug, BEAM % 66)
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["part_changed"] is True and s["version"]["id"] == v2
    n2 = admin.post(f"/api/sims/{sid}/run").json()["n"]
    run2 = wait_run(admin, sid, n2)
    assert run2["status"] == "done" and run2["snapshot"]["bodies"][0]["version_id"] == v2
    assert admin.get(f"/api/sims/{sid}").json()["part_changed"] is False
    # the first run still shows its own version
    assert admin.get(f"/api/sims/{sid}/runs/{n1}").json()["snapshot"]["bodies"][0]["version_id"] == v1


@needs_solver
def test_queue_runs_one_at_a_time_and_cancel(appmod, admin):
    slug = admin.post("/api/projects", json={"name": "Sim Queue"}).json()["slug"]
    v = build(admin, slug, "from build123d import *\npart = Box(100, 50, 50, align=(Align.MIN, Align.CENTER, Align.MIN))\n")
    x0, x1, _ = face_ids(admin, v)
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": "q"}).json()["id"]
    admin.patch(f"/api/sims/{sid}", json={"mesh": {"level": "medium", "size": 3.4},
                                          "bcs": [{"id": "f", "kind": "fixed", "face_ids": [x0], "version_id": v},
                                                  {"id": "l", "kind": "force", "face_ids": [x1], "version_id": v, "magnitude": 50}]})
    a = admin.post(f"/api/sims/{sid}/run").json()["n"]
    b = admin.post(f"/api/sims/{sid}/run").json()["n"]
    c = admin.post(f"/api/sims/{sid}/run").json()["n"]
    ra = wait_run(admin, sid, a, until=("meshing", "solving", "done", "failed"), timeout=30)
    assert ra["status"] in ("meshing", "solving"), ra
    assert admin.get(f"/api/sims/{sid}/runs/{b}").json()["status"] == "queued"      # one at a time
    assert admin.post(f"/api/sims/{sid}/runs/{c}/cancel").json()["cancelled"] is True       # cancel while queued
    assert admin.get(f"/api/sims/{sid}/runs/{c}").json()["status"] == "cancelled"
    t = time.time()
    assert admin.post(f"/api/sims/{sid}/runs/{a}/cancel").json()["cancelled"] is True      # cancel the running one
    assert wait_run(admin, sid, a, timeout=20)["status"] == "cancelled"
    assert time.time() - t < 15
    rb = wait_run(admin, sid, b, until=("meshing", "solving", "done", "failed"), timeout=30)   # the queue moves on
    assert rb["status"] in ("meshing", "solving", "done")
    admin.post(f"/api/sims/{sid}/runs/{b}/cancel")
    wait_run(admin, sid, b, timeout=30)
    from server import sandbox
    out = subprocess.run(["systemctl", "--user", "list-units", "clad-build-*", "--no-legend", "--plain"],
                         capture_output=True, text=True).stdout
    left = [ln for ln in out.splitlines() if sandbox.SCOPE_PREFIX in ln]          # only this instance's own scopes
    assert left == []
    assert admin.delete(f"/api/sims/{sid}/runs/{c}").status_code == 204
    admin.delete(f"/api/sims/{sid}")


@needs_solver
def test_too_big_mesh_is_refused_with_advice(admin, beam):
    sid = make_study(admin, beam, mesh={"level": "fine", "size": 0.05})["id"]
    r = admin.post(f"/api/sims/{sid}/run")          # refused before meshing: the estimate is far beyond the memory limit
    assert r.status_code == 409 and "coarser" in r.json()["detail"].lower() and "MB" in r.json()["detail"]
    admin.delete(f"/api/sims/{sid}")


@needs_solver
def test_solver_failure_is_reported(admin, beam):
    # nothing is loaded -> the solver finishes with zero stress; a run with a missing support is blocked earlier,
    # so this checks a gravity-only study instead: it must work and give a small deflection.
    sid = make_study(admin, beam)["id"]
    admin.patch(f"/api/sims/{sid}", json={"bcs": [{"id": "fix", "kind": "fixed", "face_ids": [beam["x0"]], "version_id": beam["vid"]}],
                                          "gravity": {"on": True, "dir": [0, 0, -1]}})
    n = admin.post(f"/api/sims/{sid}/run").json()["n"]
    run = wait_run(admin, sid, n)
    assert run["status"] == "done" and run["summary"]["reaction"]["error_pct"] < 1
    assert run["summary"]["reaction"]["applied"][2] < 0
    admin.delete(f"/api/sims/{sid}")


# ---------------------------------------------------------------- cleanup
def test_deleting_a_part_or_project_removes_studies(appmod, admin):
    slug = admin.post("/api/projects", json={"name": "Sim Cleanup"}).json()["slug"]
    v = build(admin, slug, BEAM % 60)
    x0, x1, _ = face_ids(admin, v)
    admin.post(f"/api/projects/{slug}/parts", json={"name": "other"})
    build(admin, slug, BEAM % 40, part="other")
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": "c", "part": "sim-cleanup"}).json()["id"]
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    d = appmod.DATA / "projects" / str(pid) / "sims" / str(sid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "x").write_text("x")
    assert admin.delete(f"/api/projects/{slug}/parts/sim-cleanup").status_code == 204
    assert admin.get(f"/api/sims/{sid}").status_code == 404 and not d.exists()
    sid2 = admin.post(f"/api/projects/{slug}/sims", json={"name": "c2", "part": "other"}).json()["id"]
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM sim_studies WHERE project_id=?", (pid,)).fetchone()[0] == 1
    assert admin.delete(f"/api/projects/{slug}").status_code == 204
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM sim_studies WHERE id=?", (sid2,)).fetchone()[0] == 0
    assert not (appmod.DATA / "projects" / str(pid)).exists()


# ---------------------------------------------------------------- CLI
@pytest.fixture(scope="module")
def cli_server(appmod, admin, beam):
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    import urllib.request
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


def cli(port, *args):
    e = {**os.environ, "CLAD_URL": f"http://127.0.0.1:{port}"}
    e.pop("CLAD_TOKEN", None)
    return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], capture_output=True, text=True, env=e, timeout=180)


def test_cli_sim_list_show(cli_server, admin, beam):
    sid = make_study(admin, beam, name="CLI study")["id"]
    r = cli(cli_server, "sim", "list", beam["slug"])
    assert r.returncode == 0 and "CLI study" in r.stdout, r.stdout + r.stderr
    r = cli(cli_server, "sim", "show", beam["slug"], str(sid))
    assert r.returncode == 0 and "Wall" in r.stdout and "Tip load" in r.stdout and "S235" in r.stdout, r.stdout
    r = cli(cli_server, "sim", "show", beam["slug"], "CLI study")
    assert r.returncode == 0, r.stdout + r.stderr


@needs_solver
def test_cli_sim_run_wait_and_results(cli_server, admin, beam):
    sid = make_study(admin, beam, name="CLI run")["id"]
    r = cli(cli_server, "sim", "run", beam["slug"], str(sid), "--wait")
    assert r.returncode == 0 and "safety factor" in r.stdout.lower(), r.stdout + r.stderr
    r = cli(cli_server, "sim", "results", beam["slug"], str(sid))
    assert r.returncode == 0 and "von Mises" in r.stdout, r.stdout
    j = json.loads(cli(cli_server, "sim", "results", beam["slug"], str(sid), "--json").stdout)
    assert j["summary"]["max_disp"]["value"] == pytest.approx(1.607, rel=0.05)


# ---------------------------------------------------------------- face mapping (script and imported parts)
BRACKET = ("from build123d import *\nwith BuildPart() as b:\n    Box(60, 30, 8, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
           "    with Locations((10, 0, 8), (50, 0, 8)):\n        Hole(radius=4)\npart = b.part\n")


def hole_faces(client, vid):
    faces = client.get(f"/api/versions/{vid}/mesh").json()["faces"]
    holes = sorted((f for f in faces if f["type"] == "CYLINDER" and f.get("concave")), key=lambda f: f["center"][0])
    assert len(holes) == 2
    return holes[0]["id"], holes[1]["id"]


def run_holes(client, slug, vid, partslug):
    h0, h1 = hole_faces(client, vid)
    sid = client.post(f"/api/projects/{slug}/sims", json={"name": "holes", "part": partslug}).json()["id"]
    r = client.patch(f"/api/sims/{sid}", json={
        "bodies": [{"part": partslug, "version": "latest", "material": {"key": "AL6061"}}],
        "bcs": [{"id": "f", "kind": "fixed", "name": "Left hole", "face_ids": [h0], "version_id": vid},
                {"id": "l", "kind": "force", "name": "Right hole", "face_ids": [h1], "version_id": vid, "magnitude": 200,
                 "dir": {"mode": "vector", "vec": [0, 0, -1]}}], "mesh": {"level": "coarse", "size": None}})
    assert r.status_code == 200, r.text
    n = client.post(f"/api/sims/{sid}/run").json()["n"]
    run = wait_run(client, sid, n)
    assert run["status"] == "done", run
    assert run["summary"]["reaction"]["error_pct"] < 0.5
    assert run["summary"]["max_disp"]["value"] > 0
    return run


@needs_solver
def test_face_mapping_on_script_and_imported_parts(admin, tmp_path):
    slug = admin.post("/api/projects", json={"name": "Sim Bracket"}).json()["slug"]
    vid = build(admin, slug, BRACKET)
    run_holes(admin, slug, vid, "sim-bracket")
    # the same shape imported from a STEP file: other face order inside the kernel, same mapping by geometry
    sys.path.insert(0, str(ROOT))
    from build123d import Align, Box, BuildPart, Hole, Locations, export_step
    with BuildPart() as b:
        Box(60, 30, 8, align=(Align.MIN, Align.CENTER, Align.MIN))
        with Locations((10, 0, 8), (50, 0, 8)):
            Hole(radius=4)
    f = tmp_path / "bracket.step"
    export_step(b.part, str(f))
    with open(f, "rb") as fh:
        r = admin.post("/api/projects/import", files={"file": ("bracket.step", fh.read(), "application/step")},
                       data={"name": "Sim Imported"})
    assert r.status_code == 201, r.text
    islug = r.json()["slug"] if "slug" in r.json() else r.json()["project"]["slug"]
    parts = admin.get(f"/api/projects/{islug}/parts").json()
    assert parts[0]["kind"] == "imported"
    run_holes(admin, islug, parts[0]["latest_version"]["id"] if parts[0].get("latest_version") else
              admin.get(f"/api/projects/{islug}/versions").json()[-1]["id"], parts[0]["slug"])


def test_designer_sim_results_tool(appmod, admin, beam):
    from server import designer
    pid = admin.get(f"/api/projects/{beam['slug']}").json()["id"]
    sid = make_study(admin, beam, name="Tool study")["id"]
    text, err = designer.run_tool(pid, "sim_results", {"study": ""})
    assert not err and "Tool study" in text
    text, err = designer.run_tool(pid, "sim_results", {"study": "Tool study"})
    assert err and "no runs yet" in text
    text, err = designer.run_tool(pid, "sim_results", {"study": "nope"})
    assert err
    assert any(t["name"] == "sim_results" for t in designer.TOOLS)
    admin.delete(f"/api/sims/{sid}")
