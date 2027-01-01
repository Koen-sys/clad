"""Browser checks for the hover tip in the assembly (contract 16 follow-up). Needs Playwright and a test server holding the
"Hover demo" project: part "Housing" (40x30x20 cup, 2.4 mm walls, open top) placed as instance "left cup" at x = -35, and part
"Cover plate" (50x40x4) placed as instance "top lid" at x = 25. The part names differ from the instance names on purpose.

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_hover_name.py http://127.0.0.1:8851
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8851"
OUT = str(Path(__file__).resolve().parents[1] / ".shots")
SLUG = "hover-demo"
results, errors, unauthorized = [], [], set()


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path):
    with urllib.request.urlopen(BASE + path) as f:
        return json.loads(f.read())


with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_context(viewport={"width": 1500, "height": 850}).new_page()
    pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
    pg.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 and r.status != 401 else unauthorized.add(r.url) if r.status == 401 else None)
    ev = pg.evaluate
    wait = lambda s=0.4: time.sleep(s)

    def open_(hash_):
        pg.goto(BASE + "/" + hash_)
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        ev("localStorage.setItem('clad.nav','sw'); CLAD.nav.mode='sw'")
        wait(0.6)

    def view(name):
        ev(f"CLAD.nav.setView('{name}', {{animate:false}})")
        wait(0.3)

    def screen(pt):
        return ev("p => CLAD.toScreen(...p)", pt)

    def mode(m):
        pg.click(f"#modes [data-mode={m}]")
        pg.mouse.move(5, 5)

    def measure(on):
        if bool(ev("CLAD.S.measure")) != on:
            pg.click("#measbtn")
        pg.mouse.move(5, 5)
        wait(0.2)

    def section(origin, normal=(0, 0, 1)):
        if not ev("CLAD.S.section.on"):
            pg.click("#secbtn")
        ev("a => CLAD.section.setFromSel({origin:a[0], normal:a[1]})", [list(origin), list(normal)])
        wait(0.6)

    def section_off():
        if ev("CLAD.S.section.on"):
            pg.click("#secbtn")
        wait(0.3)

    def pick_ok(xy, m):
        return ev("a => !!CLAD.pick({clientX:a[0], clientY:a[1]}, a[2])", [xy[0], xy[1], m])

    def find(m, world_pts):
        """first world point whose screen position the given pick mode hits"""
        for w in world_pts:
            xy = screen(w)
            if pick_ok(xy, m):
                return xy
        return None

    def hover(xy):
        """move over xy and return (tip text or '', hovered instance id)"""
        pg.mouse.move(xy[0] - 3, xy[1] - 3)
        pg.mouse.move(*xy)
        wait(0.4)
        tip = pg.inner_text("#tip") if pg.is_visible("#tip") else ""
        return tip, ev("CLAD.S.hover && CLAD.S.hover.inst")

    asm = api(f"/api/projects/{SLUG}/assembly")["instances"]
    house = next(i for i in asm if i["part_name"] == "Housing")
    lid = next(i for i in asm if i["part_name"] == "Cover plate")

    HOUSE_FACE = [(-35, -15, 10), (-35, 15, 10), (-35, 0, 10)]
    HOUSE_VERTEX = [(-15, -15, 20), (-55, -15, 20), (-15, 15, 20), (-55, 15, 20)]
    HOUSE_EDGE = [(-35, -15, 20), (-35, 15, 20), (-15, 0, 20), (-55, 0, 20)]
    LID_FACE = [(25, 0, 4), (40, 10, 4), (10, -10, 4)]
    LID_VERTEX = [(0, -20, 4), (50, -20, 4), (0, 20, 4), (50, 20, 4)]
    LID_EDGE = [(25, -20, 4), (25, 20, 4), (0, 0, 4), (50, 0, 4)]

    # ------------------------------------------------------------------ Assembly view
    print("== assembly")
    open_(f"#/{SLUG}/assembly")
    view("iso")
    wait()
    for m, hp, lp in [("face", HOUSE_FACE, LID_FACE), ("point", HOUSE_FACE, LID_FACE),
                      ("edge", HOUSE_EDGE, LID_EDGE), ("vertex", HOUSE_VERTEX, LID_VERTEX),
                      ("part", HOUSE_FACE, LID_FACE)]:
        mode(m)
        for label, pts, want in [("housing", hp, ("Housing", house["id"])), ("lid", lp, ("Cover plate", lid["id"]))]:
            xy = find(m, pts) if m != "part" else screen(pts[0])
            if xy is None:
                check(f"{m} mode: {label} reachable", False, "no pick point found")
                continue
            tip, hid = hover(xy)
            check(f"{m} mode, {label}: tip is the part name only", tip == want[0] and hid == want[1], (tip, hid))
    mode("face")

    # with measure on
    measure(True)
    xy = find("vertex", HOUSE_VERTEX) or find("face", HOUSE_FACE)
    tip, _ = hover(xy)
    check("measure on: tip is the part name only", tip == "Housing", tip)
    measure(False)

    # empty space
    tip, _ = hover(screen([0, 120, 0]))
    check("empty space: no tip", tip == "" and not pg.is_visible("#tip"), tip)

    # screenshot with the tip over the housing
    xy = find("face", HOUSE_FACE)
    hover(xy)
    pg.screenshot(path=f"{OUT}/asm-hover-name.png")

    # Section on: over cut material only the wall label
    section([0, 0, 4])
    view("top")
    xy = screen([-35 - 18.8, 3, 4])
    tip, _ = hover(xy)
    check("section cut: wall label only", tip.startswith("wall 2.4 mm") and "·" not in tip and "Housing" not in tip and "left cup" not in tip, tip)
    section_off()

    # ------------------------------------------------------------------ Part view
    print("== part")
    open_(f"#/{SLUG}/part/housing")
    view("iso")
    wait()
    xy = screen([0, -15, 10])
    tip, _ = hover(xy)
    check("part view: detailed face text unchanged", "mm²" in tip and "Housing" not in tip, tip)

    check("no console errors", not errors, errors[:6])
    b.close()

print("401 responses (test client has no login cookie):", sorted(unauthorized))
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
