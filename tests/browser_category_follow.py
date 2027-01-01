"""Headless check that the parts panel's categories follow the selection (assembly view).
usage: python tests/browser_category_follow.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8852), CLAD_DATA, CLAD_WORK
Builds its own small project and deletes it at the end."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8852")
OUT = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "docs" / "screens")
ENV = {**os.environ, "CLAD_URL": BASE, "CLAD_DATA": os.environ.get("CLAD_DATA", str(ROOT / "data")), "CLAD_WORK": os.environ.get("CLAD_WORK", str(ROOT / "work"))}
NAME = f"catfollow-ui-{int(time.time())}"
BLOCKS = [f"block{k}" for k in range(1, 8)]
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=120) as f:
        d = f.read()
        return json.loads(d) if d else None


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200).stdout


def make_project():
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    for part in [*BLOCKS, "base", "pin", "spare"]:
        (tmp / f"{part}.py").write_text("from build123d import *\npart = Box(10, 10, 5)\n")
        clad("part", "new", NAME, part); clad("build", NAME, str(tmp / f"{part}.py"), "--part", part, "-m", "test")
    for k, part in enumerate(BLOCKS):
        clad("asm", NAME, "add", part, f"--at={k * 20},0,0")
    clad("asm", NAME, "add", "base", "--at=20,35,0")
    for k in range(3):
        clad("asm", NAME, "add", "pin", f"--at={50 + k * 25},35,0")
    for group, parts in (("Alpha", BLOCKS), ("Frame", ["base"]), ("Pins", ["pin"]), ("Zspare", ["spare"])):
        clad("group", NAME, group, *parts)


with sync_playwright() as p:
    make_project()
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 850})
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
    pg.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))
    ev = pg.evaluate

    def insts():
        return api(f"/api/projects/{NAME}")["assembly"]["instances"]

    def wait(t=0.6):
        time.sleep(t)

    def load():
        pg.goto(f"{BASE}/#/{NAME}/assembly")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        wait(1.5)
        top()

    def top():
        ev("CLAD.setView('top')"); wait(0.8)

    def xy(i):
        c = [(a + b_) / 2 for a, b_ in zip(i["bbox"]["min"], i["bbox"]["max"])]
        return ev("p => CLAD.toScreen(...p)", [c[0], c[1], i["bbox"]["max"][2]])

    def pick(i, shift=False):
        if shift:
            pg.keyboard.down("Shift")
        pg.mouse.click(*xy(i))
        if shift:
            pg.keyboard.up("Shift")
        wait()

    def empty_xy():
        r = pg.locator("#c").bounding_box()
        return r["x"] + 30, r["y"] + r["height"] - 60

    def empty(shift=False):
        if shift:
            pg.keyboard.down("Shift")
        pg.mouse.click(*empty_xy())
        if shift:
            pg.keyboard.up("Shift")
        wait()

    def esc():
        ev("document.activeElement.blur()"); pg.keyboard.press("Escape"); wait(0.3)

    def opened():
        return ev("[...document.querySelectorAll('#partslist .ggroup')].filter(g => g.querySelector('.gbody')).map(g => g.querySelector('.grow').dataset.grp)")

    def sel():
        return ev("CLAD.S.selInst")

    def point():
        return ev("[...document.querySelectorAll('#partslist .point')].map(e => [+e.dataset.id, e.className])")

    def glow():
        return ev("CLAD.asmRecs.filter(r => r.mesh3.material.emissive.getHex()).map(r => r.inst.id)")

    def row(i):
        return pg.locator(f"#partslist [data-id='{i['id']}']")

    def head(g):
        return pg.locator(f"#partslist .grow[data-grp='{g}']")

    def mode(m):
        pg.click(f"#modes button[data-mode={m}]")

    def in_sidebar(i):
        r, s = row(i).bounding_box(), pg.locator("#left").bounding_box()
        return r["y"] >= s["y"] - 1 and r["y"] + r["height"] <= s["y"] + s["height"] + 1

    def page_still():
        return ev("[document.documentElement, document.body, document.querySelector('#proj')].every(e => !e.scrollTop) && scrollY === 0")

    def follows(name, i, group):
        pt = point()
        check(name, sel() == i["id"] and opened() == [group] and len(pt) == 1 and pt[0][0] == i["id"] and "sel" in pt[0][1].split(), (sel(), i["id"], opened(), pt))

    def gone(name):
        check(name, sel() is None and opened() == [] and point() == [] and glow() == [], (sel(), opened(), point(), glow()))

    try:
        load()
        by = {}
        for i in insts():
            by.setdefault(i["part"], []).append(i)
        base, pins, b1, b2, b7 = by["base"][0], by["pin"], by["block1"][0], by["block2"][0], by["block7"][0]

        print("== start")
        check("all categories folded", opened() == [] and pg.locator("#partslist .grow").count() == 4, opened())
        ev(f"localStorage.setItem('clad.groups.{NAME}', JSON.stringify({{Alpha: true, Frame: true}}))")
        pg.reload(); load()
        check("folded after a reload with an old stored state, key removed", opened() == [] and ev(f"localStorage.getItem('clad.groups.{NAME}')") is None, opened())
        check("header title explains it", "selected" in head("Alpha").get_attribute("title"))
        pg.screenshot(path=f"{OUT}/category-none.png")

        print("== picking")
        for m in ("face", "part", "edge"):
            mode(m); empty()
            if m == "edge":      # on the edge of the box
                c = ev("p => CLAD.toScreen(...p)", [base["bbox"]["min"][0], (base["bbox"]["min"][1] + base["bbox"]["max"][1]) / 2, base["bbox"]["max"][2]])
                pg.mouse.click(c[0] + 1, c[1]); wait()
            else:
                pick(base)
            follows(f"{m} mode: 3D pick unfolds only its category and points", base, "Frame")
        pg.mouse.click(*xy(b2)); wait()
        check("edge mode: a click on a body beside its edges is not empty space", sel() == base["id"], sel())
        mode("face")
        pick(b2); follows("the previous category folds", b2, "Alpha")
        check("glow on the picked instance", glow() == [b2["id"]], glow())
        pg.screenshot(path=f"{OUT}/category-selected.png")
        pick(pins[1]); follows("several instances: the instance's own row in the open list", pins[1], "Pins")
        check("it is the .irow", "irow" in point()[0][1])
        check("arrow drawn in the accent colour", ev("(e => { const s = getComputedStyle(e, '::before'); return [s.borderLeftColor, s.borderLeftWidth] })(document.querySelector('#partslist .point'))")[1] == "6px")
        pg.screenshot(path=f"{OUT}/category-multi.png")

        print("== deselect")
        empty(); gone("click on empty space")
        pg.screenshot(path=f"{OUT}/category-deselected.png")
        pick(b1); esc(); gone("Escape")
        pick(b1); pick(b1, shift=True); gone("Shift+click removes the last selection")
        pick(b1); empty(shift=True)
        follows("Shift+click on empty space changes nothing", b1, "Alpha")
        pg.click("#isobtn", trial=True)
        empty()
        pg.click("#isobtn"); wait()
        check("Isolate after deselect has no target", "Select an instance first" in pg.inner_text("#toast") and all(i["visible"] for i in insts()))

        print("== things that keep the selection")
        pick(b2)
        x, y = empty_xy()
        cam = ev("CLAD.camera.position.toArray()")
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + 90, y - 50, steps=6); pg.mouse.up(); wait()
        pg.mouse.move(x, y); pg.mouse.down(button="middle"); pg.mouse.move(x + 90, y - 50, steps=6); pg.mouse.up(button="middle"); wait()
        check("orbit drag", sel() == b2["id"] and ev("CLAD.camera.position.toArray()") != cam, (sel(), cam, ev("CLAD.camera.position.toArray()")))
        top()
        pg.click("#left h3:has-text('Parts')"); pg.click("[data-tab=chat]"); pg.click("#mtext"); pg.click("[data-tab=comments]"); pg.click("#ctext"); wait(0.3)
        pg.keyboard.press("Escape"); wait(0.3)
        follows("clicks in sidebar and chat, Escape in a text box", b2, "Alpha")
        ev("document.activeElement.blur()"); pg.keyboard.press("m"); wait(0.3)
        pg.mouse.click(*xy(b1)); wait()
        check("a measuring click", ev("CLAD.S.measure") and sel() == b2["id"], (ev("CLAD.S.measure"), sel()))
        empty()
        follows("the click on empty space that only ends measuring", b2, "Alpha")
        check("measuring ended", not ev("CLAD.S.measure"))
        pg.keyboard.press("t"); wait()
        check("triad on", ev("CLAD.asmMove.triad"))
        hit = None
        px = ev("CLAD.toScreen(...CLAD.asmMove._proxy.position.toArray())")
        for dx in range(15, 140, 5):
            pg.mouse.move(px[0] + dx, px[1]); wait(0.05)
            if ev("CLAD.asmMove.busy()"):
                hit = px[0] + dx; break
        check("found a triad handle", hit is not None)
        if hit:
            pg.mouse.down(); pg.mouse.up(); wait()
            check("a click on the triad", sel() == b2["id"], sel())
        esc()
        check("Escape closes the triad only", not ev("CLAD.asmMove.triad") and sel() == b2["id"] and opened() == ["Alpha"], (ev("CLAD.asmMove.triad"), sel()))
        pg.mouse.click(*xy(b2), button="right"); wait()
        check("context menu open", pg.is_visible(".ctxmenu"))
        esc()
        check("Escape closes the context menu only", not pg.is_visible(".ctxmenu") and sel() == b2["id"], sel())
        pg.keyboard.press(" "); wait(0.3)
        check("view popup open", pg.is_visible(".viewpop"))
        pg.keyboard.press("Escape"); wait(0.3)
        check("Escape closes the view popup only", not pg.is_visible(".viewpop") and sel() == b2["id"], sel())
        pg.click("#toolsbtn"); pg.keyboard.press("Escape"); wait(0.3)
        check("Escape closes the Tools menu only", sel() == b2["id"], sel())
        pg.click("#snipbtn"); pg.keyboard.press("Escape"); wait(0.3)
        check("Escape closes the snip editor only", pg.locator(".snip-ov").count() == 0 and sel() == b2["id"], sel())
        ev("document.activeElement.blur()"); pg.keyboard.press("l"); wait(0.2)
        armed = ev("CLAD.lasso.armed")
        pg.keyboard.press("Escape"); wait(0.3)
        check("Escape disarms the lasso only", armed and not ev("CLAD.lasso.armed") and sel() == b2["id"], (armed, sel()))
        pg.click("#secbtn"); wait()
        pg.mouse.move(*xy(b2))
        follows("turning the section on", b2, "Alpha")
        pg.click("#secbtn"); wait(0.3)
        pick(b2); pg.click("#selchips .chip b")
        wait(0.3)
        follows("removing the chip in the chat panel", b2, "Alpha")
        a = xy(b1)
        pg.mouse.move(*a); pg.mouse.down(); pg.mouse.move(a[0], a[1] - 40, steps=6); pg.mouse.up(); wait(1.2)
        check("dragging an instance selects it, never deselects", sel() == b1["id"] and opened() == ["Alpha"], sel())
        pg.keyboard.press("Control+z"); wait(1.2)
        check("eye click on the selected row keeps it", (row(b1).locator("[data-eye]").click(), wait(1.0), sel() == b1["id"])[-1])
        row(b1).locator("[data-eye]").click(); wait(1.0)

        print("== several categories")
        empty(); pick(b1); pick(base, shift=True)
        check("Shift+click: every category with a selected component", opened() == ["Alpha", "Frame"] and [x[0] for x in point()] == [base["id"]], (opened(), point()))
        pick(pins[0], shift=True)
        check("three categories", opened() == ["Alpha", "Frame", "Pins"], opened())
        pick(pins[0], shift=True)
        check("removing one component folds its category, the rest stay", opened() == ["Alpha", "Frame"] and sel() in (b1["id"], base["id"]), (opened(), sel()))
        esc(); gone("Escape clears all")
        mode("part")

        def loop(items):
            pts = [xy(i) for i in items]
            x0, x1 = min(q[0] for q in pts) - 45, max(q[0] for q in pts) + 45
            y0, y1 = min(q[1] for q in pts) - 45, max(q[1] for q in pts) + 45
            ev("document.activeElement.blur()"); pg.keyboard.press("l")
            pg.mouse.move(x0, y0); pg.mouse.down()
            for q in ((x1, y0), (x1, y1), (x0, y1), (x0, y0 + 3)):
                pg.mouse.move(*q, steps=4)
            pg.mouse.up(); wait()

        loop([b1, base])
        check("lasso across two categories", opened() == ["Alpha", "Frame"] and sel() is not None, (opened(), sel()))
        x, y = empty_xy()
        ev("document.activeElement.blur()"); pg.keyboard.press("l")
        pg.mouse.move(x, y - 30); pg.mouse.down()
        for q in ((x + 40, y - 30), (x + 40, y + 10), (x, y + 10)):
            pg.mouse.move(*q, steps=3)
        pg.mouse.up(); wait()
        check("an empty lasso is a drag: the component stays selected", sel() is not None and opened() != [], (opened(), sel()))
        esc()
        mode("face")

        print("== headers by hand")
        head("Zspare").click()
        check("a header click looks inside without a selection", opened() == ["Zspare"] and sel() is None, opened())
        head("Zspare").click()
        check("and folds again", opened() == [])
        head("Zspare").click(); head("Frame").click()
        pick(b1)
        follows("hand-opened categories close at the next selection change", b1, "Alpha")
        head("Alpha").click()
        check("the selected category can be folded", opened() == [] and sel() == b1["id"], opened())
        api(f"/api/projects/{NAME}/assembly/instances/{pins[2]['id']}", "PATCH", {"visible": False}); wait(6)
        check("stays folded over a re-render", opened() == [] and not ev("CLAD.asmRecs.find(r => r.inst.id === %d).group.visible" % pins[2]["id"]), opened())
        pick(b2); follows("until the selection changes", b2, "Alpha")
        head("Pins").click(modifiers=["Control"]); wait()
        check("Ctrl+click: all instances selected, category open", opened() == ["Pins"] and sorted(ev("CLAD.S.selection.map(s => s.inst)")) == sorted(x["id"] for x in pins), (opened(), sel()))
        head("Pins").click(); head("Pins").click(modifiers=["Control"]); wait()
        check("Ctrl+click opens a hand-folded one too", opened() == ["Pins"], opened())
        api(f"/api/projects/{NAME}/assembly/instances/{pins[2]['id']}", "PATCH", {"visible": True}); wait(6)

        print("== rows")
        esc(); head("Alpha").click(); row(b1).click(); wait()
        follows("row click in a hand-opened category", b1, "Alpha")
        head("Frame").click()
        row(base).locator("[data-cmt]").click(); wait()
        follows("comment pencil", base, "Frame")
        for hgt, label in ((850, "tall window"), (500, "short window")):
            pg.set_viewport_size({"width": 1500, "height": hgt}); wait()
            esc(); head("Alpha").click(); row(b1).click(); wait()
            head("Pins").click()
            row(pins[0]).scroll_into_view_if_needed()
            before = row(pins[0]).bounding_box()
            pg.mouse.click(before["x"] + before["width"] / 2, before["y"] + before["height"] / 2); wait(0.8)
            after = row(pins[0]).bounding_box()
            follows(f"{label}: row click, the category above folds", pins[0], "Pins")
            check(f"{label}: the row stays under the pointer", abs(after["y"] - before["y"]) <= 1.5, (before["y"], after["y"]))
            pg.mouse.move(*empty_xy()); wait(0.3)
            check(f"{label}: padding gone once the pointer leaves", ev("!parseFloat(document.querySelector('#partslist').style.paddingTop)"))
        esc(); head("Alpha").click(); row(b1).click(); wait(); head("Pins").click()
        row(pins[1]).scroll_into_view_if_needed()
        row(pins[1]).dblclick(); wait(1.5)
        check("double-click on a row opens the part", ev("location.hash").endswith("/part/pin"), ev("location.hash"))
        load()

        print("== pointing and scrolling")
        pg.set_viewport_size({"width": 1500, "height": 500}); wait(); top(); esc()
        ev("document.querySelector('#left').scrollTop = 0")
        pick(b7)
        wait(0.8)
        check("a row off screen is scrolled into view", in_sidebar(b7) and ev("document.querySelector('#left').scrollTop") > 0, row(b7).bounding_box())
        check("the page did not scroll", page_still())
        check("nudge on a new selection", "nudge" in point()[0][1] and ev("getComputedStyle(document.querySelector('#partslist .point'), '::before').animationName") == "rownudge", point())
        pg.screenshot(path=f"{OUT}/category-scrolled.png")
        ev("document.querySelector('#left').scrollTop = 0")
        api(f"/api/projects/{NAME}/assembly/instances/{pins[2]['id']}", "PATCH", {"visible": False}); wait(6)
        check("a re-render neither scrolls nor nudges again", ev("document.querySelector('#left').scrollTop") == 0 and "nudge" not in point()[0][1], (ev("document.querySelector('#left').scrollTop"), point()))
        esc(); pick(b1)
        row(b1).scroll_into_view_if_needed()
        top0 = ev("document.querySelector('#left').scrollTop")
        pick(b2); wait(0.5)
        check("no scroll when already visible", in_sidebar(b2) and ev("document.querySelector('#left').scrollTop") == top0, (top0, ev("document.querySelector('#left').scrollTop")))
        pg.emulate_media(reduced_motion="reduce")
        esc(); ev("document.querySelector('#left').scrollTop = 0")
        pg.mouse.click(*xy(b7))
        check("reduced motion: scrolled at once, no nudge", in_sidebar(b7) and ev("getComputedStyle(document.querySelector('#partslist .point'), '::before').animationName") == "none")
        pg.emulate_media(reduced_motion="no-preference")
        pg.set_viewport_size({"width": 1500, "height": 850}); wait(); top()

        print("== removal")
        esc(); pick(b7)
        api(f"/api/projects/{NAME}/assembly/instances/{b7['id']}", "DELETE"); wait(6)
        gone("selected instance removed elsewhere")
        check("no chip left", pg.locator("#selchips .chip").count() == 0)
        api(f"/api/projects/{NAME}/assembly/instances/{pins[2]['id']}", "PATCH", {"visible": True}); wait(6)
        pick(base)
        pg.mouse.click(*xy(base), button="right"); pg.click(".ctxmenu [data-a=del]"); wait(1.5)
        gone("removed through the context menu")
        check("no chip left after the menu", pg.locator("#selchips .chip").count() == 0)

        check("no console errors", not errs, errs[:6])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
