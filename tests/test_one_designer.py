"""Contract 26: one assistant, the Designer. The migration, what the host session may see, who gets what, no API use."""
import ast
import asyncio
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

import pytest
from starlette.testclient import TestClient

from conftest import BOX, PNG, PNG_URL, ROOT
from test_accounts import live_server, run_cli  # noqa: F401  (fixture)
from test_mcp import ORIGIN, _limits, account, call, mods, sign_in, text, web  # noqa: F401  (fixtures)
from test_print_api import PIN, PLA, make_project, materials, run

STORED_KEY = b"gAAAAA-STORED-KEY-CIPHERTEXT-0123456789"
STORED_HINT = "sk-test-hint-zz9q"


@pytest.fixture(autouse=True)
def _signups(appmod):
    """The whole suite signs up users from one address: these tests neither inherit that limit nor add to it."""
    from server import auth
    saved = dict(auth._FAILS)
    auth._FAILS.clear()
    yield
    auth._FAILS.clear()
    auth._FAILS.update(saved)


# ---------------------------------------------------------------- migration
def dump(path, drop=()):
    con = sqlite3.connect(path)
    out = {}
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})") if (table, r[1]) not in drop]
        out[table] = (cols, sorted(map(repr, con.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall())))
    con.close()
    return out


def test_migration_drops_the_choice_and_the_keys(appmod, admin, tmp_path):
    from server import auth
    old = tmp_path / "clad.db"
    src, dst = sqlite3.connect(appmod.DB_PATH), sqlite3.connect(old)
    src.backup(dst)
    src.close()
    dst.executescript("""
        DROP TABLE IF EXISTS designer_runs;
        ALTER TABLE users ADD COLUMN model TEXT NOT NULL DEFAULT 'claude-opus-5-5';
        ALTER TABLE users ADD COLUMN api_key_enc TEXT;
        ALTER TABLE users ADD COLUMN api_key_hint TEXT;
        ALTER TABLE users ADD COLUMN default_assistant TEXT;
        ALTER TABLE projects ADD COLUMN assistant TEXT NOT NULL DEFAULT 'builtin';
        CREATE TABLE designer_runs(id INTEGER PRIMARY KEY, user_id INTEGER, project_id INTEGER, status TEXT);
    """)
    dst.execute("UPDATE users SET api_key_enc=?, api_key_hint=?, default_assistant='own'", (STORED_KEY.decode(), STORED_HINT))
    for name, assistant in (("m-resident", "resident"), ("m-builtin", "builtin"), ("m-own", "own")):
        dst.execute("INSERT INTO projects(name, slug, printer, created, assistant) VALUES(?,?,'{}',?,?)",
                    (name, f"{name}-{uuid.uuid4().hex[:6]}", time.time(), assistant))
    dst.execute("INSERT INTO designer_runs(user_id, project_id, status) VALUES(1, 1, 'ok')")
    dst.commit()
    dst.close()
    assert STORED_KEY in old.read_bytes()
    dropped = {(t, c) for t, cols in auth.DROPPED.items() for c in cols}
    before = dump(old, dropped)

    auth.migrate(old, tmp_path / "data", tmp_path / "work", tmp_path / "bk")

    con = sqlite3.connect(old)
    assert not dropped & {(t, r[1]) for t in ("users", "projects") for r in con.execute(f"PRAGMA table_info({t})")}
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    for f in tmp_path.glob("clad.db*"):
        data = f.read_bytes()
        assert STORED_KEY not in data and STORED_HINT.encode() not in data, f.name
    assert dump(old) == before                       # every table, row and remaining column is as it was
    once = old.read_bytes()
    auth.migrate(old, tmp_path / "data", tmp_path / "work", tmp_path / "bk")
    assert old.read_bytes() == once or dump(old) == before


# ---------------------------------------------------------------- who the host session hears
@pytest.fixture(scope="module")
def boss(web, appmod, admin):
    """The admin, on a client that can sign in an MCP app."""
    c = TestClient(appmod.app, base_url=ORIGIN)
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"})
    assert r.status_code == 200, r.text
    c.user = r.json()
    return c


def project(client, name):
    r = client.post("/api/projects", json={"name": f"{name} {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    return r.json()


def say(client, slug, words):
    r = client.post(f"/api/projects/{slug}/messages", json={"text": words})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def events(service, slug=None):
    r = service.get("/api/wait", params={"timeout": 0, **({"project": slug} if slug else {})})
    assert r.status_code == 200, r.text
    return [e for e in r.json()["events"] if slug is None or e["project"] == slug]


def test_non_admin_project_never_reaches_the_host(web, appmod, admin, service):
    user = account(appmod, "nohost@example.com")
    p = project(user, "Private")
    slug = p["slug"]
    assert p["host"] is False
    r = user.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"})
    assert r.status_code == 201, r.text
    say(user, slug, "secret message")
    vid = r.json()["version"]["id"]
    body = {"version_id": vid, "text": "secret comment", "selections": [], "snapshot": PNG_URL}
    assert user.post(f"/api/projects/{slug}/comments", json=body).status_code == 201
    assert user.post(f"/api/projects/{slug}/comments", json={**body, "draft": True}).status_code == 201
    assert user.post(f"/api/projects/{slug}/batches/send", json={"note": "secret note"}).status_code == 201
    service.post("/api/presence", json={"agent": "claude"})
    assert events(service, slug) == []
    assert not [e for e in events(service) if e["project"] == slug]
    state = user.get(f"/api/projects/{slug}/activity").json()["state"]
    assert state["connected"] is False and state["mcp"] is False and state["state"] == "idle", state
    # what the host does there all the same leaves no trace of its presence
    assert service.get(f"/api/projects/{slug}/comments?all=1").status_code == 200
    assert service.post(f"/api/projects/{slug}/activity", json={"text": "looking"}).status_code == 200
    state = user.get(f"/api/projects/{slug}/activity").json()["state"]
    assert state["connected"] is False and state["state"] == "idle", state


def test_non_admin_print_is_not_reviewed_by_the_host(web, appmod, admin, service):
    from server.print import profiles
    if not profiles.slicer_status()[0]:
        pytest.skip("no slicer")
    user = account(appmod, "printer@example.com")
    slug = make_project(user, (("pin", PIN),))
    materials(user, slug, pin=PLA)
    service.post("/api/presence", json={"agent": "claude"})
    j = run(user, slug)
    assert j["status"] == "ready" and j["review"] == "none", j
    assert events(service, slug) == []


def test_host_project_is_delivered_once_either_way(web, appmod, boss, service):
    tok = sign_in(web, boss)["access_token"]
    p = project(boss, "Both")
    slug = p["slug"]
    assert p["host"] is True
    # the host session reads first
    mid = say(boss, slug, "for whoever comes first")
    assert [e["id"] for e in events(service, slug) if e["type"] == "message"] == [mid]
    assert service.post(f"/api/projects/{slug}/messages/read", json={"upto": mid}).status_code == 200
    assert events(service, slug) == []
    assert "for whoever comes first" not in text(web, tok, "get_work", project=slug)
    # the owner's MCP connection reads first
    say(boss, slug, "second round")
    assert "second round" in text(web, tok, "get_work", project=slug)
    assert events(service, slug) == []
    msgs = service.get(f"/api/projects/{slug}/messages").json()
    assert all(m["read_by_claude"] for m in msgs if m["author"] == "user")


def wait_coroutine(web, appmod, boss, slug, limit):
    """-> (coroutine of a real wait_for_work, its connection info) for a wait that the test can drop."""
    from server import mcp_server, oauth
    tok = sign_in(web, boss)["access_token"]
    info = oauth.verify_access(tok, ORIGIN + "/mcp")
    c = mcp_server.Call(info["uid"], {"project": slug, "timeout_s": limit}, info)

    class Session:
        async def report_progress(self, *a):
            pass

    class Ctx:
        session = Session()

    return mcp_server.t_wait_for_work(c, Ctx()), info


def test_events_are_withheld_only_while_the_owner_waits(web, appmod, boss, service, mods):
    server = mods[1]
    p = project(boss, "Waiting")
    slug = p["slug"]
    mine = project(boss, "Elsewhere")["slug"]

    async def scenario():
        coro, _info = wait_coroutine(web, appmod, boss, slug, 30)
        task = asyncio.create_task(coro)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if server.waiting(boss.user["id"], p["id"]):
                break
        assert server.waiting(boss.user["id"], p["id"])
        # written straight to the database, so that the wait has not seen it when it is dropped
        with appmod.db() as con:
            for pid_slug in (slug, mine):
                pid = appmod.project_row(con, pid_slug)["id"]
                con.execute("INSERT INTO messages(project_id, author, text, created) VALUES(?,'user','held',?)",
                            (pid, time.time()))
        assert events(service, slug) == []
        assert len(events(service, mine)) == 1          # only the project it waits on
        task.cancel()                                   # the client stops the call
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not server.waiting(boss.user["id"], p["id"])
        assert len(events(service, slug)) == 1

    asyncio.run(scenario())


def test_a_dead_wait_cannot_hold_events_back(web, appmod, boss, service, mods):
    server = mods[1]
    p = project(boss, "Dead wait")
    slug = p["slug"]
    say(boss, slug, "stuck?")
    uid = boss.user["id"]
    try:
        # the connection dropped but the task has not cleaned up
        info = {"uid": uid}
        server._WAITS[uid] = {p["id"]: [(info, time.monotonic() + 100)]}
        assert events(service, slug) == []
        info["gone"] = True
        assert len(events(service, slug)) == 1
        # a wait that is never cleaned up runs out with its own time limit; also the one on all projects
        server._WAITS[uid] = {"*": [({"uid": uid}, time.monotonic() + 0.3)]}
        assert events(service, slug) == []
        time.sleep(0.4)
        assert len(events(service, slug)) == 1
    finally:
        server._WAITS.pop(uid, None)


def test_another_users_wait_withholds_nothing(web, appmod, boss, service, mods):
    server = mods[1]
    p = project(boss, "Not theirs")
    say(boss, p["slug"], "hello")
    other = account(appmod, "otherwaiter@example.com")
    try:
        server._WAITS[other.user["id"]] = {"*": [({}, time.monotonic() + 30)]}
        assert len(events(service, p["slug"])) == 1
    finally:
        server._WAITS.pop(other.user["id"], None)


def handoff(web, appmod, boss, service, mods, monkeypatch, grace):
    """A message arrives for a host project, the owner's wait_for_work answers "New work". -> (slug, token)"""
    server = mods[1]
    monkeypatch.setattr(server, "HANDOFF_GRACE", grace)
    slug = project(boss, "Handoff")["slug"]
    say(boss, slug, "first")
    coro, _info = wait_coroutine(web, appmod, boss, slug, 20)
    assert "New work" in asyncio.run(coro)
    assert not server._waits(boss.user["id"])            # the wait itself is over
    assert events(service, slug) == []                   # still kept for the get_work that follows
    return slug, sign_in(web, boss)["access_token"]


def test_handoff_ends_when_get_work_has_read(web, appmod, boss, service, mods, monkeypatch):
    slug, tok = handoff(web, appmod, boss, service, mods, monkeypatch, 60)
    assert "first" in text(web, tok, "get_work", project=slug)
    assert events(service, slug) == []
    say(boss, slug, "second")                            # long before the grace period is over
    assert [e["text"] for e in events(service, slug)] == ["second"]


def test_handoff_without_get_work_releases(web, appmod, boss, service, mods, monkeypatch):
    slug, _tok = handoff(web, appmod, boss, service, mods, monkeypatch, 1.5)
    time.sleep(1.7)
    assert [e["text"] for e in events(service, slug)] == ["first"]


# ---------------------------------------------------------------- the host session's presence
def test_browser_sessions_never_mark_the_host_connected(appmod, admin, service):
    appmod.PRESENCE.update(last_seen=None, activity=None, activity_project=None, waiting=0)
    slug = project(admin, "Browser build")["slug"]
    r = admin.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"})
    assert r.status_code == 201, r.text
    assert admin.post(f"/api/projects/{slug}/activity", json={"text": "from a browser"}).status_code == 200
    say(admin, slug, "hi")
    agent = {"X-Clad-Agent": "claude"}
    assert admin.post(f"/api/projects/{slug}/messages/read", json={"upto": 10**9}, headers=agent).status_code == 200
    assert admin.post("/api/presence", json={"agent": "claude"}).status_code == 403
    assert admin.get("/api/wait", params={"timeout": 0}).status_code == 403
    assert appmod.PRESENCE["last_seen"] is None and appmod.PRESENCE["activity"] is None, appmod.PRESENCE
    assert service.get("/api/presence").json()["connected"] is False
    # the host session's own build does
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v2"})
    assert r.status_code == 201, r.text
    assert service.get("/api/presence").json()["connected"] is True


# ---------------------------------------------------------------- old clients, describing without a key
def test_old_clients_change_nothing(appmod, admin):
    user = account(appmod, "oldtab@example.com")
    r = user.post("/api/projects", json={"name": "Old tab", "assistant": "resident"})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    assert r.json()["host"] is False and "assistant" not in r.json()
    before = user.get(f"/api/projects/{slug}").json()
    r = user.patch(f"/api/projects/{slug}", json={"assistant": "builtin"})
    assert r.status_code < 500, r.text
    after = user.get(f"/api/projects/{slug}").json()
    assert {k: v for k, v in after.items() if k != "updated"} == {k: v for k, v in before.items() if k != "updated"}
    me = user.get("/api/auth/me").json()
    for body in ({"api_key": "x" * 40}, {"default_assistant": "resident"}, {"model": "some-model"}):
        r = user.put("/api/me/settings", json=body)
        assert r.status_code < 500, r.text
    assert user.get("/api/auth/me").json() == me and set(me) == {"id", "email", "name", "is_admin"}
    assert user.delete("/api/me/api_key").status_code in (404, 405)
    assert user.get("/api/me/usage").status_code == 404
    assert user.get(f"/api/projects/{slug}/designer").status_code in (404, 405)


def test_describe_needs_no_key(appmod, admin):
    user = account(appmod, "describe@example.com")
    r = user.post("/api/projects/generate", data={"prompt": "a wall hook", "assistant": "builtin"},
                  files=[("image", ("a.png", PNG, "image/png"))])
    assert r.status_code == 201, r.text
    msgs = user.get(f"/api/projects/{r.json()['slug']}/messages").json()
    assert [(m["author"], m["text"], len(m["images"]), m["read_by_claude"]) for m in msgs] == [("user", "a wall hook", 1, False)]


# ---------------------------------------------------------------- the CLI
def test_cli_leaves_other_users_projects_alone(live_server, appmod, admin):  # noqa: F811
    user = account(appmod, "clisecret@example.com")
    p = project(user, "Cli private")
    say(user, p["slug"], "cli secret message")
    r = run_cli(live_server, "inbox")
    assert r.returncode == 0 and "cli secret message" not in r.stdout, r.stdout + r.stderr
    r = run_cli(live_server, "inbox", p["slug"])
    assert "another user" in r.stdout and "cli secret message" not in r.stdout, r.stdout + r.stderr
    r = run_cli(live_server, "wait", "-p", p["slug"], "-t", "1")
    assert r.returncode == 1 and "cli secret message" not in r.stdout, r.stdout + r.stderr
    msgs = user.get(f"/api/projects/{p['slug']}/messages").json()
    assert not msgs[0]["read_by_claude"]


# ---------------------------------------------------------------- no API use left
def test_no_anthropic_api_left():
    crypto = {ROOT / "server/printer/store.py",     # encrypts the printer's access code (contract 29); it no longer guards API keys
              ROOT / "server/local.py"}             # checks the ed25519 signature of local mode's packs (contract 41)
    for f in sorted((ROOT / "server").rglob("*.py")):
        banned = ("anthropic",) if f in crypto else ("anthropic", "cryptography")
        src = f.read_text()
        assert not re.search(r"api\.anthropic\.com|console\.anthropic|x-api-key", src), f.name
        for node in ast.walk(ast.parse(src)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not [n for n in names if n.split(".")[0] in banned], f.name
    assert not (ROOT / "server/keys.py").exists()
    for f in ("requirements.txt", "docker-compose.yml"):
        assert not re.search(r"anthropic|SECRET_KEY|API_KEY", (ROOT / f).read_text(), re.I), f
    code = "import sys, server.app; print('anthropic' in sys.modules)"
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip().endswith("False"), r.stdout + r.stderr
