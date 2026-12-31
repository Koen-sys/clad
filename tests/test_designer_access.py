"""Contract 39: the designer token (default deny, host projects only), the designer network, the CLI from another machine."""
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conftest import BOX, PNG_URL, ROOT
from server import designeraccess

# Every route template the designer token may use, as "METHOD /path". A new route that a rule happens to match shows up here.
ALLOWED = """
GET /api/projects
GET /api/presence
POST /api/presence
GET /api/wait
GET /api/sim-status
GET /api/gen-status
GET /api/print-status
GET /api/render-status
GET /api/sim-materials
GET /api/print-materials
POST /api/comments/seen
GET /api/library
GET /api/library/folders
GET /api/library/{slug}
GET /api/library/{slug}/summary
GET /api/library/{slug}/mesh
GET /api/library/{slug}/thumbnail
GET /api/library/{slug}/step
POST /api/library/{slug}/measure
GET /api/projects/{ref}
GET /api/projects/{ref}/messages
POST /api/projects/{ref}/messages
POST /api/projects/{ref}/messages/read
POST /api/projects/{ref}/ask
GET /api/projects/{ref}/activity
POST /api/projects/{ref}/activity
POST /api/projects/{ref}/designer-status
GET /api/projects/{ref}/uploads/{name}
GET /api/projects/{ref}/batches
GET /api/projects/{ref}/batches/{bid}
GET /api/projects/{ref}/comments
GET /api/projects/{ref}/parts/{part}/comments
GET /api/projects/{ref}/parts
POST /api/projects/{ref}/parts
GET /api/projects/{ref}/parts/{part}
POST /api/projects/{ref}/groups
GET /api/projects/{ref}/versions
POST /api/projects/{ref}/versions
GET /api/projects/{ref}/parts/{part}/versions
POST /api/projects/{ref}/parts/{part}/versions
GET /api/projects/{ref}/versions/{num}/diff
GET /api/projects/{ref}/parts/{part}/versions/{num}/diff
GET /api/projects/{ref}/mesh
GET /api/projects/{ref}/parts/{part}/mesh
GET /api/projects/{ref}/thumbnail
GET /api/projects/{ref}/parts/{part}/thumbnail
GET /api/projects/{ref}/last_failed
GET /api/projects/{ref}/parts/{part}/last_failed
GET /api/projects/{ref}/files/{name}
GET /api/projects/{ref}/parts/{part}/files/{name}
POST /api/projects/{ref}/measure
POST /api/projects/{ref}/parts/{part}/measure
POST /api/projects/{ref}/import
POST /api/projects/{ref}/library
GET /api/projects/{ref}/assembly
PUT /api/projects/{ref}/assembly
GET /api/projects/{ref}/assembly/check
GET /api/projects/{ref}/assembly/export.step
GET /api/projects/{ref}/assembly/export.3mf
GET /api/projects/{ref}/assembly/export.stl
POST /api/projects/{ref}/assembly/instances
POST /api/projects/{ref}/assembly/measure
PATCH /api/projects/{ref}/assembly/instances/{iid}
DELETE /api/projects/{ref}/assembly/instances/{iid}
PATCH /api/projects/{ref}/assembly/instances/{iid}/flex
PUT /api/projects/{ref}/assembly/instances/{iid}/ground
GET /api/projects/{ref}/mates
POST /api/projects/{ref}/mates
GET /api/projects/{ref}/mates/free
POST /api/projects/{ref}/mates/solve
PATCH /api/projects/{ref}/mates/{mid}
DELETE /api/projects/{ref}/mates/{mid}
GET /api/projects/{ref}/guides
POST /api/projects/{ref}/guides
GET /api/projects/{ref}/guides/{gid}
PATCH /api/projects/{ref}/guides/{gid}
DELETE /api/projects/{ref}/guides/{gid}
GET /api/projects/{ref}/guides/{gid}/check
GET /api/projects/{ref}/renders
POST /api/projects/{ref}/renders
GET /api/projects/{ref}/renders/estimate
GET /api/projects/{ref}/renders/motion
GET /api/projects/{ref}/renders/{rid}
GET /api/projects/{ref}/renders/{rid}/file
GET /api/projects/{ref}/renders/{rid}/poster
POST /api/projects/{ref}/renders/{rid}/cancel
GET /api/projects/{ref}/render-materials
PUT /api/projects/{ref}/render-materials
GET /api/projects/{ref}/prints
POST /api/projects/{ref}/prints
GET /api/projects/{ref}/prints/setup
PUT /api/projects/{ref}/prints/setup
GET /api/projects/{ref}/prints/{jid}
GET /api/projects/{ref}/prints/{jid}/file
GET /api/projects/{ref}/prints/{jid}/brief
GET /api/projects/{ref}/prints/{jid}/mesh/{part}
POST /api/projects/{ref}/prints/{jid}/set
POST /api/projects/{ref}/prints/{jid}/review
POST /api/projects/{ref}/prints/{jid}/cancel
GET /api/projects/{ref}/sims
GET /api/projects/{ref}/gens
POST /api/projects/{ref}/sims/setup
POST /api/projects/{ref}/gens/setup
GET /api/sims/{sid}
PATCH /api/sims/{sid}
GET /api/sims/{sid}/rounds
GET /api/sims/{sid}/brief
GET /api/sims/{sid}/runs
GET /api/sims/{sid}/runs/{n}
GET /api/sims/{sid}/runs/{n}/results
GET /api/sims/{sid}/runs/{n}/modes
GET /api/sims/{sid}/runs/{n}/vib
GET /api/sims/{sid}/runs/{n}/vib.bin
GET /api/sims/{sid}/runs/{n}/surface
POST /api/sims/{sid}/improve
POST /api/sims/{sid}/run
POST /api/sims/{sid}/runs/{n}/cancel
GET /api/gens/{sid}
PATCH /api/gens/{sid}
GET /api/gens/{sid}/brief
GET /api/gens/{sid}/runs
GET /api/gens/{sid}/runs/{n}
GET /api/gens/{sid}/runs/{n}/preview
GET /api/gens/{sid}/runs/{n}/stl
GET /api/gens/{sid}/runs/{n}/results
GET /api/gens/{sid}/runs/{n}/sections
GET /api/gens/{sid}/runs/{n}/case/{i}
POST /api/gens/{sid}/run
POST /api/gens/{sid}/verify
POST /api/gens/{sid}/runs/{n}/cancel
GET /api/versions/{vid}
GET /api/versions/{vid}/mesh
GET /api/versions/{vid}/mesh.bin
GET /api/versions/{vid}/thumbnail
GET /api/versions/{vid}/files/{name}
POST /api/versions/{vid}/measure
PATCH /api/comments/{cid}
POST /api/comments/{cid}/replies
GET /api/comments/{cid}/snapshot
GET /api/comments/{cid}/images/{name}
POST /api/messages/{mid}/read
GET /api/messages/{mid}/snapshot
"""


def token(appmod):
    return (appmod.DATA / "designer.token").read_text().strip()


@pytest.fixture(scope="module")
def designer(appmod):
    return TestClient(appmod.app, client=("10.9.0.2", 40000), headers={"Authorization": "Bearer " + token(appmod)})


@pytest.fixture(scope="module")
def theirs(appmod, second):
    """A non-admin user's project with a version, a comment and a message."""
    p = second.post("/api/projects", json={"name": "Theirs Private"}).json()
    v = second.post(f"/api/projects/{p['slug']}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    c = second.post(f"/api/projects/{p['slug']}/comments",
                    json={"version_id": v, "text": "secret", "selections": [], "snapshot": PNG_URL}).json()["id"]
    m = second.post(f"/api/projects/{p['slug']}/messages", json={"text": "secret chat"}).json()["id"]
    with appmod.db() as con:
        sim = con.execute("INSERT INTO sim_studies(project_id, name, type, config, created, updated) VALUES(?,?,?,?,0,0)",
                          (p["id"], "s", "static", "{}")).lastrowid
        cols = [r[1] for r in con.execute("PRAGMA table_info(gen_studies)")]
        vals = {"project_id": p["id"], "name": "g", "config": "{}", "created": 0, "updated": 0}
        keys = [k for k in vals if k in cols]
        gen = con.execute(f"INSERT INTO gen_studies({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
                          [vals[k] for k in keys]).lastrowid
    return {"ref": p["slug"], "id": p["id"], "vid": v, "cid": c, "mid": m, "sims": sim, "gens": gen}


def routes(appmod):
    """(method, template) of every route of the app, those of included routers too."""
    from fastapi.routing import iter_route_contexts
    out = []
    for r in iter_route_contexts(appmod.app.routes):
        path = getattr(r, "path", None)
        if path is None:
            path = r.starlette_route.path
        out += [(m, path or "/") for m in sorted((r.methods or {"GET", "POST"}) - {"HEAD"})]
    assert len(out) > 150 and ("GET", "/api/auth/me") in out     # included routers are in it
    return out


def concrete(template, ids):
    def fill(m):
        name = m.group(1).split(":")[0]
        if name == "ref":
            return str(ids["ref"])
        if name in ("vid", "cid", "mid"):
            return str(ids[name])
        if name == "sid":
            return str(ids["gens" if "/gens/" in template else "sims"])
        return {"part": "part", "name": "0" * 32 + ".png", "slug": "nothing"}.get(name, "1")
    return re.sub(r"\{([^}]*)\}", fill, template)


def call(client, method, path, **kw):
    if path == "/api/wait":
        path += "?timeout=0&watcher=1"
    if method in ("POST", "PUT", "PATCH"):
        kw.update(content=b"[", headers={"Content-Type": "application/json", **kw.get("headers", {})})
    return client.request(method, path, **kw)


def test_token_file(appmod):
    f = appmod.DATA / "designer.token"
    assert len(token(appmod)) >= 32 and f.stat().st_mode & 0o777 == 0o600
    assert token(appmod) != (appmod.DATA / "service.token").read_text().strip()


def test_route_table_default_deny(appmod, designer, seeded):
    ids = {"ref": seeded["slug"], "vid": seeded["vid"], "cid": seeded["cid"], "mid": seeded["mid"], "sims": 999999, "gens": 999999}
    allowed, denied = set(), 0
    for method, template in routes(appmod) + [("GET", "/index.html"), ("GET", "/app.js"), ("POST", "/mcp"), ("GET", "/nope")]:
        path = concrete(template, ids)
        if path == "/healthz":
            continue
        if designeraccess.match(method, path) is None:
            r = call(designer, method, path)
            assert r.status_code == 403, (method, template, r.status_code)
            denied += 1
        else:
            allowed.add(f"{method} {template}")
    assert allowed == set(ALLOWED.split("\n")) - {""}
    assert denied > 40
    print(f"allowed {len(allowed)}, denied {denied}")


def test_allowed_routes_work_on_host_projects(appmod, designer, seeded):
    ids = {"ref": seeded["slug"], "vid": seeded["vid"], "cid": seeded["cid"], "mid": seeded["mid"], "sims": 999999, "gens": 999999}
    for line in ALLOWED.strip().split("\n"):
        method, template = line.split()
        r = call(designer, method, concrete(template, ids))
        assert r.status_code not in (401, 403) and r.status_code < 500 or r.status_code == 503, (line, r.status_code, r.text[:200])


def test_allowed_routes_are_404_on_other_users_projects(appmod, designer, theirs):
    n = 0
    for line in ALLOWED.strip().split("\n"):
        method, template = line.split()
        if not re.search(r"\{(ref|vid|cid|mid|sid)\}", template):
            continue
        r = call(designer, method, concrete(template, theirs))
        assert r.status_code == 404, (line, r.status_code, r.text[:200])
        n += 1
    assert n > 100
    for ref in (theirs["ref"], theirs["id"]):
        assert designer.get(f"/api/wait?timeout=0&watcher=1&project={ref}").status_code == 404
        assert designer.get(f"/api/projects/{ref}").status_code == 404


def test_nothing_of_other_users_in_lists(appmod, designer, service, theirs, seeded):
    slugs = [p["slug"] for p in designer.get("/api/projects").json()]
    assert seeded["slug"] in slugs and theirs["ref"] not in slugs
    ev = designer.get("/api/wait?timeout=0&watcher=1").json()["events"]
    assert theirs["ref"] not in {e["project"] for e in ev}
    assert designer.post("/api/comments/seen", json={"ids": [theirs["cid"]]}).status_code == 200
    with appmod.db() as con:
        assert con.execute("SELECT seen_by_claude FROM comments WHERE id=?", (theirs["cid"],)).fetchone()[0] == 0
    before = dict(appmod.PROJECT_READY)
    designer.post("/api/presence", json={"ready": True, "project": theirs["ref"]})
    assert theirs["ref"] not in appmod.PROJECT_READY and before.keys() <= appmod.PROJECT_READY.keys()


def test_forbidden_things(designer, seeded):
    slug = seeded["slug"]
    for method, path in [("POST", "/api/auth/signup"), ("POST", "/api/auth/login"), ("GET", "/api/auth/me"),
                         ("PUT", "/api/me/settings"), ("GET", "/api/me/mcp"), ("GET", "/api/printer"),
                         ("PUT", "/api/printer"), ("GET", "/api/claude/limits"), ("POST", "/api/library"),
                         ("DELETE", "/api/library/nothing"), ("POST", f"/api/projects/{slug}/parts/x/to-library"),
                         ("DELETE", f"/api/projects/{slug}"), ("DELETE", f"/api/projects/{slug}/parts/x"),
                         ("POST", "/api/projects"), ("POST", "/api/projects/import"), ("PATCH", f"/api/projects/{slug}"),
                         ("POST", "/oauth/register"), ("POST", "/mcp"), ("GET", "/"), ("GET", "/openapi.json"),
                         ("GET", "/api/anything/new"), ("GET", f"/api/projects/{slug}/a-future-route"),
                         ("GET", f"/api/projects/{slug}/../../auth/me")]:
        assert call(designer, method, path).status_code in (403, 404), (method, path)


def test_messages_are_always_claude(designer, seeded):
    slug = seeded["slug"]
    for author in ("user", "system"):
        r = designer.post(f"/api/projects/{slug}/messages", json={"text": "hi", "author": author})
        assert r.status_code == 201 and r.json()["author"] == "claude"
    r = designer.post(f"/api/comments/{seeded['cid']}/replies", json={"text": "ok", "author": "user"})
    assert r.json()["replies"][-1]["author"] == "claude"


def test_design_work(designer, seeded):
    slug = seeded["slug"]
    r = designer.post(f"/api/projects/{slug}/versions", json={"source": BOX.replace("20", "22"), "message": "v2"})
    assert r.status_code == 201, r.text
    assert designer.post(f"/api/projects/{slug}/ask", json={"question": "Which colour?"}).status_code == 201
    assert designer.post(f"/api/projects/{slug}/activity", json={"text": "Working"}).status_code == 200
    assert designer.get(f"/api/comments/{seeded['cid']}/snapshot").status_code == 200


def test_designer_network_takes_only_the_token(appmod, designer, seeded, monkeypatch):
    monkeypatch.setattr(designeraccess, "_nets", designeraccess.parse_nets("10.9.0.0/16"))
    inside = TestClient(appmod.app, client=("10.9.0.7", 40000))
    service = (appmod.DATA / "service.token").read_text().strip()
    for headers in ({}, {"Authorization": "Bearer " + service}, {"Authorization": "Bearer wrong"}):
        for method, path in [("POST", "/api/auth/signup"), ("GET", "/api/auth/config"), ("POST", "/oauth/register"),
                             ("POST", "/mcp"), ("GET", "/"), ("GET", "/api/projects")]:
            assert call(inside, method, path, headers=dict(headers)).status_code == 403, (headers, path)
    assert inside.get("/healthz").status_code == 200
    assert designer.get("/api/projects").status_code == 200
    outside = TestClient(appmod.app, client=("10.10.0.7", 40000))
    assert outside.get("/api/auth/config").status_code == 200
    with pytest.raises(ValueError):
        designeraccess.parse_nets("172.30.99.0/24,typo")


def test_cli_from_another_machine(appmod, service, seeded, tmp_path):
    """bin/clad with the designer token: local work directory, fetched pictures, no files outside it."""
    import uvicorn
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(appmod.app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        slug = seeded["slug"]
        c = service.post(f"/api/projects/{slug}/comments",
                         json={"version_id": seeded["vid"], "text": "look here", "selections": [], "snapshot": PNG_URL})
        assert c.status_code == 201
        work = tmp_path / "work"
        work.mkdir()
        env = {"PATH": os.environ["PATH"], "CLAD_URL": f"http://127.0.0.1:{port}", "CLAD_TOKEN": token(appmod),
               "CLAD_WORK_LOCAL": str(work), "CLAD_FILE_ROOT": str(work)}

        def clad(*args):
            return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], env=env, capture_output=True, text=True,
                                  timeout=60)
        r = clad("comments", slug)
        assert r.returncode == 0, r.stderr
        shot = re.search(r"snapshot: (\S+)", r.stdout).group(1)
        assert Path(shot).is_relative_to(work) and Path(shot).read_bytes().startswith(b"\x89PNG")
        r = clad("parts", slug)
        assert str(work / slug) in r.stdout and str(appmod.DATA.parent) + "/work" not in r.stdout
        r = clad("source", slug)
        files = list((work / slug).glob("*/part.py"))
        assert r.returncode == 0 and len(files) == 1, r.stderr
        outside = tmp_path / "secret.py"
        outside.write_text(BOX)
        r = clad("build", slug, str(outside))
        assert r.returncode == 1 and "must be inside" in r.stderr
        (work / "link.py").symlink_to(outside)
        assert "must be inside" in clad("build", slug, str(work / "link.py")).stderr
        r = clad("delete", slug, "--yes")
        assert r.returncode == 1 and "403" in r.stderr
    finally:
        server.should_exit = True
