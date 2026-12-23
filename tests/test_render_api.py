"""Contract 21 through the API: materials, job content, queue, cancel, delete, restart, owners, missing engine."""
import importlib.util
import json
import time
import uuid

import numpy as np
import pytest

from server import heavy
from server.render import routes, runner, scene, store

H = "from build123d import *\n"
BLOCK = H + "part = Box(30, 20, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
PIN = H + "part = Cylinder(3, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"


def make_project(client, name, parts=(("block", BLOCK), ("steel-pin", PIN)), asm=True):
    r = client.post("/api/projects", json={"name": f"{name} {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    for part, src in parts:
        assert client.post(f"/api/projects/{slug}/parts", json={"name": part}).status_code == 201
        r = client.post(f"/api/projects/{slug}/versions?part={part}", json={"source": src, "message": "v1"})
        assert r.status_code == 201, r.text
    if asm:
        body = [{"part": "block", "at": [0, 0, 0]}, {"part": "steel-pin", "at": [0, 0, 10]},
                {"part": "steel-pin", "name": "hidden-pin", "at": [40, 0, 0], "visible": False}]
        assert client.put(f"/api/projects/{slug}/assembly", json=body).status_code == 200
    return slug


def pid_of(appmod, slug):
    with appmod.db() as con:
        return appmod.project_row(con, slug)["id"]


def wait(client, slug, rid, until=store.FINAL, timeout=150):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/api/projects/{slug}/renders/{rid}").json()
        if r["status"] in until:
            return r
        time.sleep(0.1)
    raise AssertionError(f"render {rid} stayed {r['status']}")


def idle(timeout=60):
    end = time.time() + timeout
    while heavy.busy() and time.time() < end:
        time.sleep(0.1)
    assert not heavy.busy()


@pytest.fixture(scope="module")
def box(admin):
    return make_project(admin, "Render box")


def test_materials_order(appmod, admin, box):
    def mats():
        return {m["part"]: (m["preset"], m["source"]) for m in admin.get(f"/api/projects/{box}/render-materials").json()}
    assert mats() == {"block": ("print", "default"), "steel-pin": ("steel", "guess")}
    pid = pid_of(appmod, box)
    cfg = {"bodies": [{"part": "block", "material": {"key": "AL6061"}}, {"part": "steel-pin", "material": {"key": "PLA"}}]}
    with appmod.db() as con:
        con.execute("INSERT INTO sim_studies(project_id, name, config, created, updated) VALUES(?,?,?,0,0)",
                    (pid, "s", json.dumps(cfg)))
    # a metal from a study counts; the PLA every body starts with does not override the guess
    assert mats() == {"block": ("aluminium", "simulation"), "steel-pin": ("steel", "guess")}
    r = admin.put(f"/api/projects/{box}/render-materials", json={"part": "block", "preset": "brass"})
    assert r.status_code == 200 and r.json()["source"] == "set"
    assert mats()["block"] == ("brass", "set")
    r = admin.put(f"/api/projects/{box}/render-materials", json={"part": "block", "color": "#123456"})
    assert r.json()["color"] == "#123456" and r.json()["preset"] == "aluminium"           # colour only: preset as before
    assert admin.put(f"/api/projects/{box}/render-materials", json={"part": "block", "preset": "auto"}).status_code == 200
    assert mats()["block"] == ("aluminium", "simulation")
    assert admin.put(f"/api/projects/{box}/render-materials", json={"part": "block", "preset": "cheese"}).status_code == 400
    assert admin.put(f"/api/projects/{box}/render-materials", json={"part": "nope"}).status_code == 404
    with appmod.db() as con:
        con.execute("DELETE FROM sim_studies WHERE project_id=?", (pid,))


def test_job_leaves_out_hidden_and_explodes(appmod, admin, box, tmp_path):
    pid = pid_of(appmod, box)
    jobs = []
    for k, explode in enumerate((0, 1.0)):
        info = scene.prepare(appmod, pid, store.normalize({"explode": explode}), tmp_path / str(k))
        assert info["objects"] == 2 and info["skipped"] == []
        jobs.append(json.loads((tmp_path / str(k) / "job.json").read_text()))
    a, b = ([np.array(o["matrix"])[:3, 3] for o in j["objects"]] for j in jobs)
    # block centre z=5, pin centre z=20: common centre 12.5, each moves away by its distance * 1.5
    assert b[0][2] - a[0][2] == pytest.approx(-11.25, abs=0.05) and b[1][2] - a[1][2] == pytest.approx(11.25, abs=0.05)
    assert jobs[1]["floor"]["z"] < jobs[0]["floor"]["z"]
    with np.load(tmp_path / "0" / "mesh_0.npz") as d:
        assert d["p"].shape == d["n"].shape and np.allclose(np.linalg.norm(d["n"], axis=1), 1, atol=1e-5)
    below = scene.prepare(appmod, pid, store.normalize({"view": "bottom"}), tmp_path / "below")
    assert below["objects"] == 2 and json.loads((tmp_path / "below" / "job.json").read_text())["floor"] is None
    one = tmp_path / "part"
    scene.prepare(appmod, pid, store.normalize({"part": "block"}), one)
    job = json.loads((one / "job.json").read_text())
    assert len(job["objects"]) == 1 and next(iter(job["materials"].values()))["color"] == scene.PART_COLOR


def test_request_errors(admin, box):
    url = f"/api/projects/{box}/renders"
    assert admin.post(url, json={"size": "9000x9000"}).status_code == 400
    assert admin.post(url, json={"part": "nope"}).status_code == 404
    r = admin.post(url, json={"cut": "q=1"})
    assert r.status_code == 400 and "cut" in r.json()["detail"]
    empty = admin.post("/api/projects", json={"name": f"Empty {uuid.uuid4().hex[:6]}"}).json()["slug"]
    assert admin.post(f"/api/projects/{empty}/renders", json={}).status_code == 409
    assert admin.get(f"{url}/999999").status_code == 404


def test_other_users_get_404(admin, second, box):
    with heavy.slot() as ok:                       # keep it queued: nothing is rendered here
        assert ok
        rid = admin.post(f"/api/projects/{box}/renders", json={"size": "160x100"}).json()["id"]
        base = f"/api/projects/{box}/renders"
        for method, path in (("get", base), ("get", f"{base}/{rid}"), ("get", f"{base}/{rid}/file"),
                             ("post", f"{base}/{rid}/cancel"), ("delete", f"{base}/{rid}"),
                             ("get", f"/api/projects/{box}/render-materials")):
            assert getattr(second, method)(path).status_code == 404, path
        assert second.post(base, json={}).status_code == 404
        assert second.put(f"/api/projects/{box}/render-materials", json={"part": "block"}).status_code == 404
        # a render of one project is not reachable through another one
        mine = make_project(second, "Mine", parts=(("block", BLOCK),), asm=False)
        assert second.get(f"/api/projects/{mine}/renders/{rid}").status_code == 404
        assert admin.post(f"{base}/{rid}/cancel").json()["cancelled"] is True


def test_waits_for_the_shared_slot_and_cancels(appmod, admin, box):
    idle()
    base = f"/api/projects/{box}/renders"
    with heavy.slot() as ok:                       # a simulation is running
        assert ok
        rid = admin.post(base, json={"size": "160x100"}).json()["id"]
        time.sleep(0.7)
        assert admin.get(f"{base}/{rid}").json()["status"] == "queued"
        assert admin.get(f"{base}/{rid}/file").status_code == 409
        assert admin.post(f"{base}/{rid}/cancel").json()["cancelled"] is True
        assert admin.get(f"{base}/{rid}").json()["status"] == "cancelled"
        assert admin.post(f"{base}/{rid}/cancel").json()["cancelled"] is False
    idle()
    assert not store.run_dir(appmod, pid_of(appmod, box), rid).exists()


def test_queue_limit(admin, box):
    base = f"/api/projects/{box}/renders"
    with heavy.slot() as ok:
        assert ok
        ids = [admin.post(base, json={"size": "160x100"}).json()["id"] for _ in range(store.MAX_QUEUED)]
        assert admin.post(base, json={}).status_code == 429
        for i in ids:
            assert admin.delete(f"{base}/{i}").status_code == 204
    idle()
    assert not [r for r in admin.get(base).json() if r["id"] in ids]


def test_server_restart(appmod, admin, box):
    pid = pid_of(appmod, box)
    with appmod.db() as con:
        rid = con.execute("INSERT INTO renders(project_id, kind, config, status, created) VALUES(?,?,?,?,0)",
                          (pid, "still", json.dumps(store.normalize({})), "rendering")).lastrowid
    d = store.run_dir(appmod, pid, rid)
    d.mkdir(parents=True)
    (d / "mesh_0.npz").write_bytes(b"x")
    orphan = store.run_dir(appmod, pid, rid + 1000)
    orphan.mkdir(parents=True)
    runner.Runner(appmod).startup()
    r = admin.get(f"/api/projects/{box}/renders/{rid}").json()
    assert r["status"] == "failed" and "restarted" in r["error"]
    assert not d.exists() and not orphan.exists()


def test_old_renders_are_pruned(appmod, admin, box, monkeypatch):
    monkeypatch.setenv("CLAD_RENDER_KEPT", "2")
    pid = pid_of(appmod, box)
    with appmod.db() as con:
        con.execute("DELETE FROM renders WHERE project_id=?", (pid,))
        ids = [con.execute("INSERT INTO renders(project_id, kind, config, status, created) VALUES(?,?,?,?,0)",
                           (pid, "still", "{}", s)).lastrowid for s in ("done", "done", "failed", "done", "done")]
    for i in ids:
        store.run_dir(appmod, pid, i).mkdir(parents=True, exist_ok=True)
    routes.RUNNER._prune(pid)
    with appmod.db() as con:
        left = [r[0] for r in con.execute("SELECT id FROM renders WHERE project_id=? ORDER BY id", (pid,))]
        con.execute("DELETE FROM renders WHERE project_id=?", (pid,))
    assert left == [ids[2], ids[3], ids[4]]
    assert [store.run_dir(appmod, pid, i).exists() for i in ids] == [False, False, True, True, True]


def test_part_delete_drops_its_material(appmod, admin):
    slug = make_project(admin, "Drop", asm=False)
    admin.put(f"/api/projects/{slug}/render-materials", json={"part": "block", "preset": "wood"})
    with appmod.db() as con:
        part = con.execute("SELECT id FROM parts WHERE project_id=? AND slug='block'", (pid_of(appmod, slug),)).fetchone()[0]
    assert admin.delete(f"/api/projects/{slug}/parts/block").status_code == 204
    with appmod.db() as con:
        assert not con.execute("SELECT 1 FROM render_materials WHERE part_id=?", (part,)).fetchone()


def test_missing_engine(admin, box, monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None if n == "pyluxcore" else real(n, *a))
    st = admin.get("/api/render-status").json()
    assert st["available"] is False and "pip install" in st["message"]
    r = admin.post(f"/api/projects/{box}/renders", json={})
    assert r.status_code == 503 and "--no-deps pyluxcore" in r.json()["detail"]
    assert admin.get(f"/api/projects/{box}/renders").status_code == 200            # the rest works as before
    assert admin.get(f"/api/projects/{box}/assembly").status_code == 200
    monkeypatch.setattr(importlib.util, "find_spec", real)
    monkeypatch.setattr(importlib.metadata, "version", lambda n: "2.9.0")
    assert "found 2.9.0" in admin.get("/api/render-status").json()["message"]


def test_engine_that_cannot_load(monkeypatch, tmp_path, capsys):
    import sys

    from server.render import worker
    (tmp_path / "job.json").write_text(json.dumps({"threads": 4}))
    monkeypatch.setitem(sys.modules, "pyluxcore", None)                   # import raises
    monkeypatch.setattr(worker.os, "sched_setaffinity", lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["worker", str(tmp_path)])
    assert worker.main() == 1
    assert capsys.readouterr().out.startswith("ERROR: the render engine pyluxcore cannot be loaded")


def test_spring_renders_at_its_installed_length(appmod, admin, service, tmp_path):
    spring = "part = compression_spring(od=10, wire=1, free=30, coils=8, ends='ground')\n"
    slug = make_project(admin, "Springy", parts=(("coil-spring", spring), ("block", BLOCK)), asm=False)
    body = [{"part": "coil-spring", "at": [0, 0, 0]}]
    ids = admin.put(f"/api/projects/{slug}/assembly", json=body).json()["instances"]
    iid = next(i["id"] for i in ids if i["part"] == "coil-spring")
    r = service.patch(f"/api/projects/{slug}/assembly/instances/{iid}/flex", json={"length": 18})
    assert r.status_code == 200, r.text
    scene.prepare(appmod, pid_of(appmod, slug), store.normalize({}), tmp_path)
    with np.load(tmp_path / "mesh_0.npz") as d:
        assert float(np.ptp(d["p"][:, 2])) == pytest.approx(18, abs=0.1)
