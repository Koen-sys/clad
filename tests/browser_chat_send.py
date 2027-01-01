"""Headless check of sending a chat message: Enter pressed again while it is on its way does not send it twice; attached images are still there when sending failed.
usage: python tests/browser_chat_send.py          env: CLAD_URL (default: starts its own server on port 8854)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8854")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=60) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-send-"))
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
    slug = api("/api/projects", "POST", {"name": f"send-{int(time.time())}"})["slug"]
    for n in ("one", "two"): api(f"/api/projects/{slug}/parts", "POST", {"name": n})
    said = lambda: [m["text"] for m in api(f"/api/projects/{slug}/messages") if m["author"] == "user"]
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = br.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.goto(f"{BASE}/#/{slug}/assembly"); pg.wait_for_selector("#attachbtn", state="attached", timeout=30000); pg.wait_for_timeout(700)
        held = []
        post = lambda route: held.append(route) if route.request.method == "POST" else route.continue_()
        pg.route(f"**/api/projects/{slug}/messages", post)
        pg.fill("#mtext", "only once"); pg.press("#mtext", "Enter"); pg.wait_for_timeout(200); pg.press("#mtext", "Enter"); pg.wait_for_timeout(500)
        for r in held: r.continue_()
        pg.wait_for_timeout(1000)
        check("Enter again while sending does not send twice", said() == ["only once"] and pg.input_value("#mtext") == "", [len(held), said()])
        pg.unroute(f"**/api/projects/{slug}/messages")
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        pg.fill("#mtext", "with a picture")
        pg.set_input_files("#chatimgs input[type=file]", {"name": "m.png", "mimeType": "image/png", "buffer": png})
        pg.route(f"**/api/projects/{slug}/messages", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
        pg.press("#mtext", "Enter"); pg.wait_for_timeout(1500)
        left = [pg.input_value("#mtext"), pg.locator("#chatimgs img").count()]
        check("a failed send keeps the text and the picture", left == ["with a picture", 1] and said() == ["only once"], left)
        br.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
