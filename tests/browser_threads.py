"""Browser checks for contract 22 (cosmetic threads). Needs Playwright and a test server without login (loopback); it
creates its own project "Threads browser" there. Screenshots go to CLAD_SHOTS (default .shots/).

    python tests/browser_threads.py http://127.0.0.1:8850
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8850"
OUT = Path(os.environ.get("CLAD_SHOTS") or Path(__file__).resolve().parents[1] / ".shots")
OUT.mkdir(parents=True, exist_ok=True)
results, errors = [], []
HEAD = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {
    "rod": HEAD + 'part = Cylinder(4, 30, align=MIN)\npart = chamfer(part.edges().group_by(Axis.Z)[-1], 0.8)\ncosmetic_thread("M8")\n',
    "plate": HEAD + 'part = Box(24, 24, 14, align=MIN) - Pos(0, 0, 2) * Cylinder(2.1, 12, align=MIN)\n'
                    'cosmetic_thread("M5", at=(0, 0, 14), dir=(0, 0, -1), length=8)\n',
    "leadscrew": HEAD + 'part = Cylinder(4, 150, align=MIN)\ncosmetic_thread("Tr8x2", starts=4)\n',
    "lefthand": HEAD + 'part = Cylinder(8, 6, align=MIN) + Cylinder(4, 30, align=MIN)\n'
                       'cosmetic_thread("M8", at=(0, 0, 6), length=18, left=True)\n',
    "slotted": HEAD + 'part = Cylinder(8, 24, align=MIN) - Pos(0, 0, 12) * Box(3, 30, 30, align=MIN) - Cylinder(3.4, 40)\n'
                      'cosmetic_thread("M16")\ncosmetic_thread("M8")\n',
    "plain": HEAD + "part = Cylinder(4, 20, align=MIN)\n",
}
PLACE = [("rod", [-30, 0, 0]), ("plate", [0, 0, 0]), ("leadscrew", [35, 20, 0]), ("lefthand", [30, -20, 0]),
         ("slotted", [-30, -30, 0]), ("rod", [-50, 0, 0]), ("plain", [15, 25, 0])]
FRONT, ISO = [0, -1, 0], [1, -1.2, 0.8]
# per shown mesh: thread data present, shader patched, any threaded face in the metadata
STATE = """() => CLAD.shownMeshes().map(t => ({ attr: !!t.geo.attributes.aTP, patched: t.mesh3.material.customProgramCacheKey() === 'clad-thread',
  threaded: t.mesh.faces.some(f => f.thread) }))"""


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None, method=None):
    r = urllib.request.Request(BASE + path, method=method or ("POST" if body is not None else "GET"),
                               data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=200) as f:
        return json.loads(f.read() or "null")


slug = next((p["slug"] for p in api("/api/projects") if p["slug"] == "threads-browser"), None)
if not slug:
    slug = api("/api/projects", {"name": "Threads browser"})["slug"]
    for name, src in PARTS.items():
        api(f"/api/projects/{slug}/parts", {"name": name})
        api(f"/api/projects/{slug}/parts/{name}/versions", {"source": src, "message": "v1"})
    for name, at in PLACE:
        api(f"/api/projects/{slug}/assembly/instances", {"part": name, "at": at})

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_context(viewport={"width": 1300, "height": 850}).new_page()
    pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
    ev = pg.evaluate

    def open_(hash_):
        pg.goto(BASE + "/#" + hash_)
        pg.reload()
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=40000)
        time.sleep(1.0)

    def look(target, direction, dist, name):
        ev("""([t, d, dist]) => { const c = CLAD.camera, n = CLAD.nav; n.anim = null; n.target.set(...t);
          c.position.copy(n.target).addScaledVector(c.position.clone().set(...d).normalize(), dist);
          c.up.set(0, 0, 1); c.lookAt(n.target); c.updateMatrixWorld(); }""", [target, direction, dist])
        time.sleep(0.9)
        pg.locator("#c").screenshot(path=str(OUT / f"{name}.png"))

    def select_thread():
        ev("() => { const f = CLAD.shownMeshes()[0].mesh.faces.find(f => f.thread); CLAD.S.selection = [{kind: 'face', id: f.id}]; CLAD.paint(); }")

    def section(on):
        ev("document.querySelector('#secbtn').click()")
        if on:
            ev("CLAD.section.setFromSel({origin: [0, 0, 0], normal: [0, -1, 0]})")
            time.sleep(0.4)
            ev("CLAD.section.setOn(false)")          # hide the gizmo, keep the cut

    open_(f"{slug}/part/rod")
    st = ev(STATE)[0]
    check("part view: threaded mesh is patched", st["attr"] and st["patched"], st)
    look([0, 0, 15], FRONT, 140, "rod-mid")
    look([0, 0, 26], FRONT, 30, "rod-near")
    look([0, 0, 15], FRONT, 700, "rod-far")
    look([0, 0, 15], ISO, 110, "rod-iso")
    box = pg.locator("#c").bounding_box()
    hit = ev("([x, y]) => CLAD.pick({clientX: x, clientY: y}, 'face')", [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
    face = hit and ev("i => CLAD.S.mesh.faces[i]", hit["id"])
    check("picking gives the plain cylinder face", face and face["type"] == "CYLINDER" and face["thread"]["label"] == "M8x1.25", hit)
    ev("i => { CLAD.S.selection = [{kind: 'face', id: i}]; }", hit["id"])
    canvas_box = pg.locator("#c").bounding_box()
    pg.mouse.click(canvas_box["x"] + canvas_box["width"] / 2, canvas_box["y"] + canvas_box["height"] / 2)
    time.sleep(0.5)
    look([0, 0, 15], ISO, 110, "rod-selected")
    pg.screenshot(path=str(OUT / "rod-selected-ui.png"))
    check("the selection chip names the thread", "external thread M8x1.25" in pg.inner_text("body"))

    # a new version reloads in the open viewer
    ev("CLAD.S.selection = []; CLAD.paint()")
    api(f"/api/projects/{slug}/parts/rod/versions", {"source": PARTS["rod"].replace('"M8"', '"M8", left=True'), "message": "lh"})
    pg.wait_for_function("CLAD.S.mesh && CLAD.S.mesh.faces.some(f => f.thread && f.thread.left)", timeout=30000)
    st = ev(STATE)[0]
    check("version reload keeps the thread look", st["attr"] and st["patched"], st)
    api(f"/api/projects/{slug}/parts/rod/versions", {"source": PARTS["rod"], "message": "rh"})

    open_(f"{slug}/part/plain")
    st = ev(STATE)[0]
    check("unthreaded part: no attributes, stock shader", not st["attr"] and not st["patched"], st)

    open_(f"{slug}/part/plate")
    look([0, 0, 10], [0.3, -0.6, 1], 100, "plate-top")
    section(True)
    look([0, 0, 8], FRONT, 70, "plate-section")
    look([0, 0, 9], [0.35, -1, 0.45], 42, "plate-section-near")
    select_thread()
    look([0, 0, 8], FRONT, 70, "plate-section-selected")

    open_(f"{slug}/part/leadscrew")
    look([0, 0, 75], FRONT, 290, "lead-full")
    look([0, 0, 75], FRONT, 45, "lead-near")
    look([0, 0, 75], FRONT, 900, "lead-far")
    open_(f"{slug}/part/lefthand")
    look([0, 0, 18], FRONT, 100, "left-front")
    open_(f"{slug}/part/slotted")
    look([0, 0, 12], ISO, 90, "slotted-iso")

    open_(slug)
    st = ev(STATE)
    check("assembly: exactly the threaded instances are patched",
          len(st) == len(PLACE) and all(s["attr"] == s["patched"] == s["threaded"] for s in st) and sum(s["patched"] for s in st) == 6, st)
    look([0, -5, 30], ISO, 300, "asm-iso")
    ev("""() => { const r = CLAD.asmRecs.find(r => r.inst.part === 'rod'), f = r.mesh.faces.find(f => f.thread);
      CLAD.S.selection = [{kind: 'face', id: f.id, inst: r.inst.id}]; CLAD.S.selInst = r.inst.id; CLAD.paint(); }""")
    look([-30, 0, 15], ISO, 120, "asm-selected")
    ev("CLAD.S.selection = []; CLAD.S.selInst = null; CLAD.paint()")
    section(True)
    look([0, 0, 20], [0.15, -1, 0.3], 180, "asm-section")
    section(False)
    b.close()

check("no console errors", not errors, errors)
print(f"{sum(results)}/{len(results)} checks passed; screenshots in {OUT}")
sys.exit(0 if all(results) else 1)
