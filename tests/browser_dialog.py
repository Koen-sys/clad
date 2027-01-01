"""Contract 52 "Browser": Clad's own dialog instead of the browser's. A question (delete a sim run), a text question (new part
name), the edit tray's discard guard, and leaving a study with unsaved work.
usage: CLAD_URL=http://127.0.0.1:8861 CLAD_DATA=<test data dir> tests/pw.sh tests/browser_dialog.py [screens dir]
The server must be a test server (it needs the solver, CLAD_CCX). Never point it at the live app."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8861")
assert not BASE.endswith(":8801"), "never run this against the live app"
assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
NAME = f"dialog{int(time.time())}"
res = []


def check(name, ok, extra=""):
    res.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env={**os.environ, "CLAD_URL": BASE}, check=True,
                          capture_output=True, text=True, timeout=300).stdout


def shot(page, name):
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
        page.set_viewport_size({"width": 900, "height": 560})
        page.screenshot(path=str(OUT / f"{name}.png"))
        page.set_viewport_size({"width": 1400, "height": 850})


clad("new", NAME)
with tempfile.TemporaryDirectory() as tmp:
    part = Path(tmp) / "part.py"
    part.write_text("from build123d import *\npart = Box(40, 20, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
    clad("build", NAME, str(part), "-m", "test")
clad("sim", "new", NAME, "--name", "Study", "--type", "static", "--material", "all=PLA", "--fix", "face:1",
     "--force", "face:2 10N push", "--mesh", "coarse")
clad("sim", "run", NAME, "Study", "--wait")

with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1400, "height": 850}, base_url=BASE)
    errs, native = [], []
    page = ctx.new_page()
    page.on("pageerror", lambda e: errs.append(str(e)))
    ctx.on("dialog", lambda d: (native.append(d.message), d.dismiss()))
    r = ctx.request.post("/api/auth/signup", data={"name": NAME, "password": "correct horse battery"})
    assert r.ok, r.text()
    api = lambda path: page.evaluate("async p => (await fetch(p)).json()", path)
    asked = lambda: page.locator("dialog.cdlg")
    active = lambda: page.evaluate("document.activeElement?.textContent || document.activeElement?.tagName")

    # loopback without a cookie is the service; the admin's own session reads the same projects
    page.goto(f"/#/{NAME}")
    page.wait_for_selector("#newpart", state="attached", timeout=30000)
    proj = api(f"/api/projects/{NAME}")
    if "slug" not in proj:
        sys.exit(f"the new account does not see {NAME}: run on an empty data dir (the first account is the admin)")

    # ---- a text question: new part name
    parts = lambda: [x["name"] for x in api(f"/api/projects/{NAME}/parts")]
    new_part = lambda: page.evaluate("document.querySelector('#newpart').click()")
    new_part()
    asked().wait_for()
    check("name: field has the focus", page.evaluate("document.activeElement.matches('dialog.cdlg input')"))
    for _ in range(4):
        page.keyboard.press("Tab")
        check("name: Tab stays inside", page.evaluate("!!document.activeElement.closest('dialog.cdlg')"))
    page.locator("dialog.cdlg input").fill("thrown away")
    page.keyboard.press("Escape")
    check("name: Esc cancels", asked().count() == 0 and "thrown away" not in parts())
    new_part()
    page.locator("dialog.cdlg input").fill("  bracket two  ")
    shot(page, "dialog-name")
    page.keyboard.press("Enter")
    page.wait_for_function("!document.querySelector('dialog.cdlg')")
    page.wait_for_timeout(1500)
    check("name: Enter creates the part", "bracket two" in parts(), parts())

    # ---- a question: delete a sim run
    sid = api(f"/api/projects/{NAME}/sims")[0]["id"]
    page.goto(f"/sim.html#/{NAME}/{sid}")
    page.wait_for_selector("#runlist .del", timeout=60000)
    runs = lambda: len(api(f"/api/sims/{sid}")["runs"])
    page.click("#runlist .del")
    asked().wait_for()
    check("run: the question names it", "Delete run #1" in asked().inner_text(), asked().inner_text())
    check("run: OK has the focus", active() == "Delete", active())
    shot(page, "dialog-delete-run")
    page.click("dialog.cdlg [data-no]")
    check("run: Cancel keeps it", asked().count() == 0 and runs() == 1)
    page.click("#runlist .del")
    page.keyboard.press("Escape")
    check("run: Esc keeps it", asked().count() == 0 and runs() == 1)
    page.click("#runlist .del")
    page.keyboard.press("Tab")
    check("run: Tab goes to Cancel", active() == "Cancel", active())
    page.keyboard.press("Enter")
    check("run: Enter on Cancel keeps it", asked().count() == 0 and runs() == 1)
    page.click("#runlist .del")
    page.keyboard.press("Enter")
    page.wait_for_selector("#runlist .del", state="detached", timeout=15000)
    check("run: Enter deletes it", runs() == 0)

    # ---- leaving with unsaved work: saved, nothing asked
    page.fill("#sname", "Renamed on leaving")
    page.goto(f"/#/{NAME}")
    page.wait_for_timeout(800)
    check("study: saved on leaving", api(f"/api/sims/{sid}")["name"] == "Renamed on leaving", api(f"/api/sims/{sid}")["name"])

    # ---- the edit tray's guard
    slug = api(f"/api/projects/{NAME}/parts")[0]["slug"]
    ids = []
    page.goto(f"/#/{NAME}/part/{slug}")
    page.wait_for_function("window.CladApp?.S.version", timeout=30000)
    for text in ("first edit", "second edit"):
        ids.append(page.evaluate("""async ([slug, text]) => { const S = window.CladApp.S;
            const c = await window.CladApp.api(`/api/projects/${slug}/comments`,
              { method: 'POST', body: { version_id: S.version.id, text, selections: [] } }); return c.id; }""", [NAME, text]))
    page.evaluate("window.CladApp.loadComments(true)")
    page.wait_for_function("id => window.CladApp.S.comments.some(c => c.id === id)", arg=ids[1])
    page.evaluate("id => window.CladEditTray.open(id)", ids[0])
    text = page.locator("#edtray textarea")
    text.fill("first edit, changed")
    tray = lambda: page.evaluate("window.CladEditTray.id()")
    page.evaluate("id => { window.opened = 'waiting'; window.CladEditTray.open(id).then(v => window.opened = v); }", ids[1])
    asked().wait_for()
    page.wait_for_timeout(300)
    check("tray: waits for the answer", page.evaluate("window.opened") == "waiting" and tray() == ids[0])
    shot(page, "dialog-discard")
    page.keyboard.press("Escape")
    page.wait_for_function("window.opened !== 'waiting'")
    check("tray: Esc keeps the edit (and does not close the tray)", tray() == ids[0] and text.input_value() == "first edit, changed")
    page.evaluate("id => { window.CladEditTray.open(id); }", ids[1])
    page.click("dialog.cdlg [data-ok]")
    page.wait_for_function("id => window.CladEditTray.id() === id", arg=ids[1])
    check("tray: Discard goes to the other edit", text.input_value() == "second edit")

    check("no native dialog", not native, native)
    check("no page errors", not errs, errs)
    b.close()

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
