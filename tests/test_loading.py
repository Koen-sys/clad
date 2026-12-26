"""Contract 36: gzip, content-keyed mesh addresses, the light project list, the paged chat."""
import asyncio
import gzip
import http.client
import json
import socket
import threading
import time

import pytest

from conftest import BOX, new_user

GZ, PLAIN = {"accept-encoding": "gzip"}, {"accept-encoding": "identity"}
HEAVY = """from build123d import *
part = Box(40, 30, 10, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cylinder(8, 30) + Pos(12, 0, 10) * Sphere(5)
"""


@pytest.fixture(scope="module")
def proj(service):
    slug = service.post("/api/projects", json={"name": "Loading"}).json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": HEAVY, "message": "v1"})
    assert r.status_code == 201, r.text
    assert service.post(f"/api/projects/{slug}/assembly/instances", json={"part": slug}).status_code == 201
    return {"slug": slug, "vid": r.json()["version"]["id"]}


def key_of(cl, slug):
    return cl.get(f"/api/projects/{slug}").json()["assembly"]["instances"][0]["mesh_key"]


# ------------------------------------------------------------------ 1. compression
def test_static_files(service, monkeypatch):
    from server import compress
    raw = service.get("/app.js", headers=PLAIN)
    assert "content-encoding" not in raw.headers and raw.headers["vary"] == "Accept-Encoding"
    r = service.get("/app.js", headers=GZ)
    assert r.headers["content-encoding"] == "gzip" and r.content == raw.content
    assert r.headers["vary"] == "Accept-Encoding" and r.headers["cache-control"] == "no-cache"
    assert int(r.headers["content-length"]) < len(raw.content) / 2 and r.headers["etag"] != raw.headers["etag"]
    calls = []
    real = compress.gzip.compress
    monkeypatch.setattr(compress.gzip, "compress", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    for headers, tag in ((GZ, r.headers["etag"]), (PLAIN, raw.headers["etag"])):
        again = service.get("/app.js", headers={**headers, "if-none-match": tag})
        assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == tag
        assert again.headers["vary"] == "Accept-Encoding"
    assert service.get("/app.js", headers={**GZ, "if-none-match": raw.headers["etag"]}).status_code == 200    # other encoding
    head = service.head("/app.js", headers=GZ)
    assert head.status_code == 200 and head.headers["content-length"] == r.headers["content-length"]
    part = service.get("/app.js", headers={**GZ, "range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == raw.content[10:20] and "content-encoding" not in part.headers
    assert calls == []                                   # compressed once, not per request


@pytest.mark.parametrize("path", ["/", "/style.css", "/index.html"])
def test_text_files_and_start_page(service, path):
    r = service.get(path, headers=GZ)
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert service.get(path, headers={**GZ, "if-none-match": r.headers["etag"]}).status_code == 304


def test_json_and_what_is_left_alone(service, proj, monkeypatch):
    from server import compress
    full = service.get(f"/api/projects/{proj['slug']}", headers=GZ)
    assert full.headers["content-encoding"] == "gzip" and "Accept-Encoding" in full.headers["vary"]
    plain = service.get(f"/api/projects/{proj['slug']}", headers=PLAIN)
    assert "content-encoding" not in plain.headers and plain.json()["slug"] == full.json()["slug"]
    monkeypatch.setattr(compress, "MIN_SIZE", 0)
    assert service.get("/healthz", headers=GZ).headers["content-encoding"] == "gzip"
    for path in ("/api/auth/config", "/api/auth/me", "/api/me/mcp", "/.well-known/oauth-authorization-server", "/oauth/authorize", "/mcp"):
        assert "content-encoding" not in service.get(path, headers=GZ).headers, path
    mesh = service.get(f"/api/versions/{proj['vid']}/mesh.bin", headers=GZ)
    assert mesh.headers["content-encoding"] == "gzip" and mesh.content[:4] == b"CLVM"      # once, not twice
    assert "content-encoding" not in service.get(f"/api/versions/{proj['vid']}/thumbnail", headers=GZ).headers


def test_compression_is_outermost(appmod, service, proj, monkeypatch):
    """activity.py reads response bodies (to publish what happened): it must get them uncompressed."""
    from server import activity, compress
    assert appmod.app.user_middleware[0].cls is compress.GzipText
    got, real = [], activity.publish
    monkeypatch.setattr(activity, "publish", lambda pid, kind, data: (got.append(kind), real(pid, kind, data))[1])
    r = service.post(f"/api/projects/{proj['slug']}/messages", json={"text": "x" * 2000, "author": "claude"}, headers=GZ)
    assert r.headers["content-encoding"] == "gzip" and "message" in got


def test_stream_without_length_is_not_held(appmod):
    """An MCP or event answer declares no length: the first chunk must leave before the response ends."""
    from server import compress
    for ctype in (b"text/event-stream", b"application/json"):
        sent = []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", ctype)]})
            await send({"type": "http.response.body", "body": b"x" * 2000, "more_body": True})
            assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
            await send({"type": "http.response.body", "body": b""})

        async def send(m):
            sent.append(m)
        scope = {"type": "http", "method": "GET", "path": "/api/x", "headers": [(b"accept-encoding", b"gzip")]}
        asyncio.run(compress.GzipText(app)(scope, None, send))
        assert sent[1]["body"] == b"x" * 2000


def test_event_stream_delivers_while_open(appmod, proj):
    import uvicorn
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(appmod.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning",
                                           timeout_graceful_shutdown=1))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", f"/api/projects/{proj['slug']}/events", headers={"Accept-Encoding": "gzip"})
        r = c.getresponse()
        assert r.status == 200 and r.getheader("content-encoding") is None
        assert r.getheader("content-type").startswith("text/event-stream")
        got = b""
        while b"event: hello" not in got or not got.endswith(b"\n\n"):
            chunk = r.read1(65536)
            assert chunk
            got += chunk
        c.close()
    finally:
        server.should_exit = True
        t.join(15)


# ------------------------------------------------------------------ 2. meshes asked for by content
def mesh(cl, vid, query="", **headers):
    return cl.get(f"/api/versions/{vid}/mesh.bin{query}", headers=headers)


def test_keyed_mesh_is_immutable(service, proj):
    key = key_of(service, proj["slug"])
    for q in ("", "?k=" + "0" * 32, "?k="):
        r = mesh(service, proj["vid"], q)
        assert r.headers["cache-control"] == "private, no-cache" and r.headers["vary"] == "Accept-Encoding"
    r = mesh(service, proj["vid"], f"?k={key}&f=2")
    assert r.status_code == 200 and r.headers["cache-control"] == "private, max-age=2592000, immutable"
    assert r.headers["vary"] == "Accept-Encoding, Cookie"
    again = mesh(service, proj["vid"], f"?k={key}", **{"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and "immutable" in again.headers["cache-control"]
    vers = service.get(f"/api/projects/{proj['slug']}/parts/{proj['slug']}").json()["versions"]
    assert vers[-1]["mesh_key"] == key                   # the part view sends it too


def test_remesh_changes_the_key(service, appmod, proj, monkeypatch):
    from server import viewmesh
    with appmod.db() as con:
        vdir = appmod.vdir_row(appmod.live_version(con, proj["vid"]))
    full = json.loads((vdir / "mesh.json").read_text())
    viewmesh.write_sidecar(vdir, viewmesh.encode(full, 0)[1])          # as built before the mesh was lightened
    old = key_of(service, proj["slug"])
    old_body = mesh(service, proj["vid"], f"?k={old}").content
    monkeypatch.setattr(viewmesh, "HEAVY_TRIS", 10)
    res = viewmesh.remesh_version(vdir, appmod.DATA / "tmp")
    assert res["status"] == "remeshed" and res["after"] < res["before"], res
    new = key_of(service, proj["slug"])
    assert new != old
    stale = mesh(service, proj["vid"], f"?k={old}")
    assert stale.headers["cache-control"] == "private, no-cache" and stale.content != old_body
    fresh = mesh(service, proj["vid"], f"?k={new}")
    assert "immutable" in fresh.headers["cache-control"] and fresh.content == stale.content


def test_rebuild_gives_a_new_address(service, proj):
    old = key_of(service, proj["slug"])
    r = service.post(f"/api/projects/{proj['slug']}/versions", json={"source": BOX, "message": "v2"})
    assert r.status_code == 201, r.text
    vid, new = r.json()["version"]["id"], key_of(service, proj["slug"])
    assert new != old and vid != proj["vid"]
    assert "immutable" in mesh(service, vid, f"?k={new}").headers["cache-control"]
    assert mesh(service, vid, f"?k={old}").headers["cache-control"] == "private, no-cache"


def test_access_is_still_checked(appmod, service, admin, proj):
    q = f"?k={key_of(service, proj['slug'])}"
    with appmod.db() as con:
        vid = con.execute("SELECT MAX(v.id) FROM versions v JOIN projects p ON p.id=v.project_id WHERE p.slug=?",
                          (proj["slug"],)).fetchone()[0]
    assert mesh(new_user(appmod, "loading-stranger@example.com"), vid, q).status_code == 404
    someone = new_user(appmod, "loading-leaver@example.com")
    own = someone.post("/api/projects", json={"name": "Mine"}).json()["slug"]
    v = someone.post(f"/api/projects/{own}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    q = f"?k={key_of_part(someone, own)}"
    assert "immutable" in mesh(someone, v, q).headers["cache-control"]
    out = someone.post("/api/auth/logout")
    assert out.headers["clear-site-data"] == '"cache"'
    from fastapi.testclient import TestClient
    assert mesh(TestClient(appmod.app), v, q).status_code == 401


def key_of_part(cl, slug):
    return cl.get(f"/api/projects/{slug}/parts/{slug}").json()["versions"][-1]["mesh_key"]


# ------------------------------------------------------------------ 3. light project list
def test_light_list(appmod, service, proj):
    service.get("/api/projects")                       # first view of other tests' projects writes files into them
    full = service.get("/api/projects").json()
    light = service.get("/api/projects?light=1").json()
    assert [p["slug"] for p in light] == [p["slug"] for p in full]
    assert all("assembly" in p and "versions" in p for p in full) and not any("assembly" in p or "versions" in p for p in light)
    for f, l in zip(full, light):
        if f["slug"] != proj["slug"]:                    # other tests' projects may still be changing in the background
            continue
        assert l["placed"] == len(f["assembly"]["instances"])
        for k in ("name", "description", "thumbnail", "last_activity", "comments"):
            assert l[k] == f[k], k
        for a, b in zip(f["parts"], l["parts"]):
            assert b == {**{k: a[k] for k in appmod.LIGHT_PART}, "latest": bool(a["latest"])}
    someone = new_user(appmod, "loading-light@example.com")
    assert someone.get("/api/projects?light=1").json() == []


# ------------------------------------------------------------------ 4. recent chat first
def test_paged_chat(appmod, service, admin):
    slug = service.post("/api/projects", json={"name": "Long chat"}).json()["slug"]
    url = f"/api/projects/{slug}/messages"

    def say(text, author="claude", **kw):
        return service.post(url, json={"text": text, "author": author, **kw}).json()["id"]

    def ask(text):
        return service.post(f"/api/projects/{slug}/ask", json={"question": text, "options": ["yes", "no"]}).json()["id"]

    done, still_open = ask("answered one?"), ask("open one?")
    say("yes", "user", reply_to=done)
    ids = [say(f"m{n}") for n in range(120)]
    everything = service.get(url).json()
    assert isinstance(everything, list) and len(everything) == 123
    assert [m["id"] for m in service.get(f"{url}?after={ids[-3]}").json()] == ids[-2:]
    first = service.get(f"{url}?limit=50").json()
    assert [m["id"] for m in first["messages"]] == ids[-50:] and first["more"]
    assert [m["id"] for m in first["open"]] == [still_open] and first["open"][0]["answer_id"] is None
    second = service.get(f"{url}?limit=50&before={ids[-50]}").json()
    assert [m["id"] for m in second["messages"]] == ids[-100:-50] and second["more"] and second["open"] == []
    last = service.get(f"{url}?limit=50&before={ids[-100]}").json()
    assert [m["id"] for m in last["messages"]] == [m["id"] for m in everything[:-100]] and not last["more"]
    assert [m["answer"] for m in last["messages"] if m["id"] == done] == ["yes"]
    assert first["messages"] == everything[-50:]
    whole = service.get(f"{url}?limit=200").json()
    assert whole["open"] == [] and not whole["more"] and len(whole["messages"]) == 123
    assert new_user(appmod, "loading-chat@example.com").get(f"{url}?limit=50").status_code == 404
