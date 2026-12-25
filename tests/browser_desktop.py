"""Headless check of the desktop app's connect page (contract 28), opened from file://, against a running test server.
usage: python tests/browser_desktop.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8861), CLAD_DATA (empty of users),
CLAD_WORK, CLAD_CHANNEL ("chromium" = the full browser instead of the headless shell), CLAD_DESKTOP_BIN (the desktop program;
default desktop/dist/clad-desktop-linux-x86_64: with it the page is also opened the way a user does, through that program)
The server must listen on 0.0.0.0: the page connects to this computer's network address, as the app does. Builds its own small
project and account. Never point it at the live server."""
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
EMAIL, PASSWORD = f"desk{int(time.time())}@example.com", "correct horse battery"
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
    label: a.getAttribute('aria-label'), line: getComputedStyle(top).borderBottomWidth, bg: getComputedStyle(top).backgroundColor, height: top.offsetHeight };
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
    check("the address is saved after connecting", saved() == f"http://{LAN}:{PORT}", saved())
    check("#change: filled field, does not connect by itself", (time.sleep(1.5), pg.url == PAGE + "#change" and pg.input_value(field) == f"http://{LAN}:{PORT}")[1], pg.url)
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
    h = header(pg)
    check("tab, login: header and card both have their logo", h["logos"] == 2 and h["name"] and not h["home"], h)
    pg.fill("#authform [name=name]", "Desk"); pg.fill("#authform [name=email]", EMAIL); pg.fill("#authform [name=password]", PASSWORD)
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

    # ---- the windows Clad opens itself
    pg.goto(f"{home}/#/{NAME}/assembly")
    pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=40000); time.sleep(1.5)
    pg.screenshot(path=str(OUT / "desktop-connected.png"))

    def window_(what, action, ready, url):
        try:
            with ctx.expect_page(timeout=15000) as info:
                action()
            w = info.value
            w.wait_for_function(ready, timeout=40000)
            check(f"the {what} window opens", url in w.url and w.url.startswith(home), w.url)
            time.sleep(1.5); w.screenshot(path=str(OUT / f"desktop-win-{what}.png")); w.close()
        except Exception as e:
            check(f"the {what} window opens", False, str(e)[:200])

    def tool(t):
        pg.click("#toolsbtn"); pg.click(f"#toolsmenu [data-t={t}]")

    window_("simulate", lambda: tool("static"), "window.__sim && window.__sim.S.bodies.length >= 2", "/sim.html")
    window_("print", lambda: pg.click(".dl a[data-print]"), "document.readyState === 'complete' && !!document.querySelector('canvas')", "/print.html")
    window_("render", lambda: tool("render"), "document.readyState === 'complete' && !!document.querySelector('canvas')", "/render.html")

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
    pg.fill("#authform [name=email]", EMAIL); pg.fill("#authform [name=password]", PASSWORD); pg.click("#authbtn")
    pg.wait_for_selector("#usermenu .umbtn", timeout=15000)
    pg.goto(home + "/#/"); pg.wait_for_selector("#projlist [data-key]")
    h = header(pg)
    check("app, project list: no logo, name or home icon", h["logos"] == 0 and not h["brand"], h)
    check("app, project list: the bar blends into the page and is low", h["line"] == "0px" and h["bg"] == "rgba(0, 0, 0, 0)" and h["height"] <= 36, h)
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
    # a window Clad opens itself is an app window too, not a tabbed browser window
    pg.goto(f"{home}/#/{NAME}/assembly")
    pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0", timeout=40000)
    with b.contexts[0].expect_page(timeout=15000) as info:
        pg.click(".dl a[data-print]")
    w = info.value; w.wait_for_load_state()
    check("app: a window Clad opens is an app window", w.evaluate("matchMedia('(display-mode: standalone)').matches"), w.url)
    w.close()


def through_the_program(p, program):
    """A user's first start, "Change address", a restart and the uninstall, with the real program. The "browser" it finds is a
    script that runs the real Chromium headless with a debugging port to look through."""
    tmp = Path(tempfile.mkdtemp(prefix="desk app "))
    (tmp / "bin").mkdir(); (tmp / "home dir").mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); debug = s.getsockname()[1]
    wrapper = tmp / "bin" / "google-chrome"
    wrapper.write_text(f"#!/bin/sh\nexec '{p.chromium.executable_path}' --headless=new --no-sandbox --use-angle=swiftshader "
                       f"--enable-unsafe-swiftshader --remote-debugging-port={debug} \"$@\"\n")
    wrapper.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp / "home dir"), "PATH": f"{tmp / 'bin'}:/usr/bin:/bin"}
    env.pop("XDG_DATA_HOME", None)
    base = tmp / "home dir" / ".local" / "share" / "clad-desktop"
    installed = str(base / "clad-desktop")

    def run(*args, exe=installed):
        return subprocess.run([exe, *args], env=env, timeout=30, capture_output=True, text=True)

    def connect():
        for _ in range(100):
            try:
                return p.chromium.connect_over_cdp(f"http://127.0.0.1:{debug}")
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("the browser did not start")

    def page(b, end, timeout=15):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for pg in b.contexts[0].pages:
                if pg.url.endswith(end):
                    return pg
            time.sleep(0.2)
        return None

    def quit_(b):
        b.new_browser_cdp_session().send("Browser.close")
        time.sleep(2.0)

    try:
        out = run(exe=str(program))
        check("the downloaded program installs and opens", out.returncode == 0 and Path(installed).exists(), out.stderr)
        b = connect()
        pg = page(b, "/clad-desktop/connect.html")
        check("it shows connect.html from its own folder", pg is not None, [x.url for x in b.contexts[0].pages])
        pg.fill("#addr", f"{LAN}:{PORT}"); pg.press("#addr", "Enter")
        pg.wait_for_url(f"http://{LAN}:{PORT}/**", timeout=12000)
        check("it connects", True)
        app_window(b, pg, f"http://{LAN}:{PORT}")
        pg.goto(f"http://{LAN}:{PORT}/")
        quit_(b)
        # (headless Chromium does not hand a second start over to the running one, so it is closed first)
        out = run("--change-address")
        b = connect()
        change = page(b, "connect.html#change")
        check("--change-address opens the page for it", out.returncode == 0 and change is not None, [x.url for x in b.contexts[0].pages])
        time.sleep(1.5)
        check("there the saved address is filled in and it does not connect by itself",
              change.url.endswith("#change") and change.input_value("#addr") == f"http://{LAN}:{PORT}", change.url)
        quit_(b)
        run()
        b = connect()
        check("the next start goes straight to Clad", page(b, f"{PORT}/") is not None, [x.url for x in b.contexts[0].pages])
        quit_(b)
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


program = Path(os.environ.get("CLAD_DESKTOP_BIN", ROOT / "desktop" / "dist" / "clad-desktop-linux-x86_64"))
if program.exists():
    with sync_playwright() as p:
        through_the_program(p, program)
else:
    print(f"SKIP through the program: {program} is not built")
check("no page errors or dialogs", not errs, errs[:5])
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
