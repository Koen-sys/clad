import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import anthropic
import httpx2
import pytest
from starlette.testclient import TestClient

from conftest import FakeClient, PNG, ROOT, new_user, TMP


def api_err(cls, status, msg="x"):
    req = httpx2.Request("GET", "http://x")
    return cls(msg, response=httpx2.Response(status, request=req), body=None)


# 1 -------------------------------------------------------------------------------- ownership
def test_first_user_is_admin_and_owns_old_projects(admin, seeded):
    names = [p["slug"] for p in admin.get("/api/projects").json()]
    assert seeded["slug"] in names
    assert admin.get(f"/api/projects/{seeded['slug']}").status_code == 200
    assert admin.get(f"/api/versions/{seeded['vid']}/mesh").status_code == 200


def test_second_user_sees_nothing_of_others(admin, second, seeded):
    s = seeded["slug"]
    assert second.get("/api/projects").json() == []
    routes = [("GET", f"/api/projects/{s}"), ("GET", f"/api/projects/{s}/parts"), ("GET", f"/api/projects/{s}/mesh"),
              ("GET", f"/api/projects/{s}/comments"), ("GET", f"/api/projects/{s}/messages"),
              ("GET", f"/api/projects/{s}/assembly"), ("GET", f"/api/projects/{s}/assembly/anything"),
              ("GET", f"/api/projects/{s}/designer"), ("GET", f"/api/projects/{s}/uploads/{'0' * 32}.png"),
              ("GET", f"/api/versions/{seeded['vid']}"), ("GET", f"/api/versions/{seeded['vid']}/mesh"),
              ("GET", f"/api/versions/{seeded['vid']}/files/part.stl"),
              ("GET", f"/api/comments/{seeded['cid']}/snapshot"), ("GET", f"/api/messages/{seeded['mid']}/snapshot"),
              ("POST", f"/api/projects/{s}/messages"), ("POST", f"/api/projects/{s}/comments"),
              ("PATCH", f"/api/projects/{s}"), ("POST", f"/api/projects/{s}/parts"),
              ("POST", f"/api/projects/{s}/versions"), ("POST", f"/api/projects/{s}/import"),
              ("PATCH", f"/api/comments/{seeded['cid']}"), ("DELETE", f"/api/comments/{seeded['cid']}"),
              ("POST", f"/api/comments/{seeded['cid']}/replies"), ("POST", f"/api/versions/{seeded['vid']}/measure"),
              ("POST", f"/api/versions/{seeded['vid']}/thumbnail")]
    for method, url in routes:
        r = second.request(method, url, json={})
        assert r.status_code == 404, (method, url, r.status_code, r.text)
    assert second.post("/api/comments/seen", json={"ids": [seeded["cid"]]}).status_code == 404
    assert second.get("/api/wait?timeout=0").status_code == 403
    # an unknown project looks exactly the same as someone else's
    assert second.get("/api/projects/nope").status_code == 404
    # own projects work, and are invisible to the admin-less first user? (admin sees all)
    mine = second.post("/api/projects", json={"name": "Mine"}).json()
    assert mine["assistant"] == "builtin"
    assert second.get(f"/api/projects/{mine['slug']}").status_code == 200
    assert [p["slug"] for p in second.get("/api/projects").json()] == [mine["slug"]]
    assert mine["slug"] in [p["slug"] for p in admin.get("/api/projects").json()]      # admin sees all


def test_unauthenticated_is_401_but_public_stuff_works(appmod):
    anon = TestClient(appmod.app)
    assert anon.get("/api/projects").status_code == 401
    assert anon.get("/api/presence").status_code == 401
    assert anon.get("/healthz").status_code == 200
    assert anon.get("/").status_code == 200
    assert anon.get("/api/auth/config").json() == {"signup": True}
    assert anon.get("/api/auth/me").status_code == 401
    bad = TestClient(appmod.app)
    bad.cookies.set("clad_session", "garbage")
    assert bad.get("/api/projects").status_code == 401


def test_cross_origin_post_refused(admin):
    r = admin.post("/api/projects", json={"name": "x"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


# 2 -------------------------------------------------------------------------------- sessions
def test_cookie_flags_and_hashed_tokens(appmod, admin):
    cl = TestClient(appmod.app)
    r = cl.post("/api/auth/login", json={"email": "ADMIN@example.com", "password": "correct horse"})
    assert r.status_code == 200
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=lax" in sc and "clad_session=" in sc
    token = cl.cookies.get("clad_session")
    import sqlite3
    con = sqlite3.connect(appmod.DB_PATH)
    hashes = [x[0] for x in con.execute("SELECT token_hash FROM sessions")]
    assert token not in hashes and len(hashes[0]) == 64
    stored = con.execute("SELECT pw_hash FROM users WHERE email='admin@example.com'").fetchone()[0]
    assert stored.startswith("scrypt$16384$8$1$") and "correct horse" not in stored


def test_secure_cookie_flag(appmod, admin, monkeypatch):
    monkeypatch.setenv("CLAD_SECURE_COOKIES", "1")
    r = TestClient(appmod.app).post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_logout_invalidates_session(appmod, admin):
    cl = TestClient(appmod.app)
    cl.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"})
    token = cl.cookies.get("clad_session")
    assert cl.get("/api/auth/me").status_code == 200
    assert cl.post("/api/auth/logout").status_code == 200
    stale = TestClient(appmod.app)
    stale.cookies.set("clad_session", token)
    assert stale.get("/api/auth/me").status_code == 401
    assert stale.get("/api/projects").status_code == 401


def test_password_change(appmod, admin):
    u = new_user(appmod, "pw@example.com", "old password 1")
    other = TestClient(appmod.app)
    other.post("/api/auth/login", json={"email": "pw@example.com", "password": "old password 1"})
    assert u.post("/api/me/password", json={"old": "wrong", "new": "new password 1"}).status_code == 400
    assert u.post("/api/me/password", json={"old": "old password 1", "new": "short"}).status_code == 400
    assert u.post("/api/me/password", json={"old": "old password 1", "new": "new password 1"}).status_code == 200
    assert u.get("/api/auth/me").status_code == 200                      # this session stays
    assert other.get("/api/auth/me").status_code == 401                  # others are logged out
    fresh = TestClient(appmod.app)
    assert fresh.post("/api/auth/login", json={"email": "pw@example.com", "password": "old password 1"}).status_code == 401
    assert fresh.post("/api/auth/login", json={"email": "pw@example.com", "password": "new password 1"}).status_code == 200


def test_login_rate_limit_and_identical_errors(appmod, admin):
    from server import auth
    auth.reset_rate_limits()
    cl = TestClient(appmod.app)
    a = cl.post("/api/auth/login", json={"email": "ghost@example.com", "password": "whatever 123"})
    b = cl.post("/api/auth/login", json={"email": "admin@example.com", "password": "whatever 123"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()
    for _ in range(8):
        assert cl.post("/api/auth/login", json={"email": "admin@example.com", "password": "nope nope"}).status_code == 401
    # 10 failures so far: the next attempt is blocked, even with the right password
    r = cl.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"})
    assert r.status_code == 429
    auth.reset_rate_limits()
    assert cl.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200


def test_signup_validation_and_duplicates(appmod, admin):
    cl = TestClient(appmod.app)
    assert cl.post("/api/auth/signup", json={"email": "bad", "password": "long enough 1"}).status_code == 400
    assert cl.post("/api/auth/signup", json={"email": "a@b.co", "password": "short"}).status_code == 400
    assert cl.post("/api/auth/signup", json={"email": "ADMIN@example.com", "password": "long enough 1"}).status_code == 409


def test_signup_closed(appmod, admin, monkeypatch):
    monkeypatch.setenv("CLAD_SIGNUP", "closed")
    cl = TestClient(appmod.app)
    assert cl.get("/api/auth/config").json() == {"signup": False}
    assert cl.post("/api/auth/signup", json={"email": "c@example.com", "password": "long enough 1"}).status_code == 403


# 3 -------------------------------------------------------------------------------- API key
def test_api_key_encrypted_never_returned(appmod, admin, monkeypatch):
    from server import keys
    secret = "sk-ant-api03-SECRETSECRETSECRET-a1b2"
    fake = FakeClient([])
    monkeypatch.setattr(keys, "make_client", lambda key: fake)
    u = new_user(appmod, "keyuser@example.com")
    r = u.put("/api/me/settings", json={"api_key": secret, "model": "claude-haiku-5-5", "name": "Kay"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_api_key"] and body["api_key_hint"] == "sk-ant-…a1b2" and body["model"] == "claude-haiku-5-5"
    assert secret not in json.dumps(body) and secret not in u.get("/api/auth/me").text
    assert secret not in json.dumps(u.get("/api/me/usage").json())
    raw = Path(appmod.DB_PATH).read_bytes()
    assert secret.encode() not in raw and b"SECRETSECRET" not in raw
    import sqlite3
    enc = sqlite3.connect(appmod.DB_PATH).execute("SELECT api_key_enc FROM users WHERE email='keyuser@example.com'").fetchone()[0]
    assert keys.decrypt(enc) == secret
    assert (Path(appmod.DATA) / "secret.key").stat().st_mode & 0o777 == 0o600
    assert (Path(appmod.DATA) / "service.token").stat().st_mode & 0o777 == 0o600
    assert u.put("/api/me/settings", json={"model": "gpt-4"}).status_code == 400
    assert u.delete("/api/me/api_key").json()["has_api_key"] is False
    assert not os.environ.get("ANTHROPIC_API_KEY")


def test_api_key_rejected(appmod, admin, monkeypatch):
    from server import keys
    monkeypatch.setattr(keys, "make_client", lambda key: FakeClient([], list_error=api_err(anthropic.AuthenticationError, 401)))
    u = new_user(appmod, "badkey@example.com")
    r = u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "x" * 40})
    assert r.status_code == 400 and r.json()["detail"] == "That API key was not accepted"
    assert u.get("/api/auth/me").json()["has_api_key"] is False
    assert u.put("/api/me/settings", json={"api_key": "short"}).status_code == 400


def test_key_not_in_build_subprocess_env(appmod):
    assert "CLAD_SECRET_KEY" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ


# 4 -------------------------------------------------------------------------------- service access
def test_loopback_and_service_token(appmod, admin, seeded, service, monkeypatch):
    assert service.get("/api/projects").status_code == 200
    token = (Path(appmod.DATA) / "service.token").read_text().strip()
    remote = TestClient(appmod.app)
    assert remote.get("/api/projects").status_code == 401
    assert remote.get("/api/projects", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert remote.get("/api/projects", headers={"Authorization": "Bearer wrong"}).status_code == 401
    monkeypatch.setenv("CLAD_TRUST_LOOPBACK", "0")
    assert service.get("/api/projects").status_code == 401
    assert service.get("/api/projects", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert seeded["slug"] in [p["slug"] for p in service.get("/api/projects", headers={"Authorization": f"Bearer {token}"}).json()]


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def live_server(appmod, admin, seeded):
    port = _free_port()
    env = dict(os.environ)
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    import urllib.request
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start: " + proc.stdout.read().decode()[-2000:])
    yield port
    proc.terminate()
    proc.wait(10)


def run_cli(port, *args, **env):
    e = {**os.environ, "CLAD_URL": f"http://127.0.0.1:{port}", **env}
    e.pop("CLAD_TOKEN", None)
    e.update({k: v for k, v in env.items()})
    return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], capture_output=True, text=True, env=e, timeout=60)


def test_cli_works_through_loopback_and_token(live_server, seeded):
    r = run_cli(live_server, "projects")
    assert r.returncode == 0 and seeded["slug"] in r.stdout, r.stdout + r.stderr
    r = run_cli(live_server, "parts", seeded["slug"])
    assert r.returncode == 0 and "placed" in r.stdout or "v1" in r.stdout, r.stdout + r.stderr


def test_cli_without_loopback_needs_token(appmod, seeded, monkeypatch):
    """Server with CLAD_TRUST_LOOPBACK=0: no token -> 401, with the token file -> works."""
    port = _free_port()
    env = {**os.environ, "CLAD_TRUST_LOOPBACK": "0"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        import urllib.request
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        no_token = run_cli(port, "projects", CLAD_DATA=str(TMP / "nonexistent"))
        assert no_token.returncode != 0 and "401" in (no_token.stdout + no_token.stderr)
        ok = run_cli(port, "projects")                   # CLAD_DATA points at the data dir with service.token
        assert ok.returncode == 0 and seeded["slug"] in ok.stdout, ok.stdout + ok.stderr
        ok2 = run_cli(port, "projects", CLAD_DATA=str(TMP / "nonexistent"), CLAD_TOKEN=(Path(os.environ["CLAD_DATA"]) / "service.token").read_text())
        assert ok2.returncode == 0
    finally:
        proc.terminate()
        proc.wait(10)


# 7 -------------------------------------------------------------------------------- resident-only events
def test_wait_ignores_builtin_projects(appmod, admin, service, monkeypatch):
    from server import designer
    monkeypatch.setattr(designer, "notify", lambda ref: False)          # no designer run in this test
    u = new_user(appmod, "waiter@example.com")
    mine = u.post("/api/projects", json={"name": "Builtin Wait"}).json()
    assert mine["assistant"] == "builtin"
    before = service.get("/api/wait?timeout=0").json()["events"]
    assert u.post(f"/api/projects/{mine['slug']}/messages", json={"text": "hi claude"}).status_code == 201
    after = service.get("/api/wait?timeout=0").json()["events"]
    assert [e for e in after if e["project"] == mine["slug"]] == []
    assert len(after) == len(before)
    # a resident project's message does wake it
    res = service.post("/api/projects", json={"name": "Resident Wait"}).json()
    assert res["assistant"] == "resident"
    # the user message must come from a user (the service default author is 'user')
    service.post(f"/api/projects/{res['slug']}/messages", json={"text": "wake up"})
    ev = service.get("/api/wait?timeout=0").json()["events"]
    assert any(e["project"] == res["slug"] for e in ev)
    assert not any(e["project"] == mine["slug"] for e in ev)


def test_user_cannot_post_as_claude(appmod, admin):
    u = new_user(appmod, "spoof@example.com")
    mine = u.post("/api/projects", json={"name": "Spoof"}).json()
    from server import designer
    import server.designer as d
    d_notify = d.notify
    d.notify = lambda ref: False
    try:
        m = u.post(f"/api/projects/{mine['slug']}/messages", json={"text": "x", "author": "claude"}).json()
    finally:
        d.notify = d_notify
    assert m["author"] == "user"


# 5 -------------------------------------------------------------------------------- generate endpoint
def jpeg():
    return b"\xff\xd8\xff\xe0" + b"\x00" * 100


def test_generate_validations(appmod, admin, monkeypatch):
    from server import designer, keys
    monkeypatch.setattr(designer, "start", lambda pid: None)       # don't run the designer here
    monkeypatch.setattr(keys, "make_client", lambda key: FakeClient([]))
    u = new_user(appmod, "gen@example.com")
    assert u.post("/api/projects/generate", data={"prompt": "a box"}).status_code == 400       # no key yet
    assert u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "k" * 40}).status_code == 200
    assert u.post("/api/projects/generate", data={"prompt": "  "}).status_code == 400
    # not an image, whatever the name says
    r = u.post("/api/projects/generate", data={"prompt": "a box"}, files=[("image", ("cat.png", b"GIF-not-really" + b"0" * 50, "image/png"))])
    assert r.status_code == 400
    r = u.post("/api/projects/generate", data={"prompt": "a box"}, files=[("image", ("x.png", b"<html>" + b"0" * 50, "image/png"))])
    assert r.status_code == 400
    # too big
    big = PNG + b"0" * (5 * 1024 * 1024)
    assert u.post("/api/projects/generate", data={"prompt": "a box"}, files=[("image", ("big.png", big, "image/png"))]).status_code == 413
    # too many
    many = [("image", (f"{i}.png", PNG, "image/png")) for i in range(7)]
    assert u.post("/api/projects/generate", data={"prompt": "a box"}, files=many).status_code == 400
    # nothing was created by the failures
    assert u.get("/api/projects").json() == []
    # success: png + jpeg stored under uploads/, project is builtin, owned by the user, auto-named
    r = u.post("/api/projects/generate", data={"prompt": "a small box with a lid"},
               files=[("image", ("a.png", PNG, "image/png")), ("image", ("b.jpg", jpeg(), "image/jpeg"))])
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["assistant"] == "builtin" and p["name"] == "Untitled design" and p["name_auto"] is True
    msgs = u.get(f"/api/projects/{p['slug']}/messages").json()
    assert len(msgs) == 1 and msgs[0]["author"] == "user" and msgs[0]["text"] == "a small box with a lid"
    assert len(msgs[0]["images"]) == 2
    assert u.get(msgs[0]["images"][0]).headers["content-type"] == "image/png"
    assert u.get(msgs[0]["images"][1]).headers["content-type"] == "image/jpeg"
    files = list((Path(appmod.DATA) / "projects" / str(p["id"]) / "uploads").iterdir())
    assert sorted(f.suffix for f in files) == [".jpg", ".png"]
    # with a name
    r = u.post("/api/projects/generate", data={"prompt": "x", "name": "My Name"})
    assert r.json()["name"] == "My Name" and r.json()["name_auto"] is False
    # another user can't fetch the images
    other = new_user(appmod, "gen2@example.com")
    assert other.get(msgs[0]["images"][0]).status_code == 404
    # chat message with images (multipart) and the JSON form keep working
    r = u.post(f"/api/projects/{p['slug']}/messages", data={"text": "see this"}, files=[("image", ("c.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 30, "image/webp"))])
    assert r.status_code == 201 and len(r.json()["images"]) == 1
    assert u.post(f"/api/projects/{p['slug']}/messages", json={"text": "plain"}).status_code == 201
    bad = u.post(f"/api/projects/{p['slug']}/messages", data={"text": "x"}, files=[("image", ("c.png", b"nope" * 20, "image/png"))])
    assert bad.status_code == 400


def test_images_allowed_for_resident_projects(service, appmod):
    p = service.post("/api/projects", json={"name": "Resident Img"}).json()
    r = service.post(f"/api/projects/{p['slug']}/messages", data={"text": "x"}, files=[("image", ("c.png", PNG, "image/png"))])
    assert r.status_code == 201 and len(r.json()["images"]) == 1
