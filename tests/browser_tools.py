"""Headless check of the Snip button and the Tools menu against a running test server.
usage: python tests/browser_tools.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8852), CLAD_DATA, CLAD_WORK
Builds its own small project (two overlapping parts) and deletes it at the end. No simulation is run."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8852")
OUT = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "docs" / "screens")
ENV = {**os.environ, "CLAD_URL": BASE, "CLAD_DATA": os.environ.get("CLAD_DATA", str(ROOT / "data")), "CLAD_WORK": os.environ.get("CLAD_WORK", str(ROOT / "work"))}
NAME = f"tools-ui-{int(time.time())}"
TYPES = ["static", "modal", "vibration"]
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)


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
    for part, expr in (("base", "Box(60, 40, 10)"), ("post", "Box(10, 10, 40)")):
        (tmp / f"{part}.py").write_text(f"from build123d import *\npart = {expr}\n")
        clad("part", "new", NAME, part); clad("build", NAME, str(tmp / f"{part}.py"), "--part", part, "-m", "test")
    for part, at in (("base", "0,0,0"), ("post", "15,0,15")):       # the post reaches into the base
        clad("asm", NAME, "add", part, f"--at={at}")


with sync_playwright() as p:
    make_project()
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 850})

    def watch(page):
        page.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
        page.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))

    ctx.on("page", watch)
    pg = ctx.new_page()
    ev = pg.evaluate

    def open_(hash_):
        pg.goto(f"{BASE}/#/{NAME}{hash_}")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        time.sleep(1.0)

    def empty_editor():
        return pg.is_visible(".snip-ov") and not pg.is_visible(".snip-ov .sn-box")

    def draw():
        r = pg.locator("#c").bounding_box()
        x, y = r["x"] + r["width"] * 0.25, r["y"] + r["height"] * 0.25
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + r["width"] * 0.5, y + r["height"] * 0.45, steps=5); pg.mouse.up()

    def menu_open():
        return pg.is_visible("#toolsmenu") and pg.get_attribute("#toolsbtn", "aria-expanded") == "true"

    def menu_shut():
        return not pg.is_visible("#toolsmenu") and pg.get_attribute("#toolsbtn", "aria-expanded") == "false"

    def on_screen():
        r = pg.locator("#toolsmenu").bounding_box(); v = pg.viewport_size
        return r["x"] >= 0 and r["y"] >= 0 and r["x"] + r["width"] <= v["width"] and r["y"] + r["height"] <= v["height"]

    try:
        open_("/assembly")
        print("== snip")
        check("no dropdown", pg.locator("#snipmore, .snipmenu").count() == 0 and pg.locator("#snipseg button").count() == 1)
        ev(f"localStorage.setItem('clad.snip.{NAME}', JSON.stringify({{x:.1,y:.1,w:.5,h:.5}}))")      # a box remembered by the old version
        pg.click("#snipbtn")
        check("button opens an empty editor", empty_editor())
        draw()
        check("a box can be drawn and adjusted", pg.is_visible(".snip-ov .sn-box") and pg.locator(".sn-box i").count() == 8)
        pg.screenshot(path=f"{OUT}/tools-snip-editor.png")
        pg.keyboard.press("Enter")
        pg.wait_for_function("window.CladSnip.last && CladSnip.last.width > 100", timeout=15000)
        check("Enter captures and closes", pg.locator(".snip-ov").count() == 0)
        pg.click("#snipbtn")
        check("empty again right after a capture", empty_editor())
        pg.click("#snipbtn")
        check("button closes the open editor", pg.locator(".snip-ov").count() == 0)
        pg.click("#snipbtn", modifiers=["Shift"])
        check("Shift+click is a plain click", empty_editor())
        pg.keyboard.press("Escape")
        check("Esc cancels", pg.locator(".snip-ov").count() == 0)
        pg.keyboard.press("c")
        check("C opens an empty editor", empty_editor())
        draw()
        ev("window.CladSnip.last = null")
        pg.click(".sn-acts [data-a=ok]")
        pg.wait_for_function("window.CladSnip.last && CladSnip.last.width > 100", timeout=15000)
        pg.keyboard.press("c")
        check("C: empty again after the Capture button", empty_editor())
        draw()
        pg.click(".sn-acts [data-a=cancel]")
        check("Cancel closes", pg.locator(".snip-ov").count() == 0)

        print("== menu")
        check("one Tools button in the toolbar", pg.locator("#toolbar #toolsbtn").count() == 1 and pg.get_attribute("#toolsbtn", "aria-haspopup") == "menu" and menu_shut())
        pg.click("#toolsbtn")
        names = pg.locator("#toolsmenu [role=menuitem] b").all_inner_texts()
        check("items", names == ["Static", "Modal", "Vibration", "Interference check", "Render"], names)
        check("every item has an explanation", all(t.strip() for t in pg.locator("#toolsmenu [role=menuitem] span").all_inner_texts()))
        check("open, on screen", menu_open() and on_screen())
        check("check enabled in the assembly", pg.is_enabled("#toolsmenu [data-t=check]"))
        time.sleep(0.6)
        col = ev("(e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color])(document.querySelector('#toolsbtn'))")
        check("the button is lit while its menu is open", col[0] in ("rgb(244, 162, 124)", "rgb(255, 107, 61)") and col[1] == "rgb(11, 13, 16)", col)
        pg.screenshot(path=f"{OUT}/tools-menu-assembly.png")
        ev("CLAD.S.selection = [{kind:'part', inst: CLAD.S.project.assembly.instances[0].id}]")
        mode0 = ev("CLAD.S.mode")
        for k in ("2", "c", "l", "s", "m"):
            pg.keyboard.press(k)
        check("shortcuts do not reach the view", ev("CLAD.S.mode") == mode0 and pg.locator(".snip-ov").count() == 0 and not ev("CLAD.lasso.armed || CLAD.S.section.on || CLAD.S.measure"))
        pg.keyboard.press("ArrowDown")
        check("arrows move between items", ev("document.activeElement.dataset.t") == "modal")
        pg.keyboard.press("End")
        check("End goes to the last item", ev("document.activeElement.dataset.t") == "render")
        pg.keyboard.press("Escape")
        check("Esc closes, focus back, selection kept", menu_shut() and ev("document.activeElement.id") == "toolsbtn" and ev("CLAD.S.selection.length") == 1)
        pg.keyboard.press("Enter")
        check("Enter opens it from the keyboard", menu_open())
        cam = ev("CLAD.camera.position.toArray()")
        r = pg.locator("#c").bounding_box()
        pg.mouse.click(r["x"] + 30, r["y"] + r["height"] - 60)
        check("outside click closes and does not reach the view", menu_shut() and ev("CLAD.S.selection.length") == 1 and ev("CLAD.camera.position.toArray()") == cam)
        pg.click("#toolsbtn"); pg.mouse.click(*[pg.locator("#toolsbtn").bounding_box()[k] + 5 for k in ("x", "y")])
        check("a second click on Tools closes it", menu_shut())
        pg.click("#snipbtn"); pg.click("#toolsbtn")
        check("opening Tools closes the snip editor", menu_open() and pg.locator(".snip-ov").count() == 0)
        pg.keyboard.press("Escape")

        def create(t, where):
            before = {s["id"] for s in api(f"/api/projects/{NAME}/sims")}
            pg.click("#toolsbtn")
            with ctx.expect_page(timeout=30000) as info:
                pg.click(f"#toolsmenu [data-t={t}]")
            sim = info.value
            new = [s for s in api(f"/api/projects/{NAME}/sims") if s["id"] not in before]
            check(f"{where} {t}: one study of that type", len(new) == 1 and new[0]["type"] == t, [(s["id"], s["type"]) for s in new])
            full = api(f"/api/sims/{new[0]['id']}")
            sim.wait_for_function(f"document.querySelector('#stype button.on')?.dataset.type === '{t}'", timeout=60000)
            check(f"{where} {t}: sim window shows it", sim.url.endswith(f"/{new[0]['id']}") and "sim.html" in sim.url, sim.url)
            sim.close()
            check(f"{where} {t}: menu closed", menu_shut())
            pg.wait_for_selector(f".simlist .simrow[data-id='{new[0]['id']}']", state="attached", timeout=10000)
            check(f"{where} {t}: listed in the sidebar", True)
            return full

        print("== assembly")
        for t in TYPES:
            s = create(t, "assembly")
            check(f"assembly {t}: every instance is a body", len(s["bodies"]) == 2 and s["name"] == "Assembly study", (s["name"], s["bodies"]))

        def render(where, part):
            ev("(() => { CLAD.camera.position.x += 25; CLAD.camera.position.z += 10; CLAD.camera.lookAt(CLAD.nav.target); })()")
            pg.click("#toolsbtn")
            check(f"{where}: exactly one Render in Tools, enabled", pg.locator("#toolsmenu [role=menuitem]", has_text="Render").count() == 1 and pg.is_enabled("#toolsmenu [data-t=render]"))
            cam = ev("CLAD.camera.position.toArray()")
            with ctx.expect_page(timeout=30000) as info:
                pg.click("#toolsmenu [data-t=render]")
            win = info.value
            check(f"{where} render: menu closed", menu_shut())
            win.wait_for_function("window.CLAD_RENDER && CLAD_RENDER.S.items.length && !CLAD_RENDER.S.loading", timeout=90000)
            check(f"{where} render: window of the project", win.url == f"{BASE}/render.html#/{NAME}", win.url)
            got = win.evaluate("({cam: CLAD_RENDER.S.viewerCam, part: CLAD_RENDER.S.viewerPart, target: CLAD_RENDER.S.target})")     # render.js takes the key at once
            check(f"{where} render: current camera handed over", got["cam"] and max(abs(x - y) for x, y in zip(got["cam"]["position"], cam)) < 1e-6, (got, cam))
            check(f"{where} render: what is shown", (got["part"], got["target"]) == (part, part), got)
            win.close()
            # window.open has to run inside the click itself, or a pop-up blocker stops it
            url = ev("""(() => { const real = window.open; let url = null; window.open = u => { url = u; };
              document.querySelector('#toolsbtn').click(); document.querySelector('#toolsmenu [data-t=render]').click();
              window.open = real; localStorage.removeItem(`clad-render-open:${CLAD.S.project.slug}`); return url; })()""")
            check(f"{where} render: opened synchronously in the click", url == f"/render.html#/{NAME}", url)

        render("assembly", "")

        print("== \"...\" menus")
        ev("CladAccount.user = { name: 'Tester', email: 't@example.com' }; CladAccount.renderMenu()")     # the project's menu needs a login; faked in the page only
        pg.click("#usermenu .umbtn")
        pg.wait_for_selector("#usermenu .umproj", timeout=5000)
        items = [t.strip() for t in pg.locator("#usermenu .umenu").locator("a, button").all_inner_texts()]
        check("account menu: project section, no Render", items == ["Export project", "Delete project…", "Settings", "Log out"] and pg.locator("[data-render]").count() == 0, items)
        pg.screenshot(path=f"{OUT}/account-menu-project.png")
        pg.click("#usermenu .umproj [data-del]")
        check("account menu: Delete asks first", pg.is_visible(".dlg") and pg.is_disabled(".dlg [data-ok]"))
        pg.click(".dlg [data-cancel]")
        pg.goto(f"{BASE}/#/")
        card = f"a.card.proj[href='#/{NAME}']"
        for how in ("right-click", "\u22ef button"):
            if how == "right-click":
                pg.click(card, button="right")
            else:
                pg.click(f"{card} .pmore")
            items = pg.locator(".pmenu button").all_inner_texts()
            check(f"card menu ({how}): Delete only, no Render", items == ["Delete project…"], items)
            if how != "right-click":
                pg.screenshot(path=f"{OUT}/card-menu-home.png")
            pg.click(".pmenu [data-del]")
            check(f"card menu ({how}): Delete asks first", pg.is_visible(".dlg") and pg.is_disabled(".dlg [data-ok]") and pg.locator(".pmenu").count() == 0)
            pg.click(".dlg [data-cancel]")
        open_("/assembly")

        print("== interference check")
        check("not run before", "Not run yet" in pg.inner_text("#icheck"))
        pg.set_viewport_size({"width": 1500, "height": 480})
        ev("document.querySelector('#left').scrollTop = 0")
        pg.click("#toolsbtn"); pg.click("#toolsmenu [data-t=check]")
        pg.wait_for_selector("#icheck li[data-k]", timeout=60000)
        time.sleep(0.5)
        check("result lists the overlap", "overlap" in pg.inner_text("#icheck"), pg.inner_text("#icheck"))
        lb, sb = pg.locator("#left").bounding_box(), pg.locator("#icheck li[data-k]").first.bounding_box()
        check("Check section scrolled into view", sb["y"] >= lb["y"] and sb["y"] + sb["height"] <= lb["y"] + lb["height"], (lb, sb))
        check("page itself did not scroll", ev("[document.documentElement, document.body, document.querySelector('#proj')].every(e => !e.scrollTop)"))
        pg.screenshot(path=f"{OUT}/tools-check-result.png")
        pg.set_viewport_size({"width": 1500, "height": 850})

        print("== part view")
        open_("/part/post")
        pg.click("#toolsbtn")
        it = pg.locator("#toolsmenu [data-t=check]")
        check("check disabled, says why", it.is_disabled() and it.locator("span").inner_text() == "Only in an assembly")
        pg.keyboard.press("End")
        check("End goes to Render", ev("document.activeElement.dataset.t") == "render")
        pg.keyboard.press("ArrowUp")
        check("keyboard skips the disabled item", ev("document.activeElement.dataset.t") == "vibration")
        pg.screenshot(path=f"{OUT}/tools-menu-part.png")
        pg.keyboard.press("Escape")
        render("part", "post")
        for t in TYPES:
            s = create(t, "part")
            check(f"part {t}: the open part", [x["part"] for x in s["bodies"]] == ["post"] and not s["bodies"][0].get("instance"), s["bodies"])

        print("== narrow windows")
        for w, h in ((1100, 750), (760, 600), (640, 420)):
            pg.set_viewport_size({"width": w, "height": h})
            open_("/assembly")
            # below ~900 px the side panels squeeze the centre under the width of the Face..Part group (as before): Tools adds nothing to that
            bar = ev("(e => [e.scrollWidth, e.clientWidth, document.querySelector('#modes').scrollWidth + 24, document.querySelector('#toolsseg').offsetWidth + 16])(document.querySelector('#toolbar'))")
            check(f"{w}px: toolbar wraps, no sideways overflow from Tools", bar[0] <= max(bar[1], bar[2]) and bar[3] <= max(bar[1], bar[2]), bar)
            pg.click("#toolsbtn")
            check(f"{w}x{h}: menu on screen", menu_open() and on_screen(), pg.locator("#toolsmenu").bounding_box())
            time.sleep(0.6)
            pg.screenshot(path=f"{OUT}/tools-menu-{w}.png")
            pg.keyboard.press("Escape")
        check("no console errors", not errs, errs[:6])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
