"""Switching servers in place (contract 48): a real launcher (a test-server build), a real headless Chromium, two Clad servers
and This PC (this checkout's server). One window and one browser start all along.

    cargo build --features test-server        # in desktop/
    CLAD_DESKTOP_BIN=desktop/target/debug/clad-desktop CLAD_CHROME=<chromium>/chrome CLAD_PYTHON=<venv>/bin/python \
        <python with playwright> tests/browser_inplace.py

Headless Chromium has no desktop to hand links to, so this checks the window's own way (the launcher's page), not the
clad-desktop: links. Screenshots go to .shots/ (CLAD_SHOTS)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parent.parent
BIN, CHROME = Path(os.environ["CLAD_DESKTOP_BIN"]).resolve(), os.environ["CLAD_CHROME"]
PYTHON = os.environ.get("CLAD_PYTHON", sys.executable)
OUT = Path(os.environ.get("CLAD_SHOTS", REPO / ".shots"))
OUT.mkdir(parents=True, exist_ok=True)
A, B = "http://127.0.0.2:8872", "http://127.0.0.3:8873"
HERE = "This PC"
res, errs, procs = [], [], []


def check(name, ok, extra=""):
    res.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def until(what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            got = what()
        except Exception:
            got = None
        if got:
            return got
        time.sleep(0.05)
    raise TimeoutError(getattr(what, "__name__", "condition"))


tmp = Path(tempfile.mkdtemp(prefix="clad-inplace-"))
home = tmp / "home"
base = home / ".local/share/clad-desktop"
(tmp / "bin").mkdir(parents=True)
home.mkdir()


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)


# the browser the launcher finds: Chromium, headless, with a debugging port
script(tmp / "bin/chromium", f'''[ "$1" = --version ] && {{ echo 'Chromium 161.0'; exit; }}
echo "$*" >> "{tmp}/starts.log"
exec "{CHROME}" --headless=new --no-sandbox --use-angle=swiftshader --enable-unsafe-swiftshader --remote-debugging-port=0 --window-size=1100,760 "$@"
''')
env = {"HOME": str(home), "PATH": f"{tmp}/bin:/usr/bin:/bin", "CLAD_SNAP_BIN": str(tmp / "nosnap"),
       "TMPDIR": str(tmp), **{k: os.environ[k] for k in ("LD_LIBRARY_PATH", "FONTCONFIG_FILE") if k in os.environ}}


def server(url, name):
    host, port = url[7:].split(":")
    data = tmp / name
    e = {**os.environ, "CLAD_DATA": str(data), "CLAD_WORK": str(data / "work"), "CLAD_LIBRARY_SEED": "0",
         "CLAD_SIGNUP": "open"}
    log = open(tmp / f"{name}.log", "w")
    p = subprocess.Popen([PYTHON, "-m", "uvicorn", "server.app:app", "--host", host, "--port", port], cwd=REPO, env=e,
                         stdout=log, stderr=log)
    procs.append(p)
    until(lambda: urllib.request.urlopen(url + "/healthz", timeout=2).status == 200)
    return p


def alive(pid):
    try:
        return ") Z " not in Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False


def local_pid():
    return json.loads((base / "local-ready.json").read_text())["pid"]


try:
    server(A, "server-a")
    server_b = server(B, "server-b")
    subprocess.run([str(BIN), "--install"], env=env, check=True, capture_output=True)
    exe = base / "clad-desktop"
    version = subprocess.run([str(exe), "--version"], env=env, capture_output=True, text=True).stdout.split()[1]
    # This PC: this checkout's server, in the place of the downloaded one
    script(base / f"runtime/{version}/bin/clad-local",
           f'cd "{REPO}"\nexec "{PYTHON}" -m server.local_serve "$@"\n')
    (base / "servers.json").write_text(json.dumps(
        {"servers": [{"name": "Work shop", "url": A}, {"name": "Attic", "url": B}], "last": A}))
    (base / "mode").write_text("web")
    launcher = subprocess.Popen([str(exe)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    procs.append(launcher)
    port_file = base / "profile/DevToolsActivePort"
    port = until(lambda: port_file.read_text().split()[0])
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        ctx = b.contexts[0]
        pg = until(lambda: ctx.pages and ctx.pages[0])
        pg.on("pageerror", lambda e: errs.append(str(e)))
        cdp = b.new_browser_cdp_session()

        def windows():
            return [t["targetId"] for t in cdp.send("Target.getTargets")["targetInfos"] if t["type"] == "page"]

        first = windows()

        def same(step):
            starts = (tmp / "starts.log").read_text().splitlines()
            check(f"{step}: still the one window, one browser start", windows() == first and len(starts) == 1,
                  (windows(), len(starts)))

        def at(origin):
            """There, and loaded. This PC: any port, but not the launcher's page (nor the login link on the way)."""
            there = (lambda u: re.match(r"http://127\.0\.0\.1:\d+/(#|\?|$)", u)) if origin == HERE else \
                (lambda u: u.startswith(origin + "/"))
            pg.wait_for_url(there, timeout=90000)
            pg.wait_for_load_state("load")

        def settings(signup=False):
            if signup:
                r = pg.evaluate("""async () => (await fetch('/api/auth/signup', {method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({name: 'tester', password: 'correct horse battery'})})).status""")
                assert r in (200, 201), r
            origin = "/".join(pg.url.split("/")[:3])
            pg.goto("about:blank")            # a full load: the page that is there does not know of the login yet
            pg.goto(origin + "/#/settings")
            pg.wait_for_selector("#s-server", timeout=30000)

        def selected():
            return pg.eval_on_selector_all("#s-server [aria-current] b", "l => l.map(b => b.textContent)")

        def shot(name):
            time.sleep(0.4)
            pg.screenshot(path=str(OUT / f"inplace-{name}.png"))

        def pick(server):
            pg.click(f'#s-server [data-server="{server}"]')

        def door():
            return pg.evaluate("() => JSON.parse(sessionStorage.getItem('clad.servers')).door")

        at(A)
        check("the app's window starts on the server used last", len(first) == 1, first)
        settings(signup=True)
        check("its Settings list has it selected", selected() == ["Work shop"], selected())
        shot("1-web-a")

        pick(B)
        at(B)
        settings(signup=True)
        check("web to web: the other server, selected, with the list", selected() == ["Attic"], selected())
        check("web to web: remembered", json.loads((base / "servers.json").read_text())["last"] == B)
        same("web to web")
        shot("2-web-b")

        # another origin's page has the launcher's address, and can do nothing with it but go there
        link = door()
        got = pg.evaluate("""async d => {
            const tried = async (url, opt) => { try { const r = await fetch(url, opt); return r.type + ':' + await r.text(); }
                                                catch { return 'refused'; } };
            return [await tried(d + 'state?seen=0'), await tried(d + 'to?url=local', {method: 'POST', mode: 'no-cors'}),
                    await tried(d, {mode: 'no-cors'})];
        }""", link)
        time.sleep(1.5)
        check("a server's page reads nothing from the launcher's, and cannot start This PC",
              all(g in ("refused", "opaque:") for g in got) and not (base / "local-ready.json").exists()
              and pg.url.startswith(B), got)

        pick("local")
        at(HERE)
        until(lambda: (base / "local-ready.json").exists())
        pid = local_pid()
        check("web to This PC: logged in", pg.evaluate("async () => (await fetch('/api/auth/me')).status") == 200)
        settings()
        check("web to This PC: selected, one local server", selected() == ["This PC"] and alive(pid), selected())
        check("web to This PC: remembered", (base / "mode").read_text() == "local")
        same("web to This PC")
        shot("3-this-pc")

        pick(A)
        at(A)
        settings()
        check("This PC to web: still logged in there", selected() == ["Work shop"], selected())
        until(lambda: not alive(pid), 20)
        check("This PC to web: its server is stopped", not (base / "local-ready.json").exists())
        same("This PC to web")

        pick("local")
        at(HERE)
        until(lambda: (base / "local-ready.json").exists())
        pid = local_pid()
        settings()
        pg.click("#s-manage")
        pg.wait_for_selector("#list li >> text=Attic", timeout=30000)
        check("Manage: the list in the same window, This PC's server kept", alive(pid))
        same("Manage")
        shot("4-manage")
        pg.click("#list >> text=Attic")
        at(B)
        settings()
        until(lambda: not alive(pid), 20)
        check("picked in the list: there, and This PC's server stopped", selected() == ["Attic"], selected())
        same("picked in the list")

        server_b.terminate()
        server_b.wait()
        pick(A)
        at(A)
        settings()
        pick(B)
        pg.wait_for_selector("#msg >> text=Can't reach Attic.", timeout=30000)
        check("a server that does not answer: the list says so, no error page", pg.url.startswith("http://127.0.0.1:"))
        same("unreachable")
        shot("5-unreachable")
        pg.click("#local")
        at(HERE)
        until(lambda: (base / "local-ready.json").exists())
        settings()
        check("This PC picked in the list: selected", selected() == ["This PC"], selected())
        pid = local_pid()
        same("This PC from the list")
        cdp.send("Browser.close")        # (headless does not end with its last page as an app window does)
    launcher.wait(30)
    check("the window is closed: the launcher ends and This PC's server stops",
          not alive(pid) and not (base / "local-ready.json").exists() and not (base / "local-control").exists())
    check("no page errors", not errs, errs)
finally:
    for p in procs:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
    for proc in Path("/proc").glob("[0-9]*"):         # a browser left behind by a failed run: only those of our folder
        try:
            if str(tmp).encode() in (proc / "cmdline").read_bytes():
                os.kill(int(proc.name), 15)
        except OSError:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if res and all(res) else 1)
