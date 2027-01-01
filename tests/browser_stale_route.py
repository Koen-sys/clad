"""Headless check that a page that was asked for and then left cannot come up later: the answer for an older address of the
same project arrives after the newer one is shown.
usage: python tests/browser_stale_route.py          env: CLAD_URL (default: starts its own server on port 8856)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8856")
SRC = "from build123d import *\npart = Box(20, 20, 10)\n"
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-route-"))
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


STATE = "() => [CLAD.S.view, document.querySelector('#crumb').textContent.trim(), CLAD.shownMeshes().length, !document.querySelector('#proj').hidden]"

proc, tmp = start_server()
try:
    slug = api("/api/projects", "POST", {"name": f"route-{int(time.time())}"})["slug"]
    for n in ("one", "two"):
        api(f"/api/projects/{slug}/parts", "POST", {"name": n})
        v = api(f"/api/projects/{slug}/parts/{n}/versions", "POST", {"source": SRC, "message": "test"})
        if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
        api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": n, "at": [30 if n == "two" else 0, 0, 0]})
    count = len(api(f"/api/projects/{slug}")["assembly"]["instances"])
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.goto(BASE + "/"); pg.wait_for_timeout(1500)
        held = []
        # the first question about the project is answered only after the second address is on screen
        pg.route(f"**/api/projects/{slug}", lambda route: held.append(route) if not held else route.continue_())
        go = lambda h: pg.evaluate("h => location.hash = h", h)
        go(f"#/{slug}/part/one"); pg.wait_for_timeout(700)
        go("#/"); pg.wait_for_timeout(500)
        go(f"#/{slug}/assembly")
        pg.wait_for_function(f"window.CLAD && CLAD.shownMeshes().length === {count}", timeout=40000); pg.wait_for_timeout(500)
        before = pg.evaluate(STATE)
        check("the newer address is shown", len(held) == 1 and before[0] == "asm", [len(held), before])
        held[0].continue_(); pg.wait_for_timeout(2500)
        after = pg.evaluate(STATE)
        check("the older answer changes nothing", after == before, [before, after])
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
