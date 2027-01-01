"""Headless check of assembly guides (contract 50): the chat card, the step player, Close, reduced motion, delete.
usage: python tests/browser_guides.py [screens dir]     env: CLAD_URL (default: starts its own server on port 8858)
Builds its own small project; the server it starts uses a throwaway data dir under TMPDIR."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8858")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots")
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {"base": H + "part = Box(60, 60, 10, align=MIN) - Cylinder(1.5, 10, align=MIN)\n",
         "plate": H + "part = Box(30, 16, 4, align=MIN)\n",
         "screw": H + "part = Cylinder(1.5, 10, align=MIN) + Pos(0, 0, 10) * Cylinder(3, 3, align=MIN)\n",
         "other": H + "part = Box(20, 20, 20, align=MIN)\n"}
INSTS = [("base", (0, 0, 0)), ("plate", (0, 18, 10)), ("screw", (0, 0, 0)), ("other", (90, 0, 0))]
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-guides-ui-"))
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


def make_guide():
    slug = api("/api/projects", "POST", {"name": f"guides-ui-{int(time.time())}"})["slug"]
    ids = {}
    for part, src in PARTS.items():
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        api(f"/api/projects/{slug}/parts/{part}/versions", "POST", {"source": src, "message": "test"})
    for part, at in INSTS:
        ids[part] = api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": part, "at": list(at)})["id"]
    g = api(f"/api/projects/{slug}/guides", "POST", {"title": "Fit the plate", "instances": [ids["base"], ids["plate"], ids["screw"]], "steps": [
        {"text": "Put the base down", "add": [ids["base"]]},
        {"text": "Set the plate on the base", "add": [ids["plate"]], "move": {"from": [0, 0, 30]}},
        {"text": "Tighten the screw", "fasteners": [{"inst": ids["screw"], "tool": "2.5 mm hex key", "torque": "1.2 Nm"}],
         "move": {"inst": ids["screw"], "from": [0, 0, 25]}, "rotate": {"deg": 180, "axis": [0, 0, 1]}}]})
    return slug, ids, g["id"]


OUT.mkdir(parents=True, exist_ok=True)
proc, tmp = start_server()
try:
    slug, ids, gid = make_guide()
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def context(**kw):
            c = b.new_context(viewport={"width": 1300, "height": 800}, **kw)

            def watch(page):
                page.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
                page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
                page.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))
            c.on("page", watch)
            return c

        def open_(c):
            pg = c.new_page()
            pg.goto(f"{BASE}/#/{slug}/assembly")
            pg.wait_for_function(f"window.CLAD && CLAD.shownMeshes().length === {len(INSTS)} && document.querySelector('#msgs .gcard')", timeout=40000)
            pg.wait_for_timeout(1200)
            return pg

        STATE = """() => Object.fromEntries(CLAD.asmRecs.map(r => { const m = r.group.matrix.elements, n = r.M.elements;
            return [r.inst.id, { visible: r.group.visible, faint: r.mesh3.material.transparent, off: [m[12] - n[12], m[13] - n[13], m[14] - n[14]],
                turned: Math.abs(m[0] - n[0]) + Math.abs(m[1] - n[1]) }]; }))"""
        CAM = "() => ({ p: CLAD.camera.position.toArray(), t: CLAD.nav.target.toArray() })"
        state = lambda pg: {int(k): v for k, v in pg.evaluate(STATE).items()}
        at_rest = lambda s: all(abs(x) < 1e-6 for v in s for x in s[v]["off"]) and all(s[v]["turned"] < 1e-6 for v in s)
        near = lambda a, c: all(abs(x - y) < 1e-3 for x, y in zip(a["p"] + a["t"], c["p"] + c["t"]))
        step = lambda pg: pg.text_content("#gbar .gstep")
        base, plate, screw, other = (ids[x] for x in ("base", "plate", "screw", "other"))

        c = context()
        pg = open_(c)
        check("card: title, steps, Show", pg.text_content("#msgs .gcard .mt") == "Fit the plate" and pg.text_content("#msgs .gcard .gsteps") == "3 steps")
        pg.screenshot(path=str(OUT / "guide-0-card.png"))
        pg.evaluate("CLAD.setView('front')"); pg.wait_for_timeout(600)
        cam0 = pg.evaluate(CAM)
        pg.click("#msgs .gcard .gshow")
        pg.wait_for_selector("#gbar:not([hidden])")
        s = state(pg)
        check("step 1: only the base of the guide shows", s[base]["visible"] and not s[plate]["visible"] and not s[screw]["visible"] and not s[other]["visible"], s)
        check("step 1/3 in the bar", step(pg) == "Step 1/3", step(pg))
        check("Show starts playing", pg.evaluate("CLAD.guide.playing") and pg.get_attribute("#gbar [data-a=auto]", "aria-label") == "Pause")
        pg.wait_for_timeout(1100)
        pg.click("#gbar [data-a=next]")
        pg.wait_for_timeout(100)
        s = state(pg)
        check("step 2: the plate is on its way", 1 < s[plate]["off"][2] <= 30, s[plate])
        pg.wait_for_timeout(1300)
        s = state(pg)
        check("step 2: ends at the assembled pose", at_rest(s) and s[plate]["visible"] and s[base]["visible"] and not s[screw]["visible"], s)
        pg.screenshot(path=str(OUT / "guide-2.png"))
        pg.keyboard.press("ArrowRight")
        pg.wait_for_timeout(150)
        s = state(pg)
        check("arrow key: step 3, screw moving and turning", step(pg) == "Step 3/3" and s[screw]["off"][2] > 1 and s[screw]["turned"] > 0.01, s[screw])
        pg.screenshot(path=str(OUT / "guide-3-moving.png"))
        pg.wait_for_timeout(1300)
        check("step 3: assembled", at_rest(state(pg)))
        check("tools in the bar", "2.5 mm hex key, 1.2 Nm" in pg.text_content("#gbar .ginfo"), pg.text_content("#gbar .ginfo"))
        pg.screenshot(path=str(OUT / "guide-3.png"))
        pg.click("#gbar .gtext")
        pg.wait_for_timeout(100)
        check("click on the text replays", state(pg)[screw]["off"][2] > 1)
        pg.wait_for_timeout(1100)
        pg.keyboard.press("ArrowLeft"); pg.wait_for_timeout(1200)
        s = state(pg)
        check("arrow back: step 2, screw hidden", step(pg) == "Step 2/3" and not s[screw]["visible"] and at_rest(s), s)
        frames = pg.evaluate("CLAD_FRAMES.drawn"); pg.wait_for_timeout(2200)
        check("nothing is redrawn while a step stands still", pg.evaluate("CLAD_FRAMES.drawn") - frames <= 3, pg.evaluate("CLAD_FRAMES.drawn") - frames)
        pg.click("#gbar [data-a=close]")
        pg.wait_for_timeout(1200)
        s = state(pg)
        check("Close: every part back, opaque, in place", all(v["visible"] and not v["faint"] for v in s.values()) and at_rest(s), s)
        check("Close: the view is restored", near(pg.evaluate(CAM), cam0), [pg.evaluate(CAM), cam0])
        check("Close: the bar is gone", pg.is_hidden("#gbar"))

        # autoplay: on by itself to the next step; a step by hand stops it; Play goes on
        pg.click("#msgs .gcard .gshow"); pg.wait_for_selector("#gbar:not([hidden])")
        pg.wait_for_function("document.querySelector('#gbar .gstep').textContent === 'Step 2/3'", timeout=9000)
        check("autoplay goes to step 2 by itself", pg.evaluate("CLAD.guide.playing"))
        pg.keyboard.press("ArrowLeft"); pg.wait_for_timeout(100)
        check("a step by hand stops autoplay", step(pg) == "Step 1/3" and not pg.evaluate("CLAD.guide.playing")
              and pg.get_attribute("#gbar [data-a=auto]", "aria-label") == "Play")
        pg.wait_for_timeout(5500)
        check("stopped: it stays on step 1", step(pg) == "Step 1/3")
        pg.click("#gbar [data-a=auto]")
        pg.wait_for_function("document.querySelector('#gbar .gstep').textContent === 'Step 3/3'", timeout=16000)
        pg.wait_for_timeout(300)
        check("Play: goes on to the end and stops there", not pg.evaluate("CLAD.guide.playing"))
        pg.click("#gbar [data-a=close]"); pg.wait_for_timeout(600)

        # a rebuild while the guide is open: the guide stays
        pg.click("#msgs .gcard .gshow"); pg.wait_for_selector("#gbar:not([hidden])")
        pg.click("#gbar [data-a=next]"); pg.wait_for_timeout(1000)
        api(f"/api/projects/{slug}/parts/plate/versions", "POST", {"source": H + "part = Box(34, 16, 4, align=MIN)\n", "message": "wider"})
        pg.wait_for_timeout(5000)
        s = state(pg)
        check("after a rebuild the step still shows the same parts", s[plate]["visible"] and not s[screw]["visible"] and not s[other]["visible"] and at_rest(s), s)
        # an instance that is gone
        api(f"/api/projects/{slug}/assembly/instances/{screw}", "DELETE")
        pg.click("#gbar [data-a=close]"); pg.click("#msgs .gcard .gshow"); pg.wait_for_selector("#gbar:not([hidden])")
        pg.click("#gbar [data-a=next]"); pg.click("#gbar [data-a=next]"); pg.wait_for_timeout(500)
        check("a removed instance shows as missing", "Part missing" in pg.text_content("#gbar .ginfo"))
        pg.click("#gbar [data-a=close]")
        c.close()

        c = context(reduced_motion="reduce")
        pg = c.new_page()
        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function("window.CLAD && document.querySelector('#msgs .gcard')", timeout=40000)
        pg.wait_for_timeout(1500)
        pg.click("#msgs .gcard .gshow"); pg.wait_for_selector("#gbar:not([hidden])")
        pg.click("#gbar [data-a=next]")
        pg.wait_for_timeout(60)
        check("reduced motion: the parts are in place at once", at_rest(state(pg)) and not pg.evaluate("CLAD.guide.moving"))
        pg.click("#gbar [data-a=close]")
        pg.click("#msgs .gcard .gmore"); pg.click(".gmenu button")
        pg.wait_for_function("!document.querySelector('#msgs .gcard')", timeout=10000)
        check("Delete from the card menu", api(f"/api/projects/{slug}/guides") == [])
        check("no page errors", not errs, errs[:5])
        b.close()
finally:
    if errs:
        print("page errors:", errs[:8], flush=True)
    if proc:
        proc.terminate(); proc.wait(20)
        shutil.rmtree(tmp, ignore_errors=True)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
