"""Settings' Update button (contract 49): a real launcher (a test-server build), a real headless Chromium, a Clad server, This
PC (this checkout's server) and a release server with a throwaway key. The update restarts into the same window.

    cargo build --features test-server        # in desktop/
    CLAD_DESKTOP_BIN=desktop/target/debug/clad-desktop CLAD_CHROME=<chromium>/chrome CLAD_PYTHON=<venv>/bin/python \
        <python with playwright> tests/browser_update.py

Needs openssl. Screenshots go to .shots/ (CLAD_SHOTS)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parent.parent
BIN, CHROME = Path(os.environ["CLAD_DESKTOP_BIN"]).resolve(), os.environ["CLAD_CHROME"]
PYTHON = os.environ.get("CLAD_PYTHON", sys.executable)
OUT = Path(os.environ.get("CLAD_SHOTS", REPO / ".shots"))
OUT.mkdir(parents=True, exist_ok=True)
A = "http://127.0.0.2:8874"
ASSET = "clad-desktop-linux-x86_64"
res, errs, procs = [], [], []
files, slow = {}, [0]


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


tmp = Path(tempfile.mkdtemp(prefix="clad-update-"))
home = tmp / "home"
base = home / ".local/share/clad-desktop"
(tmp / "bin").mkdir(parents=True)
home.mkdir()


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)


class Releases(BaseHTTPRequestHandler):
    def do_GET(self):
        body = files.get(self.path)
        if self.path.endswith(ASSET):
            time.sleep(slow[0])
        self.send_response(404 if body is None else 200)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *a):
        pass


def keypair(name):
    key = tmp / f"{name}.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", key], check=True, capture_output=True)
    public = subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"], check=True,
                            capture_output=True).stdout[-32:]
    return key, public.hex()


def program(version):
    return BIN.read_bytes() + f"\nCLAD-TEST-VERSION:{version}\n".encode()


def publish(key, version):
    data = program(version)
    manifest = tmp / "manifest"
    manifest.write_text(f"clad-desktop manifest 1\nversion {version}\n"
                        f"file {ASSET} {len(data)} {hashlib.sha256(data).hexdigest()}\n")
    subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", manifest, "-out", tmp / "sig"],
                   check=True, capture_output=True)
    latest = "/me/clad/releases/latest/download/clad-desktop.manifest"
    files[latest] = manifest.read_bytes()
    files[latest + ".sig"] = (tmp / "sig").read_bytes()
    files[f"/me/clad/releases/download/v{version}/{ASSET}"] = data


releases = ThreadingHTTPServer(("127.0.0.1", 0), Releases)
threading.Thread(target=releases.serve_forever, daemon=True).start()
(key, public), (other, _) = keypair("key"), keypair("other")

script(tmp / "bin/chromium", f'''[ "$1" = --version ] && {{ echo 'Chromium 161.0'; exit; }}
echo "$*" >> "{tmp}/starts.log"
exec "{CHROME}" --headless=new --no-sandbox --use-angle=swiftshader --enable-unsafe-swiftshader --remote-debugging-port=0 --window-size=1100,760 "$@"
''')
env = {"HOME": str(home), "PATH": f"{tmp}/bin:/usr/bin:/bin", "CLAD_SNAP_BIN": str(tmp / "nosnap"),
       "TMPDIR": str(tmp), **{k: os.environ[k] for k in ("LD_LIBRARY_PATH", "FONTCONFIG_FILE") if k in os.environ},
       "CLAD_DESKTOP_TEST_URL": f"http://127.0.0.1:{releases.server_port}", "CLAD_DESKTOP_TEST_REPO": "me/clad",
       "CLAD_DESKTOP_TEST_PUBKEY": public}
exe = base / "clad-desktop"


def version():
    return subprocess.run([str(exe), "--version"], env=env, capture_output=True, text=True).stdout.split()[1]


def clad_server():
    data = tmp / "server-a"
    host, port = A[7:].split(":")
    e = {**os.environ, "CLAD_DATA": str(data), "CLAD_WORK": str(data / "work"), "CLAD_LIBRARY_SEED": "0",
         "CLAD_SIGNUP": "open"}
    log = open(tmp / "server-a.log", "w")
    procs.append(subprocess.Popen([PYTHON, "-m", "uvicorn", "server.app:app", "--host", host, "--port", port],
                                  cwd=REPO, env=e, stdout=log, stderr=log))
    until(lambda: urllib.request.urlopen(A + "/healthz", timeout=2).status == 200)


def age(name):
    (base / name).write_text(str(int(time.time()) - 7200))


try:
    clad_server()
    download = tmp / "download"
    download.write_bytes(program("1.0.0"))
    download.chmod(0o755)
    subprocess.run([str(download), "--install"], env=env, check=True, capture_output=True)
    # This PC: this checkout's server, in the place of the downloaded one
    script(base / "runtime/1.0.0/bin/clad-local", f'cd "{REPO}"\nexec "{PYTHON}" -m server.local_serve "$@"\n')
    (base / "servers.json").write_text(json.dumps({"servers": [{"name": "Work shop", "url": A}], "last": A}))
    (base / "mode").write_text("web")
    (base / "later").write_text(str(int(time.time())))       # no update window: the button is the way here
    publish(key, "1.0.0")

    with sync_playwright() as p:
        def start():
            port_file = base / "profile/DevToolsActivePort"
            port_file.unlink(missing_ok=True)
            launcher = subprocess.Popen([str(exe)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(launcher)
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{until(lambda: port_file.read_text().split()[0])}")
            pg = until(lambda: b.contexts[0].pages and b.contexts[0].pages[0])
            pg.on("pageerror", lambda e: errs.append(str(e)))
            return launcher, b, pg

        launcher, b, pg = start()

        def at(origin):
            there = (lambda u: re.match(r"http://127\.0\.0\.1:\d+/(#|\?|$)", u)) if origin == "local" else \
                (lambda u: u.startswith(origin + "/"))
            pg.wait_for_url(there, timeout=90000)
            pg.wait_for_load_state("load")

        def settings():
            me = pg.evaluate("async () => (await fetch('/api/auth/me')).status")
            if me != 200:
                r = pg.evaluate("""async () => (await fetch('/api/auth/signup', {method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({name: 'tester', password: 'correct horse battery'})})).status""")
                assert r in (200, 201), r
            origin = "/".join(pg.url.split("/")[:3])
            pg.goto("about:blank")
            pg.goto(origin + "/#/settings")
            pg.wait_for_selector("#s-server", timeout=30000)

        def button():
            return pg.eval_on_selector_all("#s-update", "l => l.map(b => b.textContent)")

        def shot(name):
            time.sleep(0.5)
            pg.screenshot(path=str(OUT / f"upd-{name}.png"))

        def again(origin=A):
            """Through the app's list, so that the launcher hands the page what it knows now."""
            pg.click("#s-manage")
            pg.wait_for_selector("#list >> text=Work shop", timeout=30000)
            if origin == "local":
                pg.click("#local")
            else:
                pg.click("#list >> text=Work shop")
            at(origin)
            settings()

        def windows():
            cdp = b.new_browser_cdp_session()
            got = [t["targetId"] for t in cdp.send("Target.getTargets")["targetInfos"] if t["type"] == "page"]
            cdp.detach()
            return got

        def starts():
            return len((tmp / "starts.log").read_text().splitlines())

        def launchers():
            """The pids of the installed program that run."""
            found = []
            for proc in Path("/proc").glob("[0-9]*"):
                try:
                    if (proc / "cmdline").read_bytes().split(b"\0")[0] == str(exe).encode():
                        found.append(int(proc.name))
                except OSError:
                    pass
            return found

        at(A)
        until(lambda: (base / "last-look").exists())
        settings()
        check("no newer release: no button, and no text about it", button() == []
              and "up to date" not in pg.inner_text("body"), button())
        shot("1-none")

        publish(key, "1.2.0")
        age("last-look")
        cdp = b.new_browser_cdp_session()
        cdp.send("Browser.close")
        launcher.wait(30)
        launcher, b, pg = start()
        at(A)
        until(lambda: (base / "update-available").exists())
        settings()
        again()
        check("a newer release: the button, with its version", button() == ["Update to 1.2.0"], button())
        check("nothing is downloaded before it is pressed", version() == "1.0.0")
        shot("2-button")

        first, before = windows(), starts()
        slow[0] = 3
        pg.click("#s-update")
        pg.wait_for_selector("#text >> text=Updating…", timeout=30000)
        shot("3-updating")
        at(A)
        slow[0] = 0
        check("installed, and the previous program kept", version() == "1.2.0" and (base / "clad-desktop.old").exists())
        until(lambda: launcher.poll() is not None, 30)
        check("the old launcher ended, the new one runs", len(launchers()) == 1 and launchers()[0] != launcher.pid,
              (launchers(), launcher.pid))
        check("the same window on the same server, no second browser",
              windows() == first and starts() == before, (windows(), first, starts(), before))
        settings()
        check("afterwards: no button", button() == [], button())
        shot("4-after")

        # a release that is not signed with our key: refused, and back
        publish(other, "1.3.0")
        (base / "update-available").write_text("1.3.0")
        again()
        pg.click("#s-update")
        pg.wait_for_selector("#msg >> text=not signed with the right key", timeout=30000)
        shot("5-refused")
        check("a bad signature is refused", version() == "1.2.0")
        pg.click("#retry")
        at(A)
        check("Back returns to the server", True)

        # This PC: updates, and comes back there (the release has no local Clad: the one there is used)
        publish(key, "1.3.0")
        settings()
        again("local")
        check("This PC has the button too", button() == ["Update to 1.3.0"], button())
        first, before = windows(), starts()
        pid = launchers()
        pg.click("#s-update")
        until(lambda: version() == "1.3.0")
        until(lambda: launchers() and launchers() != pid and len(launchers()) == 1, 60)
        at("local")
        settings()
        check("This PC: restarted into the same window, on This PC, without the button",
              windows() == first and starts() == before and button() == []
              and pg.eval_on_selector_all("#s-server [aria-current] b", "l => l.map(b => b.textContent)") == ["This PC"],
              (windows(), starts(), button()))
        shot("6-this-pc")
        cdp = b.new_browser_cdp_session()
        cdp.send("Browser.close")
        until(lambda: not launchers(), 60)
    check("the window is closed: the launcher ends and This PC's server stops",
          not (base / "local-ready.json").exists() and not (base / "local-control").exists())
    check("no page errors", not errs, errs)
finally:
    releases.shutdown()
    for p in procs:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
    for proc in Path("/proc").glob("[0-9]*"):         # a browser or launcher left by a failed run: only those of our folder
        try:
            if str(tmp).encode() in (proc / "cmdline").read_bytes():
                os.kill(int(proc.name), 15)
        except OSError:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if res and all(res) else 1)
