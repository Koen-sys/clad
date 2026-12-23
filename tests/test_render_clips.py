"""Contract 21 step 2: clips and cuts. The engine is replaced by a fake worker where the queue is under test; encoding
(ffmpeg, GIF), tone mapping and cutting run for real, sandboxed. End to end with LuxCore at the bottom (skipped without
it)."""
import importlib.util
import io
import json
import threading
import time

import numpy as np
import pytest
from PIL import Image

from server import heavy
from server.render import clip, cutter, motion, routes, runner, scene, store
from server.render.store import RenderError
from test_render_api import H, idle, make_project, pid_of, wait

BASE = H + ("part = Box(80, 24, 6, align=(Align.CENTER, Align.CENTER, Align.MIN)) + "
            "Pos(-36, 0, 6) * Box(8, 24, 18, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
CARRIAGE = H + "part = Box(14, 24, 18, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
SPRING = H + 'part = compression_spring(od=11, wire=1.4, free=40, coils=9, ends="ground")\n'


def spring_rig(client, name="Spring rig"):
    """A slider on a base with a spring between the base's wall and the carriage. -> (slug, {name: instance id}, mate id)"""
    slug = make_project(client, name, parts=(("base", BASE), ("carriage", CARRIAGE), ("spring", SPRING)), asm=False)
    body = [{"part": "base", "at": [0, 0, 0]}, {"part": "carriage", "at": [0, 0, 6]}, {"part": "spring", "at": [0, 0, 40]}]
    r = client.put(f"/api/projects/{slug}/assembly", json=body)
    assert r.status_code == 200, r.text
    ids = {x["part"]: x["id"] for x in client.get(f"/api/projects/{slug}/assembly").json()["instances"]}
    r = client.post(f"/api/projects/{slug}/mates", json={
        "type": "slider", "a": f"{ids['base']}:frame:0,0,6:1,0,0", "b": f"{ids['carriage']}:frame:0,0,0:-1,0,0",
        "limits": "-10:12", "value": [4], "name": "slide"})
    assert r.status_code in (200, 201), r.text
    r = client.patch(f"/api/projects/{slug}/assembly/instances/{ids['spring']}/flex", json={
        "between": [f"{ids['base']}:frame:-32,0,15:1,0,0", f"{ids['carriage']}:frame:-7,0,9:-1,0,0"]})
    assert r.status_code == 200, r.text
    mate = client.get(f"/api/projects/{slug}/mates").json()
    mate = mate["mates"] if isinstance(mate, dict) else mate
    return slug, ids, mate[0]["id"]


@pytest.fixture(scope="module")
def rig(service):
    return spring_rig(service)


def dump(appmod):
    with appmod.db() as con:
        return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1")]
                for t in ("instances", "mates", "parts", "versions", "projects")}


def test_motion_preview_route(rig, service, appmod):
    """The window's preview gets the clip's poses from a read-only route: the real solver, springs at the frame's length."""
    slug, ids, mate = rig
    client, url = service, f"/api/projects/{slug}/renders/motion"
    before = dump(appmod)
    r = client.get(url).json()
    assert set(r) == {"moves"} and set(r["moves"]) == {str(mate)}
    assert set(r["moves"][str(mate)]) == {ids["carriage"], ids["spring"]}
    r = client.get(url, params={"mates": str(mate), "frames": 32}).json()
    assert len(r["order"]) == 32 and len(r["poses"]) == len(set(r["order"])) <= 32
    now = {x["id"]: np.array(x["matrix"]) for x in client.get(f"/api/projects/{slug}/assembly").json()["instances"]}
    first = r["poses"][r["order"][0]]
    for i, M in first.items():
        assert np.allclose(np.reshape(M, (4, 4)), now[int(i)], atol=1e-3), i
    x = [r["poses"][k][str(ids["carriage"])][3] for k in r["order"]]
    assert max(x) - min(x) == pytest.approx(22, abs=0.2)                      # the whole travel, -10..12
    stretch = [np.linalg.norm(np.reshape(r["poses"][k][str(ids["spring"])], (4, 4))[:3, 2]) for k in r["order"]]
    assert stretch[0] == pytest.approx(1, abs=1e-3) and max(stretch) - min(stretch) > 0.3
    assert client.get(url, params={"mates": "99999", "frames": 8}).status_code == 404
    assert dump(appmod) == before


# ---------------------------------------------------------------- requests
def test_clip_request():
    cfg = store.normalize({"clip": "spin"})
    assert (cfg["width"], cfg["height"], cfg["samples"]) == (960, 600, store.CLIP_QUALITIES["standard"])
    assert cfg["clip"] == {"type": "spin", "seconds": 4.0, "fps": 16, "frames": 64, "format": "mp4"}
    assert store.normalize({"clip": "explode"})["explode"] == store.CLIP_EXPLODE
    assert store.normalize({"clip": {"type": "motion", "mates": "#3, 5", "together": True}})["clip"]["mates"] == [3, 5]
    gif = store.normalize({"clip": {"type": "spin", "format": "gif"}})
    assert (gif["width"], gif["height"]) == (640, 400)
    assert store.normalize({"clip": "spin", "size": "961x601"})["width"] == 960
    for fmt in ("mp4", "gif"):
        with pytest.raises(RenderError, match=f"{fmt.upper()} has no transparent"):
            store.normalize({"clip": {"type": "spin", "format": fmt}, "look": "transparent"})
    for bad in ({"clip": "fly"}, {"clip": {"type": "spin", "seconds": 16}}, {"clip": {"type": "spin", "fps": 9}},
                {"clip": {"type": "spin", "seconds": 15, "fps": 30}}, {"clip": "spin", "size": "2000x1000"},
                {"clip": {"type": "spin", "mates": [1]}}, {"clip": "motion", "explode": 1}, {"clip": "explode", "part": "a"}):
        with pytest.raises(RenderError):
            store.normalize(bad)


def test_cut_request():
    assert store.parse_cut("x=20") == {"axis": "x", "at": 20.0, "flip": False}
    assert store.parse_cut("-Z") == {"axis": "z", "at": None, "flip": True}
    assert store.cut_plane(store.parse_cut("-y=3"), (0, 0, 0), (10, 10, 10)) == ([0.0, -1.0, 0.0], -3.0)
    assert store.cut_plane(store.parse_cut("x"), (0, 0, 0), (10, 10, 10)) == ([1.0, 0.0, 0.0], 5.0)
    n, d = store.cut_plane(store.parse_cut({"normal": [0, 0, 2], "origin": [1, 1, 4]}), (0, 0, 0), (9, 9, 9))
    assert n == [0, 0, 1] and d == 4


def test_easing_and_mate_path():
    u = [clip.pingpong(k / 64) for k in range(64)]
    assert u[0] == 0 and u[32] == 1 and all(u[k] == u[64 - k] for k in range(1, 64))
    assert max(abs(a - b) for a, b in zip(u, u[1:] + u[:1])) < 0.12                  # smooth, over the loop point too
    m = {"type": "slider", "q": [4.0], "lim": [[-10.0, 12.0]]}
    v = [motion.path(m, k / 200)[0] for k in range(201)]
    assert v[0] == v[-1] == 4 and max(v) == pytest.approx(12, abs=0.01) and min(v) == pytest.approx(-10, abs=0.01)
    assert max(v) <= 12 and min(v) >= -10
    assert max(abs(a - b) for a, b in zip(v, v[1:])) < 0.5


# ---------------------------------------------------------------- cutting
def box_mesh():
    import manifold3d as mf
    m = mf.Manifold.cube((10, 10, 10), False).to_mesh()
    v, t = np.array(m.vert_properties[:, :3], float), np.array(m.tri_verts, int)
    p = v[t].reshape(-1, 3)                                   # like CAD meshes: no shared vertices
    n = np.repeat(np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]]) / 100, 3, axis=0)
    return p, np.arange(len(p)).reshape(-1, 3), n


def volume(p, i):
    return float(np.einsum("ij,ij->i", p[i[:, 0]], np.cross(p[i[:, 1]], p[i[:, 2]])).sum() / 6)


def test_cut_is_capped_and_open_meshes_fall_back():
    p, i, n = box_mesh()
    nl = np.array((1.0, 0, 0))
    solid = cutter.Solid(p, i, n)
    assert solid.solid is not None
    cp, ci, cn = solid.trim(nl, 4.0)
    assert volume(cp, ci) == pytest.approx(400, abs=0.01)                             # closed, or this would be off
    cap = np.abs(cp[ci][:, :, 0] - 4).max(axis=1) < 1e-3
    assert cap.sum() >= 2 and np.allclose(cn[ci[cap]], nl)
    assert solid.trim(nl, -1) is None
    hole = cutter.Solid(p, i[2:], n)                                                  # one side of the box is missing
    assert hole.solid is None
    hp, hi, hn = hole.trim(nl, 4.0)
    assert hp[hi][:, :, 0].max() <= 4 + 1e-6 and len(hn) == len(hp) and len(hi)


# ---------------------------------------------------------------- the plan (poses, springs, nothing written)
def plan_of(appmod, slug, tmp_path, **body):
    cfg = store.normalize({"size": "240x150", **body})
    info = clip.plan(appmod, pid_of(appmod, slug), cfg, tmp_path)
    return info, json.loads((tmp_path / "job.json").read_text())


def test_motion_plan_follows_limits_and_springs(appmod, rig, tmp_path):
    slug, ids, mate = rig
    before = dump(appmod)
    plan, job = plan_of(appmod, slug, tmp_path, clip={"type": "motion", "seconds": 4, "fps": 16})
    assert dump(appmod) == before                                                     # byte for byte
    assert len(plan["order"]) == 64 and plan["unique"] == len(job["frames"]) <= 64
    names = {o["label"]: o for o in job["objects"]}
    carriage, spring = (next(v for k, v in names.items() if k.startswith(x)) for x in ("carriage", "spring"))
    xs, meshes, gaps = [], set(), []
    for k in plan["order"]:
        st = job["frames"][k]["set"]
        x = np.array(st[carriage["name"]]["matrix"])[0, 3]
        M = np.array(st[spring["name"]]["matrix"])
        meshes.add(st[spring["name"]]["mesh"])
        with np.load(tmp_path / job["meshes"][st[spring["name"]]["mesh"]]) as d:
            end = M[:3, :3] @ (0, 0, d["p"][:, 2].max()) + M[:3, 3]                  # the top of the coil
        xs.append(x)
        gaps.append(end[0] - (x - 7))
    assert min(xs) == pytest.approx(-10, abs=0.1) and max(xs) == pytest.approx(12, abs=0.1)
    assert max(xs) <= 12 + 1e-6 and min(xs) >= -10 - 1e-6 and xs[0] == pytest.approx(4)
    assert np.abs(gaps).max() < 0.05                                                  # touches its seat in every frame
    assert 6 <= len(meshes) <= clip.LEVELS
    assert "clamped" not in plan["info"]


def test_spring_outside_its_range_is_clamped(appmod, service, tmp_path):
    slug, ids, mate = spring_rig(service, "Short spring")
    assert service.patch(f"/api/projects/{slug}/mates/{mate}", json={"limits": "-10:30"}).status_code == 200
    plan, _ = plan_of(appmod, slug, tmp_path, clip={"type": "motion", "seconds": 1, "fps": 10})
    assert plan["info"]["clamped"] and "spring" in plan["info"]["clamped"][0]


def test_motion_errors(appmod, service, rig):
    slug, ids, mate = rig
    url = f"/api/projects/{slug}/renders"
    for body, code, words in (({"mates": [999]}, 404, "no mate #999"), ({"mates": "x"}, 400, "mate numbers")):
        r = service.post(url, json={"clip": {"type": "motion", **body}})
        assert r.status_code in (code, 503) and (r.status_code == 503 or words in r.json()["detail"]), r.text
    plain = make_project(service, "No mates")
    r = service.post(f"/api/projects/{plain}/renders", json={"clip": "motion"})
    assert r.status_code in (409, 503)
    r = service.post(url, json={"clip": "spin", "look": "transparent"})
    assert r.status_code == 400 and "MP4 has no transparent" in r.json()["detail"]
    e = service.get(f"{url}/estimate?clip=motion&seconds=2").json()
    assert e["seconds"] > 0 and e["frames"] == 32


def test_solver_problem_names_the_mate(appmod, rig, monkeypatch):
    slug, ids, mate = rig
    with appmod.db() as con:
        insts, ms = motion.read(con, pid_of(appmod, slug))
    monkeypatch.setattr(motion.mates, "solve_all", lambda *a, **k: {
        "T": {}, "q": {}, "bad": [{"mate": mate, "instance": None, "mm": 1, "deg": 0}]})
    with pytest.raises(RenderError, match=f"mate #{mate} slide .*cannot run"):
        motion.poses(insts, ms, motion.choose(ms), 10, False)


# ---------------------------------------------------------------- the queue, with a fake worker
FAKE = '''
import json, os, resource, signal, sys
from pathlib import Path
import numpy as np
root = Path(sys.argv[1])
job = json.loads((root / "job.json").read_text())
chunk = json.loads((root / "chunk.json").read_text())
mode = job["samples"]
for k, n in enumerate(chunk["frames"]):
    if k == 3:
        break
    if (mode == 2 and k == 1 and not (root / "crashed").exists()) or (mode == 3 and k == 0 and n >= 3):
        (root / "crashed").write_text("x")
        sys.stdout.flush()
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.kill(os.getpid(), signal.SIGSEGV)
    if mode == 4:
        import time
        time.sleep(600)
    img = np.full((job["height"], job["width"], 3), 0.05 + 0.02 * (n % 20), "f4")
    with open(root / "tmp.npy", "wb") as f:
        np.save(f, img)
    os.replace(root / "tmp.npy", root / f"frame_{n:04d}.npy")
    print(f"F {n} 0.01", flush=True)
print("END", flush=True)
os._exit(0)
'''
OK, CRASH_ONCE, CRASH_ALWAYS, HANG = 1, 2, 3, 4


@pytest.fixture
def fake(tmp_path, monkeypatch):
    (tmp_path / "fake_clip.py").write_text(FAKE)
    monkeypatch.setattr(routes.RUNNER, "modules", {**routes.RUNNER.modules, "worker": "fake_clip"})
    monkeypatch.setattr(routes.RUNNER, "ro_paths", (str(tmp_path),))
    monkeypatch.setattr(routes.RUNNER, "env", {"PYTHONPATH": f"{tmp_path}:{runner.sandbox.ROOT}"})
    monkeypatch.setattr(runner, "engine_status", lambda: (True, "fake"))
    monkeypatch.setattr(routes, "engine_status", lambda: (True, "fake"))


def post(client, slug, mode, fmt="mp4", **body):
    r = client.post(f"/api/projects/{slug}/renders", json={
        "size": "160x100", "samples": mode, "clip": {"type": "spin", "seconds": 1, "fps": 10, "format": fmt}, **body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture(scope="module")
def box(admin):
    return make_project(admin, "Clip queue")


def check_video(appmod, admin, slug, r):
    base = f"/api/projects/{slug}/renders/{r['id']}"
    assert r["status"] == "done", r["error"]
    assert r["files"] == ["clip.mp4", "poster.png"] and r["kind"] == "clip"
    assert sorted(p.name for p in store.run_dir(appmod, pid_of(appmod, slug), r["id"]).iterdir()) == r["files"]
    f = admin.get(base + "/file")
    assert f.headers["content-type"] == "video/mp4" and f.content[4:8] == b"ftyp"
    part = admin.get(base + "/file", headers={"Range": "bytes=4-7"})
    assert part.status_code == 206 and part.content == b"ftyp"
    assert admin.get(base + "/poster").content.startswith(b"\x89PNG")


def test_chunks_let_a_waiting_job_in(appmod, admin, box, fake, monkeypatch):
    idle()
    seen = []
    with heavy.slot():                                     # the clip waits behind us; then we queue another job
        rid = post(admin, box, OK)

        def other():
            with heavy.slot():
                seen.append(admin.get(f"/api/projects/{box}/renders/{rid}").json()["status"])
        t = threading.Thread(target=other)
        time.sleep(0.5)
        t.start()
        time.sleep(0.5)
    t.join(60)
    r = wait(admin, box, rid)
    assert seen and seen[0] != "done"                      # the waiting job ran in the middle of the clip
    check_video(appmod, admin, box, r)
    assert r["stats"]["chunks"] == 4 and r["stats"]["frames"] == r["stats"]["rendered"] == 10


def test_crash_is_retried_once(appmod, admin, box, fake):
    r = wait(admin, box, post(admin, box, CRASH_ONCE))
    check_video(appmod, admin, box, r)
    r = wait(admin, box, post(admin, box, CRASH_ALWAYS, fmt="gif"))
    assert r["status"] == "failed" and "crashed (signal 11)" in r["error"], r
    idle()
    assert not store.run_dir(appmod, pid_of(appmod, box), r["id"]).exists()


def test_gif(appmod, admin, box, fake):
    r = wait(admin, box, post(admin, box, OK, fmt="gif"))
    assert r["status"] == "done", r["error"]
    f = admin.get(f"/api/projects/{box}/renders/{r['id']}/file")
    assert f.headers["content-type"] == "image/gif"
    im = Image.open(io.BytesIO(f.content))
    total = 0
    for k in range(im.n_frames):
        im.seek(k)
        total += im.info["duration"]
    assert total == 1000 and im.info.get("loop") == 0


def test_cancel(appmod, admin, box, fake):
    idle()
    rid = post(admin, box, HANG)
    wait(admin, box, rid, until=("rendering",) + store.FINAL)
    time.sleep(1)
    assert admin.post(f"/api/projects/{box}/renders/{rid}/cancel").json()["cancelled"] is True
    idle(10)
    end = time.time() + 5
    while store.run_dir(appmod, pid_of(appmod, box), rid).exists() and time.time() < end:
        time.sleep(0.1)
    assert not store.run_dir(appmod, pid_of(appmod, box), rid).exists()


def test_restart_resumes(appmod, admin, box, fake, monkeypatch):
    """A clip that was interrupted after some frames goes on from them; after two restarts it fails."""
    idle()
    pid = pid_of(appmod, box)
    cfg = store.normalize({"size": "160x100", "samples": OK, "clip": {"type": "spin", "seconds": 1, "fps": 10}})
    with appmod.db() as con:
        rid = con.execute("INSERT INTO renders(project_id, kind, config, status, created) VALUES(?,?,?,?,?)",
                          (pid, "clip", json.dumps(cfg), "rendering", time.time())).lastrowid
        hopeless = con.execute("INSERT INTO renders(project_id, kind, config, status, stats, created) VALUES(?,?,?,?,?,?)",
                               (pid, "clip", json.dumps(cfg), "rendering", json.dumps({"resumes": 2}), time.time())).lastrowid
    rdir = store.run_dir(appmod, pid, rid)
    state = {"plan": clip.plan(appmod, pid, cfg, rdir), "spent": 5, "frame_s": [], "chunks": 1, "peak_mb": 0,
             "uncapped": [], "sample_s": 0, "work": 0, "denoise_s": 0, "denoise_px": 0}
    Image.new("RGB", (160, 100), (10, 200, 10)).save(rdir / "frame_0000.png")        # made before the restart
    with appmod.db() as con:
        con.execute("UPDATE renders SET stats=? WHERE id=?", (json.dumps(state), rid))
    new = runner.Runner(appmod)
    new.modules, new.ro_paths, new.env = routes.RUNNER.modules, routes.RUNNER.ro_paths, routes.RUNNER.env
    new.startup()
    assert (rdir / "frame_0000.png").is_file()
    new.resume()
    r = wait(admin, box, rid)
    check_video(appmod, admin, box, r)
    assert r["stats"]["chunks"] == 4 and r["stats"]["seconds"] > 5                    # 1 before + 3 for 9 frames
    poster = np.asarray(Image.open(io.BytesIO(admin.get(f"/api/projects/{box}/renders/{rid}/poster").content)))
    assert tuple(poster[50, 80]) == (10, 200, 10)                                    # the old frame was not redone
    h = admin.get(f"/api/projects/{box}/renders/{hopeless}").json()
    assert h["status"] == "failed" and "restarted" in h["error"]


# ---------------------------------------------------------------- end to end with the engine
engine = pytest.mark.skipif(importlib.util.find_spec("pyluxcore") is None, reason="pyluxcore is not installed")


def frames_of(data, tmp_path):
    import subprocess
    from server.render import encode
    (tmp_path / "v.mp4").write_bytes(data)
    subprocess.run([encode.ffmpeg()[0], "-loglevel", "error", "-i", str(tmp_path / "v.mp4"), str(tmp_path / "f%03d.png")],
                   check=True, timeout=60)
    return np.stack([np.asarray(Image.open(p), dtype=float) for p in sorted(tmp_path.glob("f*.png"))])


@engine
def test_real_motion_clip(appmod, service, rig, tmp_path):
    slug, ids, mate = rig
    before = dump(appmod)
    r = service.post(f"/api/projects/{slug}/renders",
                     json={"size": "320x200", "samples": 16, "clip": {"type": "motion", "seconds": 1, "fps": 12}})
    assert r.status_code == 201, r.text
    r = wait(service, slug, r.json()["id"], timeout=400)
    assert r["status"] == "done", r["error"]
    assert dump(appmod) == before
    a = frames_of(service.get(f"/api/projects/{slug}/renders/{r['id']}/file").content, tmp_path)
    assert a.shape == (12, 200, 320, 3)
    assert a[:, :30, :60].std(axis=0).mean() < 0.3                                   # a still corner does not flicker
    assert np.abs(a[0] - a[6]).max() > 30                                            # and something does move


@engine
def test_real_cut_still(service, rig):
    slug, ids, mate = rig
    out = {}
    for name, cut in (("whole", None), ("cut", "y=0")):
        r = service.post(f"/api/projects/{slug}/renders", json={"size": "320x200", "samples": 16, "view": "front", "cut": cut})
        assert r.status_code == 201, r.text
        r = wait(service, slug, r.json()["id"], timeout=200)
        assert r["status"] == "done", r["error"]
        assert not r["stats"].get("uncapped")
        out[name] = np.asarray(Image.open(io.BytesIO(service.get(f"/api/projects/{slug}/renders/{r['id']}/file").content)),
                               dtype=float)
    d = np.abs(out["whole"] - out["cut"]).max(axis=2)
    assert d.max() > 8
