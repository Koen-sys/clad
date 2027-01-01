"""Contract 32 + amendment 1: select components in the assembly, the right-click menu of the 3D view and the parts list, Print on one bed.
usage: python tests/browser_asm_menu.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8871), CLAD_DATA, CLAD_WORK
Needs a test server with a slicer. Builds its own small project and deletes it at the end. Never point it at the live server."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8871").rstrip("/")
assert not BASE.endswith(":8801"), "never run this against the live app"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots")
OUT.mkdir(parents=True, exist_ok=True)
ENV = {**os.environ, "CLAD_URL": BASE, "CLAD_DATA": os.environ.get("CLAD_DATA", str(ROOT / "data")), "CLAD_WORK": os.environ.get("CLAD_WORK", str(ROOT / "work"))}
NAME = f"asmmenu-ui-{int(time.time())}"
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
    for part, size in (("block", "30, 20, 10"), ("pin", "10, 10, 16"), ("slab", "130, 100, 4")):
        (tmp / f"{part}.py").write_text(f"from build123d import *\npart = Box({size}, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
        clad("part", "new", NAME, part); clad("build", NAME, str(tmp / f"{part}.py"), "--part", part, "-m", "test")
    for part, x, y in (("block", 0, 0), ("block", 50, 0), ("block", 100, 0), ("pin", 0, 50), ("pin", 40, 50),
                       ("slab", 0, 180), ("slab", 150, 180), ("slab", 300, 180)):
        clad("asm", NAME, "add", part, f"--at={x},{y},0")


with sync_playwright() as p:
    make_project()
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 850})
    pg = ctx.new_page()

    def watch(page):
        page.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)

    watch(pg)
    ev = pg.evaluate
    menu = pg.locator(".asmmenu")

    def insts():
        return api(f"/api/projects/{NAME}")["assembly"]["instances"]

    def wait(t=0.6):
        time.sleep(t)

    def load():
        pg.goto(f"{BASE}/#/{NAME}/assembly")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        wait(1.5)
        ev("CLAD.setView('top')"); wait(0.8)

    def xy(i):
        c = [(a + b_) / 2 for a, b_ in zip(i["bbox"]["min"], i["bbox"]["max"])]
        return ev("p => CLAD.toScreen(...p)", [c[0], c[1], i["bbox"]["max"][2]])

    def click(i, *mods, button="left"):
        for m in mods:
            pg.keyboard.down(m)
        pg.mouse.click(*xy(i), button=button)
        for m in mods:
            pg.keyboard.up(m)
        wait()

    def empty_xy():
        r = pg.locator("#c").bounding_box()
        return r["x"] + 30, r["y"] + r["height"] - 60

    def esc():
        pg.keyboard.press("Escape"); wait(0.3)

    def clear():
        if menu.is_visible():
            esc()
        ev("document.activeElement.blur()"); pg.keyboard.press("Escape"); wait(0.3)

    def selected():
        return sorted(ev("[...new Set(CLAD.S.selection.map(s => s.inst).filter(Boolean))]"))

    def rows():
        return sorted(ev("[...document.querySelectorAll('#partslist .irow.sel, #partslist .prow.sel[data-id]')].map(e => +e.dataset.id)"))

    def row(i):
        return pg.locator(f"#partslist [data-id='{i['id']}']")

    def unfold():                              # categories fold when nothing in them is selected
        if not pg.locator("#partslist .gbody").count():
            pg.locator("#partslist .grow").first.click(); wait()

    def title():                               # heading of the first group
        return pg.inner_text(".asmmenu .mt >> nth=0")

    def items():                               # items of the first group
        return pg.locator(".asmmenu [role=group] >> nth=0").locator("[role^=menuitem]").all_inner_texts()

    def heads():
        return ev("[...document.querySelectorAll('.asmmenu [role=group]')].map(g => g.getAttribute('aria-label'))")

    def right(at):
        pg.mouse.click(*at, button="right"); wait()

    def pick_item(a, text=None):               # a right-click on empty space, then that item
        right(empty_xy())
        (pg.locator(f".asmmenu [data-a={a}]").filter(has_text=text) if text else pg.locator(f".asmmenu [data-a={a}]")).click(); wait()

    def checked():
        return pg.locator(".asmmenu [aria-checked=true]").all_inner_texts()

    def corner():                              # bottom right of the canvas
        r = pg.locator("#c").bounding_box()
        return r["x"] + r["width"] - 3, r["y"] + r["height"] - 90

    def right_drag(at):
        pg.mouse.move(*at); pg.mouse.down(button="right"); pg.mouse.move(at[0] + 90, at[1] - 40, steps=6); pg.mouse.up(button="right"); wait()

    def inside():
        m, v = menu.bounding_box(), pg.viewport_size
        return m["x"] >= 0 and m["y"] >= 0 and m["x"] + m["width"] <= v["width"] and m["y"] + m["height"] <= v["height"]

    try:
        load()
        by = {}
        for i in insts():
            by.setdefault(i["part"], []).append(i)
        b1, b2, b3 = by["block"]
        p1, p2 = by["pin"]
        ids = lambda *x: sorted(i["id"] for i in x)

        print("== selecting")
        click(b1)
        check("a plain click picks a face", ev("CLAD.S.selection.map(s => s.kind)") == ["face"])
        click(b1, "Control")
        check("Ctrl+click replaces the face by the whole component", ev("CLAD.S.selection.map(s => [s.kind, s.inst])") == [["part", b1["id"]]], ev("CLAD.S.selection"))
        click(b2, "Control")
        check("Ctrl+click adds a component", selected() == ids(b1, b2) and rows() == ids(b1, b2), (selected(), rows()))
        click(b2, "Control")
        check("and takes it out again", selected() == ids(b1) and rows() == ids(b1), (selected(), rows()))
        click(p1, "Meta")
        check("Cmd+click too", selected() == ids(b1, p1), selected())
        clear()
        click(b1, "Shift"); click(b2, "Shift")
        check("Shift+click still adds faces", ev("CLAD.S.selection.map(s => s.kind)") == ["face", "face"], ev("CLAD.S.selection"))
        clear()
        unfold()
        row(b1).click(); wait()
        row(b2).click(modifiers=["Control"]); wait()
        check("list: Ctrl+click adds to a row selected by a plain click", selected() == ids(b1, b2) and rows() == ids(b1, b2), (selected(), rows()))
        row(b3).click(modifiers=["Shift"]); wait()
        check("list: Shift+click adds too", selected() == ids(b1, b2, b3) and rows() == ids(b1, b2, b3), (selected(), rows()))
        check("no text got selected", ev("String(getSelection())") == "", ev("String(getSelection())"))
        row(b3).click(modifiers=["Control"]); wait()
        check("list: Ctrl+click takes out", selected() == ids(b1, b2), selected())
        row(p1).click(); wait()
        check("list: a plain click lets the other components go", selected() == [] and rows() == ids(p1), (selected(), rows()))
        clear()
        head = pg.locator("#partslist .prow.multi[data-slug=block]")
        unfold()
        head.click(modifiers=["Control"]); wait()
        check("list: Ctrl+click on a part toggles all its instances", selected() == ids(b1, b2, b3) and rows() == ids(b1, b2, b3), (selected(), rows()))
        head.click(modifiers=["Shift"]); wait()
        check("and all out again", selected() == [], selected())

        print("== menu on empty space")
        clear()
        right(empty_xy())
        check("opens on empty space, nothing selected", menu.is_visible() and heads() == ["Select", "Tools"], menu.is_visible() and heads())
        check("no component group, no Print", pg.locator(".asmmenu [data-a=print], .asmmenu [data-a=clear]").count() == 0)
        check("select modes and tools", pg.locator(".asmmenu [role^=menuitem]").all_inner_texts() == ["Face", "Edge", "Vertex", "Point", "Part", "Section", "Measure", "Zoom to fit"], pg.locator(".asmmenu [role^=menuitem]").all_inner_texts())
        check("the current mode is marked", checked() == ["Face"], checked())
        focus = "document.activeElement.textContent"
        check("the menu has the focus, no item", ev("document.activeElement.getAttribute('role')") == "menu")
        pg.screenshot(path=str(OUT / "menu-empty.png"))
        pg.keyboard.press("ArrowDown")
        check("arrow down: the first item", ev(focus) == "Face", ev(focus))
        pg.keyboard.press("ArrowRight")
        check("arrow right: the next", ev(focus) == "Edge", ev(focus))
        pg.keyboard.press("Enter"); wait(0.2)
        check("Enter picks it", not menu.is_visible() and ev("CLAD.S.mode") == "edge", ev("CLAD.S.mode"))
        right(empty_xy()); pg.keyboard.press("ArrowUp")
        check("arrow up first: the last item", ev(focus) == "Zoom to fit", ev(focus))
        pg.keyboard.press("m"); wait(0.2)
        check("view shortcuts are off in the menu", not ev("CLAD.S.measure"))
        esc()
        check("Escape closes it", not menu.is_visible())

        print("== select modes and tools")
        for m in ("Vertex", "Point", "Part", "Edge", "Face"):
            pick_item("mode", m)
            check(f"mode {m}", ev("CLAD.S.mode") == m.lower() and pg.inner_text("#modes button.on") == m, ev("CLAD.S.mode"))
        pick_item("measure")
        check("Measure on", ev("CLAD.S.measure"))
        right(empty_xy())
        check("opens while measuring, Measure marked", menu.is_visible() and ev("CLAD.S.measure") and "Measure" in checked(), checked())
        pg.click(".asmmenu [data-a=measure]"); wait()
        check("Measure off", not ev("CLAD.S.measure"))
        pick_item("section")
        check("Section on", ev("CLAD.S.section.on"))
        right(empty_xy())
        check("Section marked", "Section" in checked(), checked())
        pg.click(".asmmenu [data-a=section]"); wait()
        check("Section off", not ev("CLAD.S.section.on"))
        pg.mouse.move(*xy(b1)); pg.mouse.wheel(0, -600); wait(0.8)
        cam = ev("CLAD.camera.position.toArray()")
        pick_item("fit"); wait(0.8)
        check("Zoom to fit", ev("CLAD.camera.position.toArray()") != cam)
        ev("CLAD.setView('top')"); wait(0.8)

        print("== right-click and the selection")
        clear()
        click(p2, button="right")
        check("nothing selected, on a component: it is selected", ev("CLAD.S.selection.map(s => [s.kind, s.inst])") == [["part", p2["id"]]] and title() == p2["name"], ev("CLAD.S.selection"))
        check("its items", items() == ["Print", "Hide", "Show only this", "Move with triad", "Open part", "Remove from assembly"], items())
        check("then the other groups", heads() == [p2["name"], "Select", "Tools"], heads())
        check("no Print together for one", pg.locator(".asmmenu").get_by_text("Print together").count() == 0)
        check("roles", menu.get_attribute("role") == "menu")
        pg.screenshot(path=str(OUT / "menu-one.png"))
        esc()
        check("Escape closes it, the selection stays", not menu.is_visible() and selected() == ids(p2), selected())
        click(b1, button="right")
        check("on an unselected component: the selection stays", selected() == ids(p2) and title() == p2["name"], (title(), selected()))
        esc()
        right(empty_xy())
        check("on empty space with one selected: it stays", selected() == ids(p2) and title() == p2["name"], (title(), selected()))
        esc(); clear()
        click(b1)                                    # a face pick counts as selected
        right(empty_xy())
        check("a picked face counts", title() == b1["name"] and ev("CLAD.S.selection.map(s => s.kind)") == ["face"], (title(), ev("CLAD.S.selection")))
        esc(); clear()
        click(b1, "Control"); click(b2, "Control"); click(p1, "Control")
        before = ev("JSON.stringify(CLAD.S.selection)")
        right(empty_xy())
        check("3 selected, empty space", title() == "3 parts selected" and ev("JSON.stringify(CLAD.S.selection)") == before, (title(), selected()))
        check("Print together, nothing destructive", items() == ["Print together", "Hide", "Show only these"], items())
        check("Clear selection is offered", pg.locator(".asmmenu [data-a=clear]").count() == 1)
        pg.screenshot(path=str(OUT / "menu-empty-3.png"))
        esc()
        click(b3, button="right")
        check("3 selected, on an unselected component", title() == "3 parts selected" and ev("JSON.stringify(CLAD.S.selection)") == before and selected() == ids(b1, b2, p1), (title(), selected()))
        esc()
        click(b2, button="right")
        check("3 selected, on a selected one", title() == "3 parts selected" and ev("JSON.stringify(CLAD.S.selection)") == before, (title(), selected()))
        pg.mouse.click(*empty_xy()); wait()
        check("a click elsewhere closes it", not menu.is_visible())
        clear()
        click(b1, "Control"); click(b2, "Control")
        pick_item("clear")
        check("Clear selection", selected() == [] and rows() == [] and ev("CLAD.S.selInst") is None, (selected(), rows()))

        print("== right-drag")
        click(b1, "Control")
        for label, at in (("on a component", xy(b2)), ("on empty space", empty_xy())):
            cam = ev("CLAD.camera.position.toArray()")
            right_drag(at)
            check(f"right-drag {label} pans, no menu", not menu.is_visible() and ev("CLAD.camera.position.toArray()") != cam and selected() == ids(b1), selected())
        ev("CLAD.setView('top')"); wait(0.8)

        print("== inside the window")
        right(corner())
        check("bottom right of the view", menu.is_visible() and inside(), menu.bounding_box())
        esc()
        ev("document.querySelector('#c').dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: innerWidth - 2, clientY: innerHeight - 2}))")
        wait()
        check("at the corner of the window", menu.is_visible() and inside(), menu.bounding_box())
        esc()
        for w in ctx.pages[1:]:
            w.close()
        pg.set_viewport_size({"width": 1000, "height": 520}); wait(1.0)
        right(corner())
        check("1000x520: the whole menu, inside", menu.is_visible() and inside() and heads()[-2:] == ["Select", "Tools"], menu.bounding_box())
        pg.screenshot(path=str(OUT / "menu-small-window.png"))
        esc()
        pg.set_viewport_size({"width": 1000, "height": 260}); wait(1.0)
        ev("document.querySelector('#c').dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: 600, clientY: 200}))"); wait()
        check("a very low window: it scrolls", inside() and menu.evaluate("m => m.scrollHeight > m.clientHeight"), menu.bounding_box())
        esc()
        pg.set_viewport_size({"width": 1000, "height": 520}); wait(1.0)
        pg.locator("#partslist .grow").first.wait_for()
        ev("document.querySelector('#left').scrollTop = 9999"); wait(0.3)
        clear(); unfold()
        row(p1).scroll_into_view_if_needed()
        box = row(p1).bounding_box()
        pg.mouse.click(box["x"] + box["width"] - 30, box["y"] + box["height"] / 2, button="right"); wait()
        check("menu from a row of a scrolled list, inside the window", menu.is_visible() and title() == p1["name"] and inside(), (menu.is_visible(), menu.bounding_box()))
        esc()
        row(p1).evaluate("e => e.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: innerWidth - 2, clientY: innerHeight - 2}))")
        wait()
        check("kept inside the window near the corner", menu.is_visible() and inside(), menu.bounding_box())
        esc()
        pg.set_viewport_size({"width": 1500, "height": 850}); wait(1.0); load()

        print("== list menu, hide and show")
        unfold()
        row(b1).click(); wait(); row(b2).click(modifiers=["Control"]); wait()
        row(b2).click(button="right"); wait()
        check("list menu for the selection", title() == "2 parts selected" and selected() == ids(b1, b2), (title(), selected()))
        check("the list menu has only the component group", len(heads()) == 1 and items() == ["Print together", "Hide", "Show only these"], (heads(), items()))
        pg.screenshot(path=str(OUT / "menu-list.png"))
        pg.click(".asmmenu [data-a=vis]"); wait(2)
        vis = lambda: sorted(i["id"] for i in insts() if i["visible"])
        all_ids = sorted(i["id"] for i in insts())
        check("Hide", vis() == sorted(set(all_ids) - set(ids(b1, b2))), vis())
        row(b2).click(button="right"); wait()
        check("all hidden: Show", items()[1] == "Show", items())
        pg.click(".asmmenu [data-a=vis]"); wait(2)
        check("Show", vis() == all_ids, vis())
        row(b2).click(button="right"); pg.click(".asmmenu [data-a=only]"); wait(2)
        check("Show only these", vis() == ids(b1, b2), vis())
        pick_item("showAll"); wait(1.5)
        check("Show all parts from the menu", vis() == all_ids, vis())
        right(empty_xy())
        check("and not offered when all are shown", pg.locator(".asmmenu [data-a=showAll]").count() == 0)
        esc()
        unfold(); head.click(button="right"); wait()
        check("right-click on a part with several instances: all of them", title() == "3 parts selected" and selected() == ids(b1, b2, b3), (title(), selected()))
        esc()

        print("== printlist on (contract 33): right-click is its own")
        clear()
        pg.click("#plbtn"); wait()
        check("printlist is on", ev("CladPrintlist.on"))
        click(b1, button="right")
        check("no menu in 3D", not menu.is_visible())
        right(empty_xy())
        check("nor on empty space", not menu.is_visible())
        unfold()
        row(b1).click(button="right"); wait()
        check("no menu in the list", not menu.is_visible())
        row(b1).click(modifiers=["Control"]); wait()
        check("Ctrl+click selects nothing", selected() == [], selected())
        click(b1, button="right")                     # marks the part back
        pg.click("#plbtn"); wait()
        click(b1, button="right")
        check("off again: the menu is back", menu.is_visible() and title() == b1["name"])
        esc()

        print("== print")
        clear()
        click(b1, "Control"); click(b2, "Control"); click(p1, "Control")
        click(p1, button="right")
        with ctx.expect_page() as popup:
            pg.click(".asmmenu [data-a=print]")
        w = popup.value
        watch(w)
        want = [i["id"] for i in insts() if i["id"] in ids(b1, b2, p1)]
        check("the print address", w.url.startswith(f"{BASE}/print.html#/{NAME}/~") and sorted(map(int, w.url.split("~")[1].split(","))) == sorted(want), w.url)
        w.set_viewport_size({"width": 1440, "height": 900})
        expect(w.locator("#crumb")).to_contain_text("3 components")
        qty = lambda: {r: int(w.locator(f'.mrow[data-part="{r}"] input[type=number]').input_value()) for r in w.eval_on_selector_all(".mrow", "els => els.map(e => e.dataset.part)")}
        check("the selected parts and quantities", qty() == {"block": 2, "pin": 1}, qty())
        check("one material, no exceptions", not w.locator("#more").is_visible() and w.locator(".mrow select").count() == 0)
        check("one bed is on", w.locator("#onebed").is_checked())
        w.select_option("#printer", "Bambu Lab A1 mini")
        expect(w.locator("#material")).to_be_enabled()
        w.select_option("#material", "Bambu PLA Basic")
        expect(w.locator("#prepare")).to_be_enabled(); wait(0.5)
        w.screenshot(path=str(OUT / "print-ask.png"))
        w.click("#prepare")
        expect(w.locator("#download")).to_be_visible(timeout=180000)
        w.wait_for_function("+document.querySelector('#bedc').dataset.objects === 3")
        check("one plate with all three", not w.locator("#plates").is_visible() and w.locator(".lies [data-obj]").count() == 2)
        wait(1)
        w.screenshot(path=str(OUT / "print-one-plate.png"))
        saved = {r["part"]: (r["include"], r["qty"]) for r in api(f"/api/projects/{NAME}/prints/setup")["parts"]}
        check("quantities of the assembly untouched", saved["block"] == (True, 3) and saved["pin"] == (True, 2), saved)

        print("== does not fit")
        w.close()
        clear()
        head_s = pg.locator("#partslist .prow.multi[data-slug=slab]")
        unfold(); head_s.click(button="right"); wait()
        with ctx.expect_page() as popup:
            pg.click(".asmmenu [data-a=print]")
        w = popup.value
        watch(w)
        w.set_viewport_size({"width": 1440, "height": 900})
        expect(w.locator("#crumb")).to_contain_text("3 components")
        expect(w.locator("#material")).to_be_enabled()
        w.select_option("#material", "Bambu PLA Basic")
        w.click("#prepare")
        expect(w.locator('[data-act="several"]')).to_be_visible(timeout=120000)
        check("says why", "These 3 pieces do not fit together on one bed of the Bambu Lab A1 mini." in w.inner_text("#rscroll"), w.inner_text("#rscroll"))
        w.screenshot(path=str(OUT / "print-does-not-fit.png"))
        w.reload()
        expect(w.locator('[data-act="several"]')).to_be_visible()
        w.click('[data-act="several"]')
        expect(w.locator("#download")).to_be_visible(timeout=180000)
        check("Use several beds: three plates", w.locator("#plates [role=tab]").count() == 3, w.locator("#plates [role=tab]").count())
        w.click('#rscroll [data-act="back"]')
        expect(w.locator("#prepare")).to_be_visible()
        check("going back keeps the choice", not w.locator("#onebed").is_checked() and qty() == {"slab": 3}, qty())
        w.close()

        print("== one component")
        clear()
        click(p2, button="right")
        pg.click(".asmmenu [data-a=triad]"); wait()
        check("Move with triad", ev("CLAD.asmMove.triad") and ev("CLAD.S.selInst") == p2["id"])
        esc()
        click(p2, button="right")
        pg.click(".asmmenu [data-a=del]"); wait(1.5)
        check("Remove from assembly", p2["id"] not in [i["id"] for i in insts()])
        click(p1, button="right")
        pg.click(".asmmenu [data-a=open]"); wait(1.5)
        check("Open part", ev("location.hash").endswith("/part/pin") and not menu.is_visible(), ev("location.hash"))

        print("== part view")
        wait(1.5)
        r = pg.locator("#c").bounding_box()
        middle = (r["x"] + r["width"] / 2, r["y"] + r["height"] / 2)
        for label, at in (("on the part", middle), ("on empty space", empty_xy())):
            right(at)
            check(f"part view menu {label}: no component group", menu.is_visible() and heads() == ["Select", "Tools"] and pg.locator(".asmmenu [data-a=print], .asmmenu [data-a=showAll]").count() == 0, menu.is_visible() and heads())
            esc()
        right(middle)
        pg.screenshot(path=str(OUT / "menu-part-view.png"))
        pg.locator(".asmmenu [data-a=mode]").filter(has_text="Part").click(); wait()
        check("mode from the part view", ev("CLAD.S.mode") == "part")
        pg.mouse.click(*middle); wait()
        right(empty_xy())
        check("Clear selection in the part view", ev("CLAD.S.selection.length") == 1 and pg.locator(".asmmenu [data-a=clear]").count() == 1, ev("CLAD.S.selection"))
        pg.click(".asmmenu [data-a=clear]"); wait()
        check("cleared", ev("CLAD.S.selection.length") == 0)
        pick_item("measure")
        check("Measure in the part view", ev("CLAD.S.measure"))
        pick_item("measure")
        check("and off", not ev("CLAD.S.measure"))
        cam = ev("CLAD.camera.position.toArray()")
        right_drag(middle)
        check("part view: right-drag pans, no menu", not menu.is_visible() and ev("CLAD.camera.position.toArray()") != cam)

        check("no console errors", not errs, errs[:6])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
