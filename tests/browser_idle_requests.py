"""Headless check that an open, idle page does no needless work: the assembly view does not ask for the part list again and
again (for the Generative design section, which only Part view shows), the start page draws no 3D frames, and both still
work when they are opened again.
usage: python tests/browser_idle_requests.py            env: CLAD_URL (default: starts its own server on port 8861)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8861")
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-idlereq-"))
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
    slug = api("/api/projects", "POST", {"name": f"idlereq-{int(time.time())}"})["slug"]
    for name, x in (("a", 20), ("b", 12)):
        api(f"/api/projects/{slug}/parts", "POST", {"name": name})
        api(f"/api/projects/{slug}/parts/{name}/versions", "POST", {"source": f"from build123d import *\npart = Box({x}, 20, 10)\n", "message": "t"})
        api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": name, "at": [x * 2, 0, 0]})
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        seen = []
        pg.on("request", lambda r: seen.append(r.url.split("?")[0][len(BASE):]))
        gensec = "() => !!document.querySelector('#gensec-part') && !document.querySelector('#lp-part').hidden"
        pg.goto(f"{BASE}/#/{slug}/part/a")
        pg.wait_for_function(gensec, timeout=40000)
        check("part view: Generative design is there", True)
        pg.evaluate(f"location.hash = '#/{slug}/assembly'")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length >= 2", timeout=40000); pg.wait_for_timeout(2000)
        seen.clear(); pg.wait_for_timeout(9000)
        n = sum(u == f"/api/projects/{slug}/parts" for u in seen)
        check("assembly view: the part list is not polled", n == 0, f"{n} requests in 9 s")
        pg.evaluate(f"location.hash = '#/{slug}/part/b'")
        pg.wait_for_function(gensec, timeout=20000)
        check("part view again: Generative design is there", True)
        pg.evaluate("location.hash = '#/'"); pg.wait_for_timeout(1500)
        d = pg.evaluate("CLAD_FRAMES.drawn"); pg.wait_for_timeout(4000); n = pg.evaluate("CLAD_FRAMES.drawn") - d
        check("start page: no 3D frames", n == 0, f"{n} frames in 4 s")
        d = pg.evaluate("CLAD_FRAMES.drawn")
        pg.evaluate(f"location.hash = '#/{slug}/assembly'"); pg.wait_for_timeout(3000)
        check("back in the assembly: drawn again", pg.evaluate("CLAD_FRAMES.drawn") > d and pg.evaluate("CLAD.shownMeshes().length") >= 2)
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
