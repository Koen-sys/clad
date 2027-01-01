"""The project page's shortcuts do nothing while it is hidden (library), and still work after returning. Runs against a test server.
usage: tests/pw.sh tests/browser_keys_outside.py     env: CLAD_URL (default http://127.0.0.1:8860), CLAD_DATA, CLAD_WORK
Builds its own small project and deletes it at the end."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8860").rstrip("/")
assert not BASE.endswith(":8801"), "never run this against the live app"
NAME = f"keys-ui-{int(time.time())}"
ENV = {**os.environ, "CLAD_URL": BASE}
res, errs, writes = [], [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


def clad(*args):
    subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200)


def api(path, body=None):
    req = urllib.request.Request(BASE + path, data=body and json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def places():
    return [[i[k] for k in ("tx", "ty", "tz")] for i in api(f"/api/projects/{NAME}/assembly")["instances"]]


STATE = """() => ({ measure: CLAD.S.measure, mode: CLAD.S.mode, sel: CLAD.S.selInst, triad: CLAD.asmMove.triad, lasso: CLAD.lasso.armed,
  popup: !document.querySelector('#viewport .viewpop').hidden, tray: CladEditTray.isOpen() })"""

with sync_playwright() as p:
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "box.py").write_text("from build123d import *\npart = Box(30, 30, 10)\n")
    clad("part", "new", NAME, "box"); clad("build", NAME, str(tmp / "box.py"), "--part", "box", "-m", "test")
    for at in ("0,0,0", "60,0,0"):
        clad("asm", NAME, "add", "box", f"--at={at}")
    vid = api(f"/api/projects/{NAME}")["parts"][0]["latest"]["id"]
    cid = api(f"/api/projects/{NAME}/comments", {"version_id": vid, "text": "a note", "selections": []})["id"]
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_page(viewport={"width": 1500, "height": 850})
    pg.on("pageerror", lambda e: errs.append(str(e.stack or e)[:300]))
    pg.on("request", lambda r: writes.append(f"{r.method} {r.url}") if r.method != "GET" and ("/assembly" in r.url or "/comments" in r.url) else None)

    def ready():
        pg.wait_for_function("window.CLAD && CLAD.S.view === 'asm' && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        time.sleep(1.5)

    def press(*keys):
        for k in keys:
            pg.keyboard.press(k); time.sleep(0.4)

    def click_inst():          # select the moved instance with a plain click
        pg.mouse.click(*pg.evaluate("p => CLAD.toScreen(...p)", [moved[0][0], moved[0][1], moved[0][2] + 5])); time.sleep(0.5)

    try:
        pg.goto(f"{BASE}/#/{NAME}/assembly"); ready()
        start = places()
        x, y = pg.evaluate("p => CLAD.toScreen(...p)", [60, 0, 5])
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + 40, y + 10, steps=8); pg.mouse.up(); time.sleep(2)
        after = places()
        moved = [q for q, s in zip(after, start) if q != s]
        check("an instance was moved", len(moved) == 1, after)
        pg.evaluate("id => CladEditTray.open(id)", cid)
        pg.fill("#edtray .et-text", "unsaved words")
        check("setup: instance selected, edit tray open", pg.evaluate(STATE)["sel"] is not None and pg.evaluate(STATE)["tray"], pg.evaluate(STATE))

        pg.evaluate("location.hash = '#/library'"); pg.wait_for_selector("#lib:not([hidden])"); time.sleep(1)
        pg.evaluate("() => { document.activeElement.blur(); window.__eaten = []; addEventListener('keydown', e => { if (e.defaultPrevented) __eaten.push(e.key); }); }")
        before = pg.evaluate(STATE); writes.clear()
        press("Escape", "Escape")          # the first one used to be eaten by the edit tray (closing it unasked)
        check("library: Esc throws nothing (in-app)", not errs, errs[:2])
        press("m", "t", "l", "Space", "ArrowLeft", "3", "Control+z")
        time.sleep(1)
        now = pg.evaluate(STATE)
        check("library: no page errors", not errs, errs[:3])
        check("library: measure stays off", now["measure"] is False, now)
        check("library: mode, selection, triad, lasso, view popup, edit tray untouched", now == before, (before, now))
        check("library: no key is swallowed", not pg.evaluate("__eaten"), pg.evaluate("__eaten"))
        check("library: no write request, nothing moved", not writes and places() == after, writes)

        errs.clear()
        pg.goto("about:blank"); pg.goto(f"{BASE}/#/library"); pg.wait_for_selector("#lib:not([hidden])"); time.sleep(1.5)
        press("Escape", "m", "t", "Control+z")
        check("fresh load on the library: no errors", not errs, errs[:3])

        # same page again, in-app: project -> library -> project keeps the undo history
        pg.goto("about:blank"); pg.goto(f"{BASE}/#/{NAME}/assembly"); ready()
        start = places()
        x, y = pg.evaluate("p => CLAD.toScreen(...p)", [moved[0][0], moved[0][1], moved[0][2] + 5])
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + 40, y + 10, steps=8); pg.mouse.up(); time.sleep(2)
        after = places()
        moved = [q for q, s in zip(after, start) if q != s]
        check("moved again", len(moved) == 1, after)
        pg.evaluate("location.hash = '#/library'"); pg.wait_for_selector("#lib:not([hidden])"); time.sleep(1)
        press("Escape", "Control+z")
        errs.clear()
        pg.evaluate(f"location.hash = '#/{NAME}/assembly'"); ready()
        pg.evaluate("document.activeElement.blur()")
        click_inst()
        check("back: an instance is selected", pg.evaluate(STATE)["sel"] is not None)
        press("t")
        check("back: T shows the triad", pg.evaluate(STATE)["triad"])
        press("t", "Escape")
        check("back: Esc clears the selection", pg.evaluate(STATE)["sel"] is None, pg.evaluate(STATE))
        press("m")
        check("back: M turns measure on", pg.evaluate(STATE)["measure"])
        press("m")
        check("back: M turns it off", not pg.evaluate(STATE)["measure"])
        press("Control+z"); time.sleep(1.5)
        check("back: Ctrl+Z undoes the move", places() == start, (places(), start))
        check("back: no page errors", not errs, errs[:3])
    finally:
        b.close()
        clad("delete", NAME, "--yes")

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
