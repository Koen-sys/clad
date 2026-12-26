"""Contract 33, server side: the default rule, the per part override, the printed marks and what they must not touch."""
import sqlite3
import uuid

from conftest import BOX, new_user

from server import activity

H = "from build123d import *\n"
SPRING = H + "part = compression_spring(12, 1.2, 30, 8)\n"


def make(client):
    slug = client.post("/api/projects", json={"name": f"Printlist {uuid.uuid4().hex[:6]}"}).json()["slug"]
    for name, src in (("cap", BOX), ("ref-motor", BOX), ("spring", SPRING), ("empty", None)):
        assert client.post(f"/api/projects/{slug}/parts", json={"name": name}).status_code == 201
        if src:
            r = client.post(f"/api/projects/{slug}/versions?part={name}", json={"source": src, "message": "v1"})
            assert r.status_code == 201, r.text
    body = [{"part": p, "name": f"{p}-{n}", "at": [k * 40, n * 40, 0]}
            for k, p in enumerate(("cap", "ref-motor", "spring", "empty")) for n in range(2)]
    assert client.put(f"/api/projects/{slug}/assembly", json=body).status_code == 200
    return slug


def get(client, slug):
    p = client.get(f"/api/projects/{slug}").json()
    return p, {i["name"]: i for i in p["assembly"]["instances"]}


def mark(client, slug, iid, printed=True):
    return client.put(f"/api/projects/{slug}/printlist/instances/{iid}", json={"printed": printed})


def override(client, slug, part, print_):
    return client.put(f"/api/projects/{slug}/printlist/parts/{part}", json={"print": print_})


def column(appmod, sql, *args):
    with appmod.db() as con:
        return con.execute(sql, args).fetchone()[0]


def test_default_rule(admin, appmod):
    slug = make(admin)
    p, inst = get(admin, slug)
    assert {k: v["not_printed"] for k, v in inst.items() if k.endswith("-0")} == {
        "cap-0": False, "ref-motor-0": True, "spring-0": True, "empty-0": True}
    assert {x["slug"]: x["not_printed"] for x in p["parts"]} == {"cap": False, "ref-motor": True, "spring": True, "empty": True}
    assert not any(i["printed"] for i in inst.values())
    # the Print window's saved ticks are for one print job, not for this
    with appmod.db() as con:                  # written directly: PUT prints/setup needs the slicer installed
        for name, include in (("cap-0", 0), ("ref-motor-0", 1)):
            con.execute("INSERT INTO print_prefs(part_id, project_id, include) SELECT id, project_id, ? FROM parts WHERE id=?",
                        (include, inst[name]["part_id"]))
    _, inst = get(admin, slug)
    assert inst["cap-0"]["not_printed"] is False and inst["ref-motor-0"]["not_printed"] is True
    with appmod.db() as con:                                       # a library part (no library in the test server)
        con.execute("UPDATE parts SET kind='library' WHERE id=?", (inst["cap-0"]["part_id"],))
    assert get(admin, slug)[1]["cap-1"]["not_printed"] is True


def test_override(admin, appmod):
    slug = make(admin)
    ids = get(admin, slug)[1]
    stored = lambda name: column(appmod, "SELECT print_override FROM parts WHERE id=?", ids[name]["part_id"])
    assert override(admin, slug, "cap", False).json() == {"part": "cap", "not_printed": True}
    assert override(admin, slug, "ref-motor", True).status_code == 200
    inst = get(admin, slug)[1]
    assert inst["cap-0"]["not_printed"] and inst["cap-1"]["not_printed"] and not inst["ref-motor-1"]["not_printed"]
    assert (stored("cap-0"), stored("ref-motor-0")) == (0, 1)
    override(admin, slug, "cap", True)
    override(admin, slug, "ref-motor", False)
    assert (stored("cap-0"), stored("ref-motor-0")) == (None, None)          # back to the rule


def test_marks_and_foreign_ids(admin, appmod):
    slug, other = make(admin), make(admin)
    inst, theirs = get(admin, slug)[1], get(admin, other)[1]
    assert mark(admin, slug, inst["cap-0"]["id"]).json() == {"id": inst["cap-0"]["id"], "printed": True}
    now = get(admin, slug)[1]
    assert now["cap-0"]["printed"] and not now["cap-1"]["printed"]
    mark(admin, slug, inst["cap-0"]["id"], False)
    assert not get(admin, slug)[1]["cap-0"]["printed"]
    assert mark(admin, slug, theirs["cap-0"]["id"]).status_code == 404
    assert mark(admin, slug, 10**9).status_code == 404
    assert override(admin, slug, "nothing", True).status_code == 404
    assert override(admin, slug, theirs["cap-0"]["part_id"], False).status_code == 404
    assert not get(admin, other)[1]["cap-0"]["printed"] and not get(admin, other)[1]["cap-0"]["not_printed"]


def test_other_users_get_404(appmod, admin):
    slug = make(admin)
    iid = get(admin, slug)[1]["cap-0"]["id"]
    stranger = new_user(appmod, f"pl-{uuid.uuid4().hex[:8]}@example.com")
    assert mark(stranger, slug, iid).status_code == 404
    assert override(stranger, slug, "cap", False).status_code == 404
    assert not get(admin, slug)[1]["cap-0"]["printed"]


def test_migration_of_an_old_database(appmod, admin, tmp_path, monkeypatch):
    slug = make(admin)
    old = tmp_path / "clad.db"
    src, dst = sqlite3.connect(appmod.DB_PATH), sqlite3.connect(old)
    src.backup(dst)
    src.close()
    dst.execute("ALTER TABLE instances DROP COLUMN printed")
    dst.execute("ALTER TABLE parts DROP COLUMN print_override")
    dst.commit()
    dst.close()
    monkeypatch.setattr(appmod, "DB_PATH", old)
    appmod.migrate()
    appmod.migrate()
    with appmod.db() as con:
        assert "printed" in [r[1] for r in con.execute("PRAGMA table_info(instances)")]
        assert "print_override" in [r[1] for r in con.execute("PRAGMA table_info(parts)")]
    inst = get(admin, slug)[1]
    assert not inst["cap-0"]["printed"] and mark(admin, slug, inst["cap-0"]["id"]).status_code == 200


def test_survives_rebuild_asm_set_and_move(admin):
    slug = make(admin)
    inst = get(admin, slug)[1]
    mark(admin, slug, inst["cap-0"]["id"])
    mark(admin, slug, inst["cap-1"]["id"])
    r = admin.post(f"/api/projects/{slug}/versions?part=cap", json={"source": BOX.replace("20", "22"), "message": "v2"})
    assert r.status_code == 201, r.text
    assert admin.patch(f"/api/projects/{slug}/assembly/instances/{inst['cap-0']['id']}", json={"at": [1, 2, 3]}).status_code == 200
    body = [{"part": i["part"], "name": i["name"], "at": i["at"], "rot": i["rot"]} for i in get(admin, slug)[1].values()]
    body[0]["id"] = inst["cap-0"]["id"]                           # by id, the rest by part + name
    assert admin.put(f"/api/projects/{slug}/assembly", json=body).status_code == 200
    now = get(admin, slug)[1]
    assert now["cap-0"]["id"] == inst["cap-0"]["id"] and now["cap-0"]["printed"] and now["cap-1"]["printed"]
    assert not now["ref-motor-0"]["printed"]


def test_a_mark_is_silent(admin, service, appmod, monkeypatch):
    """No version, chat message, wait event, step or working state: only the other tabs hear of it."""
    slug = make(admin)
    iid = get(admin, slug)[1]["cap-0"]["id"]
    pid = column(appmod, "SELECT id FROM projects WHERE slug=?", slug)
    wait = lambda: service.get(f"/api/wait?project={slug}&timeout=1").json()["events"]
    wait()                                                        # whatever building the project left
    counts = lambda: [column(appmod, f"SELECT COUNT(*) FROM {t} WHERE project_id=?", pid)
                      for t in ("versions", "messages", "comments", "activity")]
    before, state, sent = counts(), activity.state_json(pid)["state"], []
    monkeypatch.setattr(activity, "publish", lambda p, etype, data: sent.append((p, etype)))
    assert mark(admin, slug, iid).status_code == 200
    assert override(admin, slug, "cap", False).status_code == 200
    assert sent == [(pid, "assembly")] * 2
    assert counts() == before and activity.state_json(pid)["state"] == state == "idle"
    assert wait() == []
