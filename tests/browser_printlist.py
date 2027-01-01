"""Headless check of Printlist (contract 33): the grey/green/black filter over the assembly, clicks, a second tab.
usage: python tests/browser_printlist.py [screens dir]     env: CLAD_URL (default: starts its own server on port 8857)
Builds its own small project and deletes it at the end. The server it starts uses a throwaway data dir under TMPDIR."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8857")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots")
NAME = f"printlist-ui-{int(time.time())}"
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {"cap": H + "part = Box(16, 16, 8, align=MIN)\n",
         "rod": H + "part = Cylinder(6, 30, align=MIN)\ncosmetic_thread('M12')\n",
         "ref-motor": H + "part = Box(18, 18, 14, align=MIN)\n",
         "spring": H + "part = compression_spring(14, 2, 26, 7)\n"}
INSTS = [("cap", 0, 0), ("cap", 30, 0), ("cap", 60, 0), ("cap", 90, 0), ("rod", 0, 32), ("ref-motor", 45, 32), ("spring", 88, 32)]
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-printlist-ui-"))
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"), "CLAD_LIBRARY_SEED": "0"}
    env["LD_LIBRARY_PATH"] = f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"      # not the browser's libraries
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", BASE.rsplit(":", 1)[1]],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(150):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            return proc, tmp
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
    proc.kill()
    sys.exit("server did not start:\n" + (tmp / "server.log").read_text()[-2000:])


def make_project():
    slug = api("/api/projects", "POST", {"name": NAME})["slug"]
    for part, src in PARTS.items():
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        api(f"/api/projects/{slug}/versions?part={part}", "POST", {"source": src, "message": "test"})
    api(f"/api/projects/{slug}/assembly", "PUT", [{"part": p, "name": f"{p} {n + 1}", "at": [x, y, 0]} for n, (p, x, y) in enumerate(INSTS)])
    return slug


proc, tmp = start_server()
try:
    slug = make_project()
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        ctx = b.new_context(viewport={"width": 1300, "height": 800})

        def watch(page):
            page.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
            page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text and "status of 500" not in m.text else None)
            page.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))

        ctx.on("page", watch)
        pg = ctx.new_page()

        def wait(t=0.5):
            pg.wait_for_timeout(t * 1000)      # not time.sleep: routed requests are answered meanwhile

        def open_(page, top=True):
            page.goto("about:blank")      # a real load: the same address with another hash would not be one
            page.goto(f"{BASE}/#/{slug}/assembly")
            page.wait_for_function(f"window.CLAD && CLAD.shownMeshes().length === {len(INSTS)} && !document.querySelector('#proj').hidden", timeout=40000)
            time.sleep(1.2)
            if top:
                page.evaluate("CLAD.setView('top')"); time.sleep(0.8)

        def insts():
            return {i["name"]: i for i in api(f"/api/projects/{slug}")["assembly"]["instances"]}

        def at(name, dx=0.0, dy=0.0, page=None):
            i = insts()[name]
            lo, hi = i["bbox"]["min"], i["bbox"]["max"]
            return (page or pg).evaluate("p => CLAD.toScreen(...p)", [(lo[0] + hi[0]) / 2 + dx, (lo[1] + hi[1]) / 2 + dy, hi[2]])

        def spot(name):      # a point of the surface: the spring has a hole in the middle
            return at(name, *((4.2, 4.2) if name.startswith("spring") else (0, 0)))

        def pixel(xy, page=None):
            return (page or pg).evaluate("""([x, y]) => { const c = document.querySelector('#c'), r = c.getBoundingClientRect(), o = document.createElement('canvas');
                o.width = o.height = 1; const g = o.getContext('2d');
                g.drawImage(c, Math.round((x - r.left) * c.width / r.width), Math.round((y - r.top) * c.height / r.height), 1, 1, 0, 0, 1, 1);
                return [...g.getImageData(0, 0, 1, 1).data].slice(0, 3); }""", xy)

        luma = lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        is_grey = lambda c: max(c) - min(c) < 30 and 70 < luma(c) < 170
        is_green = lambda c: c[1] > 1.3 * c[0] and c[1] > 1.2 * c[2] and luma(c) > 150
        is_black = lambda c: luma(c) < 55

        def picture():
            return pg.evaluate("document.querySelector('#c').toDataURL()")

        def state(page=None):      # name -> the colour the instance's surface is painted with
            return (page or pg).evaluate("""() => Object.fromEntries(CLAD.asmRecs.map(r => { const a = r.geo.attributes.color.array,
                i = CLAD.S.project.assembly.instances.find(x => x.id === r.inst.id);
                const c = new r.base.constructor(a[0], a[1], a[2]).getHex(); return [i.name, ({0x767b84: 'grey', 0x5cf08a: 'green', 0x121316: 'black'})[c] || c.toString(16)]; }))""")

        def look():      # everything the filter may change
            return pg.evaluate("""() => JSON.stringify([CLAD.asmRecs.map(r => [r.inst.id, ...r.geo.attributes.color.array.slice(0, 3), r.mesh3.material.emissive.getHex(),
                r.cap.material.color.getHex(), r.edges.material.color.getHex()]), document.querySelector('#hint').textContent])""")

        def click(name, key=None):
            if key:
                pg.keyboard.down(key)
            pg.mouse.click(*spot(name))
            if key:
                pg.keyboard.up(key)
            wait(0.6)

        def hint():
            return pg.inner_text("#hint")

        def toast():
            return pg.inner_text("#toast") if pg.is_visible("#toast") else ""

        def selection():
            return pg.evaluate("[CLAD.S.selection.length, CLAD.S.selInst]")

        def filter_on():
            return pg.evaluate("window.CladPrintlist.on && document.querySelector('#plbtn').classList.contains('on') && document.querySelector('#plbtn').getAttribute('aria-pressed') === 'true'")

        def away():
            pg.mouse.move(5, 5); wait(0.6)

        def fits(w, h):      # a narrow toolbar scrolls anyway: the button must be visible and must not add a row
            r, t = pg.locator("#plbtn").bounding_box(), pg.locator("#toolbar").bounding_box()
            over, with_, without = pg.evaluate("""(() => { const t = document.querySelector('#toolbar'), s = document.querySelector('#plseg'), a = t.scrollHeight;
                s.hidden = true; const b = t.scrollHeight; s.hidden = false; return [t.scrollWidth - t.clientWidth, a, b]; })()""")
            check(f"{w}x{h}: button visible in the toolbar, adds no row or overflow", r["x"] >= t["x"] and r["x"] + r["width"] <= t["x"] + t["width"]
                  and r["y"] + r["height"] <= t["y"] + t["height"] and over <= 0 and with_ == without, (r, t, over, with_, without))

        print("== off")
        open_(pg)
        fits(1300, 800)
        check("button labelled Printlist, off", pg.inner_text("#plbtn") == "Printlist" and pg.get_attribute("#plbtn", "aria-pressed") == "false")
        away()
        before, shot0, hint0 = look(), picture(), hint()
        pg.screenshot(path=str(OUT / "printlist-1-off.png"))

        print("== on")
        click("cap 1")
        check("something is selected before", selection()[0] == 1)
        pg.click("#plbtn"); away()
        check("on", filter_on())
        check("selection cleared", selection() == [0, None], selection())
        want = {"cap 1": "grey", "cap 2": "grey", "cap 3": "grey", "cap 4": "grey", "rod 5": "grey", "ref-motor 6": "black", "spring 7": "black"}
        check("grey, ref- part and spring black", state() == want, state())
        cols = {n: pixel(spot(n)) for n in want}
        check("pixels: grey", all(is_grey(cols[n]) for n in want if want[n] == "grey"), cols)
        check("pixels: black", all(is_black(cols[n]) for n in want if want[n] == "black"), cols)
        x0, y0 = at("ref-motor 6", -9)
        line = [luma(pixel([x0 + k, y0])) for k in range(-4, 5)]
        check("black part has a visible outline", max(line) > luma(cols["ref-motor 6"]) + 35, line)
        check("hint", hint() == "Click: printed · Right-click: not a printed part · 0 of 5 printed", hint())
        check("threads off, caps follow", pg.evaluate("CLAD.asmRecs.every(r => r.cap.material.color.getHex() !== 0xe0564a)"))

        print("== click in every selection mode")
        for k, mode in enumerate(("face", "edge", "vertex", "point", "part")):
            pg.click(f"#modes button[data-mode={mode}]")
            click("cap 1")
            on = state()["cap 1"] == "green"
            check(f"{mode}: click marks green, only this instance", on and state()["cap 2"] == "grey" and insts()["cap 1"]["printed"] and not insts()["cap 2"]["printed"], state())
            check(f"{mode}: nothing selected, no triad", selection() == [0, None] and not pg.evaluate("CLAD.asmMove.triad"), selection())
            click("cap 1")
            check(f"{mode}: second click undoes", state()["cap 1"] == "grey" and not insts()["cap 1"]["printed"], state())
        pg.click("#modes button[data-mode=face]")
        for key in ("Control", "Shift", "Meta"):
            click("cap 2", key)
            check(f"{key}+click marks like a plain click", state()["cap 2"] == ("green" if key != "Shift" else "grey") and selection() == [0, None], (state(), selection()))
        click("cap 1"); click("cap 3"); click("rod 5")
        check("green pixels, lighter than grey, grey lighter than black", all(is_green(pixel(spot(n))) for n in ("cap 1", "cap 3", "rod 5"))
              and luma(pixel(spot("cap 1"))) - luma(pixel(spot("cap 4"))) > 60 and luma(pixel(spot("cap 4"))) - luma(pixel(spot("ref-motor 6"))) > 50,
              [pixel(spot(n)) for n in ("cap 1", "cap 4", "ref-motor 6")])
        check("count", hint().endswith("4 of 5 printed"), hint())
        versions = [x["version_count"] for x in api(f"/api/projects/{slug}")["parts"]]
        check("no versions made", versions == [1, 1, 1, 1], versions)

        print("== hover, black, drag, keys")
        pg.mouse.move(*spot("cap 1")); wait()
        check("tooltip printed", pg.inner_text("#tip") == "cap · printed", pg.inner_text("#tip"))
        check("hover highlights that instance only", pg.evaluate("CLAD.asmRecs.filter(r => r.mesh3.material.emissive.getHex()).length") == 1 and pg.evaluate("CLAD.overlay.items.length") == 0)
        pg.mouse.move(*spot("cap 4")); wait()
        check("tooltip unprinted", pg.inner_text("#tip") == "cap", pg.inner_text("#tip"))
        pg.mouse.move(*spot("ref-motor 6")); wait()
        check("tooltip black", pg.inner_text("#tip") == "ref-motor · not a printed part", pg.inner_text("#tip"))
        click("ref-motor 6")
        check("click on black: toast only", state()["ref-motor 6"] == "black" and toast() == "Not a printed part. Right-click to change that." and not insts()["ref-motor 6"]["printed"], toast())
        pos = [insts()[n]["at"] for n in ("cap 4",)]
        x, y = spot("cap 4")
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + 60, y + 40, steps=6); pg.mouse.up(); wait()
        check("a left drag moves and marks nothing", [insts()["cap 4"]["at"]] == pos and state()["cap 4"] == "grey")
        cam = pg.evaluate("CLAD.camera.position.toArray()")
        pg.mouse.move(*spot("cap 4")); pg.mouse.down(button="middle"); pg.mouse.move(x + 80, y + 60, steps=6); pg.mouse.up(button="middle"); wait()
        check("orbit works", pg.evaluate("CLAD.camera.position.toArray()") != cam and state()["cap 4"] == "grey")
        pg.evaluate("CLAD.setView('top')"); wait(0.8)
        x, y = spot("cap 4")
        pg.mouse.move(x, y); pg.mouse.down(button="right"); pg.mouse.move(x + 60, y, steps=6); pg.mouse.up(button="right"); wait()
        check("a right drag changes nothing", state()["cap 4"] == "grey" and not pg.is_visible(".ctxmenu"))
        pg.evaluate("CLAD.setView('top')"); wait(0.8)
        pg.mouse.dblclick(*spot("cap 4")); wait()
        check("double click does not open the part, marks and unmarks", pg.url.endswith("/assembly") and state()["cap 4"] == "grey", (pg.url, state()))
        pg.keyboard.press("t"); pg.keyboard.press("l"); wait(0.3)
        check("no triad, no lasso", not pg.evaluate("CLAD.asmMove.triad || CLAD.lasso.armed"))
        r = pg.locator("#c").bounding_box()
        pg.mouse.move(r["x"] + 40, r["y"] + 60); pg.mouse.down(); pg.mouse.move(r["x"] + r["width"] - 40, r["y"] + r["height"] - 60, steps=8); pg.mouse.up(); wait()
        check("dragging over empty space selects nothing", selection() == [0, None], selection())

        print("== right-click")
        pg.mouse.click(*spot("cap 4"), button="right"); wait(0.8)
        s = state()
        check("whole part black, no menu, no selection", [s[f"cap {k}"] for k in (1, 2, 3, 4)] == ["black"] * 4 and not pg.is_visible(".ctxmenu") and selection() == [0, None], s)
        check("toast", toast() == "cap: not a printed part (all 4)", toast())
        check("stored on the part", all(i["not_printed"] for n, i in insts().items() if n.startswith("cap")))
        check("count follows", hint().endswith("1 of 1 printed"), hint())
        pg.mouse.click(*spot("cap 4"), button="right"); wait(0.8)
        check("back, marks kept", [state()[f"cap {k}"] for k in (1, 2, 3, 4)] == ["green", "green", "green", "grey"] and toast() == "cap: to be printed (all 4)", (state(), toast()))
        pg.evaluate("CLAD.setView('iso')"); away()
        pg.wait_for_function("document.querySelector('#toast').hidden")
        pg.screenshot(path=str(OUT / "printlist-2-on.png"))
        pg.evaluate("CLAD.setView('top')"); wait(0.8)
        pg.mouse.click(*spot("ref-motor 6"), button="right"); wait(0.8)
        check("a black part can be switched on", state()["ref-motor 6"] == "grey" and hint().endswith("4 of 6 printed"), (state(), hint()))

        print("== reload and second tab")
        kept = state()
        open_(pg)
        check("after a reload the filter is off", not pg.evaluate("window.CladPrintlist.on") and hint() == hint0)
        pg.click("#plbtn"); away()
        check("marks and overrides survive a reload", state() == kept, (state(), kept))
        other = ctx.new_page(); open_(other)
        other.click("#plbtn"); time.sleep(0.5)
        check("second tab shows the same", state(other) == kept, state(other))
        other.evaluate("window.__meshes = CLAD.asmRecs.map(r => r.mesh3.uuid).join()")
        click("cap 4")
        other.wait_for_function("document.querySelector('#hint').textContent.endsWith('5 of 6 printed')", timeout=8000, polling=200)
        check("second tab follows, meshes not reloaded", state(other)["cap 4"] == "green" and other.evaluate("window.__meshes === CLAD.asmRecs.map(r => r.mesh3.uuid).join()"), state(other))
        other.close(); pg.bring_to_front()

        print("== slow and failing saves")
        held = []
        pg.route("**/printlist/instances/*", lambda route: held.append(route))
        click("cap 4")
        check("green or grey at once, before the server answered", state()["cap 4"] == "grey" and insts()["cap 4"]["printed"] and len(held) == 1, state())
        pg.evaluate("CladApp.pollProject()"); wait(0.8)
        check("a refresh does not undo a click on its way", state()["cap 4"] == "grey", state())
        held.pop().continue_(); wait(1.0)
        check("saved", state()["cap 4"] == "grey" and not insts()["cap 4"]["printed"])
        pg.unroute("**/printlist/instances/*")
        pg.route("**/printlist/instances/*", lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail":"no disk"}'))
        click("cap 4")
        check("failure rolls back with a toast", state()["cap 4"] == "grey" and toast() == "Could not save: no disk", (state(), toast()))
        pg.unroute("**/printlist/instances/*")

        print("== list, measure, section")
        pg.locator("#partslist .grow").first.click(); wait()
        row = pg.locator("#partslist [data-id]").first
        if row.count():
            row.click(); wait()
        check("parts list keeps the filter colours", state()["cap 1"] == "green" and pg.evaluate("CLAD.asmRecs.every(r => !r.mesh3.material.emissive.getHex())"), state())
        pg.keyboard.press("m"); wait()
        check("Measure switches the filter off", pg.evaluate("CLAD.S.measure && !window.CladPrintlist.on"))
        pg.click("#plbtn"); wait()
        check("Printlist switches Measure off", filter_on() and not pg.evaluate("CLAD.S.measure"))
        pg.click("#secbtn"); away()
        z = pg.evaluate("CLAD.asmRecs[0].mesh3.material.clippingPlanes[0].constant")
        cut = pg.evaluate("p => CLAD.toScreen(...p)", [0, 32, z])
        check("section: the cut face has the filter colour", is_green(pixel(cut)) or (pixel(cut)[1] > 1.3 * pixel(cut)[0]), pixel(cut))
        pg.screenshot(path=str(OUT / "printlist-section.png"))
        pg.mouse.click(*cut); wait(0.8)
        check("a click on the cut face marks the cut instance", state()["rod 5"] == "grey" and not insts()["rod 5"]["printed"], state())
        pg.mouse.click(*cut); wait(0.8)
        check("section: and back", state()["rod 5"] == "green")
        pg.click("#secbtn"); wait()

        print("== off again")
        pg.click("#plbtn"); wait()
        check("off", not pg.evaluate("window.CladPrintlist.on") and pg.get_attribute("#plbtn", "aria-pressed") == "false")
        pg.evaluate("CLAD.S.selection = []; CladApp.repaint()")
        open_(pg); away()
        same = look()
        pg.click("#plbtn"); wait(); pg.click("#plbtn"); away()
        check("off restores identical colours and hint", look() == same == before and hint() == hint0, (look(), before))
        check("and an identical picture", picture() == shot0)
        pg.screenshot(path=str(OUT / "printlist-3-off-again.png"))
        click("cap 1")
        check("selecting works again", selection()[0] == 1)
        pg.mouse.click(*spot("cap 1"), button="right"); wait()
        check("context menu works again", pg.is_visible(".ctxmenu"))
        pg.keyboard.press("Escape")

        print("== 900x600")
        pg.set_viewport_size({"width": 900, "height": 600}); wait(0.8)
        pg.evaluate("CLAD.setView('iso')"); wait(0.8)
        pg.click("#plbtn"); away()
        fits(900, 600)
        h, v = pg.locator("#hint").bounding_box(), pg.locator("#viewport").bounding_box()
        check("hint stays in the viewport", h["x"] + h["width"] <= v["x"] + v["width"] and h["y"] >= v["y"], (h, v))
        pg.screenshot(path=str(OUT / "printlist-4-900x600.png"))

        print("== leaving")
        pg.locator("#crumb a").first.click(); wait()
        pg.goto(f"{BASE}/#/{slug}/part/cap"); wait(2)
        check("part view: no button, filter off", not pg.is_visible("#plbtn") and not pg.evaluate("window.CladPrintlist.on"))
        pg.goto(f"{BASE}/#/{slug}/assembly"); wait(2)
        check("back in the assembly: button there, off", pg.is_visible("#plbtn") and not pg.evaluate("window.CladPrintlist.on"))
        pg.click("#plbtn"); pg.goto(f"{BASE}/#/"); wait(1.5)
        check("leaving the project ends it", not pg.evaluate("window.CladPrintlist.on || document.body.classList.contains('printlist')"))
        check("no console errors", not errs, errs[:6])
        b.close()
    api(f"/api/projects/{slug}", "DELETE")
finally:
    if proc:
        proc.terminate(); proc.wait(15)
        shutil.rmtree(tmp, ignore_errors=True)

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
