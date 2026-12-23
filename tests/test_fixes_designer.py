"""Fixes in the built-in designer: numeric project names (a slug that reads as another project's id) and system notices
pushing the user's messages out of the chat history."""
import time

import pytest

from conftest import BOX

SMALL = BOX.replace("size = 20", "size = 10")


def mk(service, name):
    r = service.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"], r.json()["slug"]


def set_slug(appmod, pid, slug):
    """A project from before the fix: give it a numeric slug, which new_project no longer makes (before any files exist)."""
    with appmod.db() as con:
        con.execute("UPDATE projects SET slug=? WHERE id=?", (slug, pid))
    return pid, slug


def next_id(appmod):
    with appmod.db() as con:
        return (con.execute("SELECT MAX(id) FROM projects").fetchone()[0] or 0) + 1


def pair(appmod, service, order):
    """(a, b): project a's slug is project b's id. b was created before ('lower') or after ('higher') a."""
    if order == "lower":
        b = mk(service, f"Plain {next_id(appmod)}")
        a = set_slug(appmod, mk(service, f"Numeric {next_id(appmod)}")[0], str(b[0]))
    else:
        a = mk(service, f"Numeric {next_id(appmod)}")
        b = mk(service, f"Plain {next_id(appmod)}")
        a = set_slug(appmod, a[0], str(b[0]))
    assert a[1] == str(b[0])
    return a[0], b[0]


def fill(appmod, pid, size_code):
    """A built part 'post' with an instance, made without any ref lookup that could pick the other project."""
    with appmod.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        part = appmod.create_part_row(con, p, "post")
        appmod.assembly.insert_instance(con, p, part)
        out = appmod.vdir(pid, part["id"], 1)
        res = appmod.run_build(size_code, out, appmod.json.loads(p["printer"]), appmod.work_dir(p["slug"], "post"))
        assert res["ok"], res
        appmod.commit_version(con, p, part, 1, "seed", res)
        con.execute("UPDATE projects SET name_auto=1 WHERE id=?", (pid,))


def snapshot(appmod, pid):
    with appmod.db() as con:
        p = dict(con.execute("SELECT name, name_auto FROM projects WHERE id=?", (pid,)).fetchone())
        rows = {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} WHERE project_id=? ORDER BY id", (pid,))]
                for t in ("parts", "versions", "instances", "messages")}
        slug = con.execute("SELECT slug FROM projects WHERE id=?", (pid,)).fetchone()[0]
    root = appmod.WORK / slug
    files = {str(f.relative_to(root)): f.read_bytes() for f in sorted(root.rglob("part.py"))}
    return p, rows, files


def context(appmod, pid):
    from server import designer
    with appmod.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return designer.build_first_message(con, p, [], [])[-1]["text"]


# ---------------------------------------------------------------- numeric project names
def test_project_row_int_is_an_id_and_str_is_unchanged(appmod, service):
    a, b = pair(appmod, service, "lower")
    with appmod.db() as con:
        assert appmod.project_row(con, a)["id"] == a
        assert appmod.project_row(con, b)["id"] == b
        old = con.execute("SELECT id FROM projects WHERE id=? OR slug=?", (b, str(b))).fetchone()[0]
        assert appmod.project_row(con, str(b))["id"] == old


def test_project_row_int_never_falls_back_to_a_slug(appmod, service):
    free = next_id(appmod) + 50                                    # no project has this id (e.g. it was deleted)
    set_slug(appmod, mk(service, f"Numeric {free}")[0], str(free))
    with appmod.db() as con, pytest.raises(appmod.HTTPException):
        appmod.project_row(con, free)


@pytest.mark.parametrize("order", ["lower", "higher"])
@pytest.mark.parametrize("target", ["numeric_slug", "that_id"])
def test_designer_tools_stay_in_their_project(appmod, service, order, target):
    from server import designer
    a, b = pair(appmod, service, order)
    mine, other = (a, b) if target == "numeric_slug" else (b, a)
    fill(appmod, mine, BOX)
    fill(appmod, other, SMALL)
    before = snapshot(appmod, other)

    text, err = designer.run_tool(mine, "measure", {"part": "post", "refs": ["point:0,0,0", "point:0,0,0"]})
    assert not err, text
    text, err = designer.run_tool(mine, "measure", {"part": "post", "refs": ["face:0"]})
    assert not err and ("400" in text), text                       # a face of the 20 mm box, not of the 10 mm one

    text, err = designer.run_tool(mine, "build_part", {"part": "post", "code": BOX, "message": "again"})
    assert not err and '"version": 2' in text, text
    text, err = designer.run_tool(mine, "build_part", {"part": "lid", "code": BOX, "message": "new", "group": "Top"})
    assert not err, text
    with appmod.db() as con:
        lid = con.execute("SELECT * FROM parts WHERE project_id=? AND slug='lid'", (mine,)).fetchone()
        assert lid and lid["grp"] == "Top"

    text, err = designer.run_tool(mine, "set_part_groups", {"groups": {"Frame": ["post"]}})
    assert not err, text
    with appmod.db() as con:
        assert con.execute("SELECT grp FROM parts WHERE project_id=? AND slug='post'", (mine,)).fetchone()[0] == "Frame"
        ids = [r[0] for r in con.execute("SELECT id FROM instances WHERE project_id=?", (mine,))]
    text, err = designer.run_tool(mine, "instance_ground", {"instance": ids[0]})    # mates.py refuses a foreign instance
    assert not err, text
    text, err = designer.run_tool(mine, "rename_project", {"name": f"Renamed {mine}"})
    assert not err, text

    ctx = context(appmod, mine)
    assert f"PROJECT 'Renamed {mine}'" in ctx and "PART lid" in ctx and "size = 20" in ctx and "size = 10" not in ctx
    assert snapshot(appmod, other) == before


# ---------------------------------------------------------------- chat history
def say(appmod, pid, author, texts):
    with appmod.db() as con:
        for t in texts:
            con.execute("INSERT INTO messages(project_id, author, text, selections, read_by_claude, created) VALUES(?,?,?,?,?,?)",
                        (pid, author, t, "[]", 1, time.time()))


def chat_lines(appmod, pid):
    lines = context(appmod, pid).split("\nCHAT ")[1].split("\n")[1:]
    return [ln for ln in lines if ln.startswith("[")]


def test_system_notices_do_not_push_the_chat_out(appmod, service):
    pid = mk(service, "Notices")[0]
    say(appmod, pid, "user", ["please make a shelf"])
    say(appmod, pid, "system", [f"notice {i}" for i in range(30)])
    assert chat_lines(appmod, pid) == ["[user] please make a shelf"] + [f"[system] notice {i}" for i in range(20, 30)]


def test_chat_and_notices_merge_in_order(appmod, service):
    pid = mk(service, "Merged")[0]
    want = []
    for i in range(25):
        say(appmod, pid, "user" if i % 2 else "claude", [f"m{i}"])
        say(appmod, pid, "system", [f"n{i}"])
        if i >= 5:
            want.append(f"[{'user' if i % 2 else 'claude'}] m{i}")
        if i >= 15:
            want.append(f"[system] n{i}")
    assert chat_lines(appmod, pid) == want


def test_chat_without_notices_is_the_last_20(appmod, service):
    pid = mk(service, "Quiet")[0]
    say(appmod, pid, "user", [f"m{i}" for i in range(25)])
    assert chat_lines(appmod, pid) == [f"[user] m{i}" for i in range(5, 25)]
