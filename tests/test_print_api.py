"""Contract 23 through the API with the real slicer in its sandbox (skipped when slicer/ is not installed)."""
import io
import json
import re
import time
import uuid
import zipfile

import numpy as np
import pytest
import trimesh

from conftest import new_user

from server import sandbox
from server.print import profiles, recipe, slicer

pytestmark = pytest.mark.skipif(not profiles.slicer_status()[0], reason="no slicer (tools/install_slicer.sh)")

H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
BLOCK = H + "part = Box(70, 55, 8, align=MIN)\n"
PIN = H + "part = Cylinder(5, 12, align=MIN)\n"
HUGE = H + "part = Box(400, 400, 400, align=MIN)\n"
MINI, X1C = "Bambu Lab A1 mini", "Bambu Lab X1 Carbon"
PLA, PETG = "Bambu PLA Basic", "Bambu PETG HF"


def make_project(client, parts, instances=None):
    r = client.post("/api/projects", json={"name": f"Print {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    for part, src in parts:
        assert client.post(f"/api/projects/{slug}/parts", json={"name": part}).status_code == 201
        r = client.post(f"/api/projects/{slug}/versions?part={part}", json={"source": src, "message": "v1"})
        assert r.status_code == 201, r.text
    if instances:
        body, x = [], 0
        for part, n in instances:
            for i in range(n):
                body.append({"part": part, "name": f"{part}-{i}", "at": [x, 0, 0]})
                x += 80
        assert client.put(f"/api/projects/{slug}/assembly", json=body).status_code == 200
    return slug


def base(slug):
    return f"/api/projects/{slug}/prints"


def materials(client, slug, **by_part):
    r = client.put(base(slug) + "/setup", json={"parts": [{"part": k.replace("_", "-"), "material": v}
                                                          for k, v in by_part.items()]})
    assert r.status_code == 200, r.text
    return r.json()


def prepare(client, slug, printer=MINI, **body):
    return client.post(base(slug), json={"printer": printer, "nozzle": "0.4", "materials_confirmed": True, **body})


def wait(client, slug, jid, timeout=150):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"{base(slug)}/{jid}").json()
        if j["status"] not in ("queued", "slicing") and not j["revising"]:
            return j
        time.sleep(0.3)
    raise AssertionError(f"job stayed {j['status']}: {j['progress']}")


def run(client, slug, **kw):
    r = prepare(client, slug, **kw)
    assert r.status_code == 201, r.text
    return wait(client, slug, r.json()["id"])


@pytest.fixture(scope="module")
def box(admin):
    """Seven blocks and three pins: more than one A1 mini plate, two materials."""
    return make_project(admin, (("block", BLOCK), ("pin", PIN), ("ref-motor", PIN)), [("block", 7), ("pin", 3), ("ref-motor", 1)])


@pytest.fixture(scope="module")
def job(admin, box):
    materials(admin, box, block=PLA, pin=PETG)
    j = run(admin, box)
    assert j["status"] == "ready", j
    return j


def test_status_and_materials(admin):
    s = admin.get("/api/print-status").json()
    assert s["ok"] and s["version"]
    models = {p["model"]: p for p in s["printers"]}
    assert models[MINI]["bed"][0] == 180 and not models[MINI]["enclosed"] and models[X1C]["enclosed"]
    mats = admin.get("/api/print-materials", params={"printer": MINI, "nozzle": "0.4"}).json()
    assert {"type": "PLA", "name": PLA, "id": PLA} in mats
    assert admin.get("/api/print-materials", params={"printer": "Ender", "nozzle": "0.4"}).status_code == 400


def test_setup_and_refusals(admin, box):
    rows = {p["part"]: p for p in admin.get(base(box) + "/setup").json()["parts"]}
    assert rows["block"]["qty"] == 7 and rows["block"]["include"] and rows["pin"]["size"][2] == 12
    assert rows["ref-motor"]["include"] is False and rows["ref-motor"]["why_excluded"] == "bought part"
    other = make_project(admin, (("block", BLOCK),))
    r = prepare(admin, other)
    assert r.status_code == 400 and "no material" in r.json()["detail"]
    materials(admin, other, block=PLA)
    r = prepare(admin, other, materials_confirmed=False)
    assert r.status_code == 400 and "confirm" in r.json()["detail"]
    assert admin.put(base(other) + "/setup", json={"parts": [{"part": "block", "material": "Cheese"}]}).status_code == 400
    assert admin.put(base(other) + "/setup", json={"parts": [{"part": "block", "qty": 100}]}).status_code == 400
    admin.put(base(other) + "/setup", json={"parts": [{"part": "block", "qty": 0}]})
    r = prepare(admin, other)
    assert r.status_code == 400 and "nothing to print" in r.json()["detail"]


def test_single_part_quantity_leaves_assembly_alone(admin, box):
    r = admin.put(base(box) + "/setup?part=pin", json={"parts": [{"part": "pin", "include": True, "qty": 5}]})
    assert r.status_code == 200 and r.json()["parts"][0]["qty"] == 5
    r = admin.put(base(box) + "/setup", json={"parts": [{"part": "pin", "include": True, "qty": 5}]})   # without ?part=
    assert r.status_code == 200
    assert {p["part"]: p["qty"] for p in admin.get(base(box) + "/setup").json()["parts"]}["pin"] == 3


def test_plates_matrices_and_options(appmod, admin, box, job):
    assert job["problems"] == [] and job["plates"] and job["totals"]["plates"] == len(job["plates"]) >= 3
    assert {p["material"]["key"] for p in job["plates"]} == {PLA, PETG}
    objs = [o for p in job["plates"] for o in p["objects"]]
    assert sorted(o["part"] for o in objs) == ["block"] * 7 + ["pin"] * 3
    meshes = {}
    for part in ("block", "pin"):
        r = admin.get(f"{base(box)}/{job['id']}/mesh/{part}")
        assert r.status_code == 200
        meshes[part] = trimesh.load(io.BytesIO(r.content), file_type="stl")
    for p in job["plates"]:
        boxes = []
        for o in p["objects"]:
            v = trimesh.transform_points(meshes[o["part"]].vertices, np.array(o["matrix"]))
            lo, hi = v.min(axis=0), v.max(axis=0)
            assert np.allclose(lo, o["bbox"]["min"], atol=0.02) and np.allclose(hi, o["bbox"]["max"], atol=0.02)
            assert abs(lo[2]) < 0.01 and lo[:2].min() >= 0 and hi[:2].max() <= 180
            for a, b in boxes:
                assert (hi[:2] <= a[:2] + 1e-6).any() or (lo[:2] >= b[:2] - 1e-6).any()
            boxes.append((lo, hi))
    # the slicer's own bounding boxes agree with the matrices (each plate is sliced by itself: plate coordinates)
    with appmod.db() as con:
        row = con.execute("SELECT project_id, result FROM print_jobs WHERE id=?", (job["id"],)).fetchone()
    res = json.loads(row["result"])
    cache = appmod.DATA / "projects" / str(row["project_id"]) / "prints" / "cache"
    seen = [json.loads((cache / h / "plate.json").read_text()) for h in res["cache"] if (cache / h / "plate.json").is_file()]
    theirs = {(round(b["x"], 1), round(b["y"], 1), round(b["width"], 1), round(b["depth"], 1)) for s in seen for b in s["bboxes"]}
    ours = {(round(o["bbox"]["min"][0], 1), round(o["bbox"]["min"][1], 1), round(o["bbox"]["size"][0], 1),
             round(o["bbox"]["size"][1], 1)) for o in objs}
    assert ours <= theirs, (ours - theirs, theirs)
    keys = [o["key"] for o in job["options"]]
    assert keys[-1] == "standard" and {"0.08", "0.12", "0.16"} <= set(keys)
    assert len({o["label"] for o in job["options"]}) == len(keys)
    assert [o["recommended"] for o in job["options"]].count(True) == 1 and job["chosen"] == recipe.recommend(job["options"])
    assert job["options"][0]["time_s"] > job["options"][-1]["time_s"]
    assert job["review"] in ("none", "waiting") and job["summary"]


def test_x1c_offers_standard_once(admin):
    slug = make_project(admin, (("pin", PIN),))
    materials(admin, slug, pin=PLA)
    j = run(admin, slug, printer=X1C)
    assert [o["key"] for o in j["options"]] == ["0.08", "0.12", "0.16", "standard"], j


def test_download_reloads_in_the_slicer(admin, box, job, tmp_path):
    r = admin.get(f"{base(box)}/{job['id']}/file")
    assert r.status_code == 200 and job["file"]["zip"]
    outer = zipfile.ZipFile(io.BytesIO(r.content))
    assert len(outer.namelist()) == 2
    total = 0
    for i, name in enumerate(sorted(outer.namelist())):
        data = outer.read(name)
        z = zipfile.ZipFile(io.BytesIO(data))
        settings = json.loads(z.read("Metadata/project_settings.config"))
        assert settings["printer_settings_id"] == "Bambu Lab A1 mini 0.4 nozzle" and settings["different_settings_to_system"][0]
        model = z.read("Metadata/model_settings.config").decode()
        assert "assemble_" not in model
        plates = model.count("<plate>")
        total += plates
        src = tmp_path / f"{i}.3mf"
        src.write_bytes(data)
        out = tmp_path / f"o{i}"
        out.mkdir()
        res = sandbox.run(["server.print.slicer"], rw_dir=out, ro_paths=[src], timeout=120, mem_mb=2048,
                          exec_cmd=[profiles.binary(), "--datadir", out / "dd", "--slice", "0", "--outputdir", out, src],
                          exec_paths=[profiles.slicer_dir()],
                          exec_env={"LD_LIBRARY_PATH": f"{profiles.slicer_dir()}/app/bin:{profiles.slicer_dir()}/libs"})
        assert res.returncode == 0, res.stdout[-2000:] + res.stderr[-2000:]
        assert len(json.loads((out / "result.json").read_text())["sliced_plates"]) == plates
    assert total == len(job["plates"])


def test_choose(admin, box, job):
    r = admin.post(f"{base(box)}/{job['id']}/choose", json={"option": "standard"})
    assert r.status_code == 200 and r.json()["chosen"] == "standard"
    assert r.json()["totals"]["time_s"] == job["options"][-1]["time_s"]
    assert admin.get(f"{base(box)}/{job['id']}/file").status_code == 200
    assert admin.post(f"{base(box)}/{job['id']}/choose", json={"option": "9"}).status_code == 400
    admin.post(f"{base(box)}/{job['id']}/choose", json={"option": job["chosen"]})


def test_changed_values_reach_the_gcode(tmp_path):
    presets = profiles.presets()
    machine = presets.machines()[MINI]["nozzles"]["0.4"]
    trimesh.creation.box((20, 20, 6), transform=trimesh.transformations.translation_matrix((10, 10, 3))).export(tmp_path / "b.stl")
    proc, changed = recipe.build(presets, "0.20mm Standard @BBL A1M", "0.20mm Standard @BBL A1M", standard=True,
                                 support=False, brim=False, overrides={"outer_wall_speed": 31, "wall_loops": 4})
    spec = {"machine": presets.flat("machine", machine), "process": proc, "bed": "Textured PEI Plate",
            "filament": presets.flat("filament", presets.filaments(machine)[PLA]["preset"]),
            "plates": [[{"stl": "b.stl", "x": 40, "y": 40}]]}
    slicer.run(spec, tmp_path, tmp_path / "out", slicer.Controls())
    gcode = zipfile.ZipFile(tmp_path / "out" / slicer.OUT).read("Metadata/plate_1.gcode").decode()
    assert re.search(r"^; outer_wall_speed = 31$", gcode, re.M) and re.search(r"^; wall_loops = 4$", gcode, re.M)
    assert re.search(r"^G1 .*F1860", gcode, re.M), "31 mm/s is used for real moves"
    low, _ = recipe.build(presets, "0.12mm High Quality @BBL A1M", "0.20mm Standard @BBL A1M", standard=False,
                          support=False, brim=False)
    plates = slicer.run({**spec, "process": low}, tmp_path, tmp_path / "out2", slicer.Controls())
    gcode = zipfile.ZipFile(tmp_path / "out2" / slicer.OUT).read("Metadata/plate_1.gcode").decode()
    layers = int(re.search(r"^; total layer number: (\d+)$", gcode, re.M).group(1))
    assert re.search(r"^; layer_height = 0.12$", gcode, re.M) and 47 <= layers <= 51 and plates[0]["time_s"]   # 6 mm (0.2 mm: 30)


@pytest.mark.parametrize("model", [MINI, "Bambu Lab A1", "Bambu Lab P1S", "Bambu Lab P2S", X1C, "Bambu Lab H2D"])
def test_printers_slice(model, tmp_path):
    presets = profiles.presets()
    m = presets.machines()[model]
    machine = m["nozzles"]["0.4"]
    options, reference = recipe.layer_options(presets, machine, "0.4")
    name = next(o[2] for o in options if o[0] == "0.12")
    proc, _ = recipe.build(presets, name, reference, standard=False, support=False, brim=False)
    from server.print import orient
    mesh = trimesh.creation.box((30, 30, 6))
    c = orient.candidates(mesh.vertices, mesh.faces, m["bed"])[0]
    plates, _ = orient.pack([(0, *c["size"][:2], orient.GAP)], orient.usable_area(presets.flat("machine", machine)))
    it = plates[0][0]
    mesh.apply_transform(orient.matrix(c, 0, 0, it["rot90"]))
    mesh.export(tmp_path / "b.stl")
    fil = presets.filaments(machine)[PLA]["preset"]
    got = slicer.run({"machine": presets.flat("machine", machine), "process": proc, "bed": "Textured PEI Plate",
                      "filament": presets.flat("filament", fil),
                      "plates": [[{"stl": "b.stl", "x": it["x"], "y": it["y"]}]]}, tmp_path, tmp_path / "out",
                     slicer.Controls())
    assert got[0]["time_s"] > 0 and got[0]["filament_g"] > 0 and got[0]["filament_m"] > 0
    assert sandbox.MODE == "strict"


def test_part_too_big(admin):
    slug = make_project(admin, (("pin", PIN), ("huge", HUGE)), [("pin", 1), ("huge", 1)])
    materials(admin, slug, pin=PLA, huge=PLA)
    j = run(admin, slug)
    assert j["status"] == "ready" and [p["part"] for p in j["problems"]] == ["huge"], j
    assert [o["part"] for p in j["plates"] for o in p["objects"]] == ["pin"]
    admin.put(base(slug) + "/setup", json={"parts": [{"part": "pin", "include": False}, {"part": "huge", "include": True}]})
    j = run(admin, slug)
    assert j["status"] == "failed" and "does not fit" in j["error"] and j["file"] is None
    assert admin.get(f"{base(slug)}/{j['id']}/file").status_code == 409


def test_slicer_failure(admin, monkeypatch):
    slug = make_project(admin, (("pin", PIN),))
    materials(admin, slug, pin=PETG)
    monkeypatch.setattr(slicer, "run", lambda *a, **k: (_ for _ in ()).throw(slicer.SliceError("boom")))
    monkeypatch.setattr(slicer, "cache_key", lambda *a: uuid.uuid4().hex)
    j = run(admin, slug)
    assert j["status"] == "failed" and "boom" in j["error"], j


def test_slicer_missing(admin, box, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAD_SLICER", str(tmp_path))
    s = admin.get("/api/print-status").json()
    assert not s["ok"] and "install_slicer.sh" in s["message"] and s["printers"] == []
    assert prepare(admin, box).status_code == 503
    assert admin.get(base(box) + "/setup").status_code == 200


def test_review(appmod, admin, service, box, monkeypatch):
    slug = make_project(admin, (("pin", PIN),))
    materials(admin, slug, pin=PLA)
    service.post("/api/presence", json={"agent": "claude"})
    j = run(admin, slug)
    assert j["review"] == "waiting"
    url = f"{base(slug)}/{j['id']}"
    events = service.get("/api/wait", params={"project": slug, "timeout": 3}).json()["events"]
    assert [(e["type"], e["id"]) for e in events] == [("print", j["id"])]
    assert service.get("/api/wait", params={"project": slug, "timeout": 0}).json()["events"] == []
    text = service.get(url + "/brief").text
    assert "orient" in text and "options:" in text and "plate 1" in text
    # only the agent
    assert admin.post(url + "/set", json={"layer": "0.16", "why": "x"}).status_code == 403
    assert admin.post(url + "/review", json={"note": "x"}).status_code == 403
    assert service.post(url + "/set", json={"set": {"post_process": "x"}, "why": "x"}).status_code == 400
    assert service.post(url + "/set", json={"why": "x"}).status_code == 400
    # a change re-slices; the job stays downloadable
    r = service.post(url + "/set", json={"set": {"wall_loops": 5}, "layer": "0.16", "why": "stiffer"})
    assert r.status_code == 200 and r.json()["status"] == "ready" and r.json()["revising"]
    after = wait(admin, slug, j["id"])
    assert after["chosen"] == "0.16" and after["error"] is None and after["totals"]["filament_g"] >= j["totals"]["filament_g"] * 0.8
    assert any(s["label"] == "wall loops" and s["value"] == "5" for s in after["plates"][0]["settings"])
    assert admin.get(url + "/file").status_code == 200
    # a change that fails keeps the old result
    monkeypatch.setattr(slicer, "run", lambda *a, **k: (_ for _ in ()).throw(slicer.SliceError("boom")))
    assert service.post(url + "/set", json={"set": {"wall_loops": 6}, "why": "x"}).status_code == 200
    kept = wait(admin, slug, j["id"])
    assert kept["status"] == "ready" and "boom" in kept["error"] and kept["totals"] == after["totals"]
    assert admin.get(url + "/file").status_code == 200
    monkeypatch.undo()
    r = service.post(url + "/review", json={"note": "5 walls:\n stiffer."})
    assert r.json()["review"] == "done" and r.json()["review_note"] == "5 walls: stiffer."
    with appmod.db() as con:
        con.execute("UPDATE print_jobs SET review='waiting', review_at=? WHERE id=?", (time.time() - 301, j["id"]))
    assert admin.get(url).json()["review"] == "none"
    other = new_user(appmod, f"{uuid.uuid4().hex[:8]}@example.com")
    for path in ("", "/file", "/mesh/pin"):
        assert other.get(url + path).status_code == 404


def test_restart(appmod, admin):
    from server.print.runner import Runner
    slug = make_project(admin, (("pin", PIN),))
    with appmod.db() as con:
        pid = appmod.project_row(con, slug)["id"]
        jid = con.execute("INSERT INTO print_jobs(project_id, status, printer, nozzle, config, created) "
                          "VALUES(?,'slicing','x','0.4','{}',0)", (pid,)).lastrowid
    first = Runner(appmod)
    first.startup()
    assert jid in first.resumable
    second = Runner(appmod)
    second.startup()
    assert jid not in second.resumable
    with appmod.db() as con:
        assert con.execute("SELECT status FROM print_jobs WHERE id=?", (jid,)).fetchone()[0] == "failed"


SPOOL = H + ("part = Cylinder(25, 4, align=MIN) + Pos(0, 0, 4) * Cylinder(5, 30, align=MIN) "
             "+ Pos(0, 0, 34) * Cylinder(25, 4, align=MIN)\n")


def test_supports_only_on_the_plates_that_need_them(admin, tmp_path):
    slug = make_project(admin, (("block", BLOCK), ("spool", SPOOL)), [("block", 1), ("spool", 1)])
    materials(admin, slug, block=PLA, spool=PLA)
    j = run(admin, slug)
    assert j["status"] == "ready", j
    supports = {p["objects"][0]["part"]: next(s["value"] for s in p["settings"] if s["label"] == "Supports")
                for p in j["plates"]}
    assert supports == {"block": "off", "spool": "tree supports"}
    z = zipfile.ZipFile(io.BytesIO(admin.get(f"{base(slug)}/{j['id']}/file").content))
    assert json.loads(z.read("Metadata/project_settings.config"))["enable_support"] == "0"
    model = z.read("Metadata/model_settings.config").decode()
    assert model.count('key="enable_support" value="1"') == 1
    assert model.index('value="spool"') < model.index('key="enable_support"')


def test_collision_is_packed_again_and_early_results(admin, monkeypatch):
    from server.print.runner import Runner
    slug = make_project(admin, (("pin", PIN),), [("pin", 3)])
    materials(admin, slug, pin=PLA)
    real, publish, early = slicer.run, Runner._publish, []

    def run_(job, stl_dir, out_dir, ctls, slice_it=True):
        if slice_it and len(job["plates"][0]) > 1:
            raise slicer.SliceError("G-code conflicts detected after slicing.")
        return real(job, stl_dir, out_dir, ctls, slice_it)

    def publish_(self, jid, result):
        early.append([o["key"] for o in result["options"]])
        publish(self, jid, result)

    monkeypatch.setattr(slicer, "run", run_)
    monkeypatch.setattr(slicer, "cache_key", lambda job, *a: uuid.uuid4().hex)
    monkeypatch.setattr(Runner, "_publish", publish_)
    j = run(admin, slug)
    assert j["status"] == "ready" and [len(p["objects"]) for p in j["plates"]] == [1, 1, 1], j
    assert early[0] == ["0.12", "standard"] and len(j["options"]) == 4


# ------------------------------------------------------------------ contract 32: a selection of components, on one bed
BAR = H + "part = Box(120, 50, 8, align=MIN)\n"


# a closed cavity: supports in every pose, and they stay inside the footprint
HOLLOW = H + "part = Box(50, 50, 30, align=MIN) - Pos(0, 0, 5) * Box(40, 40, 20, align=MIN)\n"


def instances(client, slug, part=None):
    return [i["id"] for i in client.get(f"/api/projects/{slug}").json()["assembly"]["instances"] if part in (None, i["part"])]


def test_selection_setup_quantities_and_prefs(appmod, admin):
    slug = make_project(admin, (("block", BLOCK), ("pin", PIN), ("ref-motor", PIN)), [("block", 3), ("pin", 2), ("ref-motor", 1)])
    blocks, motor = instances(admin, slug, "block"), instances(admin, slug, "ref-motor")
    admin.put(base(slug) + "/setup", json={"parts": [{"part": "block", "include": False, "qty": 7},
                                                  {"part": "pin"}]})     # two named: the assembly's answers
    admin.put(base(slug) + "/setup?part=block", json={"parts": [{"part": "block", "qty": 9}]})
    q = f"/setup?inst={blocks[0]},{blocks[1]},{motor[0]}"
    rows = admin.get(base(slug) + q).json()["parts"]
    assert [(r["part"], r["qty"], r["include"]) for r in rows] == [("block", 2, True), ("ref-motor", 1, True)]
    r = admin.put(base(slug) + q, json={"parts": [{"part": "block", "material": PLA, "include": True, "qty": 5},
                                                  {"part": "ref-motor", "material": PLA, "qty": 0}]})
    assert r.status_code == 200, r.text
    after = {r["part"]: (r["material"], r["include"], r["qty"]) for r in admin.get(base(slug) + "/setup").json()["parts"]}
    assert after["block"] == (PLA, False, 7) and after["ref-motor"] == (PLA, False, 1)
    assert admin.get(base(slug) + "/setup?part=block").json()["parts"][0]["qty"] == 9
    other = instances(admin, make_project(admin, (("pin", PIN),), [("pin", 1)]))
    for bad, code in (("x", 400), ("", 400), (f"{blocks[0]},,", 400), (",".join(["1"] * 501), 400), (str(other[0]), 404), ("9" * 18, 404)):
        assert admin.get(base(slug) + f"/setup?inst={bad}").status_code == code, bad
    assert admin.get(base(slug) + f"/setup?inst={blocks[0]}&part=block").status_code == 400
    for bad, code in (([], 400), (["1"], 400), (other, 404), ("1", 400)):
        assert prepare(admin, slug, instances=bad).status_code == code, bad
    assert prepare(admin, slug, instances=blocks, part="block").status_code == 400
    assert prepare(admin, slug, instances=blocks, quantities={"pin": 1}).status_code == 404


def test_one_plate_with_supports_for_some_pieces(admin):
    slug = make_project(admin, (("block", BLOCK), ("spool", SPOOL)), [("block", 1), ("spool", 1)])
    materials(admin, slug, block=PLA, spool=PLA)
    ids = instances(admin, slug)
    j = run(admin, slug, instances=ids, one_plate=True)
    assert j["status"] == "ready" and len(j["plates"]) == 1 and j["one_plate"] and j["instances"] == ids, j
    assert sorted(o["part"] for o in j["plates"][0]["objects"]) == ["block", "spool"] and j["file"]["name"].endswith("-selection.3mf")
    z = zipfile.ZipFile(io.BytesIO(admin.get(f"{base(slug)}/{j['id']}/file").content))
    assert json.loads(z.read("Metadata/project_settings.config"))["enable_support"] == "0"
    model = z.read("Metadata/model_settings.config").decode()
    assert model.count('key="enable_support" value="1"') == 1 and model.index('value="spool"') < model.index('key="enable_support"')
    j = run(admin, slug, instances=ids)                  # without one_plate: the ordinary division
    assert j["status"] == "ready" and len(j["plates"]) == 2 and not j["one_plate"], j


def test_one_plate_takes_the_smaller_gap_or_fails(admin):
    slug = make_project(admin, (("hollow", HOLLOW), ("bar", BAR)), [("hollow", 1), ("bar", 1)])
    materials(admin, slug, hollow=PLA, bar=PLA)
    ids = instances(admin, slug)
    j = run(admin, slug, instances=ids, one_plate=True, quantities={"bar": 2})     # 15 mm apart they would not fit
    assert j["status"] == "ready" and [len(p["objects"]) for p in j["plates"]] == [3], (j["error"], j["problems"])
    j = run(admin, slug, instances=ids, one_plate=True, quantities={"hollow": 0, "bar": 12})
    assert j["status"] == "failed" and j["one_plate_failed"], j
    assert j["error"] == f"These 12 pieces do not fit together on one bed of the {MINI}."


def test_one_plate_needs_one_material(admin):
    slug = make_project(admin, (("block", BLOCK), ("pin", PIN)), [("block", 1), ("pin", 1)])
    materials(admin, slug, block=PLA, pin=PETG)
    r = prepare(admin, slug, instances=instances(admin, slug), one_plate=True)
    assert r.status_code == 400 and "one material" in r.json()["detail"]


def test_one_plate_stays_one_when_the_slicer_objects(admin, monkeypatch):
    slug = make_project(admin, (("pin", PIN),), [("pin", 3)])
    materials(admin, slug, pin=PLA)
    real = slicer.run

    def run_(job, stl_dir, out_dir, ctls, slice_it=True):
        plates = real(job, stl_dir, out_dir, ctls, slice_it)
        if slice_it and not recipe.truthy(profiles.first(job["process"].get("enable_support"))):
            plates[0]["warning"] = "floating regions, please enable support"
        return plates

    monkeypatch.setattr(slicer, "run", run_)
    monkeypatch.setattr(slicer, "cache_key", lambda job, *a: uuid.uuid4().hex)
    j = run(admin, slug, instances=instances(admin, slug), one_plate=True)
    assert j["status"] == "ready" and [len(p["objects"]) for p in j["plates"]] == [3], j
    assert next(s["value"] for s in j["plates"][0]["settings"] if s["label"] == "Supports") != "off"
    z = zipfile.ZipFile(io.BytesIO(admin.get(f"{base(slug)}/{j['id']}/file").content))
    assert json.loads(z.read("Metadata/project_settings.config"))["enable_support"] == "1"


@pytest.mark.parametrize("printer", [MINI, "Bambu Lab P1S", X1C, "Bambu Lab X2D", "Bambu Lab H2D"])
def test_project_file_purge_tables(admin, printer):
    slug = make_project(admin, (("pin", PIN),))
    materials(admin, slug, pin=PLA)
    job = run(admin, slug, printer=printer)
    assert job["status"] == "ready", job
    r = admin.get(f"{base(slug)}/{job['id']}/file")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        d = json.loads(z.read("Metadata/project_settings.config"))
    nozzles, filaments = len(d["nozzle_diameter"]), len(d["filament_colour"])
    assert nozzles == (2 if printer.endswith(("X2D", "H2D")) else 1) and filaments == 1
    assert len(d["flush_volumes_matrix"]) == nozzles * filaments ** 2
    assert len(d["flush_volumes_vector"]) == 2 * filaments
    assert len(d["flush_multiplier"]) == len(d["flush_multiplier_fast"]) == nozzles
