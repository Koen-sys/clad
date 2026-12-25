"""DELETE /api/projects/{ref}: rows, files, authorization, running designer, traversal."""
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import BOX, PNG_URL, new_user


def count(appmod, table, **where):
    con = sqlite3.connect(appmod.DB_PATH)
    q = f"SELECT COUNT(*) FROM {table}" + (" WHERE " + " AND ".join(f"{k}=?" for k in where) if where else "")
    return con.execute(q, tuple(where.values())).fetchone()[0]


def make_project(cl, name, with_asm=True):
    r = cl.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    r = cl.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"})
    assert r.status_code == 201, r.text
    vid = r.json()["version"]["id"]
    r = cl.post(f"/api/projects/{slug}/comments", json={"version_id": vid, "text": "hi", "selections": [], "snapshot": PNG_URL})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert cl.post(f"/api/comments/{cid}/replies", json={"text": "reply", "author": "user"}).status_code in (200, 201)
    assert cl.post(f"/api/projects/{slug}/messages", json={"text": "hello"}).status_code == 201
    return cl.get(f"/api/projects/{slug}").json()


def test_owner_deletes_everything(appmod, admin):
    u = new_user(appmod, "owner-del@example.com")
    p = make_project(u, "To Delete")
    pid, slug = p["id"], p["slug"]
    assert (appmod.DATA / "projects" / str(pid)).exists() and (appmod.WORK / slug).exists()
    # second project of the same user must survive
    other = make_project(u, "Keep Me")
    con = sqlite3.connect(appmod.DB_PATH)
    # the table of a database from before contract 26 (new ones don't have it)
    con.execute("CREATE TABLE IF NOT EXISTS designer_runs(id INTEGER PRIMARY KEY, user_id INTEGER, project_id INTEGER, "
                "status TEXT, created REAL)")
    con.execute("INSERT INTO designer_runs(user_id, project_id, status, created) VALUES(?,?,?,?)",
                (u.user["id"], pid, "ok", time.time()))
    con.commit()
    r = u.delete(f"/api/projects/{slug}")
    assert r.status_code == 204, r.text
    assert u.get(f"/api/projects/{slug}").status_code == 404
    assert not (appmod.DATA / "projects" / str(pid)).exists() and not (appmod.WORK / slug).exists()
    for t in ("parts", "versions", "comments", "messages", "instances"):
        assert count(appmod, t, project_id=pid) == 0, t
    assert count(appmod, "replies") >= 1 and not [1 for r in sqlite3.connect(appmod.DB_PATH).execute(
        "SELECT 1 FROM replies WHERE comment_id NOT IN (SELECT id FROM comments)")]
    assert not sqlite3.connect(appmod.DB_PATH).execute(
        "SELECT 1 FROM comment_anchors WHERE comment_id NOT IN (SELECT id FROM comments)").fetchall()
    assert count(appmod, "designer_runs", project_id=pid) == 0
    assert u.get(f"/api/projects/{other['slug']}").status_code == 200
    assert u.get(f"/api/projects/{other['slug']}/parts").status_code == 200
    # a project created afterwards with the same name gets a clean slate
    again = make_project(u, "To Delete")
    assert u.get(f"/api/projects/{again['slug']}/comments").json() != []
    assert len(u.get(f"/api/projects/{again['slug']}/parts").json()) == 1


def test_other_user_gets_404_and_nothing_is_deleted(appmod, admin, second):
    u = new_user(appmod, "owner-del2@example.com")
    p = make_project(u, "Not Yours")
    r = second.delete(f"/api/projects/{p['slug']}")
    assert r.status_code == 404
    assert (appmod.DATA / "projects" / str(p["id"])).exists() and (appmod.WORK / p["slug"]).exists()
    assert count(appmod, "versions", project_id=p["id"]) == 1
    anon = type(second)(appmod.app)
    assert anon.delete(f"/api/projects/{p['slug']}").status_code == 401
    assert second.delete("/api/projects/does-not-exist").status_code == 404


def test_unowned_project_is_admin_only(appmod, service, admin, second):
    p = make_project(service, "Unowned Thing")
    assert second.delete(f"/api/projects/{p['slug']}").status_code == 404
    assert (appmod.WORK / p["slug"]).exists()
    r = admin.delete(f"/api/projects/{p['slug']}")
    assert r.status_code == 204
    assert not (appmod.DATA / "projects" / str(p["id"])).exists() and not (appmod.WORK / p["slug"]).exists()


def test_service_access_can_delete(appmod, service):
    p = make_project(service, "Service Del")
    assert service.delete(f"/api/projects/{p['id']}").status_code == 204
    assert service.get(f"/api/projects/{p['slug']}").status_code == 404


def test_hostile_slug_cannot_escape(appmod, service):
    victim = appmod.WORK.parent / "victim-dir"
    victim.mkdir(exist_ok=True)
    (victim / "keep.txt").write_text("keep")
    con = sqlite3.connect(appmod.DB_PATH)
    cur = con.execute("INSERT INTO projects(name, slug, printer, created) VALUES(?,?,?,?)",
                      ("Evil", "../victim-dir", json.dumps(appmod.DEFAULT_PRINTER), time.time()))
    con.commit()
    pid = cur.lastrowid
    (appmod.DATA / "projects" / str(pid)).mkdir(parents=True, exist_ok=True)
    r = service.delete(f"/api/projects/{pid}")
    assert r.status_code == 204
    assert (victim / "keep.txt").read_text() == "keep"          # the directory outside WORK is untouched
    assert count(appmod, "projects", id=pid) == 0
    assert not (appmod.DATA / "projects" / str(pid)).exists()
    # an absolute-looking and a dot slug are refused as well
    for bad in ("..", ".", "/etc"):
        cur = con.execute("INSERT INTO projects(name, slug, printer, created) VALUES(?,?,?,?)",
                          ("Evil2", bad + f"x{time.time()}" if bad == "/etc" else bad, json.dumps(appmod.DEFAULT_PRINTER), time.time()))
        con.commit()
        r = service.delete(f"/api/projects/{cur.lastrowid}")
        assert r.status_code == 204
    assert appmod.WORK.exists() and appmod.DATA.exists()
    assert (appmod.DATA / "clad.db").exists()


def test_activity_is_forgotten_on_delete(appmod, service):
    """Contract 6: steps, in-memory work state and SSE subscribers of a deleted project go away."""
    from server import activity
    p = make_project(service, "Activity Gone")
    pid, slug = p["id"], p["slug"]
    assert service.post(f"/api/projects/{slug}/activity", json={"text": "Working on it"}).status_code == 200
    assert count(appmod, "activity", project_id=pid) >= 1 and activity._S[pid]["state"] == "working"
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    assert count(appmod, "activity", project_id=pid) == 0
    assert pid not in activity._S and pid not in activity._subs
