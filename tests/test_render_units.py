"""Contract 21, pure functions: framing, views, request validation, tone curve, material order, normals."""
import json
import math
import sqlite3

import numpy as np
import pytest

from server.render import agent, estimate, scene, store, tone
from server.render.store import RenderError

CUBE = np.array([[x, y, z] for x in (-10, 10) for y in (-10, 10) for z in (0, 20)], dtype=float)


def projected(points, cam, width, height):
    """Image coordinates in -1..1 (x right, y up) as LuxCore sees them: `fov` spans the longer side."""
    orig, target, up = (np.array(cam[k]) for k in ("orig", "target", "up"))
    d = scene.unit(orig - target)
    x, y = scene.basis(d, up)
    q = points - orig
    depth = -(q @ d)
    long = math.tan(math.radians(cam["fov"]) / 2)
    th, tv = (long, long * height / width) if width >= height else (long * width / height, long)
    return (q @ x) / depth / th, (q @ y) / depth / tv


@pytest.mark.parametrize("view", ["iso", "front", "back", "left", "right", "top", "bottom", "30,-20"])
@pytest.mark.parametrize("size", [(1600, 1000), (600, 960)])
def test_framing_fills_and_centres(view, size):
    cam = scene.camera(store.parse_view(view), CUBE, *size)
    X, Y = projected(CUBE, cam, *size)
    assert max(np.abs(X).max(), np.abs(Y).max()) == pytest.approx(scene.MARGIN, abs=0.005)
    assert X.max() + X.min() == pytest.approx(0, abs=0.02)
    assert Y.max() + Y.min() == pytest.approx(0, abs=0.02)


def test_viewer_camera_is_kept():
    view = store.parse_view({"camera": {"position": [0, -100, 10], "target": [0, 0, 10], "fov": 35}})
    cam = scene.camera(view, CUBE, 1600, 1000)
    assert cam["orig"] == [0, -100, 10] and cam["target"] == [0, 0, 10]
    # three.js gives the vertical angle; LuxCore wants the one over the longer side
    assert math.tan(math.radians(cam["fov"]) / 2) == pytest.approx(math.tan(math.radians(35) / 2) * 1.6)
    tall = scene.camera(view, CUBE, 1000, 1600)
    assert tall["fov"] == pytest.approx(35)


def test_request_validation():
    cfg = store.normalize({})
    assert (cfg["target"], cfg["look"], cfg["width"], cfg["height"], cfg["view"]) == ("assembly", "light", 1600, 1000, {"name": "iso"})
    assert store.normalize({"size": "4k"})["width"] == 3840
    assert store.normalize({"width": 800, "height": 600})["height"] == 600
    assert store.normalize({"view": "-30,20"})["view"] == {"az": -30.0, "el": 20.0}
    for bad in ({"size": "4000x4000"}, {"size": "3840x2161"}, {"size": "10x10"}, {"size": "big"}, {"look": "pink"},
                {"view": "sideways"}, {"view": "0,95"}, {"explode": -1}, {"explode": float("nan")}, {"samples": 0},
                {"part": "a", "explode": 0.5}, {"cut": "x=wide"},
                {"view": {"camera": {"position": [0, 0, 1], "target": [0, 0, 1]}}},
                {"view": {"camera": {"position": [0, 0, 9], "target": [0, 0, 0], "up": [0, 0, 1]}}}):
        with pytest.raises(RenderError):
            store.normalize(bad)


def test_tone_curve():
    ramp = np.repeat(np.linspace(0, 20, 400, dtype=np.float32)[:, None], 3, axis=1)[None]
    out = tone.agx(ramp)[0]
    assert out.min() >= 0 and out.max() <= 1
    assert np.all(np.diff(out[:, 1]) >= -1e-4) and out[0, 1] < 0.01 and out[-1, 1] > 0.9
    assert np.ptp(out, axis=1).max() < 0.02                      # grey stays grey
    assert np.isfinite(tone.agx(np.array([[np.nan, np.inf, -1]]))).all()


def test_tone_transparent_and_shadow():
    frame = np.zeros((4, 6, 4), np.float32)
    frame[1, 1] = (.2, .2, .2, 1)          # opaque
    frame[1, 2] = (.1, .1, .1, .5)         # half covered edge: same colour, half the alpha
    shadow = np.ones((4, 6), np.float32)
    shadow[3, :] = 0.2
    img = tone.to_image(frame, shadow)
    assert img[1, 1, 3] == 255 and img[1, 2, 3] == 128
    assert abs(int(img[1, 1, 0]) - int(img[1, 2, 0])) <= 1
    assert img[0, 0].tolist() == [0, 0, 0, 0]
    assert img[3, 0, 3] > 100 and img[3, 0, :3].tolist() == [0, 0, 0]
    assert tone.to_image(np.full((70, 3, 3), .2, np.float32)).shape == (70, 3, 3)


def test_guess_from_names():
    assert scene.guess("rubber-foot") == "rubber"
    assert scene.guess("MGN12 rail") == "steel"
    assert scene.guess("m3-nut") == "brass"
    assert scene.guess("glass-window") == "glass"
    assert scene.guess("spoilboard") == "wood"
    assert scene.guess("nema17") == "black_plastic"
    assert scene.guess("rail-bracket") is None and scene.guess("motor-mount") is None      # printed parts
    assert scene.guess("lid") is None and scene.guess("x-carriage") is None
    assert scene.guess("Motors / NEMA") == "black_plastic"                                # a library folder
    for metal in ("ref-block", "MGN12H linear carriage", "mgn12h-carriage", "linear-block", "hgh15ca-block"):
        assert scene.guess(metal) == "steel", metal
    for printed in ("end-block", "stopper-block", "block", "x-carriage-mgn12h", "toolrack-block", "ref-block-mount"):
        assert scene.guess(printed) != "steel", printed


def test_normals_keep_faces_apart():
    # two faces meeting at 90 degrees without shared vertices: each keeps its own normal
    p = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    n = scene.normals(p, np.array([[0, 1, 2], [3, 4, 5]]))
    assert np.allclose(n[:3], [0, 0, 1]) and np.allclose(n[3:], [1, 0, 0])


def test_brief():
    r = {"id": 3, "status": "done", "config": store.normalize({"explode": 0.5}), "stats": {"seconds": 7.5}, "error": None}
    assert agent.brief(r) == "render 3: done assembly 1600x1000 light iso explode 0.5, 7.5 s"


def test_low_views_get_a_backdrop():
    center, radius = np.array([0.0, 0.0, 10.0]), 17.0
    def floor(view, sweep=True):
        cam = scene.camera(store.parse_view(view), CUBE, 1600, 1000)
        return np.array(scene.floor_mesh(cam, center, radius, 0.0, 1600, 1000, sweep)["points"])
    assert floor("front")[:, 2].max() > 10 * radius and floor("front")[:, 1].max() > 10 * radius   # behind = +y
    assert floor("iso")[:, 2].max() == 0 and floor("top")[:, 2].max() == 0                          # stays flat
    assert floor("front", sweep=False)[:, 2].max() == 0


def test_spoilboard_is_wood():
    assert scene.guess("ref-spoilboard") == "wood" and scene.guess("ref-spoilboard", "Reference") == "wood"


def test_every_instance_reaches_the_engine_with_its_material(tmp_path):
    """What scene.py resolved is what the worker hands to LuxCore, object by object (LuxCore replaced by a recorder)."""
    from types import SimpleNamespace

    from server.render import worker
    infos = [{"preset": p, "color": "#e8895a" if p == "print" else "#" + store.PRESETS[p][0]} for p in store.PRESETS]
    materials = {f"p{k}": scene.material_of(i) for k, i in enumerate(infos)}
    np.savez(tmp_path / "mesh_0.npz", p=np.eye(3, dtype=np.float32), i=np.array([[0, 1, 2]]), n=np.eye(3, dtype=np.float32))
    cam = scene.camera(store.parse_view("iso"), CUBE, 320, 200)
    job = {"look": "light", "meshes": ["mesh_0.npz"], "materials": materials, "lights": [], "floor": None,
           "objects": [{"name": f"o{k}", "mesh": 0, "material": f"p{k}", "matrix": np.eye(4).tolist()} for k in range(len(infos))],
           "sky": scene.STUDIO | {"color": scene.STUDIO["sky"]}, "frames": [{"camera": cam}]}
    props = {}

    class Properties:
        def SetFromString(self, text):
            props.update(line.split(" = ", 1) for line in text.splitlines() if line)

    fake = SimpleNamespace(Properties=Properties,
                           Scene=lambda: SimpleNamespace(DefineMesh=lambda *a: None, Parse=lambda P: None))
    worker.build_scene(fake, job, tmp_path)
    for k, info in enumerate(infos):
        key = props[f"scene.objects.o{k}.material"]
        _, metallic, rough, _ = store.PRESETS[info["preset"]]
        if info["preset"] == "glass":
            assert props[f"scene.materials.{key}.type"] == "archglass"
            continue
        assert props[f"scene.materials.{key}.basecolor"] == worker.lin(info["color"].lstrip("#"))
        assert float(props[f"scene.materials.{key}.metallic"]) == metallic
        assert float(props[f"scene.materials.{key}.roughness"]) == rough


def history_of(*rows):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE renders(status TEXT, config TEXT, stats TEXT, finished REAL)")
    for n, (cfg, stats) in enumerate(rows):
        con.execute("INSERT INTO renders VALUES('done', ?, ?, ?)", (cfg, stats, n))
    return con


CFG = store.normalize({"size": "1600x1000", "quality": "high"})


def test_estimate_first_value():
    secs, n = estimate.seconds(history_of(), CFG, 2_500_000, False)
    assert n == 0 and 60 < secs < 120                                     # measured here: 89 s
    draft = estimate.seconds(history_of(), store.normalize({"quality": "draft"}), 2_500_000, False)[0]
    assert draft < secs / 4
    clear = store.normalize({"quality": "high", "look": "transparent"})
    assert estimate.passes(clear, True)[0] > estimate.passes(clear, False)[0] > estimate.passes(CFG, False)[0]


def test_estimate_learns_from_history():
    work, px = estimate.passes(CFG, False)
    first = estimate.seconds(history_of(), CFG, 2_500_000, False)[0]
    rest = estimate.overhead(2_500_000, px)

    def measured(rate, per_px, slow):
        st = {"sample_s": work / rate, "work": work, "denoise_s": px * per_px, "denoise_px": px, "triangles": 2_500_000,
              "seconds": work / rate + px * per_px + slow * rest}
        return json.dumps(CFG), json.dumps(st)

    secs, n = estimate.seconds(history_of(*[measured(1e6, 1e-6, 2)] * 3), CFG, 2_500_000, False)
    assert n == 3 and secs == pytest.approx(work / 1e6 + px * 1e-6 + 2 * rest, abs=0.2) and secs > 1.5 * first
    # only the newest rows count, and one odd render does not decide
    rows = [measured(9e5, 1e-6, 1)] * 20 + [measured(4e6, 1e-6, 1)] * estimate.HISTORY + [measured(1e5, 1e-6, 1)]
    assert estimate.seconds(history_of(*rows), CFG, 2_500_000, False)[0] == pytest.approx(
        work / 4e6 + px * 1e-6 + rest, abs=0.2)


def test_estimate_ignores_bad_history():
    good = {"sample_s": 1, "work": 1e7, "denoise_s": 1, "denoise_px": 0, "seconds": 5, "triangles": 10}
    cfg = json.dumps(CFG)
    bad = [(cfg, "not json"), (cfg, "[]"), (cfg, "{}"), (cfg, "null"), ("{}", json.dumps(good)), ("x", json.dumps(good))]
    bad += [(cfg, json.dumps({**good, **d})) for d in ({"sample_s": 0}, {"work": "many"}, {"seconds": None},
                                                       {"triangles": -1}, {"sample_s": float("nan")})]
    bad.append((cfg, json.dumps({k: v for k, v in good.items() if k != "seconds"})))
    first = estimate.seconds(history_of(), CFG, 1000, False)
    assert estimate.seconds(history_of(*bad), CFG, 1000, False) == first
    secs, n = estimate.seconds(history_of(*bad[-5:], (cfg, json.dumps(good))), CFG, 1000, False)     # no denoise figure
    assert n == 1 and secs > 0


def test_lift_moves_everything_alike():
    from server.render import worker
    M = [[1.0, 0, 0, 5], [0, 1.0, 0, 6], [0, 0, 1.0, 7], [0, 0, 0, 1.0]]
    cam = {"orig": [0, -30.0, 40.0], "target": [0, 0, -10.0], "up": [0, 0, 1], "fov": 38}
    job = {"frames": [{"camera": cam}, {"camera": cam, "set": {"o0": {"matrix": M}, "o1": {"mesh": 1}}}],
           "objects": [{"name": "o0", "matrix": M}], "lights": [{"quad": [[1, 2, 3.0]] * 1}],
           "floor": {"points": [[0, 0, -20.0]]}}
    worker.lift(job)
    dz = 2 * (30 ** 2 + 50 ** 2) ** .5 + 10
    near = pytest.approx
    assert job["floor"]["points"][0] == near([0, 0, dz - 20]) and dz - 20 > 0
    assert job["lights"][0]["quad"][0] == near([1, 2, dz + 3])
    assert job["objects"][0]["matrix"][2][3] == near(dz + 7) and job["objects"][0]["matrix"][0][3] == 5
    for f in job["frames"]:
        assert f["camera"]["orig"] == near([0, -30, dz + 40]) and f["camera"]["target"] == near([0, 0, dz - 10])
    assert job["frames"][1]["set"]["o0"]["matrix"][2][3] == near(dz + 7) and job["frames"][1]["set"]["o1"] == {"mesh": 1}
    job["floor"] = None
    worker.lift(job)                                      # a view from below has no floor


def test_small_clips_do_not_distort_the_estimate_of_large_ones():
    """Measured on a 4 core VM: seconds per frame of a small, a normal and a full HD clip."""
    import json
    from server.render import estimate
    seen = [(320, 200, 21672, 0.66), (960, 600, 2530210, 5.08), (1920, 1080, 2530210, 16.2)]

    class Con:
        def __init__(self, rows): self.rows = rows
        def execute(self, *a): return self.rows
    rows = [{"config": json.dumps({"width": w, "height": h, "samples": 16}),
             "stats": json.dumps({"frame_s": s, "triangles": t})} for w, h, t, s in seen]
    cfg = {"width": 960, "height": 600, "samples": 16, "clip": {"type": "spin", "frames": 64}}
    for history in ([], rows[:1] * 12, rows[1:2] * 12, rows[2:] * 12, rows):
        t, n, _ = estimate.clip_seconds(Con(history), cfg, 2530210, 64)
        assert n == len(history) and t == pytest.approx(340, rel=0.25)          # what it really took


@pytest.mark.parametrize("words, view, cut", [
    (["--cut", "-x"], None, "-x"), (["--cut", "-x=20"], None, "-x=20"), (["--cut", "x=-5"], None, "x=-5"),
    (["--view", "-30,20"], "-30,20", None), (["--view", "-30,-20", "--cut", "-z"], "-30,-20", "-z")])
def test_cli_values_that_start_with_a_minus(monkeypatch, words, view, cut):
    import importlib.machinery
    import importlib.util
    import sys
    from pathlib import Path
    loader = importlib.machinery.SourceFileLoader("clad_cli", str(Path(__file__).resolve().parent.parent / "bin/clad"))
    cli = importlib.util.module_from_spec(importlib.util.spec_from_loader("clad_cli", loader))
    loader.exec_module(cli)
    seen = []
    monkeypatch.setattr(cli, "cmd_render", seen.append)
    monkeypatch.setattr(cli, "heartbeat", lambda *a: None)
    monkeypatch.setattr(sys, "argv", ["clad", "render", "p", *words])
    cli.main()
    assert (seen[0].view, seen[0].cut, seen[0].args) == (view, cut, ["p"])
