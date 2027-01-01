"""Measuring two holes shows the centre-to-centre distance, with the end dots on the centres. Runs against a test server.
usage: tests/pw.sh tests/browser_measure_holes.py [shots dir]     env: CLAD_URL (default http://127.0.0.1:8860), CLAD_DATA, CLAD_WORK
Builds its own small project and library component; the project is deleted at the end."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, math, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8860").rstrip("/")
assert not BASE.endswith(":8801"), "never run this against the live app"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots"); OUT.mkdir(parents=True, exist_ok=True)
NAME = f"holes-ui-{int(time.time())}"
ENV = {**os.environ, "CLAD_URL": BASE}
PART = "from build123d import *\npart = Box(80, 40, 10) - Pos(-20, 0, 0) * Cylinder(5, 10) - Pos(20, 0, 0) * Cylinder(5, 10)\n"
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200).stdout


# a screen point where a click picks exactly this entity: tried along the hole's rim (edge) or down its wall (face)
FIND = """([kind, id, inst, cx, cy, zs]) => { const c = CLAD.renderer.domElement;
  for (const z of zs) for (let k = 0; k < 72; k++) { const a = (k + 0.5) / 72 * 2 * Math.PI;
    const [x, y] = CLAD.toScreen(cx + 5 * Math.cos(a), cy + 5 * Math.sin(a), z), e = { clientX: x, clientY: y };
    const p = CLAD.pickMeasure(e);
    if (p && p.kind === kind && p.id === id && (!inst || p.inst === inst) && document.elementFromPoint(x, y) === c) return [x, y]; } }"""
DOTS = """() => { const all = []; (window.__LV || CLAD).scene.traverse(o => { if (o.renderOrder === 11 && o.isPoints) all.push(o.position.toArray()); }); return all; }"""


def near(a, b):
    return all(abs(x - y) < 0.01 for x, y in zip(a, b))


def rows(pg, panel):
    cells = pg.locator(panel + " .kv span").all_inner_texts()
    return list(zip(cells[::2], cells[1::2]))


def settle(pg, panel):
    time.sleep(0.5)
    pg.wait_for_function("s => !document.querySelector(s).textContent.includes('Measuring')", arg=panel, timeout=120000)
    time.sleep(0.7)


def measure(pg, label, picks, want, centres, shot=None):
    """picks: two (kind, id, inst, cx, cy, zs); want: the centre distance; centres: where the end dots must be."""
    for q in picks:
        at = pg.evaluate(FIND, list(q))
        if not at:
            pg.screenshot(path=str(OUT / "holes-debug.png"))
            return check(f"{label}: found a screen point for {q[0]} {q[1]}", False, q)
        pg.mouse.click(*at); settle(pg, "#measpanel")
    pg.mouse.move(5, 845)
    r = rows(pg, "#measpanel")
    keys = [k for k, _ in r]
    check(f"{label}: panel", keys[:5] == ["Center distance", "ΔX", "ΔY", "ΔZ", "Closest distance"] and dict(r)["Center distance"] == f"{want:g} mm", r)
    text = pg.locator("#dims .dl3:not(.faint)").all_inner_texts()
    check(f"{label}: dimension label", text == [f"{want:g} mm"], text)
    dots = pg.evaluate(DOTS)[-2:]
    check(f"{label}: end dots on the centres", all(near(d, c) for d, c in zip(dots, centres)), dots)
    pg.click("#measpanel [data-a=add]")
    msg = pg.input_value("#mtext").splitlines()[-1]
    check(f"{label}: message text", msg.startswith("Center distance ") and f"{want:.2f} mm" in msg, msg)
    pg.fill("#mtext", "")
    if shot:
        pg.screenshot(path=str(OUT / f"holes-{shot}.png"))
    pg.keyboard.press("Escape")


with sync_playwright() as p:
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "plate.py").write_text(PART)
    clad("part", "new", NAME, "plate"); clad("build", NAME, str(tmp / "plate.py"), "--part", "plate", "-m", "test")
    for at, rot in (("0,0,0", "0,0,0"), ("0,100,0", "0,0,90")):
        clad("asm", NAME, "add", "plate", f"--at={at}", f"--rot={rot}")
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_page(viewport={"width": 1500, "height": 850})
    pg.on("pageerror", lambda e: errs.append("pageerror " + str(e.stack or e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)

    def api(path):
        return json.load(urllib.request.urlopen(BASE + path, timeout=60))

    def open_(hash_):
        pg.goto(f"{BASE}/#/{NAME}{hash_}"); pg.reload()
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        time.sleep(1.5)

    try:
        proj = api(f"/api/projects/{NAME}")
        vid = next(x for x in proj["parts"] if x["slug"] == "plate")["latest"]["id"]
        mesh = api(f"/api/versions/{vid}/mesh")
        # hole at x = -20 / 20: its wall face and its top rim
        wall = {x: next(f["id"] for f in mesh["faces"] if f["type"] == "CYLINDER" and abs(f["axis"]["origin"][0] - x) < 0.1) for x in (-20, 20)}
        rim = {x: next(e["id"] for e in mesh["edges"] if e["type"] == "CIRCLE" and abs(e["center"][0] - x) < 0.1 and e["center"][2] > 0) for x in (-20, 20)}

        def face(x, inst=None, cx=None, cy=0):
            return ("face", wall[x], inst, x if cx is None else cx, cy, [3, 2, 1, 0, -1, -2, -3, -4])

        def edge(x, inst=None, cx=None, cy=0):
            return ("edge", rim[x], inst, x if cx is None else cx, cy, [5])

        open_("/part/plate")
        pg.click("#measbtn")
        measure(pg, "part walls", [face(-20), face(20)], 40, [(-20, 0, 0), (20, 0, 0)], "part-faces")
        if not pg.evaluate("CLAD.S.measure"):
            pg.click("#measbtn")
        measure(pg, "part rims", [edge(-20), edge(20)], 40, [(-20, 0, 5), (20, 0, 5)], "part-rims")

        open_("/assembly")
        ids = [i["id"] for i in api(f"/api/projects/{NAME}/assembly")["instances"]]
        pg.click("#measbtn")
        # instance 2 is turned 90 degrees and moved to y = 100, so its hole x = -20 sits at (0, 80)
        measure(pg, "assembly", [edge(20, ids[0]), edge(-20, ids[1], 0, 80)], round(math.hypot(20, 80), 2), [(20, 0, 5), (0, 80, 5)], "assembly")

        # library component from the same part, seen through the library viewer
        step = urllib.request.urlopen(f"{BASE}/api/versions/{vid}/files/part.step", timeout=60).read()
        user = b.new_context()          # library uploads need a signed-in user, not the loopback service
        cred = {"name": "Holes", "password": "correct horse battery"}
        if not user.request.post(f"{BASE}/api/auth/signup", data=cred).ok:
            assert user.request.post(f"{BASE}/api/auth/login", data=cred).ok
        r = user.request.post(f"{BASE}/api/library", multipart={"name": NAME, "file": {"name": "plate.step", "mimeType": "application/step", "buffer": step}})
        assert r.ok, r.text()
        slug = r.json()["slug"]

        def hook(route):
            r = route.fetch()
            route.fulfill(response=r, body=r.text().replace("viewer = V;", "viewer = V; window.__LV = V;"))
        pg.route("**/library.js*", hook)
        pg.goto(f"{BASE}/#/library/{slug}"); pg.reload()
        pg.wait_for_function("window.__LV && __LV.mesh", timeout=60000)
        time.sleep(1.5)
        pg.click("#lmodes [data-mode=edge]"); pg.click("#lmeas")
        find = """(cx) => { const v = __LV, c = v.renderer.domElement, r = c.getBoundingClientRect();
          for (let k = 0; k < 72; k++) { const a = (k + 0.5) / 72 * 2 * Math.PI;
            const s = new v.camera.position.constructor(cx + 5 * Math.cos(a), 5 * Math.sin(a), 5).project(v.camera);
            const e = { clientX: r.left + (s.x + 1) / 2 * r.width, clientY: r.top + (1 - s.y) / 2 * r.height };
            const h = v.pick(e); if (h && h.kind === 'edge' && v.mesh.edges[h.id].type === 'CIRCLE' && Math.abs(v.mesh.edges[h.id].center[0] - cx) < 0.1 && v.mesh.edges[h.id].center[2] > 0 && document.elementFromPoint(e.clientX, e.clientY) === c) return [e.clientX, e.clientY]; } }"""
        for x in (-20, 20):
            pg.mouse.click(*pg.evaluate(find, x)); settle(pg, "#libmeas")
        pg.mouse.move(5, 845)
        r = dict(rows(pg, "#libmeas"))
        check("library: panel", r.get("Center distance") == "40 mm" and r.get("Closest distance") == "30 mm", r)
        check("library: dimension label", pg.locator("#libvp .dl3").all_inner_texts() == ["40 mm"])
        dots = pg.evaluate(DOTS)
        check("library: end dots on the centres", len(dots) == 2 and near(dots[0], (-20, 0, 5)) and near(dots[1], (20, 0, 5)), dots)
        pg.screenshot(path=str(OUT / "holes-library.png"))
        pg.keyboard.press("Escape")
        check("library: Esc removes the label", pg.locator("#libvp .dl3").count() == 0)
        check("no console errors", not errs, errs[:6])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
