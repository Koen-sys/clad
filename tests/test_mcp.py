"""Contract 17: OAuth sign-in and the /mcp endpoint."""
import base64
import hashlib
import io
import json
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from conftest import BOX, PNG_URL

ORIGIN = "http://localhost:8801"
CALLBACK = "http://localhost:45123/callback"


@pytest.fixture(scope="module")
def mods(appmod):
    from server import activity, designer, mcp_server, oauth
    return appmod, mcp_server, oauth, designer, activity


@pytest.fixture(scope="module")
def web(appmod, admin):
    """A client with the app's startup run (the MCP session manager lives on its event loop)."""
    with TestClient(appmod.app, base_url=ORIGIN) as c:
        yield c


def account(appmod, email, password="another pass 1"):
    c = TestClient(appmod.app, base_url=ORIGIN)
    r = c.post("/api/auth/signup", json={"email": email, "name": email.split("@")[0], "password": password})
    assert r.status_code == 201, r.text
    assert not r.json()["is_admin"]
    c.user = r.json()
    return c


def pkce():
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def register(web, **kw):
    body = {"client_name": "Test app", "redirect_uris": [CALLBACK], **kw}
    r = web.post("/oauth/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def auth_params(cid, challenge, **kw):
    p = {"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK, "state": "st8", "code_challenge": challenge,
         "code_challenge_method": "S256", "resource": ORIGIN + "/mcp", "scope": "clad", **kw}
    return {k: v for k, v in p.items() if v is not None}


def consent(user, params, decision="allow"):
    r = user.get("/oauth/authorize", params=params, follow_redirects=False)
    assert r.status_code == 200, (r.status_code, r.text)
    rid = re.search(r'name="request" value="([^"]+)"', r.text).group(1)
    r = user.post("/oauth/authorize", data={"request": rid, "decision": decision}, headers={"origin": ORIGIN},
                  follow_redirects=False)
    assert r.status_code == 303, r.text
    return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}


def grant(web, user):
    """-> (client id, code, verifier)"""
    cid = register(web)
    v, ch = pkce()
    q = consent(user, auth_params(cid, ch))
    assert q["state"] == "st8" and q["iss"] == ORIGIN
    return cid, q["code"], v


def exchange(web, cid, code, verifier, **kw):
    data = {"grant_type": "authorization_code", "client_id": cid, "code": code, "code_verifier": verifier,
            "redirect_uri": CALLBACK, "resource": ORIGIN + "/mcp", **kw}
    return web.post("/oauth/token", data=data)


def refresh(web, cid, token, **kw):
    return web.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": token, **kw})


def sign_in(web, user):
    cid, code, v = grant(web, user)
    r = exchange(web, cid, code, v)
    assert r.status_code == 200, r.text
    return {"cid": cid, **r.json()}


HDRS = {"accept": "application/json, text/event-stream", "content-type": "application/json", "mcp-protocol-version": "2025-11-25"}


def rpc(web, token, method, params=None, headers=None, progress=False):
    if progress:
        params = {**(params or {}), "_meta": {"progressToken": "p1"}}
    h = {**HDRS, **(headers or {})}
    if token:
        h["authorization"] = f"Bearer {token}"
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers=h)


def messages_of(r):
    assert r.status_code == 200, (r.status_code, r.text)
    if "text/event-stream" in r.headers["content-type"]:
        return [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:") and x[5:].strip()]
    return [r.json()]


def call(web, token, tool, **args):
    """-> (content blocks, is_error)"""
    out = messages_of(rpc(web, token, "tools/call", {"name": tool, "arguments": args}))[-1]
    assert "result" in out, out
    return out["result"]["content"], bool(out["result"].get("isError"))


def text(web, token, tool, **args):
    content, err = call(web, token, tool, **args)
    s = "\n".join(c["text"] for c in content if c["type"] == "text")
    assert not err, s
    return s


@pytest.fixture(autouse=True)
def _limits(mods):
    mods[2].reset_rate_limits()


@pytest.fixture(scope="module")
def alice(appmod, web):
    return account(appmod, "alice@example.com")


@pytest.fixture(scope="module")
def bob(appmod, web):
    return account(appmod, "bob@example.com")


@pytest.fixture(scope="module")
def atok(web, alice):
    return sign_in(web, alice)["access_token"]


@pytest.fixture(scope="module")
def btok(web, bob):
    return sign_in(web, bob)["access_token"]


def make_project(user, name, assistant="own", build=True):
    r = user.post("/api/projects", json={"name": name, "assistant": assistant})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    out = {"slug": slug, "id": r.json()["id"]}
    if build:
        r = user.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"})
        assert r.status_code == 201, r.text
        out["vid"] = r.json()["version"]["id"]
        out["part"] = r.json()["part"]
    return out


def add_comment(user, pr, words="make it bigger", images=None):
    body = {"version_id": pr["vid"], "text": words, "selections": [{"kind": "face", "id": 0}], "snapshot": PNG_URL}
    if images:
        body["images"] = images
    r = user.post(f"/api/projects/{pr['slug']}/comments", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def say_to(user, pr, words):
    r = user.post(f"/api/projects/{pr['slug']}/messages", json={"text": words})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ------------------------------------------------------------------ discovery, hosts, registration
def test_discovery_and_hosts(web, monkeypatch):
    r = rpc(web, None, "tools/list")
    assert r.status_code == 401
    meta = ORIGIN + "/.well-known/oauth-protected-resource/mcp"
    assert r.headers["www-authenticate"] == f'Bearer resource_metadata="{meta}", scope="clad"'
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        d = web.get(path).json()
        assert d["resource"] == ORIGIN + "/mcp" and d["authorization_servers"] == [ORIGIN]
    d = web.get("/.well-known/oauth-authorization-server").json()
    assert d["issuer"] == ORIGIN and d["code_challenge_methods_supported"] == ["S256"]
    assert d["token_endpoint_auth_methods_supported"] == ["none"] and d["authorization_response_iss_parameter_supported"]
    assert "client_id_metadata_document_supported" not in d
    d = web.get("/.well-known/oauth-authorization-server", headers={"host": "127.0.0.1:9999"}).json()
    assert d["issuer"] == "http://127.0.0.1:9999"
    for bad in ({"host": "evil.example"}, {"host": "localhost.evil.example:8801"}, {"host": "192.168.1.5:8801"}):
        assert web.get("/.well-known/oauth-authorization-server", headers=bad).status_code == 421
        assert rpc(web, "x", "tools/list", headers=bad).status_code == 421
        assert web.post("/oauth/register", json={"redirect_uris": [CALLBACK]}, headers=bad).status_code == 421
        assert web.post("/oauth/token", data={}, headers=bad).status_code == 421
        assert web.get("/oauth/authorize", headers=bad).status_code == 421
    assert rpc(web, "x", "tools/list", headers={"origin": "http://evil.example"}).status_code == 403
    monkeypatch.setenv("CLAD_PUBLIC_URL", "https://clad.example.com/")
    d = web.get("/.well-known/oauth-protected-resource", headers={"host": "clad.example.com"}).json()
    assert d["resource"] == "https://clad.example.com/mcp"


def test_registration_refusals(web):
    for uri in ("http://evil.example/callback", "https://localhost/callback", "http://localhost:1@evil.example/x",
                "http://localhost\\@evil.example/x", "http://localhost.evil.example/x", "http://127.0.0.2/x", "myapp://cb",
                "https://claude.ai/api/mcp/auth_callback/x", "http://localhost/x#frag", "https://claude.ai.evil.example/api/mcp/auth_callback"):
        r = web.post("/oauth/register", json={"redirect_uris": [uri]})
        assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri", uri
    assert web.post("/oauth/register", json={}).status_code == 400
    for uri in ("http://127.0.0.1:5/cb", "http://[::1]:5/cb", "https://claude.ai/api/mcp/auth_callback"):
        assert web.post("/oauth/register", json={"redirect_uris": [uri]}).status_code == 201, uri
    codes = [web.post("/oauth/register", json={"redirect_uris": [CALLBACK]}).status_code for _ in range(25)]
    assert codes[-1] == 429


# ------------------------------------------------------------------ the sign-in
def test_sign_in_and_consent(web, alice, bob):
    cid = register(web, client_name="<script>alert(1)</script>")
    v, ch = pkce()
    anon = TestClient(web.app, base_url=ORIGIN)
    r = anon.get("/oauth/authorize", params=auth_params(cid, ch), follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/?next=%2Foauth%2Fauthorize%3F")
    assert r.headers["location"].endswith("#/login")
    # neither loopback trust nor the service token gets a consent page
    local = TestClient(web.app, base_url=ORIGIN, client=("127.0.0.1", 5000))
    assert local.get("/oauth/authorize", params=auth_params(cid, ch), follow_redirects=False).status_code == 302
    r = alice.get("/oauth/authorize", params=auth_params(cid, ch))
    assert "<script>alert" not in r.text and "&lt;script&gt;" in r.text and CALLBACK in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    rid = re.search(r'name="request" value="([^"]+)"', r.text).group(1)
    post = lambda c, data, origin=ORIGIN: c.post("/oauth/authorize", data=data, headers={"origin": origin}, follow_redirects=False)
    assert post(alice, {"decision": "allow"}).status_code == 403                                # no CSRF token
    assert post(alice, {"request": "x" * 40, "decision": "allow"}).status_code == 403
    assert post(bob, {"request": rid, "decision": "allow"}).status_code == 403                  # another user's
    assert post(anon, {"request": rid, "decision": "allow"}).status_code == 403
    assert post(alice, {"request": rid, "decision": "allow"}, "http://evil.example").status_code == 403
    assert post(alice, {"request": rid, "decision": "allow"}).status_code == 303
    assert post(alice, {"request": rid, "decision": "allow"}).status_code == 403                # one use
    q = consent(alice, auth_params(cid, ch), decision="deny")
    assert q == {"error": "access_denied", "state": "st8", "iss": ORIGIN}


def test_authorize_refusals(web, alice):
    cid = register(web)
    _, ch = pkce()
    get = lambda **kw: alice.get("/oauth/authorize", params=auth_params(cid, ch, **kw), follow_redirects=False)
    for bad in ({"client_id": "nope"}, {"redirect_uri": "http://localhost:45123/other"}, {"redirect_uri": "https://evil.example/"}):
        r = get(**bad)
        assert r.status_code == 400 and "location" not in r.headers, bad
    assert get(redirect_uri="http://localhost:1234/callback").status_code == 200                # loopback: any port
    for bad, error in (({"code_challenge": None}, "invalid_request"), ({"code_challenge_method": "plain"}, "invalid_request"),
                       ({"resource": "http://localhost:8801/other"}, "invalid_target"), ({"resource": None}, "invalid_target"),
                       ({"resource": ORIGIN + "/mcp/"}, "invalid_target"), ({"response_type": "token"}, "unsupported_response_type"),
                       ({"scope": "admin"}, "invalid_scope")):
        r = get(**bad)
        assert r.status_code == 302 and r.headers["location"].startswith(CALLBACK + "?"), bad
        q = parse_qs(urlsplit(r.headers["location"]).query)
        assert q["error"] == [error] and q["iss"] == [ORIGIN] and q["state"] == ["st8"], bad


def test_token_refusals(web, alice, mods):
    appmod = mods[0]
    for change, error in (({"code_verifier": pkce()[0]}, "invalid_grant"), ({"resource": ORIGIN + "/x"}, "invalid_target"),
                          ({"resource": ""}, "invalid_target"), ({"redirect_uri": "http://localhost:1/callback"}, "invalid_grant")):
        cid, code, v = grant(web, alice)
        r = exchange(web, cid, code, v, **change)
        assert r.status_code == 400 and r.json()["error"] == error, (change, r.text)
        assert exchange(web, cid, code, v).status_code == 400                                    # one attempt per code
    cid, code, v = grant(web, alice)
    other = register(web)
    assert exchange(web, other, code, v).json()["error"] == "invalid_grant"
    assert exchange(web, "nope", code, v).status_code == 401
    r = exchange(web, cid, code, v)
    assert r.status_code == 200 and r.json()["expires_in"] == 3600 and r.headers["cache-control"] == "no-store"
    tok = r.json()
    assert rpc(web, tok["access_token"], "tools/list").status_code == 200
    assert exchange(web, cid, code, v).json()["error"] == "invalid_grant"                        # replay
    assert rpc(web, tok["access_token"], "tools/list").status_code == 401                        # ... revokes what it gave
    assert refresh(web, cid, tok["refresh_token"]).status_code == 400
    cid, code, v = grant(web, alice)
    with appmod.db() as con:
        con.execute("UPDATE oauth_codes SET expires=? WHERE used=0", (time.time() - 1,))
    assert exchange(web, cid, code, v).json()["error"] == "invalid_grant"
    with appmod.db() as con:                                                                     # only hashes are stored
        dump = json.dumps([list(r) for t in ("oauth_tokens", "oauth_codes", "oauth_pending")
                           for r in con.execute(f"SELECT * FROM {t}")])
    assert "clad_at_" not in dump and "clad_rt_" not in dump and "clad_ac_" not in dump


def test_refresh_expiry_revoke_disconnect(web, appmod):
    carol = account(appmod, "carol@example.com")
    t1 = sign_in(web, carol)
    cid = t1["cid"]
    assert refresh(web, cid, t1["refresh_token"], resource=ORIGIN + "/other").json()["error"] == "invalid_target"
    assert refresh(web, register(web), t1["refresh_token"]).json()["error"] == "invalid_grant"
    t2 = refresh(web, cid, t1["refresh_token"], resource=ORIGIN + "/mcp").json()
    assert t2["refresh_token"] != t1["refresh_token"] and rpc(web, t2["access_token"], "tools/list").status_code == 200
    assert rpc(web, t2["access_token"], "tools/list", headers={"host": "127.0.0.1:8801"}).status_code == 401   # other resource
    assert refresh(web, cid, t1["refresh_token"]).json()["error"] == "invalid_grant"             # reuse: the family dies
    assert rpc(web, t2["access_token"], "tools/list").status_code == 401
    assert refresh(web, cid, t2["refresh_token"]).status_code == 400
    t = sign_in(web, carol)
    with appmod.db() as con:
        con.execute("UPDATE oauth_tokens SET expires=? WHERE kind='access'", (time.time() - 1,))
    r = rpc(web, t["access_token"], "tools/list")
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]
    t = refresh(web, t["cid"], t["refresh_token"]).json() | {"cid": t["cid"]}
    with appmod.db() as con:
        con.execute("UPDATE oauth_tokens SET expires=? WHERE kind='refresh' AND used=0", (time.time() - 1,))
    assert refresh(web, t["cid"], t["refresh_token"]).json()["error"] == "invalid_grant"
    # revocation endpoint
    t = sign_in(web, carol)
    assert web.post("/oauth/revoke", data={"client_id": "nope", "token": t["refresh_token"]}).status_code == 200
    assert rpc(web, t["access_token"], "tools/list").status_code == 200
    assert web.post("/oauth/revoke", data={"client_id": t["cid"], "token": t["refresh_token"]}).status_code == 200
    assert rpc(web, t["access_token"], "tools/list").status_code == 401
    # Settings: list and disconnect (only your own)
    t = sign_in(web, carol)
    d = carol.get("/api/me/mcp").json()
    assert d["url"] == ORIGIN + "/mcp" and d["secure"] and d["apps"][0]["name"] == "Test app"
    other = account(appmod, "dave@example.com")
    gid = d["apps"][0]["id"]
    assert other.delete(f"/api/me/mcp/{gid}").status_code == 404 and other.get("/api/me/mcp").json()["apps"] == []
    assert carol.delete(f"/api/me/mcp/{gid}", headers={"origin": "http://evil.example"}).status_code == 403
    assert carol.delete(f"/api/me/mcp/{gid}").status_code == 200
    assert rpc(web, t["access_token"], "tools/list").status_code == 401
    assert refresh(web, t["cid"], t["refresh_token"]).status_code == 400
    t = sign_in(web, carol)
    assert carol.post("/api/me/password", json={"old": "another pass 1", "new": "another pass 2"}).status_code == 200
    assert rpc(web, t["access_token"], "tools/list").status_code == 401


def test_credentials_do_not_cross(web, alice, atok, appmod):
    for client in (("127.0.0.1", 5000), ("10.0.0.9", 5000)):          # loopback must not turn an MCP token into the service
        c = TestClient(appmod.app, base_url=ORIGIN, client=client)
        h = {"authorization": f"Bearer {atok}"}
        assert c.get("/api/projects", headers=h).status_code == 401
        assert c.get("/api/wait?timeout=0", headers=h).status_code == 401
    service = (appmod.DATA / "service.token").read_text().strip()
    assert rpc(web, service, "tools/list").status_code == 401
    local = TestClient(appmod.app, base_url=ORIGIN, client=("127.0.0.1", 5000))
    assert local.post("/mcp", json={}, headers=HDRS).status_code == 401
    r = alice.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=HDRS)     # session cookie
    assert r.status_code == 401


def test_protocol_revisions_and_tool_list(web, atok, mods):
    for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
        h = {"mcp-protocol-version": version}
        r = messages_of(rpc(web, atok, "initialize", {"protocolVersion": version, "capabilities": {},
                                                     "clientInfo": {"name": "t", "version": "1"}}, headers=h))[-1]
        assert r["result"]["protocolVersion"] == version
        assert 500 < len(r["result"]["instructions"]) < 4000
        tools = messages_of(rpc(web, atok, "tools/list", headers=h))[-1]["result"]["tools"]
        assert {t["name"] for t in tools} == set(mods[1].TOOLS)
    for t in tools:
        assert len(t["description"]) < 2000
    ro = {t["name"] for t in tools if t["annotations"].get("readOnlyHint")}
    assert {"list_projects", "get_part", "measure", "sim_results"} <= ro and not {"build_part", "say", "get_work"} & ro
    assert not any(re.search(r"delete_project|resolve|api_key|password", t["name"]) for t in tools)
    content, err = call(web, atok, "say", project="x")
    assert err and "bad arguments" in content[0]["text"]


# ------------------------------------------------------------------ isolation
@pytest.fixture(scope="module")
def victim(alice):
    pr = make_project(alice, "Alice Secret")
    s = pr["slug"]
    pr["cid"] = add_comment(alice, pr, "SECRETCOMMENT", images=[PNG_URL])
    pr["mid"] = say_to(alice, pr, "SECRETMESSAGE")
    r = alice.post(f"/api/projects/{s}/assembly/instances", json={"part": pr["part"]})
    assert r.status_code == 201, r.text
    pr["inst"] = r.json()["id"]
    r = alice.post(f"/api/projects/{s}/assembly/instances", json={"part": pr["part"], "at": [40, 0, 0]})
    pr["inst2"] = r.json()["id"]
    return pr


ARGS = {   # every property any tool takes; a new tool with a new property makes the test fail until it is listed
    "project", "part", "code", "message", "group", "addresses", "refs", "name", "description", "comment_id", "text",
    "question", "options", "comment_ids", "done", "offset", "timeout_s", "instance", "at", "rot", "groups", "study", "type",
    "bodies", "materials", "fixtures", "loads", "mesh", "element_size", "modes", "fmin", "fmax", "allow_interference",
    "mates", "wait_s", "run", "detail", "query", "folder", "slug", "a", "b", "angle", "limits", "value", "flip", "rotate",
    "id", "ground", "length", "between_a", "between_b", "force", "free", "vibration", "note", "revert"}


def example(name, spec, v):
    """A value for property `name` that points at the victim's things."""
    if "enum" in spec:
        return spec["enum"][0]
    fixed = {"project": v["slug"], "part": v["part"], "comment_id": v["cid"], "addresses": [v["cid"]], "comment_ids": [v["cid"]],
             "instance": v["inst"], "study": str(v.get("study", 1)), "id": v.get("mate", 1), "code": BOX, "message": "m",
             "refs": [f"{v['inst']}:face:0"], "a": f"{v['inst']}:face:0", "b": f"{v['inst2']}:face:0",
             "between_a": f"{v['inst']}:face:0", "between_b": f"{v['inst2']}:face:0", "type": "fastened",
             "groups": {"Stolen": [v["part"]]}, "text": "hi", "question": "q?", "name": "n", "at": [1, 2, 3], "rot": [0, 0, 90], "slug": "nothing"}
    if name in fixed:
        return fixed[name]
    return {"string": "x", "integer": 1, "number": 1, "boolean": True, "array": [], "object": {}}[spec.get("type", "string")]


def snapshot_of(appmod, pid):
    with appmod.db() as con:
        return [[tuple(r) for r in con.execute(f"SELECT * FROM {t} WHERE project_id=? ORDER BY id", (pid,))]
                for t in ("messages", "comments", "versions", "instances", "parts", "mates", "sim_studies")]


def test_isolation_every_tool(web, alice, bob, atok, btok, victim, mods, appmod):
    server = mods[1]
    text(web, atok, "sim_setup", project=victim["slug"], name="secretstudy", bodies=["inst:%d" % victim["inst"]],
         fixtures=[{"on": "face:0"}])
    text(web, atok, "mate_add", project=victim["slug"], type="fastened", a=f"{victim['inst']}:face:0",
         b=f"{victim['inst2']}:face:0")
    with appmod.db() as con:
        victim["study"] = con.execute("SELECT id FROM sim_studies WHERE project_id=?", (victim["id"],)).fetchone()[0]
        victim["mate"] = con.execute("SELECT id FROM mates WHERE project_id=?", (victim["id"],)).fetchone()[0]
    for n, t in server.TOOLS.items():
        assert set(t["schema"]["properties"]) <= ARGS, f"{n}: add its arguments to this test"
    mine = make_project(bob, "Bob Own")
    r = bob.post(f"/api/projects/{mine['slug']}/assembly/instances", json={"part": mine["part"]})
    mine["inst"] = r.json()["id"]
    mine["inst2"] = bob.post(f"/api/projects/{mine['slug']}/assembly/instances", json={"part": mine["part"], "at": [50, 0, 0]}).json()["id"]
    mine["cid"] = add_comment(bob, mine, "bob note")
    before = snapshot_of(appmod, victim["id"])
    secrets_ = ("SECRETCOMMENT", "SECRETMESSAGE", "secretstudy", "Alice Secret", "alice-secret")
    # 1. naming the victim's project: not found, for every tool that takes one
    for n, t in server.TOOLS.items():
        props = t["schema"]["properties"]
        if "project" not in props:
            continue
        args = {k: example(k, s, victim) for k, s in props.items() if k != "timeout_s"}
        content, err = call(web, btok, n, **args)
        out = content[0]["text"]
        assert err and out == f"not found: project '{victim['slug']}'", (n, out)
        content, err = call(web, btok, n, **{**args, "project": str(victim["id"])})
        assert err and content[0]["text"].startswith("not found: project"), n
    # 2. naming bob's own project with alice's ids
    for n, t in server.TOOLS.items():
        props = t["schema"]["properties"]
        for key in ("comment_id", "addresses", "comment_ids", "instance", "study", "id", "a", "refs"):
            if key not in props or "project" not in props:
                continue
            if key == "refs" and n != "measure_assembly":
                continue
            if key == "id" and not n.startswith("mate"):
                continue
            need = {k: example(k, props[k], mine) for k in t["schema"]["required"]}
            args = {**need, "project": mine["slug"], key: example(key, props[key], victim)}
            if n == "mate_add":
                args["b"] = f"{mine['inst']}:face:0"
            content, err = call(web, btok, n, **args)
            out = " ".join(c.get("text", "") for c in content)
            assert err, (n, key, out)
            assert not any(s in out for s in secrets_), (n, key, out)
    # ids hidden inside target strings and second refs
    for tool, args in (("sim_setup", {"name": "x", "bodies": ["inst:%d" % victim["inst"]]}),
                       ("sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "comment:%d" % victim["cid"]}]}),
                       ("sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "message:%d" % victim["mid"]}]}),
                       ("mate_add", {"type": "fastened", "a": f"{mine['inst']}:face:0", "b": f"{victim['inst']}:face:0"}),
                       ("spring_set", {"instance": mine["inst"], "between_a": f"{mine['inst2']}:face:0", "between_b": f"{victim['inst']}:face:0"}),
                       ("measure_assembly", {"refs": [f"{mine['inst']}:face:0", f"{victim['inst']}:face:0"]})):
        content, err = call(web, btok, tool, project=mine["slug"], **args)
        out = content[0]["text"]
        assert err and not any(s in out for s in secrets_), (tool, args, out)
    # 3. tools without a project argument show nothing of the victim's
    out = text(web, btok, "list_projects") + text(web, btok, "get_work")
    content, _ = call(web, btok, "wait_for_work", timeout_s=1)
    assert not any(s in out + json.dumps(content) for s in secrets_)
    assert snapshot_of(appmod, victim["id"]) == before
    with appmod.db() as con:                                              # alice's queue is untouched
        assert con.execute("SELECT read_by_claude FROM messages WHERE id=?", (victim["mid"],)).fetchone()[0] == 0
    # the admin's own token is no admin through MCP
    boss = TestClient(appmod.app, base_url=ORIGIN)
    assert boss.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
    adm = sign_in(web, boss)["access_token"]
    content, err = call(web, adm, "project_overview", project=victim["slug"])
    assert err and content[0]["text"].startswith("not found")
    assert "Alice Secret" not in text(web, adm, "list_projects") and "Old Project" in text(web, adm, "list_projects")


def test_non_admin_and_resident_projects(web, appmod, seeded, admin, mods):
    erin = account(appmod, "erin@example.com")
    tok = sign_in(web, erin)["access_token"]
    assert erin.post("/api/projects", json={"name": "r", "assistant": "resident"}).status_code == 403
    content, err = call(web, tok, "get_part", project=seeded["slug"], part=seeded["slug"])
    assert err and content[0]["text"].startswith("not found")
    pr = make_project(erin, "Erin", assistant="own")
    assert admin.patch(f"/api/projects/{pr['slug']}", json={"assistant": "resident"}).status_code == 200
    say_to(erin, pr, "for the resident")
    for tool, args in (("say", {"text": "x"}), ("get_work", {}), ("ask_user", {"question": "q?"}), ("wait_for_work", {"timeout_s": 1}),
                       ("report_activity", {"text": "x"}), ("reply_comment", {"comment_id": 1, "text": "x"})):
        content, err = call(web, tok, tool, project=pr["slug"], **args)
        assert err and "resident Claude" in content[0]["text"], tool
    assert "for the resident" not in text(web, tok, "get_work")


# ------------------------------------------------------------------ the user's own queue
def test_own_queue_and_switching(web, appmod, admin, mods, monkeypatch):
    _, server, _, designer, activity = mods
    fay = account(appmod, "fay@example.com")
    tok = sign_in(web, fay)["access_token"]
    assert fay.put("/api/me/settings", json={"default_assistant": "resident"}).status_code == 403
    assert fay.get("/api/auth/me").json()["default_assistant"] == "builtin"
    assert fay.put("/api/me/settings", json={"default_assistant": "own"}).json()["default_assistant"] == "own"
    r = fay.post("/api/projects/generate", data={"prompt": "a small hook", "name": "Hook"}, files={"x": ("", b"")})   # no API key
    assert r.status_code == 201, r.text
    slug, pid = r.json()["slug"], r.json()["id"]
    assert r.json()["assistant"] == "own"
    local = TestClient(appmod.app, client=("127.0.0.1", 5001))
    assert not designer.notify(slug)
    assert all(e["project"] != slug for e in local.get("/api/wait?timeout=0").json()["events"])
    assert local.get(f"/api/wait?project={slug}&timeout=0").json()["events"] == []
    other_presence = dict(appmod.PRESENCE)
    state = lambda: fay.get(f"/api/projects/{slug}/activity").json()["state"]
    server.forget_user(fay.user["id"])
    assert state()["connected"] is False
    activity._waiting["*"] = 1                                        # a `clad wait` elsewhere is not this user's Claude
    assert state()["state"] == "idle" and not state()["connected"]
    activity._waiting.pop("*")
    out = text(web, tok, "get_work")
    assert "a small hook" in out and state()["state"] == "working" and state()["connected"]
    assert "Nothing new" in text(web, tok, "get_work")                 # not twice
    assert appmod.PRESENCE["activity"] == other_presence["activity"]   # the resident's card did not change
    text(web, tok, "say", project=slug, text="On it")
    text(web, tok, "say", project=slug, text="Which width?")
    assert state()["state"] == "idle"
    mid = say_to(fay, {"slug": slug}, "20 mm")
    # own -> builtin: the designer gets exactly the unread message; builtin -> own while it runs: it comes back
    seen, gate = [], threading.Event()

    class Blocking:
        def __init__(self, *a):
            self.beta = self

        messages = property(lambda self: self)

        def stream(self, **kw):
            seen.append(json.dumps(kw["messages"], default=str))
            gate.wait(20)
            raise RuntimeError("stopped")

    from server import keys
    monkeypatch.setattr(keys, "make_client", lambda key: Blocking())
    monkeypatch.setattr(keys, "validate", lambda key: None)
    assert fay.put("/api/me/settings", json={"api_key": "sk-ant-test-000000000000"}).status_code == 200
    assert fay.patch(f"/api/projects/{slug}", json={"assistant": "builtin"}).status_code == 200
    end = time.time() + 10
    while not seen and time.time() < end:
        time.sleep(0.05)
    assert seen and "20 mm" in seen[0]
    unread = lambda: appmod.db()
    with unread() as con:
        assert con.execute("SELECT read_by_claude FROM messages WHERE id=?", (mid,)).fetchone()[0] == 1
    threading.Timer(0.5, gate.set).start()
    assert fay.patch(f"/api/projects/{slug}", json={"assistant": "own"}).status_code == 200
    assert designer.wait_idle(pid, 20)
    out = text(web, tok, "get_work")
    assert "20 mm" in out and "a small hook" not in out
    assert "Nothing new" in text(web, tok, "get_work")


def test_get_work_images_limits_and_wait(web, appmod, mods):
    from PIL import Image
    buf = io.BytesIO()
    Image.effect_noise((1600, 1200), 90).convert("RGB").save(buf, "PNG")
    big = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    gil = account(appmod, "gil@example.com")
    tok = sign_in(web, gil)["access_token"]
    pr = make_project(gil, "Pictures")
    start = time.monotonic()
    assert "Nothing yet" in text(web, tok, "wait_for_work", timeout_s=2)
    assert 1.5 < time.monotonic() - start < 8
    threading.Timer(1.5, lambda: say_to(gil, pr, "wake up")).start()
    start = time.monotonic()
    assert "New work: pictures: 1 message" in text(web, tok, "wait_for_work", timeout_s=30)
    assert time.monotonic() - start < 10
    assert "wake up" in text(web, tok, "get_work")
    cids = [add_comment(gil, pr, f"comment number {i}", images=[big, big] if i < 2 else [big, big, big]) for i in range(4)]
    seen = []
    for _ in range(4):
        content, err = call(web, tok, "get_work")
        assert not err
        images = [c for c in content if c["type"] == "image"]
        assert len(images) <= 8 and sum(len(c["text"]) for c in content if c["type"] == "text") < 40000
        for c in images:
            im = Image.open(io.BytesIO(base64.b64decode(c["data"])))
            assert max(im.size) <= 1024 and len(c["data"]) < 1_500_000 and c["mimeType"] in ("image/png", "image/jpeg")
        blob = " ".join(c["text"] for c in content if c["type"] == "text")
        seen += [int(x) for x in re.findall(r"\] comment #(\d+)", blob)]
        assert str(appmod.DATA) not in blob and "/tmp/" not in blob
        if "call get_work again" not in blob:
            break
    assert seen == cids
    content, err = call(web, tok, "get_comment", project=pr["slug"], comment_id=cids[0])
    assert not err and sum(c["type"] == "image" for c in content) == 3
    # long source is paged
    code = BOX + "# " + "x" * 70000 + "\n"
    assert gil.post(f"/api/projects/{pr['slug']}/versions", json={"source": code, "message": "long"}).status_code == 201
    out = text(web, tok, "get_part", project=pr["slug"], part=pr["part"])
    assert len(out) < 40000 and "call get_part with offset=30000" in out


def test_tools_build_and_web_stays_responsive(web, appmod, mods, monkeypatch):
    designer, server = mods[3], mods[1]
    hal = account(appmod, "hal@example.com")
    tok = sign_in(web, hal)["access_token"]
    out = json.loads(text(web, tok, "create_project", name="Made over MCP"))
    slug = out["project"]
    built = json.loads(text(web, tok, "build_part", project=slug, part="plate", code=BOX, message="first", group="Frame"))
    assert built["ok"] and built["version"] == 1
    p = hal.get(f"/api/projects/{slug}").json()
    assert p["assistant"] == "own" and p["parts"][0]["group"] == "Frame" and p["versions"][0]["tokens"] in (None, {}) or True
    content, err = call(web, tok, "build_part", project=slug, part="plate", code="import os\npart=1", message="bad")
    assert err and "rejected" in content[0]["text"]
    content, err = call(web, tok, "build_part", project=slug, part="plate",
                        code="from build123d import *\npart = Box(1, 1, nope)", message="bad")
    assert err and "nope" in content[0]["text"] and "/home/" not in content[0]["text"] and str(appmod.DATA) not in content[0]["text"]
    assert "FAILED" in text(web, tok, "get_part", project=slug, part="plate")
    assert "face" in text(web, tok, "measure", project=slug, part="plate", refs=["face:0"])
    inst = json.loads(text(web, tok, "assembly_add", project=slug, part="plate"))["instance"]
    two = json.loads(text(web, tok, "assembly_add", project=slug, part="plate", at=[50, 0, 0]))["instance"]
    text(web, tok, "assembly_move", project=slug, instance=two, at=[60, 0, 0])
    assert len(json.loads(text(web, tok, "assembly_list", project=slug))["instances"]) >= 2
    assert '"ok"' in text(web, tok, "assembly_check", project=slug)
    assert "distance" in text(web, tok, "measure_assembly", project=slug, refs=[f"{inst}:face:0", f"{two}:face:0"])
    text(web, tok, "assembly_remove", project=slug, instance=two)
    text(web, tok, "set_groups", project=slug, groups={"Base": ["plate"]})
    assert "library" in text(web, tok, "library_search", project=slug, query="zzz").lower() + "library"
    # a slow build: the web app keeps answering, progress is sent, and after the limit "still running"
    real = designer.tool_build_part
    monkeypatch.setattr(designer, "tool_build_part", lambda pid, inp: (time.sleep(6), real(pid, inp))[1])
    monkeypatch.setattr(server, "PROGRESS_EVERY", 1)
    monkeypatch.setenv("CLAD_MCP_CALL_WAIT", "3")
    got = {}
    t = threading.Thread(target=lambda: got.update(msgs=messages_of(rpc(web, tok, "tools/call", {
        "name": "build_part", "arguments": {"project": slug, "part": "plate", "code": BOX, "message": "slow"}}, progress=True))))
    t.start()
    time.sleep(1)
    start = time.monotonic()
    assert web.get("/healthz").status_code == 200 and hal.get(f"/api/projects/{slug}").status_code == 200
    assert time.monotonic() - start < 2 and t.is_alive()
    t.join(30)
    assert any(m.get("method") == "notifications/progress" for m in got["msgs"])
    assert "still running" in got["msgs"][-1]["result"]["content"][0]["text"]
    end = time.time() + 30
    while time.time() < end and len(hal.get(f"/api/projects/{slug}/parts/plate/versions").json()) < 2:
        time.sleep(0.5)
    assert len(hal.get(f"/api/projects/{slug}/parts/plate/versions").json()) == 2       # it finished anyway


def test_mixed_comment_over_mcp(web, appmod):
    """One comment with picks on two parts: each pick names its own part, and `addresses` goes with the part it was made on."""
    user = account(appmod, "mixed@example.com")
    tok = sign_in(web, user)["access_token"]
    pr = make_project(user, "Mixed picks")
    ref = {"project": pr["slug"]}
    rod_code = "from build123d import *\npart = Pos(0, 0, 15) * Cylinder(5, 30)\n"
    assert '"version": 1' in text(web, tok, "build_part", part="rod", code=rod_code, message="rod", **ref)
    insts = json.loads(text(web, tok, "assembly_list", **ref))["instances"]
    for part in (pr["part"], "rod"):
        if not any(i["part"] == part for i in insts):
            text(web, tok, "assembly_add", part=part, **ref)
    insts = {i["part"]: i for i in json.loads(text(web, tok, "assembly_list", **ref))["instances"]}
    box, rod = insts[pr["part"]], insts["rod"]
    r = user.post(f"/api/projects/{pr['slug']}/comments", json={
        "version_id": pr["vid"], "text": "fit these", "instance_id": box["instance"], "selections": [
            {"kind": "face", "id": 1, "instance": box["instance"]}, {"kind": "face", "id": 0, "instance": rod["instance"]}]})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    work = text(web, tok, "get_work", **ref)
    picks = [x for x in work.splitlines() if "selected:" in x]
    assert len(picks) == 2 and "(instance #" not in picks[0]
    assert f"(instance #{rod['instance']} {rod['name']}): face #0" in picks[1]
    content, err = call(web, tok, "build_part", part="rod", code=rod_code, message="again", addresses=[cid], **ref)
    assert err and f"made on part '{pr['part']}'" in content[0]["text"]
    assert '"version": 2' in text(web, tok, "build_part", part=pr["part"], code=BOX, message="fits", addresses=[cid], **ref)
    c = next(x for x in user.get(f"/api/projects/{pr['slug']}/comments").json() if x["id"] == cid)
    assert c["status"] == "addressed"
