"""The render window's preview repeats numbers of the server (camera, floor, lights, materials, tone curve) in web/render.js.
This fails when one side changes without the other. No browser."""
import ast
import re
from pathlib import Path

import numpy as np

from server.render import clip, scene, store, tone

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "web" / "render.js").read_text()
TONE = (ROOT / "server" / "render" / "tone.py").read_text()
SCENE = (ROOT / "server" / "render" / "scene.py").read_text()
VIDEO = (ROOT / "web" / "rendervideo.js").read_text()
CLIP = (ROOT / "server" / "render" / "clip.py").read_text()


def js(name, **known):
    """The value of `name = <literal>` in render.js (numbers, strings, arrays, objects, names given in `known`)."""
    m = re.search(rf"(?:const |, ){name} = ", JS)
    assert m, f"render.js has no constant {name}"
    depth, i = 0, m.end()
    while depth or JS[i] not in ",;":
        depth += (JS[i] in "[{(") - (JS[i] in "]})")
        i += 1
    text = re.sub(r"([{,]\s*)([A-Za-z_]\w*)\s*:", r"\1'\2':", JS[m.end():i])          # quote object keys
    node = ast.parse(text.strip(), mode="eval")

    def value(n):
        if isinstance(n, ast.Name):
            return known[n.id]
        if isinstance(n, ast.Dict):
            return {value(k): value(v) for k, v in zip(n.keys, n.values)}
        if isinstance(n, (ast.List, ast.Tuple)):
            return [value(x) for x in n.elts]
        return ast.literal_eval(n)
    return value(node.body)


def plain(v):
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    return v


def test_camera_and_lights():
    assert js("FOV_V") == scene.FOV_V
    assert js("MARGIN") == scene.MARGIN
    assert js("EXPLODE_K") == scene.EXPLODE_K
    assert js("PART_COLOR") == "#" + scene.PART_COLOR
    assert js("LIGHT") == scene.LIGHT
    assert js("SOFTBOXES") == [list(box[1:]) for box in scene.SOFTBOXES]
    assert js("VIEWS") == {k: plain(v) for k, v in store.VIEWS.items()}
    studio = js("STUDIO")
    looks = js("LOOK", STUDIO=studio)
    assert set(looks) == set(scene.LOOK)
    for name, look in scene.LOOK.items():
        assert looks[name] == {**plain(look), "floor": "#" + look["floor"]}, name


def test_floor_sweep():
    s0, bend, far = (float(x) for x in re.search(r"s0, bend, far = ([\d.]+), ([\d.]+), ([\d.]+)", SCENE).groups())
    m = re.search(r"const s0 = ([\d.]+), bend = ([\d.]+), far = ([\d.]+)", JS)
    assert m, "render.js has no floor sweep constants"
    assert [float(x) for x in m.groups()] == [s0, bend, far]


def test_materials():
    surface = js("SURFACE")
    assert set(surface) == set(store.PRESETS)
    for name, (_, metallic, roughness, _) in store.PRESETS.items():
        assert surface[name] == [metallic, roughness], name


def test_limits():
    assert js("MAX_SIDE") == store.MAX_SIDE
    assert js("MIN_SIDE") == store.MIN_SIDE
    assert re.search(r"const MAX_SIDE = .*MAX_PIXELS = 3840 \* 2160", JS) and store.MAX_PIXELS == 3840 * 2160
    slider = re.search(r'id="explode"[^>]*max="(\d+)"', (ROOT / "web" / "render.html").read_text())
    assert int(slider.group(1)) == store.MAX_EXPLODE * 100


def test_tone_curve():
    assert js("POWER") == tone.POWER
    assert js("SATURATION") == tone.SATURATION
    assert np.allclose(np.array(js("AGX_IN")).reshape(3, 3), tone._IN, atol=1e-7)
    # the curve itself: every number of tone.py's log mapping and polynomial, in both the shader and the background colour
    body = TONE[TONE.index("def agx"):TONE.index("c = np.clip(c, 0, 1) ** POWER")]
    body = body[body.index("c = np.clip((np.log2"):]
    numbers = [float(x) for x in re.findall(r"(?<![\w.])(\d*\.\d+)", body)]
    assert len(numbers) >= 9
    for start, end in (("vec3 CustomToneMapping( vec3 color ) {\n", "c = pow(clamp"), ("function agx(rgb)", "** POWER")):
        a = JS.index(start)
        found = [float(x) for x in re.findall(r"(?<![\w.])(\d*\.\d+)", JS[a:JS.index(end, a)])]
        it = iter(found)
        assert all(any(n == f for f in it) for n in numbers), f"tone curve after {start!r}: {numbers} not all in {found}"


def test_clip_motion():
    m = re.search(r"export const HOLD = ([\d.]+), CUT_LEFT = ([\d.]+), CLIP_EXPLODE = ([\d.]+), CLIP_FPS = (\d+), SPIN_SIGN = (-?1)", VIDEO)
    assert m, "rendervideo.js has no clip constants"
    hold, left, explode, fps, sign = (float(x) for x in m.groups())
    assert (hold, left, explode) == (clip.HOLD, clip.CUT_LEFT, store.CLIP_EXPLODE)
    assert fps == store.normalize({"clip": "spin"})["clip"]["fps"]
    easing = "x * x * x * (x * (6 * x - 15) + 10)"
    assert easing in VIDEO and easing in CLIP
    assert "(u - HOLD) / (0.5 - 2 * HOLD)" in VIDEO and "(u - HOLD) / (0.5 - 2 * HOLD)" in CLIP
    assert "CUT_LEFT * (max - min)" in VIDEO and "max + 0.5" in VIDEO and "proj.max()) + 0.5" in CLIP


def test_turntable_direction():
    class Model:
        objects = [{"name": "o0", "matrix": np.eye(4).tolist()}]

        def shapes(self):
            return [np.array([[-1.0, -1, 0], [1, 1, 1]])]
    states, _, _ = clip._spin(Model(), {}, 4)
    quarter = np.array(states[1]["set"]["o0"]["matrix"])
    sign = int(re.search(r"SPIN_SIGN = (-?1)", VIDEO).group(1))
    assert np.allclose(quarter[:3, :3] @ (1, 0, 0), (0, sign, 0), atol=1e-9)          # both turn the same way
    assert "[cos, -sin, 0, c[0] - cos * c[0] + sin * c[1], sin, cos, 0," in VIDEO


def test_clip_sizes():
    assert js("CLIP_MAX") == list(store.CLIP_MAX_SIDE)
    assert js("GIF_WIDTH") == store.GIF_WIDTH
    assert all(w <= store.GIF_WIDTH for w, _ in js("GIF_SIZES").values())
