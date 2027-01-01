"""The Settings page's "Server" list (contract 47): only in the desktop app's window, with the list the app hands over.

    CLAD_DATA=<new dir> CLAD_WORK=<new dir> CLAD_LIBRARY_SEED=0 CLAD_SIGNUP=open \
        <venv>/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8862
    CLAD_BROWSERS=<dir> CLAD_PW_PYTHON=<python> CLAD_URL=http://127.0.0.1:8862 tests/pw.sh tests/browser_switch.py

Screenshots go to .shots/ (CLAD_SHOTS)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8862")
assert not BASE.endswith(":8801"), "never run this against the live app"
OUT = Path(os.environ.get("CLAD_SHOTS", Path(__file__).resolve().parent.parent / ".shots"))
OUT.mkdir(parents=True, exist_ok=True)
res, errs = [], []
SERVERS = [{"name": "Work shop", "url": BASE}, {"name": "attic", "url": "http://attic:8801"},
           {"name": "clad.example", "url": "https://clad.example"}]


def check(name, ok, extra=""):
    res.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def handed(servers, on=BASE, local=True):
    return "servers=" + quote(json.dumps({"local": local, "on": on, "servers": servers}), safe="")


def open_settings(browser, mark, local=False, shot=None):
    """A new profile that comes in by the address `/` + mark and goes to Settings."""
    ctx = browser.new_context(viewport={"width": 1100, "height": 760}, color_scheme="dark")
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    if local:
        pg.route("**/api/auth/config", lambda r: r.fulfill(json={**r.fetch().json(), "local": True}))
    pg.goto(BASE + "/" + mark)
    r = pg.request.post(BASE + "/api/auth/signup", data={"name": f"s{time.time_ns()}",
                                                          "password": "correct horse battery"}, headers={"Origin": BASE})
    assert r.ok, r.text()
    address = pg.url
    pg.goto("about:blank")                 # a full load: the page that is there does not know of the login yet
    pg.goto(BASE + "/#/settings")
    pg.wait_for_selector("#settings #s-name")
    if shot:
        time.sleep(0.4)
        pg.screenshot(path=str(OUT / f"servers-{shot}.png"))
    return ctx, pg, address


def rows(pg):
    return pg.eval_on_selector_all("#s-server [data-server]", "l => l.map(b => [b.dataset.server, b.querySelector('b').textContent,"
                                   " b.getAttribute('aria-current'), !!b.querySelector('svg')])")


def watch_links(ctx, pg):
    cdp = ctx.new_cdp_session(pg)
    asked = []
    cdp.on("Page.frameRequestedNavigation", lambda e: asked.append(e["url"]))
    cdp.send("Page.enable")
    return asked


with sync_playwright() as p:
    b = p.chromium.launch()
    for name, mark in (("a browser tab", ""), ("a tab with a list in the address", "#" + handed(SERVERS)),
                       ("an app from before 1.1.2", "?app=1&appv=1.1.1&appname=Work%20shop")):
        ctx, pg, address = open_settings(b, mark)
        check(f"{name}: no Server list", pg.locator("#s-server").count() == 0)
        if "app=1" in mark:
            check(f"{name}: the marks leave the address", "app" not in address.split(BASE)[1], address)
        ctx.close()
    for count in (0, 1, 3):
        ctx, pg, address = open_settings(b, f"?app=1&appv=1.1.2&appname=x#{handed(SERVERS[:count], BASE if count else 'local')}",
                                         shot=str(count))
        on = BASE if count else "local"
        want = [["local", "This PC", None, False]] + [[s["url"], s["name"], None, False] for s in SERVERS[:count]]
        for w in want:
            if w[0] == on:
                w[2:] = ["true", True]
        check(f"{count} servers: This PC and each one, the current one selected", rows(pg) == want, rows(pg))
        check(f"{count} servers: the list leaves the address", "servers" not in address and "app" not in address.split(BASE)[1],
              address)
        asked = watch_links(ctx, pg)
        pg.click("#s-server [aria-current]")
        pg.wait_for_timeout(300)
        check(f"{count} servers: the current entry does nothing", asked == [], asked)
        if count == 3:
            pg.click('[data-server="http://attic:8801"]')
            pg.wait_for_timeout(300)
            pg.click('[data-server="local"]')
            pg.wait_for_timeout(300)
            pg.click("#s-manage")
            pg.wait_for_timeout(300)
            check("entries and Manage open the app's links",
                  asked == ["clad-desktop://open?server=http%3A%2F%2Fattic%3A8801", "clad-desktop://open?server=local",
                            "clad-desktop://switch-server"], asked)
            check("the page stays", pg.url.endswith("#/settings") and pg.locator("#s-manage").is_visible(), pg.url)
            pg.reload()
            pg.wait_for_selector("#settings #s-name")
            check("the list stays for this window", len(rows(pg)) == 4, rows(pg))
            pg.goto(BASE + "/?app=1#/settings")
            pg.reload()
            pg.wait_for_selector("#settings #s-name")
            check("an older app in the same window takes the list away", pg.locator("#s-server").count() == 0)
        ctx.close()
    # a launcher that hands over its page (contract 48): the same window goes there, no link to the desktop
    door = "http://127.0.0.1:1/" + "0123456789abcdef" * 2 + "/"
    with_door = lambda d: "?app=1#servers=" + quote(json.dumps(
        {"local": True, "on": BASE, "door": d, "servers": SERVERS}), safe="")
    for server, click in (("http://attic:8801", '[data-server="http://attic:8801"]'), ("local", '[data-server="local"]'),
                          ("", "#s-manage")):
        ctx, pg, address = open_settings(b, with_door(door))
        ctx.route("http://127.0.0.1:1/**", lambda r: r.fulfill(body="<p>launcher</p>", content_type="text/html"))
        pg.click(click)
        pg.wait_for_url(door + "**")
        check(f"'{server or 'Manage'}': the window itself goes to the app's page",
              pg.url == door + "?to=" + quote(server, safe="") and len(ctx.pages) == 1, pg.url)
        ctx.close()
    ctx, pg, address = open_settings(b, with_door("http://evil.example/0123456789abcdef0123456789abcdef/"))
    asked = watch_links(ctx, pg)
    pg.click('[data-server="local"]')
    pg.wait_for_timeout(300)
    check("an address that is not the launcher's is not gone to", asked == ["clad-desktop://open?server=local"], asked)
    ctx.close()
    # without Local (Windows)
    ctx, pg, address = open_settings(b, "?app=1#" + handed(SERVERS[:1], local=False))
    check("no This PC where there is no Local", [r[0] for r in rows(pg)] == [BASE], rows(pg))
    ctx.close()
    # a server of the app's own: everything is in the fragment, which stays through the login's redirect
    ctx, pg, address = open_settings(b, "#appv=1.1.2&" + handed(SERVERS[:1], "local"), local=True)
    check("the fragment leaves the address", "appv" not in address and "servers" not in address, address)
    pg.goto(BASE + "/?app=1#/settings")            # (the app window: in local mode display-mode says so)
    pg.evaluate("s => sessionStorage.setItem('clad.servers', s)",
                json.dumps({"local": True, "on": "local", "servers": SERVERS[:1]}))
    pg.reload()
    pg.wait_for_selector("#s-server")
    check("This PC is selected for a server of its own", rows(pg)[0] == ["local", "This PC", "true", True], rows(pg))
    ctx.close()
    b.close()

check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
