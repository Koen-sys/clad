"""Headless check of the desktop app's connect page (contract 28), opened from file://, against a running test server.
usage: python tests/browser_desktop.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8861), CLAD_DATA (empty of users),
CLAD_WORK, CLAD_CHANNEL ("chromium" = the full browser instead of the headless shell), CLAD_DESKTOP_BIN (the desktop program;
default desktop/dist/clad-desktop-linux-x86_64: with it the page is also opened the way a user does, through that program),
CLAD_DESKTOP_TEST_BIN (a test build with the test-server feature, default desktop/target/debug/clad-desktop: its update window)
The server must listen on 0.0.0.0: the page connects to this computer's network address, as the app does. Builds its own small
project and account. Never point it at the live server."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8861")
assert not BASE.endswith(":8801"), "never run this against the live app"
assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
PORT = int(BASE.rsplit(":", 1)[1])
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "screens")
OUT.mkdir(parents=True, exist_ok=True)
PAGE = (ROOT / "desktop" / "connect.html").as_uri()
ENV = {**os.environ, "CLAD_URL": BASE}
NAME = f"desktop-ui-{int(time.time())}"
NAME, PASSWORD = f"desk{int(time.time())}", "correct horse battery"
res, errs = [], []

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:     # no packet is sent
    s.connect(("192.0.2.1", 9))
    LAN = s.getsockname()[0]
assert not LAN.startswith("127."), "this test needs a network address besides loopback"


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200).stdout


def make_project():
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    for part, expr, at in (("base", "Box(60, 40, 10)", "0,0,0"), ("post", "Box(10, 10, 40)", "0,0,10")):
        (tmp / f"{part}.py").write_text(f"from build123d import *\npart = {expr}\n")
        clad("part", "new", NAME, part); clad("build", NAME, str(tmp / f"{part}.py"), "--part", part, "-m", "test")
        clad("asm", NAME, "add", part, f"--at={at}")
    shutil.rmtree(tmp)


# ---- stand-ins: a web server that is not Clad, one with Clad's favicon (on IPv6), one that never answers
def serve(favicon, host="127.0.0.1", family=socket.AF_INET):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body, kind = (favicon, "image/png") if self.path.startswith("/favicon.png") else (b"<title>stand-in</title>", "text/html")
            self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass

    class Srv(ThreadingHTTPServer):
        address_family = family
    srv = Srv((host, 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def silent():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(20)
    return s, s.getsockname()[1]


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
NOT_CLAD = serve(PIXEL)
V6 = serve((ROOT / "web" / "favicon.png").read_bytes(), "::1", socket.AF_INET6)
HUNG_SOCK, HUNG = silent()
DEAD = closed_port()

# ---- one logo (contract 28, section 7): what the header shows, in a normal tab and in the app window
HEADER = '''() => {
  const seen = e => !!e && e.getBoundingClientRect().width > 0, a = document.querySelector('#top .brand'), top = document.querySelector('#top');
  return { logos: [...document.querySelectorAll('img[src="/logo.png"]')].filter(seen).length, brand: seen(a),
    name: seen(a) && parseFloat(getComputedStyle(a).fontSize) > 0, home: seen(a?.querySelector('svg')), title: a.getAttribute('title'),
    label: a.getAttribute('aria-label'), line: getComputedStyle(top).borderBottomWidth, bg: getComputedStyle(top).backgroundColor, bar: getComputedStyle(document.querySelector('.hbar') || top).backgroundColor, height: top.offsetHeight };
}'''
PAGES = {"project": "/#/{p}/assembly", "sim": "/sim.html#/{p}/{sim}", "gen": "/gen.html#/{p}/{gen}", "print": "/print.html#/{p}", "render": "/render.html#/{p}"}


def header(pg, url=None):
    if url:
        pg.goto("about:blank"); pg.goto(url)
    pg.wait_for_function("document.querySelector('#top .brand svg')", timeout=30000); time.sleep(0.5)
    return pg.evaluate(HEADER)


def studies(pg):
    return {kind: pg.evaluate(f"""fetch('/api/projects/{NAME}/{kind}s', {{method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({body})}}).then(r => r.json()).then(s => s.id)""") for kind, body in (("sim", "{}"), ("gen", "{part: 'post'}"))}


# ---- one window (contract 28, section 8): in the app every tool opens in place of the viewer
SHOT = 0
DONE_RENDER = {"id": 1, "kind": "image", "status": "done", "stats": {"seconds": 3},
               "config": {"target": "assembly", "view": {"name": "iso"}, "width": 1600, "height": 900, "look": "light", "quality": "draft"}}


def tool(pg, t):
    pg.click("#toolsbtn"); pg.click(f"#toolsmenu [data-t={t}]")


def viewer(pg, home, hash_):
    pg.goto(f"{home}/#/{NAME}/{hash_}")
    pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=40000); time.sleep(1.5)


ONE_BODY = "!!window.__sim && window.__sim.S.bodies.length >= 1 && !!document.querySelector('#sname').value"


def study_name(pg, kind, sid):
    return pg.evaluate(f"fetch('/api/{kind}s/{sid}').then(r => r.json()).then(s => s.name)")


def same_window(ctx, pg, home, how):
    """Every tool in the same window, the ways back, no work lost. `how` is which sign says that this is the app."""
    n = len(ctx.pages)

    def alone(what):
        time.sleep(0.4)
        check(f"{how}: {what}: no second window or tab", len(ctx.pages) == n, [x.url for x in ctx.pages])

    def arrive(what, path, ready):
        try:
            pg.wait_for_url(f"**{path}**", timeout=15000); pg.wait_for_function(ready, timeout=40000)
            ok = True
        except Exception as e:
            ok = False
        check(f"{how}: {what} opens in the same window", ok, pg.url)
        check(f"{how}: {what}: the app look", pg.evaluate("document.documentElement.classList.contains('app') && !!document.querySelector('#top .brand svg')"))
        alone(what)

    def back(what, hash_):
        pg.locator("#crumb a").first.click()
        try:
            pg.wait_for_url(f"{home}/#/{NAME}/{hash_}*", timeout=15000)
            pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0", timeout=40000); ok = True
        except Exception:
            ok = False
        time.sleep(1.5)
        check(f"{how}: {what}: the project name leads back to the {hash_.split('/')[0]}", ok, pg.url)

    sim_ready = "window.__sim && window.__sim.S.bodies.length >= 2"
    viewer(pg, home, "assembly")
    pg.fill("#mtext", "not sent yet") if pg.is_visible("#mtext") else pg.evaluate("document.querySelector('#mtext').value = 'not sent yet'")
    tool(pg, "static"); arrive("Simulate", "/sim.html", sim_ready)
    back("Simulate", "assembly")
    check(f"{how}: text typed in the chat but not sent is still there", pg.evaluate("document.querySelector('#mtext').value") == "not sent yet")
    pg.evaluate("document.querySelector('#mtext').value = ''")
    pg.click(".dl a[data-print]"); arrive("Print from the assembly", "/print.html", "!!document.querySelector('#top .brand svg') && !!document.querySelector('#crumb a')")
    back("Print", "assembly")
    tool(pg, "render"); arrive("Render", "/render.html", "!!window.CLAD_RENDER && !!document.querySelector('#crumb a')")
    back("Render", "assembly")

    viewer(pg, home, "part/post")
    pg.click(".dl a[data-print]"); arrive("Print from a part", "/print.html", "!!document.querySelector('#crumb a')")
    back("Print from a part", "part/post")
    pg.locator("#gensec-part .simnew").click(); arrive("Generative design", "/gen.html", "!!document.querySelector('#crumb a')")
    back("Generative design", "part/post")

    # Ctrl, Shift and middle click would open a tab: in the app they are plain clicks
    for label, args in (("Ctrl", {"modifiers": ["Control"]}), ("Shift", {"modifiers": ["Shift"]}), ("middle", {"button": "middle"})):
        viewer(pg, home, "part/post")
        pg.click(".dl a[data-print]", **args); arrive(f"{label} click on Print", "/print.html", "!!document.querySelector('#crumb a')")
        pg.locator("#crumb a").first.click(**args)
        try:
            pg.wait_for_url(f"{home}/#/{NAME}/part/post*", timeout=15000); ok = True
        except Exception:
            ok = False
        check(f"{how}: {label} click on the project name stays here", ok, pg.url); alone(f"{label} click")

    # unsaved work: saved first, without the browser's question; a failed save keeps the page
    ids = studies(pg)
    for kind, ready in (("sim", ONE_BODY), ("gen", "!!document.querySelector('#crumb a') && !!document.querySelector('#sname').value")):
        url = f"{home}/{kind}.html#/{NAME}/{ids[kind]}"
        pg.goto("about:blank"); pg.goto(url); pg.wait_for_function(ready, timeout=40000); time.sleep(1.0)
        broken = lambda route: route.fulfill(status=500, json={"detail": "disk full"}) if route.request.method == "PATCH" else route.continue_()
        pg.route(f"**/api/{kind}s/{ids[kind]}", broken)
        pg.fill("#sname", f"kept {kind} {how}"); pg.locator("#crumb a").first.click(); pg.wait_for_timeout(1500)     # (not time.sleep: the route would not answer)
        check(f"{how}: {kind}: a failed save keeps the page, with a message",
              pg.url == url and pg.is_visible("#toast") and "stays open" in pg.inner_text("#toast") and "disk full" in pg.inner_text("#toast"),
              (pg.url, pg.inner_text("#toast")))
        pg.screenshot(path=str(OUT / f"desktop-app-{kind}-notsaved.png"))
        pg.get_by_role("link", name="All projects").click(); pg.wait_for_timeout(1000)
        check(f"{how}: {kind}: the home icon stays too", pg.url == url, pg.url)
        pg.unroute(f"**/api/{kind}s/{ids[kind]}")
        pg.fill("#sname", f"saved {kind} {how}"); pg.locator("#crumb a").first.click()
        try:
            pg.wait_for_url(f"{home}/#/{NAME}**", timeout=15000); ok = True
        except Exception:
            ok = False
        check(f"{how}: {kind}: a header link saves first and then goes", ok and study_name(pg, kind, ids[kind]) == f"saved {kind} {how}",
              (pg.url, study_name(pg, kind, ids[kind])))

    # a finished picture fills the page
    api = f"**/api/projects/{NAME}/renders"
    pg.route(api, lambda r: r.fulfill(json=[DONE_RENDER]) if r.request.method == "GET" else r.continue_())
    for what in ("file", "poster"):
        pg.route(f"{api}/1/{what}", lambda r: r.fulfill(body=(ROOT / "web" / "logo.png").read_bytes(), content_type="image/png"))
    pg.goto("about:blank"); pg.goto(f"{home}/render.html#/{NAME}"); pg.wait_for_function("!!window.CLAD_RENDER")
    pg.click("[data-tab=results]"); url = pg.url
    for label, target in (("the link", ".res .acts a[target=_blank]"), ("the thumbnail", ".res a.thumb")):
        pg.click(target)
        check(f"{how}: full size from {label}: a view inside the page", pg.is_visible("#playov img.full") and pg.url == url); alone("full size")
        if label == "the link":
            pg.screenshot(path=str(OUT / "desktop-app-fullsize.png"))
            pg.click("#playov img"); check(f"{how}: a click shows the real size", pg.evaluate("document.querySelector('#playov .pv').classList.contains('actual')"))
            pg.keyboard.press("Escape"); check(f"{how}: Escape closes it", not pg.is_visible("#playov"))
        else:
            pg.click("#playclose"); check(f"{how}: the Close button closes it", not pg.is_visible("#playov"))
    pg.click(".res a.thumb", modifiers=["Control"]); check(f"{how}: Ctrl click stays inside too", pg.is_visible("#playov img.full")); alone("Ctrl full size")
    pg.keyboard.press("Escape")
    pg.unroute(api); pg.unroute(f"{api}/1/file"); pg.unroute(f"{api}/1/poster")


make_project()
profile = tempfile.mkdtemp(prefix="desk-profile-")

with sync_playwright() as p:
    def launch():
        ctx = p.chromium.launch_persistent_context(profile, channel=os.environ.get("CLAD_CHANNEL") or None, viewport={"width": 1280, "height": 800},
            args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        ctx.add_init_script(f"window.CLAD_DEFAULT_PORT = {PORT}")

        def watch(page):
            page.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
            page.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))
        ctx.on("page", watch)
        for pg in ctx.pages:
            watch(pg)
        return ctx, ctx.pages[0] if ctx.pages else ctx.new_page()

    ctx, pg = launch()
    field = "#addr"

    def open_(hash_=""):
        pg.goto("about:blank"); pg.goto(PAGE + hash_); pg.wait_for_selector(field)

    def saved():
        open_("#change")
        return pg.evaluate("localStorage.getItem('clad.origin')")

    def msg():
        return pg.inner_text("#msg")

    def enter(text):
        pg.fill(field, text); pg.press(field, "Enter")

    def lands(origin, timeout=12000):
        try:
            pg.wait_for_url(origin + "/**", timeout=timeout); return True
        except Exception:
            return False

    def fails(timeout=9000):
        try:
            pg.wait_for_selector("#retry:visible", timeout=timeout); return True
        except Exception:
            return False

    # ---- first start
    pg.goto(PAGE); time.sleep(1.0)
    check("first start: stays on the page with an empty, focused field", pg.url == PAGE and pg.input_value(field) == ""
          and pg.evaluate("document.activeElement.id") == "addr", pg.url)
    check("labelled field and live status", pg.get_by_label("Clad address").count() == 1 and pg.get_attribute("#msg", "aria-live") == "polite")
    pg.screenshot(path=str(OUT / "desktop-first.png"))

    # ---- what is accepted
    parse = lambda t: pg.evaluate("t => parse(t)", t)
    port = str(PORT)
    for text, want in [
        ("192.168.1.20", [f"http://192.168.1.20:{port}", "https://192.168.1.20", f"https://192.168.1.20:{port}", "http://192.168.1.20"]),
        (" clad-pc.local ", [f"http://clad-pc.local:{port}", "https://clad-pc.local", f"https://clad-pc.local:{port}", "http://clad-pc.local"]),
        ("10.0.0.5:9000", ["http://10.0.0.5:9000", "https://10.0.0.5:9000"]),
        ("clad:80", ["http://clad", "https://clad:80"]),
        ("fe80::1", [f"http://[fe80::1]:{port}", "https://[fe80::1]", f"https://[fe80::1]:{port}", "http://[fe80::1]"]),
        ("[fd00::2]", [f"http://[fd00::2]:{port}", "https://[fd00::2]", f"https://[fd00::2]:{port}", "http://[fd00::2]"]),
        ("[fd00::2]:8801", ["http://[fd00::2]:8801", "https://[fd00::2]:8801"]),
        ("https://clad.example.com/#/x/assembly", ["https://clad.example.com"]),
        ("HTTP://10.0.0.5:8801", ["http://10.0.0.5:8801"])]:
        got = parse(text)
        check(f"accepts {text.strip()!r}", got.get("origins") == want, got)
    for text in ["", "javascript:alert(1)", "JavaScript://%0aalert(1)", "data:text/html,hi", "file:///etc/passwd", "ftp://host", "chrome://gpu",
                 "300.1.1.1", "192.168.1", "host:0", "host:99999", "two words", "a/b", "user@host", "http://u:p@host", "[nope]", "http://", "-x", "a..b"]:
        got = parse(text)
        check(f"rejects {text!r}", "error" in got and "origins" not in got, got)
    enter("javascript:alert(document.domain)"); time.sleep(0.5)
    check("javascript: input shows a message and goes nowhere", "address" in msg().lower() and pg.url.startswith(PAGE) and pg.get_attribute(field, "aria-invalid") == "true", msg())
    pg.screenshot(path=str(OUT / "desktop-bad.png"))

    # ---- not there, not Clad
    enter(f"127.0.0.1:{NOT_CLAD}")
    check("a web server that is not Clad is refused", fails() and f"Can't reach Clad at 127.0.0.1:{NOT_CLAD}" in msg() and pg.url.startswith(PAGE), msg())
    enter(f"127.0.0.1:{DEAD}")
    check("unreachable: message, Retry and the field", fails() and "Can't reach Clad at" in msg() and pg.is_visible(field) and pg.is_editable(field), msg())
    pg.screenshot(path=str(OUT / "desktop-unreachable.png"))
    check("nothing saved after failures", pg.evaluate("localStorage.getItem('clad.origin')") is None)
    enter(f"127.0.0.1:{HUNG}"); time.sleep(0.6)
    check("busy state with Cancel", "Looking for Clad at" in msg() and pg.is_visible("#cancel") and not pg.is_visible("#connect"), msg())
    pg.screenshot(path=str(OUT / "desktop-looking.png"))
    pg.click("#cancel"); time.sleep(0.3)
    check("Cancel stops it", "Cancelled" in msg() and pg.is_visible("#connect") and not pg.is_visible("#cancel"))
    t0 = time.time(); enter(f"127.0.0.1:{HUNG}")
    ok = fails()
    check("a silent host times out after about 5 s", ok and 4.0 < time.time() - t0 < 8.0, round(time.time() - t0, 1))
    t0 = time.time(); pg.click("#retry"); time.sleep(0.3)
    check("Retry tries the same address again", f"Looking for Clad at 127.0.0.1:{HUNG}" in msg(), msg())
    pg.click("#cancel")
    order = pg.evaluate("list => new Promise(done => find(list, done))", [f"http://127.0.0.1:{DEAD}", BASE, f"http://[::1]:{V6}"])
    check("the first in list order that is Clad wins", order == BASE, order)
    order = pg.evaluate("list => new Promise(done => find(list, done))", [f"http://127.0.0.1:{HUNG}", f"http://[::1]:{V6}"])
    check("a silent first choice does not block the second", order == f"http://[::1]:{V6}", order)

    # ---- finding it
    enter(LAN)
    check("bare IP finds the default port", lands(f"http://{LAN}:{PORT}"), pg.url)
    pg.wait_for_load_state()
    check("the app's mark is remembered and gone from the address",
          "app=1" not in pg.url and pg.evaluate("document.documentElement.classList.contains('app') && localStorage.getItem('clad.app') === '1'"), pg.url)
    check("the address is saved after connecting", saved() == f"http://{LAN}:{PORT}", saved())
    check("#change: filled field, does not connect by itself", (time.sleep(1.5), pg.url == PAGE + "#change" and pg.input_value(field) == f"http://{LAN}:{PORT}")[1], (pg.url, pg.input_value(field)))
    pg.screenshot(path=str(OUT / "desktop-change.png"))
    open_("#change"); enter(f"[::1]:{V6}")
    check("IPv6 literal", lands(f"http://[::1]:{V6}"), pg.url)
    open_("#change"); enter(f"http://{LAN}:{PORT}/#/{NAME}")
    check("full URL", lands(f"http://{LAN}:{PORT}"), pg.url)
    open_("#change"); enter(f"{LAN}:{PORT}")
    check("ip:port", lands(f"http://{LAN}:{PORT}"), pg.url)
    open_("#change"); enter(f"127.0.0.1:{DEAD}")
    check("a failed new address keeps the saved one", fails() and pg.evaluate("localStorage.getItem('clad.origin')") == f"http://{LAN}:{PORT}")

    # ---- log in
    home = f"http://{LAN}:{PORT}"
    pg.goto("about:blank"); pg.goto(PAGE)
    check("the saved address is used by itself", lands(home), pg.url)
    pg.goto(home + "/#/signup"); pg.wait_for_selector("#authform")
    pg.evaluate("localStorage.removeItem('clad.app')"); pg.reload(); pg.wait_for_selector("#authform")    # a normal browser tab
    h = header(pg)
    check("tab, login: header and card both have their logo", h["logos"] == 2 and h["name"] and not h["home"], h)
    pg.fill("#authform [name=name]", NAME); pg.fill("#authform [name=password]", PASSWORD)
    pg.click("#authbtn")
    pg.wait_for_selector("#usermenu .umbtn", timeout=15000)
    check("login works", pg.is_visible("#usermenu .umbtn"))
    if not pg.evaluate("fetch('/api/auth/me').then(r => r.json()).then(u => u.is_admin)"):
        sys.exit("this test needs a CLAD_DATA without users: only the first account is an admin and sees the test project")

    # ---- a normal tab keeps its header
    pg.goto(home + "/#/"); pg.wait_for_selector("#projlist [data-key]")
    h = header(pg)
    check("tab, project list: logo, name and the bar as before", h["logos"] == 1 and h["name"] and not h["home"] and h["line"] == "1px" and h["height"] == 44, h)
    ids = studies(pg)
    for what, path in PAGES.items():
        h = header(pg, home + path.format(p=NAME, **ids))
        check(f"tab, {what}: logo and name, no home icon, no new tooltip",
              h["logos"] == 1 and h["name"] and not h["home"] and h["label"] is None and h["title"] in (None, "Back to Clad"), h)

    # ---- restart with the same profile
    ctx.close(); ctx, pg = launch()
    pg.goto(PAGE)
    check("restart goes straight to the saved address", lands(home), pg.url)
    try:
        pg.wait_for_selector("#usermenu .umbtn", timeout=15000); ok = True
    except Exception:
        ok = False
    check("the login survived the restart", ok)

    # ---- the app known by the mark alone (no display-mode): one window
    check("after the connect page this profile is the app, without display-mode",
          pg.evaluate("document.documentElement.classList.contains('app') && !matchMedia('(display-mode: standalone)').matches"))
    pg.goto(f"{home}/#/{NAME}/assembly")
    pg.screenshot(path=str(OUT / "desktop-connected.png"))
    same_window(ctx, pg, home, "marked")

    # ---- a normal browser tab is as before
    pg.evaluate("localStorage.removeItem('clad.app')")
    viewer(pg, home, "assembly")
    check("tab: no app look", not pg.evaluate("document.documentElement.classList.contains('app')"))

    def window_(what, action, ready, url):
        try:
            with ctx.expect_page(timeout=15000) as info:
                action()
            w = info.value
            w.wait_for_function(ready, timeout=40000)
            check(f"tab: the {what} window opens", url in w.url and w.url.startswith(home), w.url)
            time.sleep(1.5); w.screenshot(path=str(OUT / f"desktop-win-{what}.png")); w.close()
        except Exception as e:
            check(f"tab: the {what} window opens", False, str(e)[:200])

    window_("simulate", lambda: tool(pg, "static"), "window.__sim && window.__sim.S.bodies.length >= 2", "/sim.html")
    window_("print", lambda: pg.click(".dl a[data-print]"), "document.readyState === 'complete' && !!document.querySelector('canvas')", "/print.html")
    window_("render", lambda: tool(pg, "render"), "document.readyState === 'complete' && !!document.querySelector('canvas')", "/render.html")
    check("tab: the viewer stayed", pg.url.startswith(f"{home}/#/{NAME}/assembly"), pg.url)
    ids = studies(pg)
    pg.goto(f"{home}/sim.html#/{NAME}/{ids['sim']}"); pg.wait_for_function(ONE_BODY, timeout=40000); time.sleep(1.0)
    pg.route(f"**/api/sims/{ids['sim']}", lambda r: r.fulfill(status=500, json={"detail": "no"}) if r.request.method == "PATCH" else r.continue_())
    before = len(errs)
    pg.fill("#sname", "unsaved in a tab"); pg.click("#top .brand"); pg.wait_for_timeout(1500)
    check("tab: leaving unsaved work asks the browser's question, as before", errs[before:] == ["dialog "] and "/sim.html" in pg.url, (errs[before:], pg.url))
    del errs[before:]
    pg.unroute(f"**/api/sims/{ids['sim']}")
    pg.evaluate("window.__sim.S.dirty = false")

    # ---- the saved address does not answer
    open_("#change")
    pg.evaluate(f"localStorage.setItem('clad.origin', 'http://127.0.0.1:{DEAD}')")
    open_()
    check("saved address unreachable: message with it, field filled", fails() and f"http://127.0.0.1:{DEAD}" in msg() and pg.input_value(field) == f"http://127.0.0.1:{DEAD}", msg())
    check("it is not thrown away", pg.evaluate("localStorage.getItem('clad.origin')") == f"http://127.0.0.1:{DEAD}")
    pg.set_viewport_size({"width": 400, "height": 640}); time.sleep(0.3)
    pg.screenshot(path=str(OUT / "desktop-narrow.png"))
    ctx.close()

shutil.rmtree(profile, ignore_errors=True)
HUNG_SOCK.close()


def app_window(b, pg, home):
    """The window the program opens: Clad's name is in its title bar, so the page shows no second logo or name."""
    check("app window: display-mode is standalone", pg.evaluate("matchMedia('(display-mode: standalone)').matches"))
    pg.goto(home + "/#/login"); pg.wait_for_selector("#authform")
    h = header(pg)
    check("app, login: only the card has the logo", h["logos"] == 1 and not h["name"], h)
    pg.fill("#authform [name=name]", NAME); pg.fill("#authform [name=password]", PASSWORD); pg.click("#authbtn")
    pg.wait_for_selector("#usermenu .umbtn", timeout=15000)
    pg.goto(home + "/#/"); pg.wait_for_selector("#projlist [data-key]")
    h = header(pg)
    check("app, project list: no logo, name or home icon", h["logos"] == 0 and not h["brand"], h)
    check("app, project list: the bar is one surface with the page's own bar and is low", h["line"] == "0px" and h["bg"] == h["bar"] and h["height"] <= 36, h)
    pg.click("#usermenu .umbtn")
    check("app, project list: the account menu opens", pg.is_visible("#usermenu .umenu"))
    pg.screenshot(path=str(OUT / "desktop-app-list.png"))
    ids = studies(pg)
    for what, path in PAGES.items():
        h = header(pg, home + path.format(p=NAME, **ids))
        check(f"app, {what}: no logo or name, a home icon called All projects",
              h["logos"] == 0 and not h["name"] and h["home"] and h["title"] == h["label"] == "All projects", h)
        pg.screenshot(path=str(OUT / f"desktop-app-{what}.png"))
        pg.get_by_role("link", name="All projects").click(); pg.wait_for_selector("#projlist [data-key]", timeout=15000)
        check(f"app, {what}: the home icon goes to the project list", pg.url.split("#")[0] == home + "/" and pg.url.split("#")[-1] in (home + "/", "/"), pg.url)
    pg.goto(home + "/#/"); pg.wait_for_selector("#projlist [data-key]")
    pg.evaluate("localStorage.removeItem('clad.app')")
    pg.reload(); pg.wait_for_selector("#projlist [data-key]")
    check("app window without the mark: display-mode is enough", pg.evaluate("document.documentElement.classList.contains('app')"))
    same_window(b.contexts[0], pg, home, "app window")


def through_the_program(p, program):
    """A user's first start, "Change address", a restart and the uninstall, with the real program. The "browser" it finds is a
    script that runs the real Chromium headless with a debugging port to look through."""
    tmp = Path(tempfile.mkdtemp(prefix="desk app "))
    (tmp / "bin").mkdir(); (tmp / "home dir").mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); debug = s.getsockname()[1]
    wrapper = tmp / "bin" / "google-chrome"
    wrapper.write_text(f"#!/bin/sh\n"
                       f"exec '{p.chromium.executable_path}' --headless=new --no-sandbox --use-angle=swiftshader "
                       f"--enable-unsafe-swiftshader --remote-debugging-port={debug} \"$@\"\n")
    wrapper.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp / "home dir"), "PATH": f"{tmp / 'bin'}:/usr/bin:/bin"}
    env.pop("XDG_DATA_HOME", None)
    base = tmp / "home dir" / ".local" / "share" / "clad-desktop"
    installed = str(base / "clad-desktop")

    def run(*args, exe=installed):
        return subprocess.run([exe, *args], env=env, timeout=30, capture_output=True, text=True)

    def connect(port=debug):
        for _ in range(100):
            try:
                return p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("the browser did not start")

    def page(b, end, timeout=15):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for pg in b.contexts[0].pages:
                if pg.url.endswith(end):
                    return pg
            time.sleep(0.2); b.contexts[0].cookies()      # a call to the browser, so that Playwright notices new windows
        return None

    def quit_(b):
        b.new_browser_cdp_session().send("Browser.close")
        time.sleep(2.0)

    def chooser():
        """The list's window: the program serves it while it runs."""
        c = connect()
        for _ in range(100):
            for pg in c.contexts[0].pages:
                if pg.url.startswith("http://127.0.0.1:") and pg.locator("#add").count():
                    return c, pg
            time.sleep(0.2); c.contexts[0].cookies()
        raise RuntimeError("no chooser")

    try:
        first = subprocess.Popen([str(program)], env=env)
        c, pick = chooser()
        check("the downloaded program installs and shows the chooser", Path(installed).exists(), pick.url)
        if pick.is_hidden("#form"):
            pick.click("#add")
        pick.fill("#address", f"{LAN}:{PORT}"); pick.click("#save")
        pick.click(f"#list .open >> text=http://{LAN}:{PORT}")
        pg = page(c, f"{PORT}/#/login")
        check("the picked server opens in the same window", pg is not None and len(c.contexts[0].pages) == 1,
              [x.url for x in c.contexts[0].pages])
        check("the program stays with the window", first.poll() is None)
        app_window(c, pg, f"http://{LAN}:{PORT}")
        pg.goto(f"http://{LAN}:{PORT}/")
        quit_(c)
        first.wait(timeout=40)
        asking = subprocess.Popen([installed, "--switch-server"], env=env)
        c, pick = chooser()
        pick.wait_for_selector("#list .open")
        check("--switch-server shows the saved server", f"{LAN}:{PORT}" in pick.inner_text("#list"), pick.inner_text("#list"))
        quit_(c)
        asking.wait(timeout=40)
        again = subprocess.Popen([installed], env=env)
        b = connect()
        pg = page(b, f"{PORT}/")
        check("the next start goes straight to Clad", pg is not None, [x.url for x in b.contexts[0].pages])
        time.sleep(1.5)
        href = pg.evaluate("location.href")
        check("as the app, with the mark taken off the address",
              href.startswith(f"http://{LAN}:{PORT}/") and "app=1" not in href and pg.evaluate("document.documentElement.classList.contains('app')"), href)
        quit_(b)
        again.wait(timeout=40)
        out = run("--uninstall")
        check("--uninstall removes it with its profile", out.returncode == 0 and not base.exists(), out.stdout + out.stderr)
    except Exception as e:
        check("through the program", False, str(e)[:300])
    finally:
        try:
            connect_quit = p.chromium.connect_over_cdp(f"http://127.0.0.1:{debug}", timeout=1000)
            quit_(connect_quit)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def update_window(p, program):
    """The window the launcher serves when there is a newer release, in a real browser: its texts, keyboard, Later and Update."""
    tmp = Path(tempfile.mkdtemp(prefix="desk upd "))
    for d in ("bin", "home dir", "dist", "snap"):
        (tmp / d).mkdir()
    wrapper = tmp / "bin" / "google-chrome"
    wrapper.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{tmp / 'starts.log'}'\n"); wrapper.chmod(0o755)
    code = program.read_bytes()
    version = lambda v: code + f"\nCLAD-TEST-VERSION:{v}\n".encode()
    download = tmp / "download"; download.write_bytes(version("1.0.0")); download.chmod(0o755)
    env = {"HOME": str(tmp / "home dir"), "PATH": f"{tmp / 'bin'}:/usr/bin:/bin", "CLAD_SNAP_BIN": str(tmp / "snap"), "TMPDIR": os.environ["TMPDIR"],
           "CLAD_DESKTOP_TEST_GRACE_MS": "500"}                  # (this "browser" ends at once: so does the launcher)
    installed = tmp / "home dir" / ".local" / "share" / "clad-desktop" / "clad-desktop"
    subprocess.run([str(download), "--install"], env=env, check=True, capture_output=True, timeout=30)
    # a server used before: a start opens it and then looks for an update (the chooser would have to be answered first)
    (installed.parent / "servers.json").write_text('{"servers":[{"name":"","url":"http://127.0.0.1:1"}],"last":"http://127.0.0.1:1"}')
    (installed.parent / "mode").write_text("web")
    # a release, signed as the release workflow does it
    (tmp / "dist" / "clad-desktop-linux-x86_64").write_bytes(version("1.2.0"))
    (tmp / "dist" / "clad-desktop-windows-x86_64.exe").write_bytes(b"windows")
    pem = tmp / "throwaway.pem"
    ssl = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True).stdout
    ssl("genpkey", "-algorithm", "ed25519", "-out", str(pem))
    public = ssl("pkey", "-in", str(pem), "-pubout", "-outform", "DER")[-32:].hex()
    subprocess.run(["sh", str(ROOT / "desktop" / "sign.sh"), "1.2.0", str(tmp / "dist"), str(pem)], check=True, capture_output=True)

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            f = tmp / "dist" / self.path.rsplit("/", 1)[1]
            body = f.read_bytes()
            time.sleep(1.0 if f.name == "clad-desktop-linux-x86_64" else 0)
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env |= {"CLAD_DESKTOP_TEST_URL": f"http://127.0.0.1:{srv.server_address[1]}", "CLAD_DESKTOP_TEST_REPO": "me/clad", "CLAD_DESKTOP_TEST_PUBKEY": public}
    ask = lambda: subprocess.run([str(installed), "--version"], env=env, capture_output=True, text=True).stdout.split()[-1]

    def start():
        log = tmp / "starts.log"
        log.write_text("")
        for f in ("last-check", "later"):
            (installed.parent / f).unlink(missing_ok=True)
        proc = subprocess.Popen([str(installed)], env=env)
        for _ in range(100):
            urls = [l.split()[0][6:] for l in log.read_text().splitlines() if l.startswith("--app=http://127.0.0.1:")]
            if urls:
                return proc, urls[0]
            time.sleep(0.1)
        proc.kill()
        raise RuntimeError("no update window")

    b = p.chromium.launch(channel=os.environ.get("CLAD_CHANNEL") or None, args=["--no-sandbox"])
    try:
        for press in ("Later", "Update"):
            proc, url = start()
            pg = b.new_page(viewport={"width": 420, "height": 300})
            pg.on("pageerror", lambda e: errs.append("update page " + str(e)))
            pg.goto(url); pg.wait_for_selector("#update:visible")
            text = pg.inner_text("main")
            check(f"update window ({press}): says what is there", "Clad 1.2.0 is available" in text and "You have 1.0.0" in text, text)
            check(f"update window ({press}): Update has the focus, the status is announced",
                  pg.evaluate("document.activeElement.id") == "update" and pg.get_attribute("#msg", "aria-live") == "polite")
            check(f"update window ({press}): everything fits", pg.evaluate("document.documentElement.scrollHeight <= 300 && document.documentElement.scrollWidth <= 420"))
            time.sleep(4.0)
            check(f"update window ({press}): nothing happens by itself", proc.poll() is None and ask() == "1.0.0")
            if press == "Later":
                pg.screenshot(path=str(OUT / "desktop-update-ask.png"))
                pg.keyboard.press("Escape"); proc.wait(10)
                time.sleep(0.5)
                # (window.close() only works in the app window itself, not in a tab that Playwright opened)
                check("update window: Escape is Later: the program ends, nothing is installed", proc.returncode == 0 and ask() == "1.0.0", ask())
                pg.close()
            else:
                pg.keyboard.press("Enter")
                pg.wait_for_selector("#bar:visible"); pg.screenshot(path=str(OUT / "desktop-update-working.png"))
                pg.locator("#msg", has_text="Updated.").wait_for(timeout=20000)
                pg.screenshot(path=str(OUT / "desktop-update-done.png"))
                check("update window: Update installs and says to open Clad again",
                      pg.inner_text("#msg") == "Updated. Close Clad and open it again to use it." and pg.inner_text("#later") == "Close" and ask() == "1.2.0", pg.inner_text("#msg"))
                proc.wait(10)
                check("update window: the program ends", proc.returncode == 0)
    except Exception as e:
        check("update window", False, str(e)[:300])
    finally:
        b.close(); srv.shutdown(); shutil.rmtree(tmp, ignore_errors=True)


test_program = Path(os.environ.get("CLAD_DESKTOP_TEST_BIN", ROOT / "desktop" / "target" / "debug" / "clad-desktop"))
if test_program.exists():
    with sync_playwright() as p:
        update_window(p, test_program)
else:
    print(f"SKIP update window: {test_program} is not built")
program = Path(os.environ.get("CLAD_DESKTOP_BIN", ROOT / "desktop" / "dist" / "clad-desktop-linux-x86_64"))
if program.exists():
    with sync_playwright() as p:
        through_the_program(p, program)
else:
    print(f"SKIP through the program: {program} is not built")
check("no page errors or dialogs", not errs, errs[:5])
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
