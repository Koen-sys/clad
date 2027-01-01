"""Browser checks for the printer (contract 29). Needs Playwright; starts its own test server (the project venv) on
127.0.0.1:8863 with temporary data, and tests/fakeprinter.py as the printer. Slices the test tag once per test print.

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_printer.py [shots dir]
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8863"
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / ".shots"
SERIAL, CODE = "01P00A000000000", "12345678"
results, errors = [], []


OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None):
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as f:
        return json.loads(f.read())


OUT.mkdir(parents=True, exist_ok=True)
tmp = Path(tempfile.mkdtemp(prefix="clad-printer-browser-"))
env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
       "CLAD_HOST": "127.0.0.1", "CLAD_PORT": "8863", "CLAD_LIBRARY_SEED": "0", "CLAD_SIGNUP": "open",
       "CLAD_PRINTER_ALLOW_LOOPBACK": "1", "TMPDIR": str(tmp), "PYTHONPATH": str(ROOT / ".pydeps")}
env.pop("LD_LIBRARY_PATH", None)
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    env["LD_LIBRARY_PATH"] = str(libs)        # the server's libraries, not the browser's
python = str(ROOT / ".venv/bin/python")
fake = subprocess.Popen([python, str(ROOT / "tests/fakeprinter.py")], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
ports = json.loads(fake.stdout.readline())
env.update(CLAD_PRINTER_MQTT_PORT=str(ports["mqtt"]), CLAD_PRINTER_FTPS_PORT=str(ports["ftps"]))
log = open(tmp / "server.log", "w")
server = subprocess.Popen([python, "-m", "server.serve"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)


def printer(**msg):
    fake.stdin.write(json.dumps(msg) + "\n")
    fake.stdin.flush()
    return json.loads(fake.stdout.readline())


try:
    for _ in range(200):
        try:
            api("/healthz")
            break
        except OSError:
            time.sleep(0.2)
    api("/api/projects", {"name": "Printer demo"})
    api("/api/projects/printer-demo/versions", {"source": "from build123d import *\npart = Box(30, 20, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))\n", "message": "box"})

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        calls = []

        def page(w=1300, h=800):
            ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme="dark")
            pg = ctx.new_page()
            pg.set_default_timeout(45000)
            pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            pg.on("request", lambda r: calls.append(r.url) if "/api/printer" in r.url else None)
            pg.add_init_script(OK_DIALOGS)
            pg.goto(BASE)
            return pg

        def post(pg, url, body):
            pg.evaluate("([u, b]) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)})", [url, body])

        admin = page()
        post(admin, "/api/auth/signup", {"name": "Ada", "password": "correct horse"})

        def settings(pg):
            pg.goto("about:blank")          # a full load: a hash change alone does not know of the login just made
            pg.goto(f"{BASE}/#/settings")
            pg.wait_for_selector("#pr-form")

        def card(pg, name, full=False):
            el = pg.locator(".pr-card")
            if full:
                el.screenshot(path=str(OUT / f"printer-{name}.png"))
            else:
                el.scroll_into_view_if_needed()
                pg.screenshot(path=str(OUT / f"printer-{name}.png"))

        def run_test(pg, button="#pr-test"):
            pg.evaluate("document.querySelector('#pr-steps').innerHTML = ''")
            pg.click(button)
            try:
                pg.wait_for_selector("#pr-steps li", state="attached", timeout=8000)
            except Exception:
                print("the test did not start:", pg.inner_text("#pr-msg"), flush=True)
                raise
            pg.wait_for_function("!document.querySelector('#pr-steps li.running, #pr-steps li.waiting') && !document.querySelector('#pr-save').disabled", timeout=70000)
            time.sleep(0.5)
            return {i: (li.get_attribute("class"), li.inner_text()) for i, li in enumerate(pg.locator("#pr-steps li").all())}

        def states(result):
            return [v[0] for v in result.values()]

        def fill(pg, code=CODE):
            pg.fill("input[name=name]", "Workshop")
            pg.fill("input[name=host]", "127.0.0.1")
            pg.fill("input[name=serial]", SERIAL)
            pg.fill("input[name=code]", code)
            pg.click("#pr-save")
            pg.wait_for_function("document.querySelector('#pr-msg').textContent.startsWith('Saved')")

        # ---- the empty card
        settings(admin)
        check("card: default model, nothing to test yet", admin.input_value("select[name=model]") == "Bambu Lab X2D"
              and admin.is_disabled("#pr-test") and not admin.is_visible("#pr-send") and not admin.is_visible("#pr-remove"))
        card(admin, "empty-card", True)
        admin.click("#pr-save")
        admin.wait_for_selector("#pr-msg.bad")
        check("card: saving nothing says what is wrong", "address" in admin.inner_text("#pr-msg"), admin.inner_text("#pr-msg"))

        # ---- wrong code
        fill(admin, "99999999")
        check("code field: empty with 'Saved'", admin.input_value("input[name=code]") == ""
              and admin.get_attribute("input[name=code]", "placeholder") == "Saved")
        r = run_test(admin)
        check("wrong code", states(r) == ["ok", "failed", "skipped", "failed", "skipped"] and "access code" in r[1][1], r)
        card(admin, "wrong-code", True)

        # ---- the other failures, then success
        fill(admin)
        printer(set={"report": False})
        r = run_test(admin)
        check("no status report", states(r) == ["ok", "ok", "failed", "ok", "ok"] and "serial number" in r[2][1], r)
        card(admin, "no-report", True)
        printer(set={"report": True, "upload_refused": True})
        r = run_test(admin)
        check("upload refused", states(r) == ["ok", "ok", "ok", "ok", "failed"] and "550" in r[4][1], r)
        card(admin, "upload-refused", True)
        printer(set={"upload_refused": False, "storage_missing": True})
        r = run_test(admin)
        check("no storage", states(r)[3:] == ["failed", "skipped"] and "USB" in r[3][1], r)
        card(admin, "no-storage", True)
        printer(set={"storage_missing": False, "drops_halfway": True})
        r = run_test(admin)
        check("connection drops halfway", states(r)[4] == "failed", r)
        printer(set={"drops_halfway": False})
        r = run_test(admin)
        check("success", states(r) == ["ok"] * 5, r)
        admin.wait_for_selector("#pr-status .pr-state.on")
        check("status on the card", "Idle" in admin.inner_text("#pr-status") and "Right nozzle" in admin.inner_text("#pr-status"),
              admin.inner_text("#pr-status"))
        check("test print offered, PLA chosen", admin.is_visible("#pr-send") and admin.input_value("#pr-material") == "Bambu PLA Basic"
              and admin.input_value("#pr-nozzle") == "0.4")
        card(admin, "success-card", True)

        # ---- a new certificate
        printer(new_cert=True)
        r = run_test(admin)
        admin.wait_for_selector("#pr-trust button", state="visible")
        check("new certificate: nothing sent, trust offered", "certificate" in r[1][1] and states(r)[1] == "failed", r)
        card(admin, "new-certificate", True)
        r = run_test(admin, "#pr-trust button")
        check("trusting it: passes", states(r) == ["ok"] * 5, r)

        # ---- the test print
        admin.wait_for_selector("#pr-go:not([disabled])")
        admin.click("#pr-go")
        admin.wait_for_selector("#pr-sent ul", timeout=200000)
        text = admin.inner_text("#pr-sent")
        name = admin.inner_text("#pr-sent p b")
        files = printer(get=True)["files"]
        check("sent: a real file on the printer, with the steps", name.startswith("Clad-test-") and files.get(name, 0) > 20000
              and "Bambu Handy" in text and "bed is clear" in text and "Clad saw" in text, [text, files])
        admin.locator("#pr-sent").scroll_into_view_if_needed()
        admin.screenshot(path=str(OUT / "printer-sent-1300x800.png"))
        printer(push={"gcode_state": "RUNNING", "subtask_name": name.removesuffix(".gcode.3mf"), "mc_percent": 35,
                      "mc_remaining_time": 63, "layer_num": 4, "total_layer_num": 10,
                      "device": {"extruder": {"state": 1 << 4 | 2, "info": [{"id": 0, "temp": 30, "snow": 0xFFFF}, {"id": 1, "temp": 220 << 16 | 219, "snow": 0}]},
                                 "bed": {"info": {"temp": 55 << 16 | 55}}, "ctc": {"info": {"temp": 31}}}})
        admin.wait_for_selector("#pr-sent .pr-ok", timeout=20000)
        admin.wait_for_function("document.querySelector('#pr-status').textContent.includes('35%')", timeout=30000)
        check("seen: the proof is shown", "starting it outside Clad works" in admin.inner_text("#pr-sent"))
        check("status while printing", all(t in admin.inner_text("#pr-status") for t in ("Printing", "35%", "1 h 3 min left", "4 of 10", "in use")),
              admin.inner_text("#pr-status"))
        card(admin, "seen-card", True)

        for w, h in ((1300, 800), (900, 600)):
            admin.set_viewport_size({"width": w, "height": h})
            settings(admin)
            admin.wait_for_selector("#pr-status .pr-state.on")
            admin.wait_for_selector("#pr-sent .pr-ok")
            overflow = admin.evaluate("[...document.querySelectorAll('.pr-card *')].filter(e => e.getClientRects().length && e.getBoundingClientRect().right > document.querySelector('.pr-card').getBoundingClientRect().right + 1).length")
            check(f"{w}x{h}: nothing sticks out of the card, results come back after a reload", overflow == 0
                  and admin.locator("#pr-steps li.ok").count() == 5, overflow)
            card(admin, f"settings-{w}x{h}")

            admin.goto(f"{BASE}/print.html#/printer-demo")
            admin.wait_for_selector("#pr-line:not([hidden]).on")
            line = admin.inner_text("#pr-line")
            box = admin.locator("#pr-line").bounding_box()
            check(f"{w}x{h}: status line in the print window", line == "Printer: Printing · 35% · 1 h 3 min left" and box["x"] + box["width"] <= w
                  and box["height"] < 30, [line, box])
            admin.screenshot(path=str(OUT / f"printer-printwindow-{w}x{h}.png"))

        # ---- offline, no buttons that control
        labels = [t.strip().lower() for t in admin.locator("button").all_inner_texts()]
        check("no start, pause or stop buttons", not any(t in ("start", "pause", "stop", "resume") for t in labels), labels)

        # ---- remove
        admin.set_viewport_size({"width": 1300, "height": 800})
        settings(admin)
        admin.click("#pr-remove")
        admin.wait_for_function("document.querySelector('#pr-msg').textContent === 'Removed.'")
        check("removed", not admin.is_visible("#pr-status") and not admin.is_visible("#pr-send") and admin.input_value("input[name=host]") == "")

        # ---- a user who is no admin
        bob = page()
        post(bob, "/api/auth/signup", {"name": "Bob", "password": "another pass 1"})
        post(bob, "/api/projects", {"name": "Bobs"})
        calls.clear()
        bob.goto(f"{BASE}/#/settings")
        bob.reload()
        bob.wait_for_selector("#s-pw")
        time.sleep(1.5)
        check("non-admin: no card, no request", not bob.locator(".pr-card, #s-printer").count() and not calls, calls)
        bob.goto(f"{BASE}/print.html#/bobs")
        bob.wait_for_selector("#emptybox")
        time.sleep(1.5)
        check("non-admin: no line in the print window, no request", not bob.is_visible("#pr-line") and not calls, calls)

        check("no console errors", not errors, errors[:6])
        b.close()
finally:
    server.terminate()
    try:
        server.wait(30)
    except subprocess.TimeoutExpired:
        server.kill()
    fake.stdin.close()
    fake.kill()
    text = (tmp / "server.log").read_text()
    if not all(results) or not results:
        print(text[-3000:])
    check("the access code is not in the server log", CODE not in text)
    shutil.rmtree(tmp, ignore_errors=True)

print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if results and all(results) else 1)
