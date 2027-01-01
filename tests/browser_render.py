"""Browser flow of the render window (contract 21): Tools > Render, preview, viewer camera handed over, material saved and reloaded,
render with progress, cancel, finished picture, failed render, missing engine. Needs a running test server with LuxCore.

  CLAD_URL=http://127.0.0.1:8845 CLAD_DATA=<test data dir> tests/pw.sh tests/browser_render.py    (see tests/pw.sh)

It builds its own small project "render-ui-test" (deleted and made again on every run), so it is quick and light.
It also builds "render-ui-rig" (a slider with a spring) for the video tests. Screenshots go to docs/screens/render-*.png.
Never point it at the live server. On a shared machine give the SERVER CLAD_RENDER_TEST_LOCK and do not hold that lock here."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8845")
assert not BASE.endswith(":8801"), "never run this against the live app"
assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
DATA = Path(os.environ["CLAD_DATA"])
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screens"
OUT.mkdir(parents=True, exist_ok=True)
SLUG = "render-ui-test"
RIG = "render-ui-rig"


OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env={**os.environ, "CLAD_URL": BASE}, check=True,
                          capture_output=True, text=True).stdout


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def setup_project():
    if any(p["slug"] == SLUG for p in api("/api/projects")):
        api(f"/api/projects/{SLUG}", "DELETE")
    clad("new", "Render UI test")
    with tempfile.TemporaryDirectory() as tmp:
        for name, code in (("base-plate", "from build123d import *\npart = Box(60, 40, 6, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"),
                           ("screw", "from build123d import *\npart = Cylinder(5, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")):
            f = Path(tmp) / f"{name}.py"
            f.write_text(code)
            clad("part", "new", SLUG, name)
            clad("build", SLUG, str(f), "--part", name, "-m", "first")
    clad("asm", SLUG, "add", "base-plate")
    clad("asm", SLUG, "add", "screw", "--at=-18,0,6")
    clad("asm", SLUG, "add", "screw", "--at=18,0,6")
    clad("group", SLUG, "Fasteners", "screw")
    clad("group", SLUG, "Frame", "base-plate")


def setup_rig():
    if any(p["slug"] == RIG for p in api("/api/projects")):
        api(f"/api/projects/{RIG}", "DELETE")
    clad("new", "Render UI rig")
    head = "from build123d import *\n"
    codes = (("base", head + "part = Box(80, 24, 6, align=(Align.CENTER, Align.CENTER, Align.MIN)) + "
                             "Pos(-36, 0, 6) * Box(8, 24, 18, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"),
             ("carriage", head + "part = Box(14, 24, 18, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"),
             ("spring", head + 'part = compression_spring(od=11, wire=1.4, free=40, coils=9, ends="ground")\n'))
    with tempfile.TemporaryDirectory() as tmp:
        for name, code in codes:
            f = Path(tmp) / f"{name}.py"
            f.write_text(code)
            clad("part", "new", RIG, name)
            clad("build", RIG, str(f), "--part", name, "-m", "first")
    api(f"/api/projects/{RIG}/assembly", "PUT", [{"part": "base", "at": [0, 0, 0]}, {"part": "carriage", "at": [0, 0, 6]},
                                                  {"part": "spring", "at": [0, 0, 40]}])
    ids = {x["part"]: x["id"] for x in api(f"/api/projects/{RIG}/assembly")["instances"]}
    api(f"/api/projects/{RIG}/mates", "POST", {"type": "slider", "a": f"{ids['base']}:frame:0,0,6:1,0,0",
        "b": f"{ids['carriage']}:frame:0,0,0:-1,0,0", "limits": "-10:12", "value": [4], "name": "slide"})
    api(f"/api/projects/{RIG}/assembly/instances/{ids['spring']}/flex", "PATCH",
        {"between": [f"{ids['base']}:frame:-32,0,15:1,0,0", f"{ids['carriage']}:frame:-7,0,9:-1,0,0"]})
    return ids


# the preview as 160x100 grey-less pixels, to see whether it changed
SHOT = """() => { const c = document.querySelector('#rc'), d = document.createElement('canvas'); d.width = 160; d.height = 100;
  const g = d.getContext('2d'); g.drawImage(c, 0, 0, 160, 100); return Array.from(g.getImageData(0, 0, 160, 100).data); }"""


def shot(w):
    time.sleep(0.6)
    return w.evaluate(SHOT)


def changed(a, b):
    return sum(abs(x - y) > 24 for x, y in zip(a, b))


def estimated(w):
    try:
        w.wait_for_function("!document.querySelector('#estimate').hidden && /^Takes (about|a few)/.test(document.querySelector('#estimate').textContent)",
                            timeout=15000)
        return True
    except Exception:
        return False


def video(ctx):
    """The video side of the window: switch, the controls of each type, the moving preview, a real clip, cancel, cut."""
    ids = setup_rig()
    w = ctx.new_page()
    watch(w, "VIDEO")
    w.set_viewport_size({"width": 1600, "height": 1000})
    w.goto(f"{BASE}/render.html#/{SLUG}")
    ready(w)
    check("image is the default", "on" in w.get_attribute("[data-kind=image]", "class") and not w.is_visible("#s-type") and w.is_visible("#s-cut"))
    w.click("[data-kind=video]")
    check("video: types, length and file shown, image cut and transparent gone",
          w.is_visible("#s-type") and w.is_visible("#s-clip") and not w.is_visible("#s-cut") and not w.is_visible("[data-look=transparent]"))
    sizes = w.eval_on_selector_all("#size option", "o => o.map(x => x.value)")
    check("only sizes a video can have", sizes == ["small", "medium", "fullhd", "custom"] and w.input_value("#size") == "small", sizes)
    check("no movable mates: Moving parts left out and explained",
          not w.is_visible("[data-type=motion]") and "slider or hinge" in w.inner_text("#typenote"))
    w.select_option("#what", "screw")
    w.wait_for_function("!CLAD_RENDER.S.loading && CLAD_RENDER.S.items.length === 1", timeout=20000)
    check("one part: no exploded view", not w.is_visible("[data-type=explode]") and "more than one part" in w.inner_text("#typenote"))

    w.goto("about:blank")          # else only the hash changes and the page reloads itself
    w.goto(f"{BASE}/render.html#/{RIG}")
    ready(w)
    w.click("[data-kind=video]")
    for kind in ("spin", "explode", "motion", "cut"):
        w.click(f"[data-type={kind}]")
        if kind == "motion":
            w.wait_for_function("CLAD_RENDER.S.motion?.poses", timeout=30000)
        seen = [w.is_visible(x) for x in ("#s-explode", "#s-mates", "#s-vcut")]
        check(f"{kind}: only its own controls", seen == [kind == "explode", kind == "motion", kind == "cut"], seen)
        check(f"{kind}: estimate shown", estimated(w), w.inner_text("#go"))
        w.evaluate("CLAD_RENDER.seek(0)")
        first = shot(w)
        w.evaluate(f"CLAD_RENDER.seek({ {'spin': 16, 'explode': 32, 'motion': 24, 'cut': 24}[kind] })")
        check(f"{kind}: the preview moves", changed(first, shot(w)) > 200, changed(first, shot(w)))
        w.evaluate("CLAD_RENDER.seek(0)")
        w.click("#play")
        w.wait_for_function("CLAD_RENDER.S.k > 3", timeout=30000)
        on = w.inner_text("#play")
        w.click("#play")
        k = w.evaluate("CLAD_RENDER.S.k")
        time.sleep(0.8)
        check(f"{kind}: play and pause", on == "Pause" and w.inner_text("#play") == "Play" and w.evaluate("CLAD_RENDER.S.k") == k)
        w.screenshot(path=str(OUT / f"render-video-{kind}.png"))
    w.click("[data-type=motion]")
    text = w.inner_text("#matepick")
    check("the mate is listed with what moves and how far", "slide" in text and "carriage" in text and "spring" in text
          and "-10 to 12 mm" in text and w.is_checked("#matepick input") and not w.is_visible("#together"), text)
    w.uncheck("#matepick input")
    check("nothing ticked: no render, said why", w.is_disabled("#renderbtn") and "Tick at least one" in w.inner_text("#gomsg"))
    w.check("#matepick input")
    w.wait_for_function("CLAD_RENDER.S.motion?.poses && !document.querySelector('#renderbtn').disabled", timeout=30000)
    w.click("[data-type=cut]")
    w.click("#vaxis [data-axis=z]")
    check("cut direction in words", w.locator("#vflip button").all_inner_texts() == ["From the top", "From below"])
    w.click("[data-format=gif]")
    sizes = w.eval_on_selector_all("#size option", "o => o.map(x => x.value)")
    check("GIF: only sizes up to 640 wide", sizes == ["gif640", "gif480", "gif320", "custom"] and w.evaluate("CLAD_RENDER.settings().width") == 640, sizes)
    w.click("[data-format=mp4]")

    # ---- a real clip from start to finish, with the spring
    w.click("[data-type=motion]")
    w.fill("#seconds", "1")
    w.dispatch_event("#seconds", "change")
    w.wait_for_function("CLAD_RENDER.S.motion?.order.length === 16", timeout=30000)
    w.click("[data-q=draft]")
    w.select_option("#size", "custom")
    w.fill("#cw", "240")
    w.fill("#ch", "150")
    w.locator("#ch").press("Tab")
    w.click("#renderbtn")
    w.wait_for_selector(".res .prog", timeout=15000)
    rid = w.evaluate("CLAD_RENDER.S.renders[0].id")
    texts = set()
    end = time.time() + 400
    while time.time() < end and w.evaluate("CLAD_RENDER.S.renders[0].status") not in ("done", "failed"):
        texts.update(w.locator(f"{card(w, rid)} .prog").all_inner_texts())
        time.sleep(0.5)
    check("progress in plain words", any(t.startswith(("Picture ", "Preparing", "Building", "Waiting", "Putting")) for t in texts)
          and any(t.startswith("Picture ") and " of " in t for t in texts), texts)
    check("the clip is made", w.evaluate("CLAD_RENDER.S.renders[0].status") == "done", w.inner_text(".res >> nth=0"))
    w.wait_for_function(f"document.querySelector('.res[data-id=\"{rid}\"] img')?.naturalWidth === 240", timeout=15000)
    check("thumbnail is the poster", w.get_attribute(f"{card(w, rid)} img", "src").endswith(f"/{rid}/poster"))
    w.click(f"{card(w, rid)} .thumb")
    w.wait_for_function("document.querySelector('#playov video')?.videoWidth === 240 && document.querySelector('#playov video').currentTime > 0.1",
                        timeout=20000)
    v = w.evaluate("(({loop, muted, controls, playsInline}) => ({loop, muted, controls, playsInline}))(document.querySelector('#playov video'))")
    check("plays in a video element", all(v.values()), v)
    w.screenshot(path=str(OUT / "render-video-playing.png"))
    with w.expect_download() as dl:
        w.click("#playdl")
    check("download MP4 with a sensible name", dl.value.suggested_filename == f"{RIG}-render-{rid}.mp4"
          and Path(dl.value.path()).read_bytes()[4:8] == b"ftyp", dl.value.suggested_filename)
    w.keyboard.press("Escape")
    check("Escape closes the video", not w.is_visible("#playov") and w.locator("#playov video").count() == 0)

    # ---- the notes of a result
    def noted(route):
        rows = route.fetch().json()
        rows[0]["stats"] = {**rows[0]["stats"], "clamped": ["spring: the gap goes from 1 to 2 mm"], "uncapped": ["carriage"]}
        route.fulfill(json=rows)
    w.route("**/renders", lambda r: noted(r) if r.request.method == "GET" else r.fallback())
    w.reload()
    ready(w)
    w.click("[data-tab=results]")
    text = w.inner_text(card(w, rid))
    check("notes about springs and cut faces", "past its range" in text and "without a closed face" in text, text)
    w.unroute("**/renders")

    # ---- cancel a clip
    w.click("[data-kind=video]")
    w.click("#renderbtn")
    w.wait_for_function(f"CLAD_RENDER.S.renders.length > 1 && CLAD_RENDER.S.renders[0].id !== {rid}", timeout=15000)
    other = w.evaluate("CLAD_RENDER.S.renders[0].id")
    w.click(f"{card(w, other)} [data-cancel]")
    w.wait_for_selector(f"{card(w, other)} .st.cancelled", timeout=30000)
    check("a clip can be cancelled", True)

    # ---- a still with a cut
    w.click("[data-kind=image]")
    w.click('[data-v="iso"]')
    whole = shot(w)
    w.click("#cutaxis [data-axis=y]")
    cut = shot(w)
    check("the cut shows in the preview", changed(whole, cut) > 200, changed(whole, cut))
    w.click("#cutflip")
    check("the other side", changed(cut, shot(w)) > 200)
    w.fill("#cutpos", "700")
    body = w.evaluate("CLAD_RENDER.settings()")
    check("cut in the request", body["cut"]["axis"] == "y" and body["cut"]["flip"] and body["cut"]["at"] is not None and "clip" not in body, body)
    check("estimate for the cut picture", estimated(w))
    w.select_option("#size", "custom")
    w.fill("#cw", "240")
    w.fill("#ch", "150")
    w.locator("#ch").press("Tab")
    w.click("[data-q=draft]")
    w.click("#renderbtn")
    w.wait_for_function("CLAD_RENDER.S.renders[0].status === 'done' && CLAD_RENDER.S.renders[0].kind === 'still'", timeout=200000)
    made = w.evaluate("CLAD_RENDER.S.renders[0]")
    check("still with a cut made", made["config"]["cut"]["axis"] == "y", made["config"])
    srcs = w.eval_on_selector_all(".res .thumb img", "i => i.map(x => x.getAttribute('src'))")
    check("every thumbnail is a poster", len(srcs) == 2 and all(x.endswith("/poster") for x in srcs), srcs)
    w.screenshot(path=str(OUT / "render-still-cut.png"))
    w.close()


results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)


errs = []


def watch(page, who):
    page.on("pageerror", lambda e: errs.append(f"{who} PAGEERR {e}"))
    page.on("console", lambda m: errs.append(f"{who} {m.text}") if m.type == "error" and not any(x in (m.location or {}).get("url", "") for x in ("estimate", "render-materials")) else None)
    page.add_init_script(OK_DIALOGS)


def ready(w):
    w.wait_for_function("window.CLAD_RENDER && !CLAD_RENDER.S.loading && CLAD_RENDER.S.items.length", timeout=60000)
    time.sleep(1)


# share of the preview's pixels that differ from its corner pixel: 0 for a blank picture
PAINTED = """() => { const c = document.querySelector('#rc'), d = document.createElement('canvas'); d.width = 160; d.height = 100;
  const g = d.getContext('2d'); g.drawImage(c, 0, 0, 160, 100); const p = g.getImageData(0, 0, 160, 100).data; let n = 0;
  for (let i = 0; i < p.length; i += 4) if (Math.abs(p[i] - p[0]) + Math.abs(p[i+1] - p[1]) + Math.abs(p[i+2] - p[2]) + Math.abs(p[i+3] - p[3]) > 24) n++;
  return n / 16000; }"""


def card(w, rid):
    return f'.res[data-id="{rid}"]'


setup_project()
with sync_playwright() as p:
    b = p.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1600, "height": 1000}, accept_downloads=True)
    pg = ctx.new_page()
    watch(pg, "APP")

    # an account on the test server (the project's account menu section needs a login)
    who = {"name": "render-test", "password": "test-server-only-pw"}
    if not ctx.request.post(f"{BASE}/api/auth/signup", data=who).ok:
        assert ctx.request.post(f"{BASE}/api/auth/login", data=who).ok, "cannot log in to the test server"

    # ---- no Render in the home card menu or the account menu; Tools > Render opens the window
    pg.goto(f"{BASE}/")
    more = pg.locator(f'#projlist a.card.proj[href="#/{SLUG}"] .pmore')
    more.click(timeout=30000)
    check("no Render in the home card menu", pg.locator(".pmenu button").all_inner_texts() == ["Delete project…"], pg.locator(".pmenu button").all_inner_texts())
    pg.keyboard.press("Escape")
    pg.goto(f"{BASE}/#/{SLUG}")
    pg.wait_for_function("window.CLAD && CLAD.asmRecs.length === 3", timeout=30000)
    pg.click("#usermenu .umbtn")
    time.sleep(0.5)
    items = [t.strip() for t in pg.locator("#usermenu .umenu").locator("a, button").all_inner_texts()]
    check("no Render in the account menu", items == ["Export project", "Delete project…", "Settings", "Log out"], items)
    pg.evaluate("CLAD.nav.rotateBy(0.5, 0, 0, false)")
    cam = pg.evaluate("CLAD.camera.position.toArray()")
    with ctx.expect_page() as pi:
        pg.click("#toolsbtn")
        pg.click("#toolsmenu [data-t=render]")
    w = pi.value
    watch(w, "RENDER")
    w.set_viewport_size({"width": 1600, "height": 1000})
    ready(w)
    check("window opens at render.html#/<project>", w.url.endswith(f"/render.html#/{SLUG}"), w.url)
    got = w.evaluate("CLAD_RENDER.camera.position.toArray()")
    check("the viewer camera is taken over", max(abs(a - c) for a, c in zip(got, cam)) < 1e-3, f"{got} {cam}")
    heads = w.locator("#matlist .grow")
    check("parts are listed in the project's groups, folded like the parts tree",
          [t.split()[0] for t in heads.all_inner_texts()] == ["Fasteners", "Frame"] and w.locator("#matlist .mat").count() == 0,
          heads.all_inner_texts())
    for g in ("Fasteners", "Frame"):
        w.click(f'#matlist .grow[data-grp="{g}"]')
    check("a click unfolds a group", w.locator("#matlist .mat").count() == 2)
    check("preview is not blank", w.evaluate(PAINTED) > 0.03, w.evaluate(PAINTED))
    w.click('[data-v="iso"]')
    box = w.locator("#rc").bounding_box()
    w.mouse.move(box["x"] + 40, box["y"] + 40)
    w.mouse.down()
    w.mouse.move(box["x"] + 160, box["y"] + 90, steps=4)
    w.mouse.up()
    check("dragging turns the camera", "camera" in w.evaluate("CLAD_RENDER.settings().view") and w.is_visible("#recentre"))
    w.click("#recentre")
    check("fit to picture keeps the angle", "az" in w.evaluate("CLAD_RENDER.settings().view"))
    w.select_option("#what", "screw")
    w.wait_for_function("!CLAD_RENDER.S.loading && CLAD_RENDER.S.items.length === 1", timeout=20000)
    check("one part can be chosen", w.evaluate("CLAD_RENDER.settings().part") == "screw" and not w.is_visible("#s-explode"))
    w.select_option("#what", "")
    w.wait_for_function("!CLAD_RENDER.S.loading && CLAD_RENDER.S.items.length === 3", timeout=20000)
    w.click('[data-v="iso"]')

    # ---- looks
    for look in ("dark", "transparent", "light"):
        w.click(f"[data-look={look}]")
        time.sleep(0.8)
        check(f"{look}: preview not blank", w.evaluate(PAINTED) > 0.02, w.evaluate(PAINTED))
        w.screenshot(path=str(OUT / f"render-{look}.png"))

    # ---- materials
    w.click('#matlist .mat[data-part="screw"] .mathead')
    check("shared material is explained", "used 2 times" in w.inner_text('#matlist .mat[data-part="screw"]'))
    check("automatic is marked", w.inner_text('#matlist .mat[data-part="screw"] .tag').lower() == "auto")
    w.select_option('#matlist .mat[data-part="screw"] select', "brass")
    w.wait_for_selector('#matlist .mat[data-part="screw"] .tag.set', timeout=10000)
    saved = {m["part"]: m for m in api(f"/api/projects/{SLUG}/render-materials")}
    check("material saved on the server", saved["screw"]["preset"] == "brass" and saved["screw"]["source"] == "set", saved["screw"])
    w.reload()
    ready(w)
    check("material used again after reload", w.evaluate("CLAD_RENDER.S.mats.get('screw').preset") == "brass"
          and w.inner_text('#matlist .mat[data-part="screw"] .tag').lower() == "chosen")
    w.click('#matlist .mat[data-part="screw"] .mathead')
    w.screenshot(path=str(OUT / "render-material.png"))
    w.click('#matlist .mat[data-part="screw"] [data-reset]')
    w.wait_for_function("CLAD_RENDER.S.mats.get('screw').source !== 'set'", timeout=10000)
    check("reset returns to the automatic guess", w.evaluate("CLAD_RENDER.S.mats.get('screw').preset") == "steel")
    # a click on the model selects its part
    box = w.locator("#rc").bounding_box()
    w.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.55)
    got = w.evaluate("[...CLAD_RENDER.S.sel]")
    check("clicking the picture selects a part", got in (["base-plate"], ["screw"]), got)

    # ---- several parts at once
    row = '#matlist .mat[data-part="{}"] .mathead'
    sel = lambda: sorted(w.evaluate("[...CLAD_RENDER.S.sel]"))
    w.click(row.format("screw"))
    w.click(row.format("base-plate"), modifiers=["Control"])
    check("Ctrl+click adds a part", sel() == ["base-plate", "screw"], sel())
    w.click(row.format("base-plate"), modifiers=["Control"])
    check("Ctrl+click removes it again", sel() == ["screw"], sel())
    w.click(row.format("base-plate"), modifiers=["Shift"])
    check("Shift+click selects the range", sel() == ["base-plate", "screw"], sel())
    w.click(row.format("screw"))
    check("a plain click selects one", sel() == ["screw"], sel())
    w.click('#matlist .grow[data-grp="Frame"]', modifiers=["Control"])
    check("Ctrl+click on a group header selects the group", sel() == ["base-plate"], sel())
    w.click(row.format("screw"), modifiers=["Control"])
    check("one editor for both", w.locator(".matbody").count() == 1 and "2 parts" in w.inner_text("#matmulti"))
    check("different materials show as Mixed",
          w.evaluate("document.querySelector('#matmulti select').selectedOptions[0].text") == "Mixed"
          and "Colour: Mixed" in w.inner_text("#matmulti"), w.inner_text("#matmulti"))
    w.select_option("#matmulti select", "aluminium")
    w.wait_for_function("!CLAD_RENDER.S.saving && [...CLAD_RENDER.S.mats.values()].every(x => x.source === 'set')", timeout=10000)
    w.evaluate("""() => { const c = document.querySelector('#matmulti input[type=color]'); c.value = '#336699';
      c.dispatchEvent(new Event('input', {bubbles: true})); c.dispatchEvent(new Event('change', {bubbles: true})); }""")
    w.wait_for_function("!CLAD_RENDER.S.saving && [...CLAD_RENDER.S.mats.values()].every(x => x.set_color === '336699')", timeout=10000)
    w.screenshot(path=str(OUT / "render-multi.png"))
    w.reload()
    ready(w)
    saved = {m["part"]: (m["preset"], m["color"]) for m in api(f"/api/projects/{SLUG}/render-materials")}
    check("both saved and shown after a reload", saved == {"screw": ("aluminium", "#336699"), "base-plate": ("aluminium", "#336699")}
          and w.evaluate("[...CLAD_RENDER.S.mats.values()].every(x => x.preset === 'aluminium' && x.set_color === '336699')"), saved)
    w.click('#matlist .grow[data-grp="Fasteners"]', modifiers=["Control"])
    w.click(row.format("base-plate"), modifiers=["Control"])
    # one of the two saves fails: it is named, the other one is saved
    w.route("**/render-materials", lambda r: r.fulfill(status=500, json={"detail": "disk full"})
            if r.request.method == "PUT" and r.request.post_data_json["part"] == "screw" else r.fallback())
    w.click("#matmulti [data-reset]")
    w.wait_for_function("!CLAD_RENDER.S.saving && CLAD_RENDER.S.mats.get('base-plate').source !== 'set'", timeout=10000)
    check("a part that was not saved is named", "Not saved: screw" in w.inner_text("#toast"), w.inner_text("#toast"))
    w.unroute("**/render-materials")
    w.click("#matmulti [data-reset]")
    w.wait_for_function("!CLAD_RENDER.S.saving && CLAD_RENDER.S.mats.get('screw').source !== 'set'", timeout=10000)
    check("reset of several parts returns to automatic",
          all(m["source"] != "set" for m in api(f"/api/projects/{SLUG}/render-materials")))
    # Ctrl+click in the picture adds, a click on the background clears
    w.click(row.format("screw"))
    w.click(row.format("screw"))
    box = w.locator("#rc").bounding_box()
    w.keyboard.down("Control")
    w.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.55)
    w.keyboard.up("Control")
    check("Ctrl+click in the picture adds a part", len(sel()) == 1, sel())
    w.mouse.click(box["x"] + 8, box["y"] + 8)
    check("a click on the background clears", sel() == [], sel())

    # ---- progress and cancel
    w.select_option("#size", "large")
    w.click("[data-q=high]")
    w.click("#renderbtn")
    w.wait_for_selector(".res .acts [data-cancel]", timeout=15000)
    rid = w.evaluate("CLAD_RENDER.S.renders[0].id")
    w.wait_for_selector(f"{card(w, rid)} .prog", timeout=10000)
    w.wait_for_function(f"/sample \\d+ of \\d+|shadow/i.test(document.querySelector('.res[data-id=\"{rid}\"] .prog')?.textContent || '')",
                        timeout=120000)
    check("progress with samples", True)
    w.screenshot(path=str(OUT / "render-progress.png"))
    w.reload()
    ready(w)
    w.click("[data-tab=results]")
    check("progress is there after reopening", w.locator(f"{card(w, rid)} .prog").count() == 1)
    w.click(f"{card(w, rid)} [data-cancel]")
    w.wait_for_selector(f"{card(w, rid)} .st.cancelled", timeout=15000)
    check("cancel", True)

    # ---- a finished picture
    w.select_option("#size", "custom")
    w.fill("#cw", "320")
    w.fill("#ch", "200")
    w.locator("#ch").press("Tab")
    w.click("[data-q=draft]")
    w.click("#renderbtn")
    w.wait_for_function("CLAD_RENDER.S.renders.length > 1 && CLAD_RENDER.S.renders[0].status === 'done'", timeout=180000)
    rid = w.evaluate("CLAD_RENDER.S.renders[0].id")
    w.wait_for_function(f"document.querySelector('.res[data-id=\"{rid}\"] img')?.naturalWidth === 320", timeout=15000)
    check("result shown with thumbnail", True)
    with w.expect_download() as dl:
        w.click(f"{card(w, rid)} a[download]")
    check("download PNG", Path(dl.value.path()).read_bytes()[:4] == b"\x89PNG")
    time.sleep(2.5)
    n = w.evaluate("performance.getEntriesByType('resource').filter(e => e.name.endsWith('/renders')).length")
    time.sleep(2.5)
    check("no polling when nothing runs",
          w.evaluate("performance.getEntriesByType('resource').filter(e => e.name.endsWith('/renders')).length") == n)
    w.screenshot(path=str(OUT / "render-result.png"))

    # ---- a failed render shows the server's message (the engine's mesh is damaged; the preview uses its own copy)
    meshes = [(f, f.read_bytes()) for f in DATA.glob("projects/*/parts/*/v*/mesh.json")
              if int(f.parts[-3]) in [x["id"] for x in api(f"/api/projects/{SLUG}")["parts"]]]
    try:
        for f, _ in meshes:
            f.write_text("{}")
        w.click("#renderbtn")
        w.wait_for_function("CLAD_RENDER.S.renders[0].status === 'failed'", timeout=60000)
        check("the server's error is shown", "cannot be read" in w.inner_text(".res >> nth=0"), w.inner_text(".res >> nth=0"))
    finally:
        for f, raw in meshes:
            f.write_bytes(raw)
    w.screenshot(path=str(OUT / "render-failed.png"))
    before = len(api(f"/api/projects/{SLUG}/renders"))
    w.click(".res >> nth=0 >> [data-del]")
    time.sleep(1.5)
    check("delete", len(api(f"/api/projects/{SLUG}/renders")) == before - 1)

    w.set_viewport_size({"width": 1280, "height": 720})
    time.sleep(1.5)
    check("1280x720: Render button visible without scrolling",
          w.evaluate("document.querySelector('#renderbtn').getBoundingClientRect().bottom <= innerHeight"))
    w.screenshot(path=str(OUT / "render-720.png"))

    video(ctx)

    # ---- no engine: clear message, button off
    w.route("**/api/render-status", lambda r: r.fulfill(json={**api("/api/render-status"), "available": False,
                                                             "message": "Renders need the engine LuxCore (pyluxcore), which is not installed."}))
    w.reload()
    ready(w)
    check("missing engine: message and no Render", w.is_visible("#engine") and w.is_disabled("#renderbtn"))
    b.close()

check("no page errors", not errs, errs[:5])
print(f"{sum(results)}/{len(results)} passed")
raise SystemExit(0 if all(results) else 1)
