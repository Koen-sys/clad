"""Contract 15: library folders replace categories (migration, folder CRUD + nesting, moving, bulk delete, restore,
permanent delete, auth, agent tools, CLI)."""
import json
import sqlite3

import pytest

from conftest import new_user
from test_library import TestClientAnon, lib, load_cli, other, SEEDS  # noqa: F401  (fixtures)


def folders(c):
    return c.get("/api/library/folders").json()


def by_name(c, name):
    return next(f for f in folders(c)["folders"] if f["name"] == name)


def test_migration_from_categories(tmp_path):
    from server import library
    con = sqlite3.connect(tmp_path / "old.db")
    con.row_factory = sqlite3.Row
    con.executescript("CREATE TABLE parts(id INTEGER PRIMARY KEY);")
    con.executescript(library.TABLES.replace(", folder_id INTEGER);", ");", 1).replace(
        "CREATE TABLE IF NOT EXISTS library_folders(", "CREATE TABLE IF NOT EXISTS _unused_folders(").replace(
        "REFERENCES library_folders(id)", ""))
    con.execute("DROP TABLE IF EXISTS _unused_folders")
    for i, (slug, cat) in enumerate([("a", "motor"), ("b", "motor"), ("c", "bearing"), ("d", "linear motion"), ("e", "electronics"), ("f", "other")]):
        con.execute("INSERT INTO library_items(slug, name, category, created, updated) VALUES(?,?,?,?,?)", (slug, slug, cat, 1, 1))
    assert "folder_id" not in [r[1] for r in con.execute("PRAGMA table_info(library_items)")]
    library.migrate(con)
    names = {r["name"]: r["id"] for r in con.execute("SELECT * FROM library_folders")}
    assert set(names) == {"Motors", "Bearings", "Linear motion", "Electronics", "Other"}
    got = {r["slug"]: r["folder_id"] for r in con.execute("SELECT slug, folder_id FROM library_items")}
    assert got == {"a": names["Motors"], "b": names["Motors"], "c": names["Bearings"], "d": names["Linear motion"],
                   "e": names["Electronics"], "f": names["Other"]}
    # idempotent: an item the user moved to Unsorted stays there
    con.execute("UPDATE library_items SET folder_id=NULL WHERE slug='a'")
    library.migrate(con)
    library.migrate(con)
    assert con.execute("SELECT folder_id FROM library_items WHERE slug='a'").fetchone()[0] is None
    assert con.execute("SELECT COUNT(*) FROM library_folders").fetchone()[0] == 5
    assert con.execute("SELECT category FROM library_items WHERE slug='a'").fetchone()[0] == "motor"     # column kept


def test_seed_goes_into_folders(lib, admin):
    d = folders(admin)
    names = {f["name"]: f for f in d["folders"]}
    assert {"Motors", "Bearings", "Fasteners"} <= set(names)
    assert names["Motors"]["count"] == 1 and names["Bearings"]["count"] == 1
    assert admin.get("/api/library/nema-17").json()["folder_path"] == "Motors"
    assert d["unsorted"] == 0 and d["all"] >= 3 and "deleted" in d


def test_folder_crud_nesting_and_cycles(lib, admin, other):
    r = admin.post("/api/library/folders", json={"name": "Machine A"})
    assert r.status_code == 201, r.text
    a = r.json()
    b = admin.post("/api/library/folders", json={"name": "Axis", "parent_id": a["id"]}).json()
    c = admin.post("/api/library/folders", json={"name": "Deep", "parent_id": b["id"]}).json()
    assert c["path"] == "Machine A / Axis / Deep"
    assert admin.post("/api/library/folders", json={"name": "axis", "parent_id": a["id"]}).status_code == 409    # sibling names are unique
    assert admin.post("/api/library/folders", json={"name": "  "}).status_code == 400
    assert admin.post("/api/library/folders", json={"name": "x", "parent_id": 9999}).status_code == 404
    # cycles
    assert admin.patch(f"/api/library/folders/{a['id']}", json={"parent_id": c["id"]}).status_code == 400
    assert admin.patch(f"/api/library/folders/{a['id']}", json={"parent_id": a["id"]}).status_code == 400
    r = admin.patch(f"/api/library/folders/{c['id']}", json={"parent_id": a["id"], "name": "Deeper"})
    assert r.status_code == 200 and r.json()["path"] == "Machine A / Deeper"
    assert admin.patch(f"/api/library/folders/{c['id']}", json={"parent_id": None}).json()["path"] == "Deeper"      # top level
    assert admin.patch(f"/api/library/folders/{c['id']}", json={"parent_id": b["id"]}).json()["path"] == "Machine A / Axis / Deeper"
    # permissions: any user creates; only the creator or an admin renames / moves / deletes
    mine = other.post("/api/library/folders", json={"name": "Mine"}).json()
    assert other.patch(f"/api/library/folders/{mine['id']}", json={"name": "Mine 2"}).status_code == 200
    assert other.patch(f"/api/library/folders/{a['id']}", json={"name": "hack"}).status_code == 403
    assert other.delete(f"/api/library/folders/{a['id']}").status_code == 403
    assert admin.delete(f"/api/library/folders/{mine['id']}").status_code == 200                                  # admin may
    assert admin.delete(f"/api/library/folders/{a['id']}?contents=bogus").status_code == 400
    for f in (c, b, a):
        admin.delete(f"/api/library/folders/{f['id']}")


def test_move_components_and_folder_filter_search(lib, admin, other):
    top = admin.post("/api/library/folders", json={"name": "Drive"}).json()
    sub = admin.post("/api/library/folders", json={"name": "Steppers", "parent_id": top["id"]}).json()
    r = admin.post("/api/library/move", json={"slugs": ["nema-17", "bearing-608"], "folder_id": sub["id"]})
    assert r.status_code == 200 and r.json()["done"] == ["nema-17", "bearing-608"]
    assert admin.get("/api/library/nema-17").json()["folder_path"] == "Drive / Steppers"
    f = {x["name"]: x for x in folders(admin)["folders"]}
    assert f["Drive"]["count"] == 0 and f["Drive"]["total"] == 2 and f["Steppers"]["count"] == 2
    # folder filter: by id, name, path; subfolders included
    for ref in (str(top["id"]), "Drive", "drive / steppers", "Steppers"):
        got = {i["slug"] for i in admin.get("/api/library", params={"folder": ref}).json()["items"]}
        assert got == {"nema-17", "bearing-608"}, ref
    assert {i["slug"] for i in admin.get("/api/library", params={"folder": "Drive", "q": "nema"}).json()["items"]} == {"nema-17"}
    assert admin.get("/api/library", params={"folder": "Nope"}).status_code == 404
    # unsorted
    assert admin.post("/api/library/move", json={"slugs": ["bearing-608"], "folder_id": None}).status_code == 200
    assert [i["slug"] for i in admin.get("/api/library", params={"folder": "none"}).json()["items"]] == ["bearing-608"]
    assert admin.get("/api/library/bearing-608").json()["folder_path"] == ""
    assert admin.post("/api/library/move", json={"slugs": ["bearing-608"], "folder_id": 9999}).status_code == 404
    # PATCH may set the folder too (and null = Unsorted)
    assert admin.patch("/api/library/bearing-608", json={"folder_id": sub["id"]}).json()["folder_id"] == sub["id"]
    assert admin.patch("/api/library/bearing-608", json={"folder_id": None}).json()["folder_id"] is None
    assert admin.patch("/api/library/bearing-608", json={"name": "608 ball bearing"}).json()["folder_id"] is None   # untouched
    # moving needs can_edit on the component
    assert other.post("/api/library/move", json={"slugs": ["nema-17"], "folder_id": None}).status_code == 403
    assert other.patch("/api/library/nema-17", json={"folder_id": None}).status_code == 403
    # delete folder: contents go up one level, nothing is deleted
    r = admin.delete(f"/api/library/folders/{sub['id']}")
    assert r.status_code == 200 and r.json()["moved_items"] == 1
    assert admin.get("/api/library/nema-17").json()["folder_path"] == "Drive"
    r = admin.delete(f"/api/library/folders/{top['id']}?contents=unsorted")
    assert r.status_code == 200
    assert admin.get("/api/library/nema-17").json()["folder_id"] is None
    # tidy: back into the seed folders
    admin.post("/api/library/move", json={"slugs": ["nema-17"], "folder_id": by_name(admin, "Motors")["id"]})
    admin.post("/api/library/move", json={"slugs": ["bearing-608"], "folder_id": by_name(admin, "Bearings")["id"]})


def test_delete_subfolders_follow_parent(lib, admin):
    a = admin.post("/api/library/folders", json={"name": "Outer"}).json()
    b = admin.post("/api/library/folders", json={"name": "Inner", "parent_id": a["id"]}).json()
    admin.post("/api/library/move", json={"slugs": ["m3-socket-head-screw-20"], "folder_id": b["id"]})
    admin.delete(f"/api/library/folders/{a['id']}")
    inner = by_name(admin, "Inner")
    assert inner["parent_id"] is None and inner["count"] == 1
    admin.delete(f"/api/library/folders/{inner['id']}")
    assert admin.get("/api/library/m3-socket-head-screw-20").json()["folder_id"] is None
    admin.post("/api/library/move", json={"slugs": ["m3-socket-head-screw-20"], "folder_id": by_name(admin, "Fasteners")["id"]})


@pytest.fixture(scope="module")
def pair(lib, admin, other):
    """Two uploaded components (by the second user)."""
    step = admin.get("/api/library/bearing-608/step").content
    out = []
    for nm in ("Bulk One", "Bulk Two", "Bulk Three"):
        r = other.post("/api/library", files={"file": (nm + ".step", step, "application/step")}, data={"name": nm, "folder_id": ""})
        assert r.status_code == 201, r.text
        out.append(r.json())
    return out


def test_upload_into_folder(lib, admin, other):
    f = other.post("/api/library/folders", json={"name": "Uploads"}).json()
    step = admin.get("/api/library/bearing-608/step").content
    r = other.post("/api/library", files={"file": ("u.step", step, "application/step")}, data={"name": "Up one", "folder_id": str(f["id"])})
    assert r.status_code == 201 and r.json()["folder_path"] == "Uploads"
    assert other.post("/api/library", files={"file": ("u.step", step, "application/step")}, data={"name": "x", "folder_id": "9999"}).status_code == 404
    assert other.post("/api/library/move", json={"slugs": ["up-one"], "folder_id": None}).json()["done"] == ["up-one"]
    assert other.post("/api/library/bulk-delete", json={"slugs": ["up-one"]}).status_code == 200


def test_bulk_delete_restore_permanent(lib, admin, other, pair, appmod):
    slugs = [p["slug"] for p in pair]
    # the second user may delete their own, not the seeds; a mixed request does the allowed part and reports the rest
    r = other.post("/api/library/bulk-delete", json={"slugs": [slugs[0], "nema-17", "ghost"]})
    assert r.status_code == 200 and r.json()["done"] == [slugs[0]] and r.json()["denied"] == ["nema-17"] and r.json()["missing"] == ["ghost"]
    assert other.post("/api/library/bulk-delete", json={"slugs": ["nema-17"]}).status_code == 403                  # nothing allowed
    r = admin.post("/api/library/bulk-delete", json={"slugs": slugs[1:]})
    assert r.json()["done"] == slugs[1:]
    listed = {i["slug"] for i in admin.get("/api/library").json()["items"]}
    assert not set(slugs) & listed
    # Deleted view: admin only
    d = admin.get("/api/library", params={"deleted": 1}).json()["items"]
    assert set(slugs) <= {i["slug"] for i in d} and all(i["deleted"] for i in d)
    assert other.get("/api/library", params={"deleted": 1}).status_code == 403
    assert folders(admin)["deleted"] >= 3 and folders(other)["deleted"] == 0
    # restore (admin only)
    assert other.post(f"/api/library/{slugs[0]}/restore").status_code == 403
    assert admin.post(f"/api/library/{slugs[0]}/restore").status_code == 200
    assert slugs[0] in {i["slug"] for i in admin.get("/api/library").json()["items"]}
    # permanent: only deleted ones, never when a project uses a revision
    assert admin.post("/api/library/bulk-delete", json={"slugs": [slugs[0]], "permanent": True}).json()["blocked"][0]["reason"] == "not deleted yet"
    pr = admin.post("/api/projects", json={"name": "Uses Bulk"}).json()["slug"]
    admin.post(f"/api/library/{slugs[1]}/restore")                       # a deleted component cannot be placed: restore, place, delete
    assert admin.post(f"/api/projects/{pr}/library", json={"slug": slugs[1]}).status_code == 201
    admin.post("/api/library/bulk-delete", json={"slugs": [slugs[1]]})
    r = admin.post("/api/library/bulk-delete", json={"slugs": slugs[1:], "permanent": True}).json()
    assert r["done"] == [slugs[2]] and len(r["blocked"]) == 1 and "Uses Bulk" in r["blocked"][0]["reason"]
    assert admin.get(f"/api/library/{slugs[2]}").status_code == 404
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM library_items WHERE slug=?", (slugs[2],)).fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM library_items WHERE slug=?", (slugs[1],)).fetchone()[0] == 1
    assert other.post("/api/library/bulk-delete", json={"slugs": [slugs[1]], "permanent": True}).status_code == 403
    # script references block too
    admin.post(f"/api/projects/{pr}/parts", json={"name": "holder"})
    assert admin.post(f"/api/projects/{pr}/parts/holder/versions", json={"source": f"from build123d import *\npart = library('{slugs[1]}')\n"}).status_code == 201
    # the project keeps working after a soft delete
    assert admin.get(f"/api/projects/{pr}/parts").status_code == 200


def test_auth_for_new_routes(lib, admin, service, other, appmod):
    assert service.get("/api/library/folders").status_code == 200
    assert service.get("/api/library", params={"deleted": 1}).status_code == 403          # agents never see deleted components
    assert service.post("/api/library/folders", json={"name": "svc"}).status_code == 403
    fid = by_name(admin, "Motors")["id"]
    assert service.patch(f"/api/library/folders/{fid}", json={"name": "x"}).status_code == 403
    assert service.delete(f"/api/library/folders/{fid}").status_code == 403
    assert service.post("/api/library/move", json={"slugs": ["nema-17"], "folder_id": None}).status_code == 403
    assert service.post("/api/library/bulk-delete", json={"slugs": ["nema-17"]}).status_code == 403
    assert service.post("/api/library/nema-17/restore").status_code == 403
    anon = TestClientAnon(appmod)
    assert anon.get("/api/library/folders").status_code == 401
    assert anon.post("/api/library/folders", json={"name": "a"}).status_code == 401
    assert other.get("/api/library/folders").status_code == 200


def test_agent_tools_show_folders(lib, admin, appmod):
    from server import designer
    pid = admin.post("/api/projects", json={"name": "Folder Tools"}).json()["id"]
    out, err = designer.run_tool(pid, "library_search", {"query": "", "folder": "Motors"})
    assert not err and out.startswith("nema-17 | ") and "| Motors |" in out and "bearing" not in out
    assert designer.run_tool(pid, "library_search", {"query": "bearing"})[0].count("| Bearings |") == 1
    out, err = designer.run_tool(pid, "library_search", {"query": "", "folder": "zzz"})
    assert "no folder" in out and "Motors" in out
    out, err = designer.run_tool(pid, "library_get", {"slug": "nema-17"})
    assert "[Motors]" in out
    schema = next(t for t in designer.TOOLS if t["name"] == "library_search")["input_schema"]["properties"]
    assert "folder" in schema and "category" not in schema
    names = {t["name"] for t in designer.TOOLS}
    assert not [n for n in names if "folder" in n]                                         # agents get no folder write tools


def test_cli_folders(lib, service, monkeypatch, capsys):
    cli = load_cli()

    def fake_call(method, path, body=None, timeout=300):
        r = service.request(method, path, json=body)
        ct = r.headers.get("content-type", "")
        return ({"_status": r.status_code, **r.json()} if r.status_code >= 400 else r.json()) if "json" in ct else r.text
    monkeypatch.setattr(cli, "call", fake_call)
    monkeypatch.setattr(cli, "heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "folders"])
    cli.main()
    out = capsys.readouterr().out
    assert "All components" in out and "  Motors  (1)" in out and "Unsorted" in out
    monkeypatch.setattr(cli.sys, "argv", ["clad", "lib", "list", "--folder", "Motors"])
    cli.main()
    out = capsys.readouterr().out
    assert "nema-17" in out and "bearing-608" not in out and "Motors" in out
    assert not [n for n in dir(cli) if n.startswith("cmd_lib_")]
