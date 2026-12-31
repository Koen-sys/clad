"""Projects with numeric names: MCP tools stay in the checked project, new slugs are never all digits, deleting by an
ambiguous number is refused, and an int part ref is an id."""
import json

import pytest

from conftest import BOX, new_user
from test_mcp import ORIGIN, _limits, account, call, mods, sign_in, web  # noqa: F401  (fixtures)

BIG = BOX.replace("size = 20", "size = 33")        # the other user's part: a face is 1089 mm2 instead of 400
SPRING = "from build123d import *\npart = compression_spring(od=10, wire=1, free=30, coils=8)\n"


def set_slug(appmod, pid, slug):
    """A project from before the fix: give it a slug that new_project no longer makes (row and work dir)."""
    with appmod.db() as con:
        old = con.execute("SELECT slug FROM projects WHERE id=?", (pid,)).fetchone()[0]
        con.execute("UPDATE projects SET slug=? WHERE id=?", (slug, pid))
    if (appmod.WORK / old).is_dir():
        (appmod.WORK / old).rename(appmod.WORK / slug)
    return slug


def mk(client, name, **kw):
    r = client.post("/api/projects", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def ok(r):
    assert r.status_code in (200, 201, 204), r.text
    return r.json() if r.status_code != 204 else None


def add_part(client, slug, name, code=BOX):
    ok(client.post(f"/api/projects/{slug}/parts", json={"name": name}))
    ok(client.post(f"/api/projects/{slug}/versions?part={name}", json={"source": code, "message": "v1"}))


def exists(appmod, pid):
    with appmod.db() as con:
        return con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone() is not None


def snapshot(appmod, pid):
    """Everything stored for one project: rows and files."""
    q = {t: f"SELECT * FROM {t} WHERE project_id=? ORDER BY id"
         for t in ("parts", "versions", "instances", "messages", "comments", "mates", "sim_studies", "activity", "batches")}
    q["projects"] = "SELECT * FROM projects WHERE id=?"
    q["replies"] = "SELECT r.* FROM replies r JOIN comments c ON c.id=r.comment_id WHERE c.project_id=? ORDER BY r.id"
    q["sim_runs"] = "SELECT r.* FROM sim_runs r JOIN sim_studies s ON s.id=r.study_id WHERE s.project_id=? ORDER BY r.n"
    with appmod.db() as con:
        rows = {k: [tuple(r) for r in con.execute(sql, (pid,))] for k, sql in q.items()}
        slug = con.execute("SELECT slug FROM projects WHERE id=?", (pid,)).fetchone()[0]
    for root in (appmod.WORK / slug, appmod.DATA / "projects" / str(pid)):
        rows[str(root)] = {str(f.relative_to(root)): f.stat().st_size for f in sorted(root.rglob("*")) if f.is_file()}
    return rows


# ---------------------------------------------------------------- MCP
def furnish(appmod, client, name, code):
    """A project with a built part 'body', two instances, a comment and a chat message."""
    pr = mk(client, name)
    s = pr["slug"]
    add_part(client, s, "body", code)
    out = {"slug": s, "id": pr["id"]}
    out["inst"] = [ok(client.post(f"/api/projects/{s}/assembly/instances", json={"part": "body", "at": [60 * i, 0, 0]}))["id"]
                   for i in range(5)]
    vid = ok(client.get(f"/api/projects/{s}/parts/body"))["versions"][-1]["id"]
    out["cid"] = ok(client.post(f"/api/projects/{s}/comments", json={"version_id": vid, "text": f"{name} COMMENT",
                                                                    "selections": [{"kind": "face", "id": 0}]}))["id"]
    ok(client.post(f"/api/projects/{s}/messages", json={"text": f"{name} MESSAGE"}))
    return out


def test_every_mcp_tool_stays_in_the_checked_project(web, appmod, mods, admin):
    from server import designer
    server = mods[1]
    xu, yu = account(appmod, "xavier@example.com"), account(appmod, "yara@example.com")
    y = furnish(appmod, yu, "SECRET", BIG)
    ytext, err = designer.run_tool(y["id"], "sim_setup", {"name": "secretstudy", "type": "modal", "bodies": [f"inst:{y['inst'][0]}"]})
    assert not err, ytext

    x = furnish(appmod, xu, "Xavier own", BOX)
    i = x["inst"]
    add_part(xu, x["slug"], "spring", SPRING)
    spring = ok(xu.post(f"/api/projects/{x['slug']}/assembly/instances", json={"part": "spring"}))["id"]
    ok(xu.post(f"/api/projects/{x['slug']}/parts/body/to-library", json={"name": "widget"}))
    for tool, args in (("mate_add", {"type": "fastened", "a": f"{i[0]}:face:0", "b": f"{i[1]}:face:0"}),
                       ("sim_setup", {"name": "xstudy", "type": "modal", "bodies": [f"inst:{i[0]}"],
                                      "fixtures": [{"on": "face:0"}], "mesh": "coarse"}),
                       ("sim_setup", {"name": "xshake", "type": "vibration", "bodies": [f"inst:{i[0]}"], "mesh": "coarse",
                                      "fixtures": [{"on": "face:0"}], "loads": [{"kind": "force", "on": "face:1", "value": 10, "direction": "z"}],
                                      "vibration": {"speeds": ["spindle 6000"], "watch": ["tip=face:1"], "goal": "at_speed tip 30um",
                                                    "parts": "body", "modes": 4}}),
                       ("guide_create", {"title": "xguide", "steps": [{"text": "a", "add": [i[0]]}]})):
        out, err = designer.run_tool(x["id"], tool, args)
        assert not err, out
    with appmod.db() as con:
        mate = con.execute("SELECT id FROM mates WHERE project_id=?", (x["id"],)).fetchone()[0]
        guide = con.execute("SELECT id FROM assembly_guides WHERE project_id=?", (x["id"],)).fetchone()[0]
    slug = set_slug(appmod, x["id"], str(y["id"]))          # x's project is now named like y's id

    args = {
        "project_overview": {}, "get_work": {}, "wait_for_work": {"timeout_s": 1}, "get_comment": {"comment_id": x["cid"]},
        "get_part": {"part": "body"}, "build_part": {"part": "extra", "code": BOX, "message": "m", "group": "G"},
        "measure": {"part": "body", "refs": ["face:0"]}, "measure_assembly": {"refs": [f"{i[0]}:face:0"]},
        "assembly_list": {}, "assembly_add": {"part": "body"}, "assembly_move": {"instance": i[2], "at": [0, 90, 0]},
        "assembly_remove": {"instance": i[4]}, "assembly_check": {}, "set_groups": {"groups": {"Frame": ["body"]}},
        "sim_setup": {"name": "second", "type": "modal", "bodies": [f"inst:{i[0]}"]}, "sim_run": {"study": "xstudy"},
        "sim_results": {"study": "xstudy"}, "sim_improve": {"study": "xshake"}, "library_search": {"query": "widget"}, "library_get": {"slug": "widget"},
        "library_measure": {"slug": "widget", "refs": ["face:0"]}, "library_add": {"slug": "widget"}, "mate_list": {},
        "mate_add": {"type": "fastened", "a": f"{i[2]}:face:0", "b": f"{i[3]}:face:0"}, "mate_update": {"id": mate, "offset": 1},
        "mate_remove": {"id": mate}, "instance_ground": {"instance": i[3]}, "spring_set": {"instance": spring, "length": 20},
        "say": {"text": "from xavier"}, "reply_comment": {"comment_id": x["cid"], "text": "done"},
        "ask_user": {"question": "which colour?"}, "report_activity": {"text": "working on it"},
        "guide_create": {"title": "second", "steps": [{"text": "a", "add": [i[0]]}]}, "guide_list": {}, "guide_get": {"id": guide},
        "guide_update": {"id": guide, "title": "renamed"}, "guide_check": {"id": guide}, "guide_delete": {"id": guide}}
    tools = {n: t for n, t in server.TOOLS.items() if "project" in t["schema"]["properties"]}
    assert set(tools) == set(args), "a tool that takes a project is new or gone: give its arguments here"
    tok = sign_in(web, xu)["access_token"]
    before, wrong = snapshot(appmod, y["id"]), []
    for n, t in tools.items():
        mine = snapshot(appmod, x["id"])
        content, err = call(web, tok, n, project=slug, **args[n])
        out = json.dumps(content)
        if err:
            wrong.append((n, "failed", out[:200]))
        if any(s in out for s in ("SECRET", "secretstudy", "1089")):
            wrong.append((n, "shows the other project", out[:200]))
        if snapshot(appmod, y["id"]) != before:
            wrong.append((n, "changed the other project"))
            before = snapshot(appmod, y["id"])
        if not t["ro"] and not err and snapshot(appmod, x["id"]) == mine:
            wrong.append((n, "wrote nothing into its own project"))
    assert not wrong, wrong


# ---------------------------------------------------------------- new slugs
def assert_slug(out, slug, name):
    assert (out["slug"], out["name"]) == (slug, name)


def test_new_project_slugs_are_never_all_digits(appmod, service):
    assert_slug(mk(service, "7"), "project-7", "7")                       # clad new and the web "new project" dialog
    assert_slug(mk(service, "7"), "project-7-2", "7")
    assert mk(service, "project 7")["slug"] == "project-7-3"
    assert_slug(mk(service, "007"), "project-007", "007")
    for name in ("\u00b2", "\u0663"):                                      # isdigit() is True, slugify drops them
        assert not mk(service, name)["slug"].isdigit()
    long = [mk(service, n)["slug"] for n in ("1" * 80,) * 11 + ("a" * 80,) * 3]
    assert len(set(long)) == len(long) and all(len(s) <= 60 and not s.isdigit() and not s.endswith("-") for s in long), long
    p = mk(service, "Renamed later")
    assert ok(service.patch(f"/api/projects/{p['slug']}", json={"name": "12"}))["slug"] == p["slug"]


def test_generate_import_and_mcp_slugs(web, appmod, service, admin):
    r = admin.post("/api/projects/generate", data={"prompt": "a box", "name": "31"})
    assert r.status_code == 201, r.text
    assert_slug(r.json(), "project-31", "31")
    p = mk(service, "Step source")
    add_part(service, p["slug"], "body")
    step = service.get(f"/api/projects/{p['slug']}/parts/body/files/part.step")
    assert step.status_code == 200, step.text
    r = service.post("/api/projects/import", data={"name": "32"}, files=[("file", ("a.step", step.content))])
    assert r.status_code == 201, r.text
    assert_slug(r.json()["project"], "project-32", "32")
    user = account(appmod, "mallory@example.com")
    content, err = call(web, sign_in(web, user)["access_token"], "create_project", name="33")
    assert not err and json.loads(content[0]["text"])["project"] == "project-33", content


# ---------------------------------------------------------------- deleting by an ambiguous number
def clash(appmod, client, label):
    """(a, b): b's slug is a's id (made before the fix)."""
    a = mk(client, f"{label} by id")
    b = mk(client, f"{label} by slug")
    set_slug(appmod, b["id"], str(a["id"]))
    return a, b


def test_delete_refuses_an_ambiguous_number(appmod, service):
    a, b = clash(appmod, service, "Clash")
    r = service.delete(f"/api/projects/{a['id']}")
    assert r.status_code == 409, r.status_code
    msg = r.json()["detail"]
    assert all(s in msg for s in (a["name"], b["name"], f"'{a['slug']}'", f"'{b['id']}'", "Nothing was deleted")), msg
    assert exists(appmod, a["id"]) and exists(appmod, b["id"])
    assert service.delete(f"/api/projects/{b['id']}").status_code == 204       # the refs the message gives
    assert exists(appmod, a["id"]) and not exists(appmod, b["id"])
    assert service.delete(f"/api/projects/{a['id']}").status_code == 204       # no longer ambiguous
    assert not exists(appmod, a["id"])


def test_delete_offers_refs_that_work_when_two_numbers_cross(appmod, service):
    a, b = mk(service, "Cross one"), mk(service, "Cross two")
    set_slug(appmod, a["id"], str(b["id"]))
    set_slug(appmod, b["id"], str(a["id"]))
    r = service.delete(f"/api/projects/{a['id']}")
    assert r.status_code == 409 and f"'0{a['id']}'" in r.json()["detail"] and f"'0{b['id']}'" in r.json()["detail"], r.text
    assert service.delete(f"/api/projects/0{b['id']}").status_code == 204
    assert exists(appmod, a["id"]) and not exists(appmod, b["id"])
    assert service.delete(f"/api/projects/0{a['id']}").status_code == 204


def test_delete_conflict_names_no_other_users_project(appmod, admin):
    u, other = new_user(appmod, "olive@example.com"), new_user(appmod, "otto@example.com")
    mine, theirs = mk(u, "Olive keeps"), mk(other, "Otto PRIVATE")
    set_slug(appmod, theirs["id"], str(mine["id"]))
    r = other.delete(f"/api/projects/{mine['id']}")                      # the auth check comes first: it is Olive's id
    assert r.status_code == 404 and "Olive" not in r.text, r.text
    r = u.delete(f"/api/projects/{mine['id']}")                           # for her the number means only her project
    assert r.status_code == 204, r.text
    assert exists(appmod, theirs["id"]) and not exists(appmod, mine["id"])


# ---------------------------------------------------------------- part refs
def test_int_part_ref_is_an_id(appmod, service):
    from server import designer
    p = mk(service, "Int parts")
    add_part(service, p["slug"], "body")
    with appmod.db() as con:
        nxt = con.execute("SELECT MAX(id) FROM parts").fetchone()[0] + 2
    add_part(service, p["slug"], str(nxt))                               # named like the id the next part gets
    theirs = appmod.work_dir(p["slug"], str(nxt)) / "part.py"
    theirs.write_text("# user work\n")
    out, err = designer.run_tool(p["id"], "build_part", {"part": "lid", "code": BOX, "message": "m", "group": "G"})
    assert not err and '"part": "lid"' in out, out
    assert theirs.read_text() == "# user work\n"
    with appmod.db() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (p["id"],)).fetchone()
        lid = con.execute("SELECT id FROM parts WHERE project_id=? AND slug='lid'", (p["id"],)).fetchone()[0]
        assert lid == nxt
        assert appmod.part_row(con, row, lid)["slug"] == "lid"
        assert appmod.part_row(con, row, str(lid))["slug"] == str(nxt)   # a string is unchanged: slug first
    inst = ok(service.post(f"/api/projects/{p['slug']}/assembly/instances", json={"part": lid}))    # JSON number
    assert inst["part"] == "lid", inst
