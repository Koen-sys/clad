"""Headless check of the Edits tray without polling: an idle page asks for no edits, and drafts, a sent batch, replies and the
chat card still appear without a reload. Without the live stream it asks again every few seconds.
usage: python tests/browser_edits_poll.py     env: CLAD_URL (default: starts its own server on port 8862)"""
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8862")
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-editspoll-"))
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
    slug = api("/api/projects", "POST", {"name": f"editspoll-{int(time.time())}"})["slug"]
    vid = api(f"/api/projects/{slug}/versions", "POST", {"source": "from build123d import *\npart = Box(20, 20, 10)\n", "message": "t"})["version"]["id"]
    draft = lambda t: api(f"/api/projects/{slug}/comments", "POST", {"version_id": vid, "text": t, "selections": [], "draft": True})
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        seen = []
        pg.on("request", lambda r: seen.append(r.url) if "/batches" in r.url or "all=1&status=draft" in r.url else None)
        pg.goto(f"{BASE}/#/{slug}/part/{api(f'/api/projects/{slug}')['parts'][0]['slug']}")
        pg.wait_for_function("window.CladLive && CladLive.ok", timeout=40000); pg.wait_for_timeout(3000)
        seen.clear(); pg.wait_for_timeout(9000)
        check("idle: no requests for edits", not seen, seen)

        def shows(name, js, timeout=4000):
            t = time.time()
            try:
                pg.wait_for_function(js, timeout=timeout, polling=100); check(name, True)
            except Exception:
                check(name, False, f"not after {time.time() - t:.1f} s")

        c = draft("first edit")
        shows("a draft made elsewhere appears", "document.querySelector('#edits .ed-drafts').textContent.includes('first edit')")
        api(f"/api/projects/{slug}/batches/send", "POST", {})
        shows("the sent batch appears", "!!document.querySelector('#edits .ed-card')")
        shows("its chat card is filled", "document.querySelector('#msgs .batchcard .bc-x')?.textContent === 'first edit'")
        api("/api/comments/seen", "POST", {"ids": [c["id"]]})
        api(f"/api/comments/{c['id']}/replies", "POST", {"text": "which side?", "author": "claude"})
        shows("a reply finishes the batch", "!document.querySelector('#edits .ed-card') && !!document.querySelector('#msgs .batchcard.done')")

        pg.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true})")
        pg.wait_for_timeout(500); seen.clear(); draft("while hidden"); pg.wait_for_timeout(3000)
        check("hidden tab: no requests for edits", not seen, seen)
        pg.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
        shows("shown again: caught up", "document.querySelector('#edits .ed-drafts').textContent.includes('while hidden')")

        q = b.new_page(viewport={"width": 1300, "height": 800})
        q.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        q.route("**/events", lambda r: r.abort())
        q.goto(pg.url); q.wait_for_selector("#edits:not([hidden])", state="attached", timeout=40000); q.wait_for_timeout(2000)
        draft("no live stream"); pg = q
        shows("without the live stream: still appears", "document.querySelector('#edits .ed-drafts').textContent.includes('no live stream')", 7000)
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
