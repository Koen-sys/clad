"""Contract 23 without a slicer: allowlist, recommendation, orientation, plate packing, the 3mf edits, cascade."""
import json
import zipfile

import numpy as np
import pytest
import trimesh

from server.print import orient, recipe, slicer, store

BED = [180.0, 180.0, 180.0]


def table():
    """A round leg with a wide top: as modelled the top needs support, upside down it does not."""
    return trimesh.creation.revolve([(0, 0), (6, 0), (6, 30), (20, 30), (20, 34), (0, 34)], sections=48)


@pytest.mark.parametrize("key,value", [
    ("post_process", "/bin/sh"), ("machine_start_gcode", "M104 S300"), ("layer_change_gcode", "x"),
    ("filament_start_gcode", "x"), ("printable_height", 900), ("nozzle_temperature", 300), ("../x", 1),
    ("layer_height", 0.3), ("wall_loops", 2.5), ("wall_loops", 99), ("sparse_infill_density", "200%"),
    ("outer_wall_speed", "nan"), ("seam_position", "back; rm"), ("enable_support", "maybe")])
def test_override_rejected(key, value):
    with pytest.raises(recipe.RecipeError):
        recipe.check_override(key, value)


def test_override_accepted():
    got = recipe.check_overrides({"wall_loops": 4, "sparse_infill_density": "30", "enable_support": True,
                                  "outer_wall_speed": 45.5, "seam_position": "back"})
    assert got == {"wall_loops": "4", "sparse_infill_density": "30%", "enable_support": "1",
                   "outer_wall_speed": "45.5", "seam_position": "back"}
    assert not any("gcode" in k or k == "post_process" for k in recipe.ALLOWED)


def test_recommend():
    def o(key, h, t):
        return {"key": key, "layer_height": h, "time_s": t}
    ref = o("standard", 0.2, 100)
    assert recipe.recommend([o("0.08", 0.08, 300), o("0.12", 0.12, 220), o("0.16", 0.16, 150), ref]) == "0.12"
    assert recipe.recommend([o("0.08", 0.08, 210), o("0.12", 0.12, 180), ref]) == "0.08"
    assert recipe.recommend([o("0.12", 0.12, 500), o("0.16", 0.16, 400), ref]) == "standard"


def test_orientation_avoids_supports():
    m = table()
    cands = orient.candidates(m.vertices, m.faces, BED)
    best = cands[0]
    assert not best["needs_support"] and not best["modelled"] and best["fits"]
    assert next(c for c in cands if c["modelled"])["needs_support"]
    moved = trimesh.transform_points(m.vertices, orient.matrix(best, 10, 20))
    assert np.allclose(moved.min(axis=0), (10, 20, 0), atol=1e-6)
    turned = trimesh.transform_points(m.vertices, orient.matrix(best, 10, 20, rot90=True))
    assert np.allclose(turned.min(axis=0), (10, 20, 0), atol=1e-6)
    assert np.allclose(np.ptp(turned, axis=0)[:2], np.ptp(moved, axis=0)[1::-1], atol=1e-6)
    assert "no supports" in orient.reason(best, cands)


def test_too_big_for_bed():
    m = trimesh.creation.box((400, 400, 400))
    assert not any(c["fits"] for c in orient.candidates(m.vertices, m.faces, BED))


def test_pack_spills_without_overlap():
    area = (0.0, 0.0, 256.0, 256.0, [(0.0, 0.0, 18.0, 28.0)])
    items = [(i, 90.0, 60.0, 6.0) for i in range(14)] + [("big", 300.0, 10.0, 6.0)]
    plates, too_big = orient.pack(items, area)
    assert too_big == ["big"] and len(plates) >= 2
    assert sorted(i["key"] for p in plates for i in p) == list(range(14))
    for p in plates:
        boxes = [(i["x"], i["y"], i["x"] + (60 if i["rot90"] else 90), i["y"] + (90 if i["rot90"] else 60)) for i in p]
        for n, a in enumerate(boxes):
            assert a[0] >= 4.99 and a[1] >= 4.99 and a[2] <= 251.01 and a[3] <= 251.01
            assert not (a[0] < 18 and a[1] < 28), "in the excluded corner"
            for b in boxes[n + 1:]:
                assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)


def test_dual_nozzle_area():
    m = {"printable_area": ["0x0", "350x0", "350x320", "0x320"],
         "extruder_printable_area": ["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"]}
    assert orient.usable_area(m)[:4] == (25.0, 0.0, 325.0, 320.0)


def test_finish_3mf(tmp_path):
    src, dst = tmp_path / "a.3mf", tmp_path / "b.3mf"
    xml = '<config><object id="2"><metadata key="name" value="assemble_1"/></object>' \
          '<object id="4"><metadata key="name" value="assemble_2"/></object></config>'
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("Metadata/model_settings.config", xml)
        z.writestr("Metadata/project_settings.config", json.dumps({"a": "b"}))
    slicer.finish_3mf(src, dst, ['A "<b>" & c', "Pin"], ["seam_position", "brim_type"], [None, "tree(auto)"])
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(dst) as z:
        root = ET.fromstring(z.read("Metadata/model_settings.config"))
        assert json.loads(z.read("Metadata/project_settings.config"))["different_settings_to_system"][0] \
            == "seam_position;brim_type"
    meta = [{m.get("key"): m.get("value") for m in o.findall("metadata")} for o in root.findall("object")]
    assert meta == [{"name": 'A "<b>" & c'}, {"name": "Pin", "enable_support": "1", "support_type": "tree(auto)"}]


# headless Studio's own defaults: 4 filaments, one nozzle
FLUSH_DEFAULT = ["0" if i % 5 == 0 else "280" for i in range(16)]


@pytest.mark.parametrize("nozzles,filaments", [(1, 1), (1, 4), (2, 1), (2, 2), (2, 4), (2, 6)])
def test_fix_flush_sizes(nozzles, filaments):
    d = {"nozzle_diameter": ["0.4"] * nozzles, "filament_colour": ["#00AE42"] * filaments,
         "flush_volumes_matrix": list(FLUSH_DEFAULT), "flush_volumes_vector": ["140"] * 8,
         "flush_multiplier": ["1"], "flush_multiplier_fast": ["1.2"]}
    slicer.fix_flush(d)
    block = ["0" if i == j else "280" for i in range(filaments) for j in range(filaments)]
    assert d["flush_volumes_matrix"] == block * nozzles
    assert d["flush_volumes_vector"] == ["140"] * (2 * filaments)
    assert d["flush_multiplier"] == ["1"] * nozzles
    assert d["flush_multiplier_fast"] == ["1.2"] * nozzles
    again = dict(d)
    slicer.fix_flush(d)
    assert d == again


def test_fix_flush_keeps_values():
    d = {"nozzle_diameter": ["0.4", "0.4"], "filament_colour": ["#000000", "#FFFFFF"],
         "flush_volumes_matrix": ["0", "100", "600", "0", "0", "200", "700", "0"],
         "flush_volumes_vector": ["140"] * 4, "flush_multiplier": ["0.5", "2"], "flush_multiplier_fast": ["1.2", "1.2"]}
    want = {k: list(v) for k, v in d.items()}
    slicer.fix_flush(d)
    assert d == want


def test_keep_newest_jobs_and_cascade(appmod, service):
    r = service.post("/api/projects", json={"name": "Prune prints"})
    slug = r.json()["slug"]
    with appmod.db() as con:
        pid = appmod.project_row(con, slug)["id"]
        for i in range(13):
            con.execute("INSERT INTO print_jobs(project_id, status, printer, nozzle, config, result, created) "
                        "VALUES(?,'ready','x','0.4','{}',?,0)", (pid, json.dumps({"cache": [f"h{i}"]})))
    cache = store.prints_dir(appmod, pid) / "cache"
    for i in range(13):
        (cache / f"h{i}").mkdir(parents=True, exist_ok=True)
    store.prune(appmod, pid)
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM print_jobs WHERE project_id=?", (pid,)).fetchone()[0] == 10
    assert sorted(d.name for d in cache.iterdir()) == sorted(f"h{i}" for i in range(3, 13))
    assert service.delete(f"/api/projects/{slug}?confirm={slug}").status_code in (200, 204)
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM print_jobs WHERE project_id=?", (pid,)).fetchone()[0] == 0
    assert not store.prints_dir(appmod, pid).exists()


def test_axis_poses_are_always_candidates():
    cands = orient.candidates(*(lambda m: (m.vertices, m.faces))(trimesh.creation.box((30, 20, 10))), BED)
    downs = [tuple(c["down"]) for c in cands]
    for axis in ((0, 0, -1), (0, 0, 1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)):
        assert axis in downs


def test_support_volume_goes_down_to_the_part_below():
    def slab(z0, z1):
        return trimesh.creation.box((40, 40, z1 - z0)).apply_translation((20, 20, (z0 + z1) / 2))

    def volume(*boxes):
        mesh = trimesh.util.concatenate(boxes)
        v, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
        m = orient.Mesh(v, faces)
        over = (m.normal[:, 2] < -0.7) & (v[faces, 2].max(axis=1) > 0.05)
        return orient.support_estimate(v, faces, over, m.area, m.normal[:, 2], v.max(axis=0))

    alone, on_part = volume(slab(20, 22))
    assert alone == pytest.approx(40 * 40 * 20, rel=0.02) and on_part == 0
    stacked, on_part = volume(slab(0, 2), slab(20, 22))
    assert stacked == pytest.approx(40 * 40 * 18, rel=0.02) and on_part == pytest.approx(1600, rel=0.02)


def _pose(n, stair, contact=1000.0):
    return {"n": n, "modelled": n == 1, "firm": contact >= 200, "down": [0, 0, -1], "terms": {"stair_mm2": stair, "contact_mm2": contact}}


def _got(grams, hours=10.0):
    return {"filament_g": grams, "support_g": 0.0, "time_s": hours * 3600}


def test_the_measured_choice_puts_visible_quality_first():
    tilted, flat, side = _pose(3, 37000, 0.0), _pose(1, 6500), _pose(2, 4500)
    # much cheaper but on an edge: out; the two others differ too little in steps to pay for it
    assert orient.choose([(flat, _got(787)), (side, _got(810)), (tilted, _got(500))]) is flat
    stepped = _pose(4, 30000)
    assert orient.choose([(flat, _got(787)), (stepped, _got(300))]) is flat
    cleaner = _pose(5, 3000)
    assert orient.choose([(flat, _got(787)), (cleaner, _got(820))]) is cleaner
    assert orient.choose([(flat, _got(400)), (cleaner, _got(820))]) is flat
    assert "less filament" in orient.compare(flat, [(flat, _got(400)), (cleaner, _got(820))])


def test_support_share_of_the_gcode(tmp_path):
    path = tmp_path / "a.3mf"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Metadata/plate_1.gcode", "; FEATURE: Outer wall\nG1 X1 Y1 E3\nG1 E-2\nG1 E2\n"
                   "; FEATURE: Support\nG1 X2 E.5 ; go\n; FEATURE: Support interface\nG3 X1 I1 E0.5\n"
                   "; FEATURE: Inner wall\nG1 X3 Y3\n")
    assert slicer.support_share(path) == pytest.approx(0.25)


def test_slicer_memory_stays_within_what_is_free(monkeypatch):
    monkeypatch.setenv("CLAD_SLICE_PARALLEL", "2")
    monkeypatch.setenv("CLAD_SLICE_MEM_RESERVE_MB", "768")
    for free, limit, alone, cap in [(3400, 3072, False, 1316), (3400, 4608, True, 2632), (32000, 3072, False, 3072),
                                    (32000, 4608, True, 4608), (900, 3072, False, 1024), (None, 3072, False, 3072)]:
        monkeypatch.setattr(slicer, "mem_free_mb", lambda free=free: free)
        assert slicer.mem_cap(limit, alone) == cap
    monkeypatch.undo()
    assert slicer.mem_free_mb() > 0


def test_one_plate_change_keeps_one_material():
    from server.print import agent
    class Presets:
        def machines(self):
            return {"P": {"nozzles": {"0.4": "m"}}}

        def filaments(self, name):
            return {"PLA": {}, "PETG": {}}

    cfg = {"printer": "P", "nozzle": "0.4", "one_plate": True,
           "parts": [{"part": "a", "material": "PLA"}, {"part": "b", "material": "PLA"}]}
    with pytest.raises(store.PrintError, match="one material"):
        agent.apply_change(Presets(), cfg, {}, {"part": "a", "material": "PETG"})
    assert {x["material"] for x in agent.apply_change(Presets(), cfg, {}, {"material": "PETG"})["parts"]} == {"PETG"}
