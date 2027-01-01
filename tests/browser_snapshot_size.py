"""Headless check of chat snapshots on a dense screen: what is sent is at most 1280 px, the chat loads a small copy, and a click
shows the full one.
usage: python tests/browser_snapshot_size.py     env: CLAD_URL (default: starts its own server on port 8863)"""
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8863")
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-snapsize-"))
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


proc, tmp = start_server()
try:
    slug = api("/api/projects", "POST", {"name": f"snapsize-{int(time.time())}"})["slug"]
    api(f"/api/projects/{slug}/versions", "POST", {"source": "from build123d import *\npart = Box(40, 30, 10)\n", "message": "t"})
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800}, device_scale_factor=2)
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.goto(f"{BASE}/#/{slug}/part/{api(f'/api/projects/{slug}')['parts'][0]['slug']}")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length === 1", timeout=40000); pg.wait_for_timeout(1000)
        canvas = pg.evaluate("[CLAD.renderer.domElement.width, CLAD.renderer.domElement.height]")
        pg.evaluate("CLAD.S.selection = [{kind: 'face', id: 0, point: [20, 0, 5]}]")
        pg.locator("[data-tab=chat]").first.click()
        pg.fill("#mtext", "this face"); pg.click("#msend")
        pg.wait_for_function("document.querySelector('#msgs .msg img')?.naturalWidth > 0", timeout=30000)
        shown = pg.evaluate("(i => [i.naturalWidth, i.naturalHeight])(document.querySelector('#msgs .msg img'))")
        check("the chat shows a small copy", max(shown) == 800, shown)
        pg.click("#msgs .msg img")
        pg.wait_for_function("document.querySelector('#lightbox img').naturalWidth > 800", timeout=30000)
        full = pg.evaluate("(i => [i.naturalWidth, i.naturalHeight])(document.querySelector('#lightbox img'))")
        check("a click shows the full picture, at most 1280 px", max(full) == 1280 < max(canvas), f"{full} of a {canvas} canvas")
        check("same shape as the view", abs(full[0] / full[1] - canvas[0] / canvas[1]) < 0.01, f"{full} {canvas}")
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
