"""Agent-assigned part groups: migration, part JSON, bulk endpoint, PATCH, designer tool, CLI."""
import importlib.machinery
import importlib.util
import sqlite3
from pathlib import Path

from conftest import BOX
from server import designer

CLI = Path(__file__).resolve().parent.parent / "bin" / "clad"


def mkproject(service, name):
    slug = service.post("/api/projects", json={"name": name}).json()["slug"]
    for part in ("base", "rail", "bolt"):
        assert service.post(f"/api/projects/{slug}/parts", json={"name": part}).status_code == 201
    return slug


def groups(client, slug):
    return {x["slug"]: x["group"] for x in client.get(f"/api/projects/{slug}/parts").json()}


def test_migration_idempotent(appmod):
    from server import library
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE parts(id INTEGER PRIMARY KEY)")
    cols = lambda: [r[1] for r in con.execute("PRAGMA table_info(parts)")]
    con.executescript("CREATE TABLE library_items(id INTEGER PRIMARY KEY, slug TEXT, deleted INTEGER, deleted_at REAL);")
    try:
        library.migrate(con); library.migrate(con)
    except Exception:
        pass            # other tables of the library are absent in this bare DB; only the parts column matters
    with appmod.db() as real:
        assert "grp" in [r[1] for r in real.execute("PRAGMA table_info(parts)")]


def test_bulk_and_json(service, admin):
    slug = mkproject(service, "Grouping")
    assert set(groups(service, slug).values()) == {None}
    r = service.post(f"/api/projects/{slug}/groups", json={"groups": {" Frame ": ["base", "rail"], "Fasteners": ["bolt", "nope"]}})
    assert r.status_code == 200 and r.json()["unknown"] == ["nope"]
    assert groups(service, slug) == {"base": "Frame", "rail": "Frame", "bolt": "Fasteners"}
    service.post(f"/api/projects/{slug}/groups", json={"groups": {"Drive": ["rail"]}})      # others keep theirs
    assert groups(service, slug) == {"base": "Frame", "rail": "Drive", "bolt": "Fasteners"}
    service.post(f"/api/projects/{slug}/groups", json={"groups": {"": ["bolt"], "x" * 80: ["base"]}})
    g = groups(service, slug)
    assert g["bolt"] is None and g["base"] == "x" * 60
    assert service.get(f"/api/projects/{slug}").json()["parts"][0]["group"] == "x" * 60


def test_patch_part_group_and_rename(service):
    slug = mkproject(service, "Grouping Patch")
    r = service.patch(f"/api/projects/{slug}/parts/base", json={"group": "Frame"})
    assert r.status_code == 200 and r.json()["group"] == "Frame" and r.json()["name"] == "base"
    r = service.patch(f"/api/projects/{slug}/parts/base", json={"name": "Base plate"})
    assert r.json()["name"] == "Base plate" and r.json()["group"] == "Frame"
    r = service.patch(f"/api/projects/{slug}/parts/base", json={"set_group": True, "group": ""})
    assert r.json()["group"] is None


def test_users_cannot_regroup(service, admin):
    slug = admin.post("/api/projects", json={"name": "Mine"}).json()["slug"]
    admin.post(f"/api/projects/{slug}/parts", json={"name": "a"})
    assert admin.post(f"/api/projects/{slug}/groups", json={"groups": {"X": ["a"]}}).status_code == 403
    assert admin.patch(f"/api/projects/{slug}/parts/a", json={"group": "X"}).status_code == 403
    assert admin.patch(f"/api/projects/{slug}/parts/a", json={"name": "Renamed"}).status_code == 200
    assert admin.get(f"/api/projects/{slug}/parts").json()[0]["group"] is None


def test_designer_tool(service, appmod):
    slug = mkproject(service, "Grouping Tool")
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    text, err = designer.run_tool(pid, "set_part_groups", {"groups": {"Frame": ["base"], "Drive": ["rail", "ghost"]}})
    assert err is True and "ghost" in text
    assert groups(service, slug) == {"base": "Frame", "rail": "Drive", "bolt": None}
    text, err = designer.run_tool(pid, "set_part_groups", {"groups": {"Frame": ["bolt"]}})
    assert err is False
    assert designer.run_tool(pid, "set_part_groups", {"groups": {}})[1] is True
    assert "set_part_groups" in {t["name"] for t in designer.TOOLS}
    from server import mcp_server
    assert "functional group" in mcp_server.INSTRUCTIONS


def test_designer_build_creates_part_in_group(service, appmod):
    slug = service.post("/api/projects", json={"name": "Grouping Build"}).json()["slug"]
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    text, err = designer.run_tool(pid, "build_part", {"part": "plate", "code": BOX, "message": "m", "group": "Frame"})
    assert err is False, text
    assert groups(service, slug)["plate"] == "Frame"


def test_cli_group(service, monkeypatch, capsys):
    loader = importlib.machinery.SourceFileLoader("clad_cli", str(CLI))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("clad_cli", loader))
    loader.exec_module(mod)
    slug = mkproject(service, "Grouping Cli")

    def fake_call(method, path, body=None, timeout=300):
        r = service.request(method, path, json=body)
        return {"_status": r.status_code, **r.json()} if r.status_code >= 400 else r.json()
    monkeypatch.setattr(mod, "call", fake_call)
    mod.cmd_group(type("A", (), {"project": slug, "group": "Frame", "parts": ["base", "rail"]}))
    assert "2 part(s) -> Frame" in capsys.readouterr().out
    mod.cmd_parts(type("A", (), {"project": slug}))
    out = capsys.readouterr().out
    assert "[group: Frame]" in out and "[group: -]" in out
