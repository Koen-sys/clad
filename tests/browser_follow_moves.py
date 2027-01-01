"""Headless check that what belongs to a place in the assembly does not stay behind when a component moves (drag, agent move):
comment pins, the coordinates on a selection chip, measurements, the interference check and its red box; and that the check of one
project is not shown in another.
usage: python tests/browser_follow_moves.py          env: CLAD_URL (default: starts its own server on port 8858)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8858")
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {"base": (H + "part = Box(120, 30, 10, align=MIN)\n", [0, 0, 0]), "slide": (H + "part = Box(20, 20, 20, align=MIN)\n", [-30, 0, 10])}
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-follow-"))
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
    slug = api("/api/projects", "POST", {"name": f"follow-{int(time.time())}"})["slug"]
    ids = {}
    for part, (src, at) in PARTS.items():
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        v = api(f"/api/projects/{slug}/parts/{part}/versions", "POST", {"source": src, "message": "test"})
        if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
        ids[part] = api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": part, "at": at})["id"]
    for i in api(f"/api/projects/{slug}")["assembly"]["instances"]:      # the first build places its part by itself
        if i["id"] not in ids.values(): api(f"/api/projects/{slug}/assembly/instances/{i['id']}", "DELETE")
    return slug, ids


# distance (px) between the pin and the place it belongs to (world point)
PIN = """p => { const e = document.querySelector('#pins .pin'); if (!e) return 1e9; const r = e.getBoundingClientRect(), q = CLAD.toScreen(...p);
  return Math.hypot(parseFloat(e.style.left) + document.querySelector('#pins').getBoundingClientRect().left - q[0],
                    parseFloat(e.style.top) + document.querySelector('#pins').getBoundingClientRect().top - q[1]); }"""

proc, tmp = start_server()
try:
    slug, ids = make(); sid = ids["slide"]
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length === 2", timeout=40000); pg.wait_for_timeout(700)
        pg.evaluate("CLAD.nav.setView('iso', {animate:false})"); pg.wait_for_timeout(300)
        px = lambda q: pg.evaluate("p => CLAD.toScreen(...p)", q)
        click = lambda q: (pg.mouse.move(*px(q)), pg.mouse.click(*px(q)), pg.wait_for_timeout(250))
        move = lambda x: (api(f"/api/projects/{slug}/assembly/instances/{sid}", "PATCH", {"tx": x}),
                          pg.wait_for_function("([i, x]) => Math.abs(CLAD.instRec(i).group.matrix.elements[12] - x) < 0.01", arg=[sid, x], timeout=20000),
                          pg.wait_for_timeout(400))
        labels = lambda: pg.evaluate("[...document.querySelectorAll('#dims .dl3')].length")

        pg.click("#modes [data-mode=point]"); click([-30, 0, 30])
        pg.click("#tabs [data-tab=comments]"); pg.fill("#ctext", "here"); pg.press("#ctext", "Enter")
        pg.wait_for_selector("#pins .pin", timeout=20000); pg.wait_for_timeout(400)
        pg.evaluate("document.activeElement?.blur()")
        check("pin on the picked point", pg.evaluate(PIN, [-30, 0, 30]) < 3)
        move(-45)
        check("pin follows a moved component", pg.evaluate(PIN, [-45, 0, 30]) < 3, pg.evaluate(PIN, [-45, 0, 30]))

        click([-45, 0, 30])
        before = pg.inner_text("#selchips")
        move(-30)
        after = pg.inner_text("#selchips")
        check("chip shows where the picked point is now", "(-45, 0, 30)" in before and "(-30, 0, 30)" in after, [before, after])
        pin = pg.evaluate(PIN, [-30, 0, 30])
        gx, gy = px([-30, 0, 30]); ex, ey = px([-15, 0, 30])
        pg.mouse.move(gx, gy); pg.mouse.down()
        for k in range(1, 7): pg.mouse.move(gx + (ex - gx) * k / 6, gy + (ey - gy) * k / 6); pg.wait_for_timeout(60)
        pg.wait_for_timeout(300)
        at = pg.evaluate("i => [...CLAD.instRec(i).group.matrixWorld.elements.slice(12, 15)]", sid)
        off = pg.evaluate(PIN, [at[0], at[1], at[2] + 20])
        check("pin follows during the drag", at[0] > -25 and off < 3, [at, off, pin])
        pg.mouse.up(); pg.wait_for_timeout(900)
        pg.keyboard.press("Control+z"); pg.wait_for_timeout(900)

        pg.evaluate("document.activeElement?.blur(); CLAD.S.selection = []; CLAD.paint()")
        pg.click("#modes [data-mode=face]"); pg.keyboard.press("m")
        click([-30, 0, 30]); click([30, 0, 10]); pg.wait_for_selector("#dims .dl3", timeout=20000)
        check("measured", labels() == 1)
        api(f"/api/projects/{slug}/assembly/instances/{sid}", "PATCH", {"visible": True}); pg.wait_for_timeout(3500)
        check("measurement stays while nothing moves", labels() == 1)
        move(-45)
        check("measurement of a moved component is gone", labels() == 0 and not pg.is_visible("#measpanel"), labels())
        pg.keyboard.press("m")

        red = lambda: pg.locator("#icheck .lvl.error").count()
        pg.click("#runcheck"); pg.wait_for_selector("#icheck .lvl.warn, #icheck .lvl.ok, #icheck .lvl.error", timeout=60000)
        check("check: no interference", red() == 0, pg.inner_text("#icheck"))
        api(f"/api/projects/{slug}/assembly/instances/{sid}", "PATCH", {"tz": 5})
        pg.wait_for_function("document.querySelector('#icheck .lvl.error')", timeout=30000)
        pg.click("#icheck li[data-k]"); pg.wait_for_timeout(300)
        api(f"/api/projects/{slug}/assembly/instances/{sid}", "PATCH", {"tz": 10}); pg.wait_for_timeout(5000)
        box = pg.evaluate("CLAD.scene.children.flatMap(o => o.children).filter(o => o.isLineSegments && o.material.color?.getHex() === 0xdc2626).length")
        check("check is renewed after a move: no stale overlap and no red box", red() == 0 and box == 0, [pg.inner_text("#icheck"), box])

        # a slow check (large assembly): never two at once, and what moved meanwhile is checked once more
        pg.evaluate("""() => { const f = window.fetch, r = window.RUNS = { now: 0, most: 0, all: 0 };
            window.fetch = async (u, ...a) => { if (!String(u).includes('/assembly/check')) return f(u, ...a);
                r.all++; r.most = Math.max(r.most, ++r.now); try { await new Promise(x => setTimeout(x, 4000)); return await f(u, ...a); } finally { r.now--; } }; }""")
        pg.click("#runcheck"); pg.wait_for_timeout(300)
        for z in (11, 12, 5): move(-45 if z != 5 else -44); api(f"/api/projects/{slug}/assembly/instances/{sid}", "PATCH", {"tz": z}); pg.wait_for_timeout(300)
        pg.wait_for_function("RUNS.now === 0 && document.querySelector('#icheck .lvl.error')", timeout=40000); pg.wait_for_timeout(500)
        runs = pg.evaluate("RUNS")
        check("slow check: one at a time, ends with the last position", runs["most"] == 1 and runs["now"] == 0 and runs["all"] <= 3 and red() == 1, [runs, red()])

        other = api("/api/projects", "POST", {"name": f"follow-other-{int(time.time())}"})["slug"]
        for n in ("a", "b"): api(f"/api/projects/{other}/parts", "POST", {"name": n})
        pg.evaluate("s => location.hash = `#/${s}/assembly`", other); pg.wait_for_timeout(2000)
        check("another project does not show this check", pg.inner_text("#icheck").strip() == "Not run yet", pg.inner_text("#icheck"))
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
