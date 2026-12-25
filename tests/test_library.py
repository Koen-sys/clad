"""Contract 13: the component library (API + auth, revisions + pinning, read-only library parts, library() in part code,
designer tools, seed dimensions, asm check and a sim body)."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path

import pytest

from conftest import new_user
from test_sim import build, needs_solver, wait_run

SEEDS = ["nema-17", "bearing-608", "m3-socket-head-screw-20"]
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def lib(appmod, admin):
    from server import library
    done = library.seed_missing(SEEDS)
    assert not library._seed_state['running']
    with appmod.db() as con:
        assert {r['slug'] for r in con.execute('SELECT slug FROM library_items')} >= set(SEEDS)
    return library


@pytest.fixture(scope="module")
def other(appmod, admin, second):
    return second


def mesh_of(client, slug):
    return client.get(f"/api/library/{slug}/mesh").json()


def test_seed_dimensions(lib, admin):
    m = mesh_of(admin, "nema-17")
    cyl = [f for f in m["faces"] if f["type"] == "CYLINDER"]
    holes = [f for f in cyl if f.get("concave") and abs(f["radius"] - 1.5) < 1e-3]          # M3 mounting holes
    pitch = sorted({round(abs(f["axis"]["origin"][0]), 3) for f in holes})
    assert len(holes) == 4 and pitch == [15.5]                                              # 31 mm pitch
    assert any(abs(f["radius"] - 2.5) < 1e-3 and not f.get("concave") for f in cyl)         # 5 mm shaft
    assert any(abs(f["radius"] - 11) < 1e-3 for f in cyl)                                   # 22 mm boss
    d = admin.get("/api/library/nema-17").json()
    assert d["size"][:2] == [42.3, 42.3] and d["generic"] is True and d["source"] == "generator"
    b = mesh_of(admin, "bearing-608")
    radii = sorted({round(f["radius"], 3) for f in b["faces"] if f["type"] == "CYLINDER"})
    assert 4.0 in radii and 11.0 in radii
    assert admin.get("/api/library/bearing-608").json()["size"] == [22.0, 22.0, 7.0]
    s = admin.get("/api/library/m3-socket-head-screw-20").json()
    assert s["size"] == [5.5, 5.5, 23.0]


def test_search_and_list(lib, admin):
    r = admin.get("/api/library", params={"q": "nema17"}).json()
    assert [i["slug"] for i in r["items"]] == ["nema-17"]
    assert admin.get("/api/library", params={"q": "shaft_d 5"}).json()["items"][0]["slug"] == "nema-17"
    assert {i["slug"] for i in admin.get("/api/library", params={"folder": "Bearings"}).json()["items"]} == {"bearing-608"}
    assert admin.get("/api/library", params={"q": "zzzz"}).json()["items"] == []


def test_auth_rules(lib, admin, service, other, appmod):
    assert service.get("/api/library").status_code == 200                                   # service reads
    assert service.post("/api/library/nema-17/measure", json={"a": {"kind": "face", "id": 0}}).status_code == 200
    step = admin.get("/api/library/bearing-608/step").content
    files = {"file": ("x.step", step, "application/step")}
    assert service.post("/api/library", files=files, data={"name": "nope"}).status_code == 403
    assert service.patch("/api/library/nema-17", json={"name": "x"}).status_code == 403
    assert service.delete("/api/library/nema-17").status_code == 403
    assert service.post("/api/library/nema-17/revisions", files=files).status_code == 403
    assert service.post("/api/library/reseed").status_code == 403
    assert TestClientAnon(appmod).get("/api/library").status_code == 401
    assert other.get("/api/library/nema-17").status_code == 200                              # all logged-in users read
    assert other.patch("/api/library/nema-17", json={"name": "x"}).status_code == 403        # seed items: admin only
    assert other.delete("/api/library/nema-17").status_code == 403


def TestClientAnon(appmod):
    from starlette.testclient import TestClient
    return TestClient(appmod.app)


@pytest.fixture(scope="module")
def mine(lib, admin, other):
    """A component uploaded by the second user (a STEP file taken from the seed set)."""
    step = admin.get("/api/library/bearing-608/step").content
    r = other.post("/api/library", files={"file": ("my_bearing.step", step, "application/step")},
                   data={"name": "My ring", "category": "bearing", "description": "test", "tags": "ring, test",
                         "specs": json.dumps([{"key": "bore_d", "value": "8", "unit": "mm"}]), "generic": "true"})
    assert r.status_code == 201, r.text
    return r.json()


def test_upload_edit_revisions(lib, admin, other, mine):
    assert mine["slug"] == "my-ring" and mine["rev"] == 1 and mine["solids"] == 1 and mine["size"] == [22.0, 22.0, 7.0]
    assert mine["tags"] == ["ring", "test"] and mine["can_edit"] is True and mine["creator"].startswith("second")
    # metadata edit: no new revision; admin may edit it, a third user may not
    r = admin.patch("/api/library/my-ring", json={"name": "My ring 2", "specs": [{"key": "od", "value": "22", "unit": "mm"}]})
    assert r.status_code == 200 and r.json()["rev"] == 1 and r.json()["specs"][0]["key"] == "od"
    third = new_user(__import__("server.app", fromlist=["app"]), "third@example.com")
    assert third.patch("/api/library/my-ring", json={"name": "z"}).status_code == 403
    assert third.delete("/api/library/my-ring").status_code == 403
    assert third.get("/api/library/my-ring").json()["can_edit"] is False
    # replacing the STEP makes revision 2, revision 1 stays
    step = admin.get("/api/library/m3-socket-head-screw-20/step").content
    r = other.post("/api/library/my-ring/revisions", files={"file": ("new.step", step, "application/step")}, data={"note": "now a screw"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["rev"] == 2 and [x["rev"] for x in d["revisions"]] == [2, 1] and d["size"] == [5.5, 5.5, 23.0]
    assert admin.get("/api/library/my-ring/mesh", params={"rev": 1}).status_code == 200
    assert d["revisions"][1]["size"] == [22.0, 22.0, 7.0]
    assert admin.get("/api/library/my-ring/step").content[:12] == b"ISO-10303-21"
    bad = other.post("/api/library", files={"file": ("a.step", b"not a step", "application/step")}, data={"name": "bad"})
    assert bad.status_code == 400


def test_library_part_pinning_readonly_and_update(lib, admin, mine):
    slug = admin.post("/api/projects", json={"name": "Lib Proj"}).json()["slug"]
    r = admin.post(f"/api/projects/{slug}/library", json={"slug": "my-ring", "rev": 1, "at": [10, 0, 0], "rot": [0, 0, 90], "name": "Ring A"})
    assert r.status_code == 201, r.text
    part, inst = r.json()["part"], r.json()["instance"]
    assert part["kind"] == "library" and part["library"]["rev"] == 1 and part["library"]["outdated"] is True
    assert inst["at"] == [10, 0, 0] and inst["rot"] == [0, 0, 90] and inst["kind"] == "library"
    ps = part["slug"]
    # build refused
    r = admin.post(f"/api/projects/{slug}/parts/{ps}/versions", json={"source": "x = 1\n"})
    assert r.status_code == 409 and "read-only" in r.json()["detail"]
    # measure works on the library part (the 608-like ring), comments work
    vid = part["latest"]["id"]
    assert admin.post(f"/api/versions/{vid}/measure", json={"a": {"kind": "face", "id": 0}}).status_code == 200
    c = admin.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "hi", "selections": [{"kind": "part"}]})
    assert c.status_code == 201, c.text
    # pinned: still revision 1 until the user updates
    assert admin.get(f"/api/projects/{slug}/parts/{ps}").json()["library"]["rev"] == 1
    r = admin.post(f"/api/projects/{slug}/parts/{ps}/library/update")
    assert r.status_code == 200 and r.json()["library"] == {**r.json()["library"], "rev": 2, "outdated": False}
    assert admin.get(f"/api/projects/{slug}/parts/{ps}").json()["version_count"] == 2
    assert admin.post(f"/api/projects/{slug}/parts/{ps}/library/update").status_code == 409
    used = admin.get("/api/library/my-ring").json()["used_in"]
    assert used and used[0]["project"] == slug and used[0]["parts"][0]["kind"] == "library"


def test_service_update_refused_but_add_allowed(lib, service, admin):
    slug = service.post("/api/projects", json={"name": "Svc Lib"}).json()["slug"]
    r = service.post(f"/api/projects/{slug}/library", json={"slug": "bearing-608"})
    assert r.status_code == 201, r.text
    ps = r.json()["part"]["slug"]
    assert service.post(f"/api/projects/{slug}/parts/{ps}/library/update").status_code == 403
    assert service.post(f"/api/projects/{slug}/library", json={"slug": "no-such"}).status_code == 404


def test_library_in_part_code(lib, admin):
    slug = admin.post("/api/projects", json={"name": "Lib Code"}).json()["slug"]
    src = ("from build123d import *\nplate = Box(60, 60, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
           "motor = Pos(0, 0, 8) * library('nema-17')\npart = plate - motor\n")
    r = admin.post(f"/api/projects/{slug}/versions", json={"source": src, "message": "cutout"})
    assert r.status_code == 201, r.text
    vol = r.json()["stats"]["volume_mm3"]
    assert r.json()["stats"]["library"] == [{"slug": "nema-17", "name": "NEMA 17 stepper motor", "rev": 1}]
    # the plate (z 0..8) loses the motor's part below z=8: motor body is z -40..0 relative -> z -32..8 -> the full 8 mm of 42.3 sq trimmed + boss etc
    m = mesh_of(admin, "nema-17")
    assert vol < 60 * 60 * 8 - 1500
    v = admin.get(f"/api/projects/{slug}/versions").json()[-1]
    assert v["stats"]["library"][0]["rev"] == 1                                              # the version shows what it used
    # unknown name: clear error with close matches; no library file left in the version dir
    bad = admin.post(f"/api/projects/{slug}/versions", json={"source": "from build123d import *\npart = library('nema17')\n"})
    assert bad.status_code == 422 and "Close matches" in bad.json()["error"] and "nema-17" in bad.json()["error"]
    bad = admin.post(f"/api/projects/{slug}/versions", json={"source": "from build123d import *\nn = 'x'\npart = library(n)\n"})
    assert bad.status_code == 422 and "literal" in bad.json()["error"]
    appmod = __import__("server.app", fromlist=["app"])
    assert not list(appmod.DATA.glob("projects/*/parts/*/v*/lib__*"))


def test_designer_tools(lib, admin, appmod):
    from server import designer
    names = {t["name"] for t in designer.TOOLS}
    assert {"library_search", "library_get", "library_measure", "library_add"} <= names
    assert not [n for n in names if n.startswith("library") and n not in ("library_search", "library_get", "library_measure", "library_add")]
    from server import mcp_server
    assert "search the library" in mcp_server.INSTRUCTIONS
    slug = admin.post("/api/projects", json={"name": "Lib Tools"}).json()["slug"]
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    out, err = designer.run_tool(pid, "library_search", {"query": "nema"})
    assert not err and out.startswith("nema-17 |") and len(out) < 1500
    out, err = designer.run_tool(pid, "library_get", {"slug": "nema-17"})
    assert not err and "face:" in out and "hole" in out and len(out) < 1800
    print("\nlibrary_get chars", len(out))
    out, err = designer.run_tool(pid, "library_get", {"slug": "nema17"})
    assert err and "nema-17" in out
    out, err = designer.run_tool(pid, "library_measure", {"slug": "bearing-608", "refs": ["face:0"]})
    assert not err and len(out) < 1500, out
    out, err = designer.run_tool(pid, "library_add", {"slug": "bearing-608", "at": [5, 0, 0]})
    assert not err and "instance #" in out and len(out) < 600
    assert admin.get(f"/api/projects/{slug}/parts").json()[0]["kind"] == "library"
    for bad in ("library_delete", "library_edit", "library_create"):
        assert designer.run_tool(pid, bad, {"slug": "nema-17"})[1] is True
    out, err = designer.run_tool(pid, "build_part", {"part": "608-ball-bearing", "code": "from build123d import *\npart = Box(1,1,1)\n", "message": "x"})
    assert err and "read-only" in out


def load_cli():
    loader = importlib.machinery.SourceFileLoader("cladcli", str(ROOT / "bin/clad"))
    spec = importlib.util.spec_from_loader("cladcli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_cli(lib, service, monkeypatch, capsys, tmp_path):
    cli = load_cli()

    def fake_call(method, path, body=None, timeout=300):
        r = service.request(method, path, json=body)
        ct = r.headers.get("content-type", "")
        return ({"_status": r.status_code, **r.json()} if r.status_code >= 400 else r.json()) if "json" in ct else r.text
    monkeypatch.setattr(cli, "call", fake_call)
    monkeypatch.setattr(cli, "heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "search", "nema"])
    cli.main()
    assert "nema-17" in capsys.readouterr().out
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "show", "nema-17"])
    cli.main()
    assert "face:" in capsys.readouterr().out
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "measure", "bearing-608", "face:0"])
    cli.main()
    assert "face" in capsys.readouterr().out.lower()
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "list", "--folder", "Bearings"])
    cli.main()
    out = capsys.readouterr().out
    assert "bearing-608" in out and "nema-17" not in out
    assert not hasattr(cli, "cmd_lib_create")


def test_asm_check_with_library_parts(lib, admin):
    slug = admin.post("/api/projects", json={"name": "Lib Asm"}).json()["slug"]
    admin.post(f"/api/projects/{slug}/library", json={"slug": "bearing-608", "at": [0, 0, 0], "name": "B1"})
    admin.post(f"/api/projects/{slug}/library", json={"slug": "bearing-608", "at": [5, 0, 0], "name": "B2"})
    d = admin.get(f"/api/projects/{slug}/assembly/check").json()
    assert d["ok"] is False and len(d["interferences"]) == 1 and d["interferences"][0]["volume_mm3"] > 10
    admin.patch(f"/api/projects/{slug}/assembly/instances/{d['interferences'][0]['b']}", json={"at": [40, 0, 0]})


@needs_solver
def test_sim_body_with_library_part(lib, admin):
    slug = admin.post("/api/projects", json={"name": "Lib Sim"}).json()["slug"]
    r = admin.post(f"/api/projects/{slug}/library", json={"slug": "bearing-608"}).json()
    vid, iid = r["part"]["latest"]["id"], r["instance"]["id"]
    faces = admin.get(f"/api/versions/{vid}/mesh").json()["faces"]
    top = [f for f in faces if f["type"] == "PLANE" and f["normal"][2] > 0.9][0]["id"]
    bot = [f for f in faces if f["type"] == "PLANE" and f["normal"][2] < -0.9][0]["id"]
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": "ring", "type": "static",
                                                         "config": {"bodies": [{"instance": iid, "material": {"key": "S235"}}]}}).json()["id"]
    r = admin.patch(f"/api/sims/{sid}", json={"bcs": [
        {"id": "f", "kind": "fixed", "body": "b1", "face_ids": [bot], "version_id": vid},
        {"id": "l", "kind": "force", "body": "b1", "face_ids": [top], "version_id": vid, "magnitude": 100,
         "dir": {"mode": "vector", "vec": [0, 0, -1]}}], "mesh": {"level": "coarse", "size": None}})
    assert r.status_code == 200, r.text
    n = admin.post(f"/api/sims/{sid}/run").json()["n"]
    res = wait_run(admin, sid, n, timeout=240)
    assert res["status"] == "done", res.get("error")


def test_delete_hides_but_keeps_working(lib, admin, other):
    slug = admin.post("/api/projects", json={"name": "Lib Del"}).json()["slug"]
    ps = admin.post(f"/api/projects/{slug}/library", json={"slug": "my-ring"}).json()["part"]["slug"]
    assert other.delete("/api/library/my-ring").status_code == 204
    assert admin.get("/api/library/my-ring").status_code == 404
    assert "my-ring" not in [i["slug"] for i in admin.get("/api/library").json()["items"]]
    assert admin.get(f"/api/projects/{slug}/parts/{ps}").json()["library"]["deleted"] is True
    assert admin.get(f"/api/projects/{slug}/parts/{ps}").json()["mesh"]
    admin.post(f"/api/projects/{slug}/parts", json={"name": "holder"})
    r = admin.post(f"/api/projects/{slug}/parts/holder/versions", json={"source": "from build123d import *\npart = library('my-ring')\n"})
    assert r.status_code == 201, r.text                                                      # still resolvable by projects
    assert admin.post(f"/api/projects/{slug}/library", json={"slug": "my-ring"}).status_code == 404


def test_part_to_library(lib, admin, service, other):
    from conftest import BOX
    slug = admin.post("/api/projects", json={"name": "ToLib"}).json()["slug"]
    ps = admin.get(f"/api/projects/{slug}").json()
    empty = admin.post(f"/api/projects/{slug}/parts", json={"name": "Blank"}).json()["slug"]
    r = admin.post(f"/api/projects/{slug}/parts/{empty}/to-library", json={"name": "x"})
    assert r.status_code == 400 and "no successful build" in r.json()["detail"]
    build(admin, slug, BOX, part=empty)
    r = admin.post(f"/api/projects/{slug}/parts/{empty}/to-library", json={"name": "Saved box", "description": "from part"})
    assert r.status_code == 201, r.text
    it = r.json()
    assert it["name"] == "Saved box" and it["rev"] == 1 and it["solids"] == 1 and it["generic"] is False
    assert admin.get(f"/api/library/{it['slug']}/step").content[:12] == b"ISO-10303-21"
    assert service.post(f"/api/projects/{slug}/parts/{empty}/to-library", json={"name": "svc"}).status_code == 403
    assert other.post(f"/api/projects/{slug}/parts/{empty}/to-library", json={"name": "o"}).status_code == 404
    # a library part cannot be saved again
    lp = admin.post(f"/api/projects/{slug}/library", json={"slug": it["slug"]}).json()["part"]["slug"]
    r = admin.post(f"/api/projects/{slug}/parts/{lp}/to-library", json={"name": "again"})
    assert r.status_code == 400 and "library component" in r.json()["detail"]
    assert admin.delete(f"/api/library/{it['slug']}").status_code in (200, 204)           # keep the shared library clean for other files
