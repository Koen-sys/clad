"""Local mode (contract 41): the one-time login link, the loopback-only server, the packs and `serve`'s ready file."""
import hashlib
import http.cookiejar
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from conftest import ROOT
from server import local

VERSION = "9.9.9"


def public_hex(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def pack(name, version=VERSION, extra=None):
    """A small .tar.xz pack: <name>/VERSION and a Python package."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as t:
        files = {f"{name}/VERSION": version + "\n", f"{name}/site-packages/clad_fake_{name}.py": "OK = True\n", **(extra or {})}
        for path, text in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(text.encode())
            t.addfile(info, io.BytesIO(text.encode()))
    return buf.getvalue()


class Releases:
    """A fake release download folder with a signed manifest."""

    def __init__(self):
        self.files, self.cut = {}, set()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = outer.files.get(self.path.lstrip("/"))
                if data is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data[:len(data) // 2] if self.path.lstrip("/") in outer.cut else data)

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.key = Ed25519PrivateKey.generate()

    def publish(self, name="sim", data=None, version=VERSION, sha=None, key=None):
        data = pack(name) if data is None else data
        fname = f"clad-pack-{name}-{VERSION}-linux-x86_64.tar.xz"
        self.files[fname] = data
        manifest = (f"clad-desktop manifest 1\nversion {version}\nfile clad-desktop-linux-x86_64 5 {'0' * 64}\n"
                    f"file {fname} {len(data)} {sha or hashlib.sha256(data).hexdigest()}\n").encode()
        self.files["clad-desktop.manifest"] = manifest
        self.files["clad-desktop.manifest.sig"] = (key or self.key).sign(manifest)
        return fname


@pytest.fixture
def releases():
    r = Releases()
    yield r
    r.http.shutdown()
    r.http.server_close()


@pytest.fixture
def runtime(tmp_path, monkeypatch, releases):
    (tmp_path / "VERSION").write_text(VERSION + "\n")
    for k, v in {"CLAD_RUNTIME": str(tmp_path), "CLAD_PACKS": str(tmp_path / "packs"), "CLAD_PACK_URL": releases.url,
                 "CLAD_PACK_PUBKEY": public_hex(releases.key)}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(local, "_sizes", {})
    monkeypatch.setattr(local, "_sizes_tried", -1e9)
    monkeypatch.setattr(local, "_jobs", {})
    before = list(sys.path)
    yield tmp_path
    sys.path[:] = before


def leftovers(runtime):
    return sorted(p.name for p in (runtime / "packs").glob("*")) if (runtime / "packs").is_dir() else []


# ------------------------------------------------------------------ login link and loopback
def test_login_token_is_single_use_and_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(local.time, "monotonic", lambda: now[0])
    t = local.new_login_token()
    assert len(t) >= 43
    assert not local.use_login_token("wrong") and not local.use_login_token("") and not local.use_login_token(None)
    assert local.use_login_token(t)
    assert not local.use_login_token(t)
    t = local.new_login_token()
    now[0] += 59
    assert local.use_login_token(t)
    t = local.new_login_token()
    now[0] += 61
    assert not local.use_login_token(t)


@pytest.mark.parametrize("client,host,ok", [
    ("127.0.0.1", "127.0.0.1:5000", True), ("::1", "[::1]:5000", True), ("127.0.0.1", "localhost", True),
    ("192.168.1.5", "127.0.0.1", False), ("127.0.0.1", "evil.example:5000", False), ("127.0.0.1", "", False),
    ("10.0.0.2", "10.0.0.1:5000", False)])
def test_only_this_computer(client, host, ok):
    assert local.request_allowed({"client": (client, 1), "headers": [(b"host", host.encode())]}) is ok


# ------------------------------------------------------------------ packs
def test_pack_install(runtime, releases):
    releases.publish()
    assert local.state("sim") == {"pack": "sim", "installed": False, "size": None}
    size = local.sizes()["sim"]
    assert local.gate("POST", "/api/sims/3/run") == {"pack": "sim", "installed": False, "size": size}
    assert local.gate("GET", "/api/sims/3/run") is None and local.gate("POST", "/api/sims/3/duplicate") is None
    local.install("sim")
    assert local.installed("sim") and leftovers(runtime) == ["sim"]
    assert local.gate("POST", "/api/sims/3/run") is None
    import clad_fake_sim                    # active without a restart
    assert clad_fake_sim.OK
    (runtime / "VERSION").write_text("10.0.0\n")
    assert not local.installed("sim"), "a pack of another bundle version does not count"


@pytest.mark.parametrize("case,said", [("signature", "not signed with the right key"), ("changed", "not signed with the right key"),
                                       ("sha", "hash in the manifest"), ("partial", "not complete"),
                                       ("version", "another version"), ("content", "expected content")])
def test_pack_refused(runtime, releases, case, said):
    if case == "signature":
        releases.publish(key=Ed25519PrivateKey.generate())
    elif case == "sha":
        releases.publish(sha="ab" * 32)
    elif case == "version":
        releases.publish(version="9.9.8")
    elif case == "content":
        releases.publish(data=pack("render"))
    else:
        fname = releases.publish()
        if case == "partial":
            releases.cut.add(fname)
        else:
            releases.files["clad-desktop.manifest"] += b"file x 1 " + b"0" * 64 + b"\n"
    with pytest.raises(Exception) as err:
        local.install("sim")
    assert said in str(err.value) or case == "partial", str(err.value)
    assert not local.installed("sim") and leftovers(runtime) == []


def test_pack_members_cannot_leave_the_folder(runtime, releases):
    releases.publish(data=pack("sim", extra={"../../escaped": "x"}))
    with pytest.raises(tarfile.TarError):
        local.install("sim")
    assert not (runtime / "escaped").exists() and not (runtime / "packs/escaped").exists() and leftovers(runtime) == []


def test_download_needs_https_or_loopback(runtime, monkeypatch):
    monkeypatch.setenv("CLAD_PACK_URL", "http://example.com/releases")
    with pytest.raises(local.PackError, match="not https"):
        local.fetch_manifest()


# ------------------------------------------------------------------ clad-local serve
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


class Client:
    def __init__(self, base):
        self.base, self.jar = base, http.cookiejar.CookieJar()
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect,
                                                urllib.request.HTTPCookieProcessor(self.jar)).open

    def __call__(self, path, body=None, method=None, headers=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     method=method, headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with self.open(req, timeout=30) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()


def start(tmp_path, data, env=None, args=("--port", "0")):
    ready = tmp_path / "ready.json"
    base = {k: v for k, v in os.environ.items() if not k.startswith("CLAD_") or k == "CLAD_LIBRARY_SEED"}
    p = subprocess.Popen([sys.executable, "-m", "server.local_serve", "serve", "--data", str(data), *args,
                          "--ready-file", str(ready)], cwd=ROOT, env={**base, **(env or {})}, stderr=subprocess.PIPE, text=True)
    return p, ready


def wait_ready(p, ready):
    end = time.time() + 60
    while not ready.exists():
        assert p.poll() is None, p.stderr.read()
        assert time.time() < end, "no ready file"
        time.sleep(0.05)
    return json.loads(ready.read_text())


def test_serve(tmp_path, releases):
    (tmp_path / "rt").mkdir()
    (tmp_path / "rt/VERSION").write_text(VERSION + "\n")
    releases.publish()
    env = {"CLAD_RUNTIME": str(tmp_path / "rt"), "CLAD_PACK_URL": releases.url, "CLAD_PACK_PUBKEY": public_hex(releases.key),
           "CLAD_HOST": "0.0.0.0", "CLAD_TRUST_LOOPBACK": "1", "CLAD_SIGNUP": "open"}          # must all be overruled
    data = tmp_path / "data"
    p, ready = start(tmp_path, data, env)
    try:
        info = wait_ready(p, ready)
        assert set(info) == {"version", "port", "login_url", "pid"}
        assert info["version"] == VERSION and info["pid"] == p.pid and info["port"] > 0
        base = f"http://127.0.0.1:{info['port']}"
        assert info["login_url"].startswith(base + "/login/once?t=")
        assert ready.stat().st_mode & 0o777 == 0o600 and (data / "service.token").stat().st_mode & 0o777 == 0o600

        # only on the loopback address
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.2", info["port"]), timeout=2).close()

        anon, me = Client(base), Client(base)
        assert anon("/healthz")[0] == 200
        assert anon("/api/projects")[0] == 401, "no anonymous loopback admin"
        assert anon("/api/projects", headers={"Host": "evil.example"})[0] == 403
        config = json.loads(anon("/api/auth/config")[2])
        assert config == {"signup": False, "local": True}
        assert anon("/api/auth/signup", {"email": "a@b.example", "password": "long enough 1"})[0] == 403

        assert anon("/login/once?t=wrong")[0] == 403 and anon("/login/once")[0] == 403
        path = info["login_url"][len(base):]
        status, headers, _ = me(path)
        assert status == 303 and headers["location"] == "/" and "HttpOnly" in headers["set-cookie"]
        assert anon(path)[0] == 403, "the link works once"
        user = json.loads(me("/api/auth/me")[2])
        assert user["is_admin"] is True

        token = (data / "service.token").read_text().strip()
        assert anon("/api/projects", headers={"Authorization": f"Bearer {token}"})[0] == 200

        # the pack: state, a refused action, install, progress
        packs = {x["pack"]: x for x in json.loads(me("/api/local/packs")[2])}
        assert set(packs) == {"sim", "render", "print"} and packs["sim"]["installed"] is False and packs["sim"]["size"] > 0
        status, _, body = me("/api/sims/1/run", {}, "POST")
        assert status == 404 or (status == 409 and json.loads(body)["pack"] == "sim")
        assert anon("/api/local/packs/sim", {}, "POST")[0] == 401
        assert me("/api/local/packs/nope", {}, "POST")[0] == 404
        assert me("/api/local/packs/sim", {}, "POST")[0] == 202
        end = time.time() + 20
        while not (state := {x["pack"]: x for x in json.loads(me("/api/local/packs")[2])}["sim"])["installed"]:
            assert state.get("state") != "failed" and time.time() < end, state
            time.sleep(0.1)

        # a second server on the same data folder
        other, _ = start(tmp_path / "rt", data, env)
        assert other.wait(30) == 3 and "already running" in other.stderr.read()

        t0 = time.time()
        p.send_signal(signal.SIGTERM)
        assert p.wait(10) == 0 and time.time() - t0 < 10
        assert not ready.exists()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", info["port"]), timeout=2).close()

        # the next start: the same account, a new link
        p, ready = start(tmp_path, data, env)
        again = wait_ready(p, ready)
        assert again["port"] == info["port"], "the same address, so the browser keeps its localStorage"
        me2 = Client(f"http://127.0.0.1:{again['port']}")
        assert me2(again["login_url"].split(str(again["port"]), 1)[1])[0] == 303
        assert json.loads(me2("/api/auth/me")[2])["id"] == user["id"]
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(15)


def test_port_is_remembered(tmp_path):
    from server.local_serve import listen_socket

    def port_of(sock):
        with sock:
            return sock.getsockname()[1]

    first = port_of(listen_socket(tmp_path, 0))
    assert port_of(listen_socket(tmp_path, 0)) == first
    with listen_socket(tmp_path, 0) as taken:
        taken.listen()
        other = port_of(listen_socket(tmp_path, 0))          # in use: a new one, which is then remembered
    assert other != first and port_of(listen_socket(tmp_path, 0)) == other
    (tmp_path / "local-port").write_text("nonsense")
    assert port_of(listen_socket(tmp_path, 0)) > 0
    assert port_of(listen_socket(tmp_path, first)) == first and (tmp_path / "local-port").read_text() != f"{first}\n"


def test_serve_failures(tmp_path):
    (tmp_path / "file").write_text("x")
    for data, args, code in [(tmp_path / "file/data", ("--port", "0"), 4), (tmp_path / "d", ("--port", "99999"), 5),
                             (tmp_path / "d", ("--port", "x"), 2)]:
        p, ready = start(tmp_path, data, args=args)
        err = p.communicate(timeout=60)[1]
        assert p.returncode == code and len(err.strip().splitlines()) == 1 and err.startswith("clad-local: "), (p.returncode, err)
        assert not ready.exists()


def test_web_mode_is_unchanged(admin):
    assert admin.get("/login/once?t=x").status_code == 404
    assert admin.get("/api/local/packs").status_code == 404
    assert "local" not in admin.get("/api/auth/config").json()
