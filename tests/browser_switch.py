"""The Settings page's "Server" row (contract 45): only in the desktop app's window of a version that knows the link.

    CLAD_DATA=<new dir> CLAD_WORK=<new dir> CLAD_LIBRARY_SEED=0 CLAD_SIGNUP=open \
        <venv>/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8862
    CLAD_BROWSERS=<dir> CLAD_PW_PYTHON=<python> CLAD_URL=http://127.0.0.1:8862 tests/pw.sh tests/browser_switch.py

Screenshots go to .shots/ (CLAD_SHOTS)."""
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8862")
assert not BASE.endswith(":8801"), "never run this against the live app"
OUT = Path(os.environ.get("CLAD_SHOTS", Path(__file__).resolve().parent.parent / ".shots"))
OUT.mkdir(exist_ok=True)
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def open_settings(browser, mark, local=False, shot=None):
    """A new profile that comes in by the address `/` + mark and goes to Settings."""
    ctx = browser.new_context(viewport={"width": 1100, "height": 760}, color_scheme="dark")
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    if local:
        pg.route("**/api/auth/config", lambda r: r.fulfill(json={**r.fetch().json(), "local": True}))
    pg.goto(BASE + "/" + mark)
    r = pg.request.post(BASE + "/api/auth/signup", data={"name": "A", "email": f"s{time.time_ns()}@example.com",
                                                          "password": "correct horse battery"}, headers={"Origin": BASE})
    assert r.ok, r.text()
    address = pg.url
    pg.goto("about:blank")                 # a full load: the page that is there does not know of the login yet
    pg.goto(BASE + "/#/settings")
    pg.wait_for_selector("#settings #s-name")
    if shot:
        time.sleep(0.4)
        pg.screenshot(path=str(OUT / f"switch-{shot}.png"))
    return ctx, pg, address


with sync_playwright() as p:
    b = p.chromium.launch()
    host = BASE.split("//")[1]
    for name, mark, shown in (("a browser tab", "", False), ("an app from before 1.1.1", "?app=1", False),
                              ("app 1.1.0", "?app=1&appv=1.1.0", False), ("app 1.1.1", "?app=1&appv=1.1.1", True),
                              ("app 2.0.0", "?app=1&appv=2.0.0", True)):
        ctx, pg, address = open_settings(b, mark, shot="web" if name == "app 1.1.1" else None)
        check(f"{name}: the Server row is {'there' if shown else 'absent'}", pg.locator("#s-server").count() == int(shown))
        check(f"{name}: the marks leave the address", "app" not in address.split(host)[1], address)
        if name == "app 1.1.1":
            check("it names the server", pg.inner_text("#s-server span") == host, pg.inner_text("#s-server"))
            cdp = ctx.new_cdp_session(pg)
            asked = []
            cdp.on("Page.frameRequestedNavigation", lambda e: asked.append(e["url"]))
            cdp.send("Page.enable")
            pg.click("#s-switch")
            pg.wait_for_timeout(500)
            check("Switch opens the app's link", asked == ["clad-desktop://switch-server"], asked)
            check("the page stays", pg.url.endswith("#/settings") and pg.locator("#s-switch").is_visible(), pg.url)
            pg.goto(BASE + "/?app=1#/settings")
            pg.reload()
            pg.wait_for_selector("#settings #s-name")
            check("an older app in the same profile takes the row away", pg.locator("#s-server").count() == 0)
        ctx.close()
    # a server of the app's own: the mark is in the fragment, which stays through the login's redirect
    ctx, pg, address = open_settings(b, "#appv=1.1.1", local=True)
    check("the fragment leaves the address", "appv" not in address, address)
    check("in a plain tab no row, whatever the version says", pg.locator("#s-server").count() == 0)
    pg.goto(BASE + "/?app=1#/settings")            # (the app window: in local mode display-mode says so)
    pg.evaluate("localStorage.setItem('clad.appv', '1.1.1')")
    pg.reload()
    pg.wait_for_selector("#s-server")
    check("a server of its own is This PC", pg.inner_text("#s-server span") == "This PC", pg.inner_text("#s-server"))
    pg.screenshot(path=str(OUT / "switch-local.png"))
    ctx, pg, address = open_settings(b, "?app=1&appv=1.1.1&appname=Work%20shop")
    check("the name of the app's server list is shown", pg.inner_text("#s-server span") == "Work shop", pg.inner_text("#s-server"))
    check("the name leaves the address", "appname" not in address, address)
    ctx.close()
    b.close()

check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
