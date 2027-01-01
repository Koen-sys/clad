"""Headless check of the quiet screens: what a user sees is short and plain, the detail stays reachable, and the 3D view
stays large in a narrow window.
usage: python tests/browser_usability.py    env: CLAD_URL (default: starts its own server on port 8860)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8860")
PART = "from build123d import *\npart = Box(60, 40, 10, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Pos(15, 0, 0) * Cylinder(2.5, 30)\n"
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-usability-"))
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
           "CLAD_LIBRARY_SEED": "0", "LD_LIBRARY_PATH": f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"}
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port",
                             BASE.rsplit(":", 1)[1]], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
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


def make():
    slug = api("/api/projects", "POST", {"name": f"usability-{int(time.time())}"})["slug"]
    for part in ("plate", "lid"):
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        v = api(f"/api/projects/{slug}/parts/{part}/versions", "POST", {"source": PART, "message": "test"})
        if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
    for i in api(f"/api/projects/{slug}")["assembly"]["instances"]:      # the first build places its part by itself
        api(f"/api/projects/{slug}/assembly/instances/{i['id']}", "DELETE")
    for k, part in enumerate(("plate", "lid")):
        api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": part, "at": [0, 0, 20 * k]})
    for i in range(5):
        api(f"/api/projects/{slug}/sims", "POST", {"part": "plate", "name": f"study {i}", "type": "static"})
    return slug


# ------------------------------------------------------------------ checks (each takes the page, on the assembly)
def layout(pg, slug):
    for w, least in ((900, 370), (1300, 680)):
        pg.set_viewport_size({"width": w, "height": 800}); pg.wait_for_timeout(500)
        box = pg.evaluate("[document.querySelector('#viewport').clientWidth, document.querySelector('#toolbar').offsetHeight]")
        pg.evaluate("CLAD.nav.setView('iso', {animate:false})"); pg.wait_for_timeout(200)
        xs = pg.evaluate("[-30, 30].flatMap(x => [-20, 20].flatMap(y => [0, 30].map(z => { const r = document.querySelector('#c').getBoundingClientRect(); return (CLAD.toScreen(x, y, z)[0] - r.left) / r.width; })))")
        check(f"{w} px: the model's sides stay in the view", min(xs) >= 0 and max(xs) <= 1, (min(xs), max(xs)))
        check(f"{w} px: the 3D view is at least {least} px wide and the toolbar at most 130 px high", box[0] >= least and box[1] <= 130, box)


def sims(pg, slug):
    pg.wait_for_selector("#simsec-asm .simmore", timeout=30000)
    rows = pg.locator("#simsec-asm .simrow")
    check("three studies shown, the rest behind a button", rows.count() == 3 and pg.inner_text("#simsec-asm .simmore") == "+2 more", rows.count())
    check("a row says only what matters, the rest is in its tooltip",
          "not run" in rows.first.inner_text() and "static" not in rows.first.inner_text() and "static" in rows.first.get_attribute("title"), rows.first.inner_text())
    pg.click("#simsec-asm .simmore"); pg.wait_for_timeout(600)
    check("all studies after the button", rows.count() == 5, rows.count())


def pick_top(pg):
    pg.evaluate("CLAD.nav.setView('iso', {animate:false})"); pg.wait_for_timeout(300)
    x, y = pg.evaluate("CLAD.toScreen(-15, 5, 30)")                    # the lid's top face
    pg.mouse.move(x, y); pg.wait_for_timeout(200); pg.mouse.click(x, y); pg.wait_for_timeout(300)


def words(pg, slug):
    pick_top(pg)
    pg.click("[data-tab=comments]"); chip = pg.inner_text("#selchips .chip")
    check("the selection is named in plain words, without face numbers", "Flat face" in chip and "#" not in chip, chip)
    pg.click("[data-tab=chat]")
    pg.click("#measbtn"); pick_top(pg)
    title = pg.inner_text("#measpanel b")
    check("the measure panel has a plain title", title == "Face", title)
    pg.click("#measbtn"); pick_top(pg)
    pg.fill("#mtext", f"what is this {time.time()}"); pg.click("#msend")
    pg.wait_for_selector("#msgs .msg.user .chip", timeout=15000)
    chip, full = pg.inner_text("#msgs .msg.user .chip"), pg.get_attribute("#msgs .msg.user .chip", "title")
    check("the chip in the chat too; the full description is its tooltip", "#" not in chip and "#" in full, (chip, full))
    m = api(f"/api/projects/{slug}/messages")[-1]
    check("the Designer still gets the face number", "face #" in " ".join(m["description"]), m["description"])
    foot = pg.locator("#msgs .msg.user .tm").last
    check("own message: just the time, the version in its tooltip", "user" not in foot.inner_text() and " v" not in foot.inner_text()
          and foot.get_attribute("title") == "v1", (foot.inner_text(), foot.get_attribute("title")))


def quiet(pg, slug):
    check("no standing hint line under the viewer", pg.inner_text("#hint").strip() == "", pg.inner_text("#hint"))
    pg.click(".navhelp-btn")
    help = pg.inner_text(".navhelp")
    check("what it said is under the ? button", all(w in help for w in ("Lasso", "Double-click", "Drag a part", "Ctrl+Z")), help)
    pg.click(".navhelp-btn"); pg.click("#measbtn")
    check("measure keeps one short line", pg.inner_text("#hint") == "Click two things to measure", pg.inner_text("#hint"))
    pg.click("#measbtn")
    pg.click("[data-tab=comments]")
    got = [pg.get_attribute("#ctext", "placeholder"), pg.get_attribute("#mtext", "placeholder"), pg.inner_text("#selchips"), pg.inner_text("#edits .ed-drafts")]
    check("short labels in the edit and chat boxes", got[:3] == ["What should change?", "Message the Designer…", "Whole part"] and "collected" not in got[3], got)


def facts(pg, slug):
    pg.goto(f"{BASE}/#/{slug}/part/lid"); pg.wait_for_selector("#stats span", timeout=30000)
    t = pg.inner_text("#stats")
    check("the part facts name no face and edge counts; they are in the tooltip",
          "Faces" not in t and "Size" in t and "faces" in pg.get_attribute("#stats", "title"), t)
    one = api("/api/projects", "POST", {"name": f"single-{int(time.time())}"})["slug"]
    api(f"/api/projects/{one}/parts", "POST", {"name": "block"})
    api(f"/api/projects/{one}/parts/block/versions", "POST", {"source": PART, "message": "test"})
    for i in api(f"/api/projects/{one}")["assembly"]["instances"]:
        api(f"/api/projects/{one}/assembly/instances/{i['id']}", "DELETE")
    pg.goto(f"{BASE}/#/"); pg.wait_for_selector(f"#projlist >> text=single-", timeout=30000); pg.click("#projlist >> text=single-")
    pg.wait_for_selector("#hmain .tile", timeout=15000); pg.wait_for_timeout(300)
    t = pg.inner_text("#hmain")
    check("a single part with no assembly is not called 'not placed' or '0 placed'", "placed" not in t, t)


def changes(pg, slug):
    pg.goto(f"{BASE}/#/{slug}/part/plate"); pg.wait_for_function("window.CladLive && CladLive.ok", timeout=30000)
    api(f"/api/projects/{slug}/parts/plate/versions", "POST", {"source": PART.replace("60, 40, 10", "64, 40, 10"), "message": "4 mm wider"})
    pg.click("#livetoast .wc", timeout=30000); pg.wait_for_selector("#diffpanel summary", timeout=15000)
    t = pg.inner_text("#diffpanel")
    check("What changed: the words first, no file name, the code folded",
          "4 mm wider" in t and "part.py" not in t and "Box(" not in t and "Code" in t, t)
    pg.click("#diffpanel summary")
    check("the code is one click away", "Box(64" in pg.inner_text("#diffpanel"), pg.inner_text("#diffpanel"))


def menus(pg, slug):
    pg.click("#toolsbtn")
    heads = pg.evaluate("[...document.querySelectorAll('#toolsmenu [role=group] > div')].map(e => [e.textContent, e.scrollWidth <= e.clientWidth, Math.round(e.getBoundingClientRect().height)])")
    check("the Tools headings are whole (not squeezed into a picture box)", [h[0] for h in heads] == ["Simulations", "Check", "Images"] and all(h[1] and h[2] < 30 for h in heads), heads)
    pg.goto(f"{BASE}/#/library"); pg.wait_for_selector("#libq", timeout=30000); pg.wait_for_timeout(500)
    check("the library has no explanation paragraph", pg.locator(".libsub").count() == 0)


CHECKS = [layout, sims, words, quiet, facts, changes, menus]

proc, tmp = start_server()
try:
    slug = make()
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for fn in CHECKS:
            pg = b.new_page(viewport={"width": 1300, "height": 800})
            pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
            pg.goto(f"{BASE}/#/{slug}/assembly")
            pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length === 2", timeout=40000); pg.wait_for_timeout(700)
            fn(pg, slug); pg.close()
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
