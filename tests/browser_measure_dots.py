"""Measure / Dimensions end points are dots of a constant size on screen. Runs against a test server (never the live one).
usage: tests/pw.sh tests/browser_measure_dots.py [shots dir]     env: CLAD_URL (default http://127.0.0.1:8860), CLAD_DATA, CLAD_WORK
The server's library needs "nema-17" (seeded unless CLAD_LIBRARY_SEED=0). Builds its own small project and deletes it at the end.
A dot is measured from two screenshots, with and without it (the rest of the scene hidden): width/height of the changed pixels."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, os, subprocess, sys, tempfile, time
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8860").rstrip("/")
assert not BASE.endswith(":8801"), "never run this against the live app"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots"); OUT.mkdir(parents=True, exist_ok=True)
NAME = f"dots-ui-{int(time.time())}"
ENV = {**os.environ, "CLAD_URL": BASE}
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


def clad(*args):
    subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200)


# dots = the Points drawn at renderOrder 11; `v` is window.CLAD or the library viewer
DOTS = "const v = window.__LV || CLAD, all = []; v.scene.traverse(o => { if (o.renderOrder === 11 && o.isPoints) all.push(o); });"
SCREEN = """(i) => { %s const o = all[i], c = v.renderer.domElement.getBoundingClientRect(), p = o.position.clone().project(v.camera);
  return { x: c.left + (p.x + 1) / 2 * c.width, y: c.top + (1 - p.y) / 2 * c.height, op: o.material.opacity, color: o.material.color.getHexString() }; }""" % DOTS
ONLY = """([i, on]) => { %s const keep = new Set(); for (let o = all[i]; o; o = o.parent) keep.add(o);
  window.__vis ??= []; v.scene.traverse(o => { if (o === v.scene) return; __vis.push([o, o.visible]); o.visible = keep.has(o) && (o !== all[i] || on); });
  document.querySelectorAll('#dims').forEach(e => e.style.visibility = 'hidden'); }""" % DOTS
RESTORE = "() => { for (const [o, vis] of (window.__vis || []).reverse()) o.visible = vis; window.__vis = []; document.querySelectorAll('#dims').forEach(e => e.style.visibility = ''); }"
DIFF = """async ([a, b]) => { const load = async s => { const i = new Image(); i.src = 'data:image/png;base64,' + s; await i.decode();
    const c = new OffscreenCanvas(i.width, i.height).getContext('2d'); c.drawImage(i, 0, 0); return c.getImageData(0, 0, i.width, i.height); };
  const A = await load(a), B = await load(b), d = []; let max = 0;
  for (let k = 0; k < A.data.length; k += 4) { const x = Math.max(...[0, 1, 2].map(j => Math.abs(A.data[k + j] - B.data[k + j]))); d.push(x); max = Math.max(max, x); }
  let x0 = 1e9, y0 = 1e9, x1 = -1, y1 = -1;
  d.forEach((x, n) => { if (x > max / 2) { const X = n % A.width, Y = n / A.width | 0; x0 = Math.min(x0, X); y0 = Math.min(y0, Y); x1 = Math.max(x1, X); y1 = Math.max(y1, Y); } });
  return { max, w: x1 - x0 + 1, h: y1 - y0 + 1 }; }"""


def count(pg):
    return pg.evaluate("() => { %s return all.length; }" % DOTS)


def size(pg, i):
    s = pg.evaluate(SCREEN, i)
    clip = {"x": round(s["x"]) - 40, "y": round(s["y"]) - 40, "width": 80, "height": 80}
    shots = []
    for on in (True, False):
        pg.evaluate(ONLY, [i, on]); time.sleep(0.4)
        shots.append(base64.b64encode(pg.screenshot(clip=clip)).decode())
        pg.evaluate(RESTORE)
    return {**s, **pg.evaluate(DIFF, shots)}


def zoom(pg, i, k):
    """Bring dot i to the middle of the view and move the camera to k times its distance (k < 1: zoom in)."""
    pg.evaluate("""([i, k]) => { %s const t = (v.nav || v.controls).target, off = v.camera.position.clone().sub(t).multiplyScalar(k);
      t.copy(all[i].position); v.camera.position.copy(t).add(off); v.camera.updateMatrixWorld(); }""" % DOTS, [i, k])
    time.sleep(0.6)


def compare(pg, label, indices, shot):
    """Every dot in `indices` has the same ~8 px size before and after a strong zoom in (and zoom out)."""
    home = pg.evaluate("() => { const v = window.__LV || CLAD; return [v.camera.position.toArray(), (v.nav || v.controls).target.toArray()]; }")
    pg.screenshot(path=str(OUT / f"dots-{shot}-default.png"))
    before = {i: size(pg, i) for i in indices}
    for i in indices:
        for name, k in (("in", 0.08), ("out", 2.5)):
            zoom(pg, i, k)
            if i == indices[0] and name == "in":
                pg.screenshot(path=str(OUT / f"dots-{shot}-zoomed.png"))
            a, b = before[i], size(pg, i)
            check(f"{label} dot {i} zoom {name}", all(6 <= d[j] <= 10 for d in (a, b) for j in "wh") and abs(a["w"] - b["w"]) <= 2 and abs(a["h"] - b["h"]) <= 2,
                  f"default {a['w']}x{a['h']}, zoomed {b['w']}x{b['h']}, opacity {b['op']}, #{b['color']}")
            pg.evaluate("([p, t]) => { const v = window.__LV || CLAD; (v.nav || v.controls).target.fromArray(t); v.camera.position.fromArray(p); }", home)
            time.sleep(0.4)


def settle(panel):
    time.sleep(0.5)
    PAGE.wait_for_function("s => !document.querySelector(s).textContent.includes('Measuring')", arg=panel, timeout=120000)
    time.sleep(0.7)


def click_points(pg, pts):
    for p in pts:
        x, y = pg.evaluate("p => CLAD.toScreen(...p)", p)
        pg.mouse.click(x, y); settle("#measpanel")


with sync_playwright() as p:
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    for part, expr in (("base", "Box(60, 40, 10)"), ("post", "Box(10, 10, 40)")):
        (tmp / f"{part}.py").write_text(f"from build123d import *\npart = {expr}\n")
        clad("part", "new", NAME, part); clad("build", NAME, str(tmp / f"{part}.py"), "--part", part, "-m", "test")
    for part, at in (("base", "0,0,0"), ("post", "60,0,15")):
        clad("asm", NAME, "add", part, f"--at={at}")
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_page(viewport={"width": 1500, "height": 850})
    globals()["PAGE"] = pg
    pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)

    def open_(hash_):
        pg.goto(f"{BASE}/#/{NAME}{hash_}"); pg.reload()
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        time.sleep(1.5)

    try:
        open_("/part/base")
        pg.click("#measbtn")
        click_points(pg, [(-30, -20, 5), (30, -20, 5)])
        check("part measurement: two end points and two line ends", count(pg) == 4, count(pg))
        compare(pg, "part", [0, 2], "part")
        click_points(pg, [(-30, 20, 5), (30, 20, 5)])
        faded = [i for i in range(count(pg)) if pg.evaluate(SCREEN, i)["op"] < 0.5]
        check("older measurement is faded", len(faded) == 4, faded)
        compare(pg, "faded", faded[:1], "faded")
        pg.keyboard.press("Escape")
        check("Esc clears the dots", count(pg) == 0, count(pg))

        pg.click("#dimbtn"); time.sleep(0.5)
        cols = [pg.evaluate(SCREEN, i)["color"] for i in range(count(pg))]
        check("dimensions: six dots in the axis colours", cols == ["e11d48"] * 2 + ["16a34a"] * 2 + ["2563eb"] * 2, cols)
        compare(pg, "dimensions", [0, 2, 4], "dims")
        pg.click("#dimbtn")
        check("dimensions off removes them", count(pg) == 0)

        open_("/assembly")
        pg.click("#measbtn")
        click_points(pg, [(-30, -20, 5), (65, -5, 35)])
        check("assembly measurement has its dots", count(pg) == 4, count(pg))
        compare(pg, "assembly", [0, 1], "assembly")

        def hook(route):
            r = route.fetch()
            body = r.text().replace("viewer = V;", "viewer = V; window.__LV = V;")
            route.fulfill(response=r, body=body)
        pg.route("**/library.js*", hook)
        pg.goto(f"{BASE}/#/library/nema-17"); pg.reload()
        pg.wait_for_function("window.__LV && __LV.mesh", timeout=60000)
        time.sleep(1.5)
        pg.click("#lmodes [data-mode=vertex]"); pg.click("#lmeas")          # in this order: any other click turns measure off
        next_vertex = """taken => { const v = __LV, c = v.renderer.domElement, r = c.getBoundingClientRect();
          for (const q of v.mesh.vertices) { const s = new v.camera.position.constructor(...q.pos).project(v.camera);
            const e = { clientX: r.left + (s.x + 1) / 2 * r.width, clientY: r.top + (1 - s.y) / 2 * r.height };
            const h = v.pick(e); if (h && h.id === q.id && document.elementFromPoint(e.clientX, e.clientY) === c && taken.every(o => Math.hypot(o[0] - e.clientX, o[1] - e.clientY) > 90)) return [e.clientX, e.clientY]; } }"""
        pts = []
        for _ in range(2):          # looked up one at a time: the readout panel appears after the first click
            pts.append(pg.evaluate(next_vertex, pts))
            pg.mouse.click(*pts[-1]); settle("#libmeas")
        pg.mouse.move(5, 845)
        check("library measurement has its dots", count(pg) == 2, count(pg))
        compare(pg, "library", [0, 1], "library")
        check("no console errors", not errs, errs[:6])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
