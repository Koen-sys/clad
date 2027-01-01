"""Headless check that text and images which are typed but not sent stay with their project: not offered (and so not sent) in
the next project that is opened, and back when the first one is opened again.
usage: python tests/browser_unsent.py          env: CLAD_URL (default: starts its own server on port 8857)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8857")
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
    tmp = Path(tempfile.mkdtemp(prefix="clad-unsent-"))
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


STATE = """() => ({ msg: document.querySelector('#mtext').value, comment: document.querySelector('#ctext').value,
  cimgs: document.querySelectorAll('#cimgs img').length, mimgs: document.querySelectorAll('#chatimgs img').length })"""
EMPTY = {"msg": "", "comment": "", "cimgs": 0, "mimgs": 0}
FULL = {"msg": "for the first", "comment": "comment of the first", "cimgs": 1, "mimgs": 1}

proc, tmp = start_server()
try:
    a, b_ = (api("/api/projects", "POST", {"name": f"unsent-{x}-{int(time.time())}"})["slug"] for x in "ab")
    for s in (a, b_):
        for n in ("one", "two"):
            api(f"/api/projects/{s}/parts", "POST", {"name": n})
            v = api(f"/api/projects/{s}/parts/{n}/versions", "POST", {"source": "from build123d import *\npart = Box(20, 20, 10)\n", "message": "test"})
            if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
            api(f"/api/projects/{s}/assembly/instances", "POST", {"part": n})
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = br.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        pg.goto(f"{BASE}/#/{a}/assembly"); pg.wait_for_selector("#attachbtn", state="attached", timeout=30000); pg.wait_for_timeout(500)
        def go(h):          # until that page is the one on screen
            pg.evaluate("h => location.hash = h", h)
            pg.wait_for_function("h => { const p = CLAD.S.project?.slug; return h === '#/' ? !p : p === h.split('/')[1] && CLAD.S.view === 'asm'; }", arg=h, timeout=40000)
            pg.wait_for_timeout(500)
        pg.fill("#mtext", "for the first")
        pg.set_input_files("#chatimgs input[type=file]", {"name": "m.png", "mimeType": "image/png", "buffer": PNG})
        pg.click("#tabs [data-tab=comments]"); pg.fill("#ctext", "comment of the first")
        pg.set_input_files("#cfile", {"name": "c.png", "mimeType": "image/png", "buffer": PNG})
        pg.wait_for_timeout(500)
        check("typed and attached in the first project", pg.evaluate(STATE) == FULL, pg.evaluate(STATE))
        go(f"#/{b_}/assembly")
        check("the other project starts empty", pg.evaluate(STATE) == EMPTY, pg.evaluate(STATE))
        go(f"#/{a}/assembly")
        check("back in the first project it is all there", pg.evaluate(STATE) == FULL, pg.evaluate(STATE))
        go("#/"); go(f"#/{b_}/assembly")
        check("also not via the start page", pg.evaluate(STATE) == EMPTY, pg.evaluate(STATE))
        go("#/"); go(f"#/{a}/assembly")
        check("and it comes back after the start page", pg.evaluate(STATE) == FULL, pg.evaluate(STATE))
        held = []
        pg.route(f"**/api/projects/{a}/comments", lambda route: held.append(route) if route.request.method == "POST" else route.continue_())
        pg.click("#tabs [data-tab=comments]"); pg.click("#partslist .grow"); pg.locator("#partslist [data-cmt]").first.click()
        pg.press("#ctext", "Enter"); pg.wait_for_timeout(1200)
        go(f"#/{b_}/assembly")
        pg.click("#tabs [data-tab=comments]"); pg.fill("#ctext", "comment of the second")
        for r in held: r.continue_()
        pg.wait_for_timeout(1500)
        check("a comment saved after leaving does not empty the other project's box",
              len(held) == 1 and pg.input_value("#ctext") == "comment of the second", [len(held), pg.input_value("#ctext")])
        go(f"#/{a}/assembly")
        check("and the saved comment is not offered again", pg.input_value("#ctext") == "", pg.input_value("#ctext"))
        br.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
