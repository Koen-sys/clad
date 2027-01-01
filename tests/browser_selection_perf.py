"""Headless check of the selection drawing costs: nothing is redrawn while nothing changes (also with a selection and with the
section on), a hover change builds no new shader program, and a selected part's outline is drawn as before.
usage: python tests/browser_selection_perf.py            env: CLAD_URL (default: starts its own server on port 8860)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8860")
assert not BASE.endswith(":8801"), "never run this against the live app"
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-selperf-"))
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


def drawn(pg, seconds=5):
    pg.wait_for_timeout(1500)
    a = pg.evaluate("CLAD_FRAMES.drawn"); pg.wait_for_timeout(seconds * 1000)
    return pg.evaluate("CLAD_FRAMES.drawn") - a


proc, tmp = start_server()
try:
    slug = api("/api/projects", "POST", {"name": f"selperf-{int(time.time())}"})["slug"]
    api(f"/api/projects/{slug}/parts", "POST", {"name": "a"})
    api(f"/api/projects/{slug}/parts/a/versions", "POST", {"source": "from build123d import *\npart = Box(20, 20, 10) - Cylinder(3, 30)\n", "message": "t"})
    api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": "a", "at": [40, 0, 0]})
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 900, "height": 600})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.add_init_script("window.LINKS = 0; { const o = WebGL2RenderingContext.prototype.linkProgram;"
                           " WebGL2RenderingContext.prototype.linkProgram = function (p) { LINKS++; return o.call(this, p); }; }")
        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length >= 1", timeout=40000); pg.wait_for_timeout(1000)
        inst = "CLAD.shownMeshes()[0].inst"
        pick = lambda js: pg.evaluate(f"CLAD.S.hover = null; CLAD.S.selection = {js}; CLAD.paint()")
        for name, js in (("nothing", "[]"), ("a face", f"[{{kind:'face', id:0, inst:{inst}}}]"), ("a part", f"[{{kind:'part', inst:{inst}}}]")):
            pick(js)
            n = drawn(pg)
            check(f"{name} selected: only the safety redraw while idle", n <= 7, f"{n} frames in 5 s")
        pick("[]"); pg.click("#secbtn"); n = drawn(pg); pg.click("#secbtn")
        check("section on: only the safety redraw while idle", n <= 7, f"{n} frames in 5 s")

        # the outline of a selected part holds every feature edge segment, also when painted a second time
        want = pg.evaluate("CLAD.shownMeshes()[0].mesh.edges.reduce((s, e) => s + e.points.length - 1, 0)")
        for turn in ("first", "second"):
            pick(f"[{{kind:'part', inst:{inst}}}]")
            got = pg.evaluate("CLAD.overlay.items.map(o => o.isLineSegments2 ? o.geometry.attributes.instanceStart.count : 0).reduce((a, b) => a + b, 0)")
            check(f"selected part, {turn} paint: outline has all {want} segments", got == want, got)

        hover = lambda i: pick("[]") if i % 2 else pg.evaluate(f"CLAD.S.selection = []; CLAD.S.hover = {{kind:'face', id:0, inst:{inst}}}; CLAD.paint()")
        for i in range(4): hover(i); pg.wait_for_timeout(200)      # both kinds of material have been drawn once
        before = pg.evaluate("LINKS")
        for i in range(8): hover(i); pg.wait_for_timeout(200)
        n = pg.evaluate("LINKS") - before
        check("hover changes build no new shader program", n == 0, f"{n} linked")
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
