"""Three fixes: STEP import leaves removed parts out; MCP project_overview keeps the conversation when there are many
system notices; an interference check that finishes after its project was deleted leaves nothing for the next one."""
import json
import threading
import time

import pytest

from conftest import BOX
from test_mcp import _limits, account, call, mods, sign_in, web  # noqa: F401  (fixtures)

SMALL = BOX.replace("size = 20", "size = 5")


def ok(r):
    assert r.status_code in (200, 201, 204), r.text
    return r.json() if r.status_code != 204 else None


def project(cl, name, parts=(), code=BOX, **kw):
    slug = ok(cl.post("/api/projects", json={"name": name, **kw}))["slug"]
    for p in parts:
        ok(cl.post(f"/api/projects/{slug}/parts", json={"name": p}))
        ok(cl.post(f"/api/projects/{slug}/versions?part={p}", json={"source": code, "message": "v1"}))
    return slug


def assembly_of(cl, slug):
    return ok(cl.get(f"/api/projects/{slug}/assembly"))["instances"]


def placed(cl, slug):
    return sorted(i["part"] for i in assembly_of(cl, slug))


def place(cl, slug, part, at=None):
    return ok(cl.post(f"/api/projects/{slug}/assembly/instances", json={"part": part, **({"at": at} if at else {})}))


# ---------------------------------------------------------------- STEP import and removed parts
@pytest.fixture(scope="module")
def step(service):
    slug = project(service, "More step source", ["body"])
    r = service.get(f"/api/projects/{slug}/parts/body/files/part.step")
    assert r.status_code == 200, r.text
    return r.content


def load(cl, slug, step, file="imp.step"):
    return ok(cl.post(f"/api/projects/{slug}/import", files=[("file", (file, step))]))


def test_import_leaves_removed_parts_out(service, step):
    slug = project(service, "More removed", ["a", "b"])
    place(service, slug, "a")
    b = place(service, slug, "b")
    ok(service.delete(f"/api/projects/{slug}/assembly/instances/{b['id']}"))
    res = load(service, slug, step)
    assert [i["part"] for i in res["instances"]] == ["imp"]
    assert placed(service, slug) == ["a", "imp"]


def test_import_places_never_placed_parts(service, step):
    slug = project(service, "More never placed", ["a", "b"])
    assert placed(service, slug) == []
    load(service, slug, step)
    assert placed(service, slug) == ["a", "b", "imp"]


def test_import_into_a_new_project(service, step):
    r = ok(service.post("/api/projects/import", files=[("file", ("one.step", step)), ("file", ("two.step", step))]))
    assert placed(service, r["project"]["slug"]) == ["one", "two"]
    assert len(r["instances"]) == 2


# ---------------------------------------------------------------- project_overview: recent chat
def chat(appmod, pid, author, text):
    with appmod.db() as con:
        con.execute("INSERT INTO messages(project_id, author, text, created) VALUES(?,?,?,?)",
                    (pid, author, text, time.time()))


def recent(web, appmod, email, messages):
    """project_overview's recent_chat (without the ids) of a new project with these (author, text) messages."""
    user = account(appmod, email)
    slug = project(user, email, assistant="own")
    pid = ok(user.get(f"/api/projects/{slug}"))["id"]
    for author, text in messages:
        chat(appmod, pid, author, text)
    content, err = call(web, sign_in(web, user)["access_token"], "project_overview", project=slug)
    assert not err, content
    lines = json.loads(content[0]["text"])["recent_chat"]
    ids = [int(x.split()[0][1:]) for x in lines]
    assert ids == sorted(ids), lines
    return [x.split(" ", 1)[1] for x in lines]


def test_notices_do_not_push_the_user_out(web, appmod):
    got = recent(web, appmod, "nora@example.com",
                 [("system", "early"), ("user", "keep me " + "x" * 400)] + [("system", f"notice {i}") for i in range(30)])
    assert got[0].startswith("user: keep me") and len(got[0]) < 320, got
    assert got[1:] == [f"system: notice {i}" for i in range(25, 30)]


def test_twelve_messages_and_five_notices_in_id_order(web, appmod):
    msgs = []
    for i in range(20):
        msgs += [("user" if i % 2 else "claude", f"m{i}"), ("system", f"n{i}")]
    got = recent(web, appmod, "omar@example.com", msgs)
    want = [f"{a}: {t}" for n, (a, t) in enumerate(msgs) if (a != "system" and n >= 16) or (a == "system" and n >= 30)]
    assert got == want and len(got) == 17, got


def test_chat_without_notices_is_unchanged(web, appmod):
    msgs = [("user" if i % 2 else "claude", f"m{i}") for i in range(20)]
    assert recent(web, appmod, "pia@example.com", msgs) == [f"{a}: {t}" for a, t in msgs[-12:]]


# ---------------------------------------------------------------- interference check that outlives its project
def overlapping(cl, name, code):
    """A project with two instances 10 mm apart: they overlap with a 20 mm box, not with a 5 mm one."""
    slug = project(cl, name, ["bx"], code=code)
    for x in (0, 10):
        place(cl, slug, "bx", [x, 0, 0])
    pid = ok(cl.get(f"/api/projects/{slug}"))["id"]
    ids = [(i["id"], i["part_id"], i["version_id"]) for i in assembly_of(cl, slug)]
    return slug, pid, ids


@pytest.fixture
def held_check(service, monkeypatch):
    """A project whose check is running (the worker has its result but has not returned), then deleted and followed by
    a new project with the same ids. finish() lets the old check end."""
    from server import app as appmod, asmcheck, assembly
    real, started, release, out = asmcheck.run, threading.Event(), threading.Event(), {}

    def run(*a, **k):
        first = not started.is_set()
        res = real(*a, **k)
        if first:
            started.set()
            assert release.wait(60)
        return res
    monkeypatch.setattr(asmcheck, "run", run)
    old, pid, ids = overlapping(service, "More check old", BOX)

    def check():
        with appmod.db() as con:
            out["res"] = assembly.run_check(con, appmod.project_row(con, pid))
    t = threading.Thread(target=check)
    t.start()

    def finish():
        release.set()
        t.join(60)
        assert not t.is_alive() and len(out["res"]["interferences"]) == 1, out
    try:
        assert started.wait(60)
        ok(service.delete(f"/api/projects/{old}"))
        new, new_pid, new_ids = overlapping(service, "More check new", SMALL)
        assert (new_pid, new_ids) == (pid, ids)             # SQLite reused every id
        yield new, finish
    finally:
        finish()
        service.delete("/api/projects/more-check-new")


def test_old_check_leaves_no_result_for_the_new_project(service, held_check):
    new, finish = held_check
    finish()
    d = ok(service.get(f"/api/projects/{new}/assembly/check"))
    assert d["interferences"] == [] and d["pairs_total"] == 0, d


def test_old_check_does_not_block_the_new_project(service, held_check):
    new, _ = held_check
    r = service.get(f"/api/projects/{new}/assembly/check")
    assert r.status_code == 200, r.text
    assert r.json()["interferences"] == []


def test_part_built_again_after_a_delete_is_measured_afresh(service):
    """No check is running here: the part's ids and folder are simply used again, by another shape."""
    def build(code):
        ok(service.post(f"/api/projects/{slug}/parts", json={"name": "bx"}))
        ok(service.post(f"/api/projects/{slug}/versions?part=bx", json={"source": code, "message": "v1"}))
        for x in (0, 10):
            place(service, slug, "bx", [x, 0, 0])
        i = assembly_of(service, slug)
        return ([(x["id"], x["part_id"], x["version_id"]) for x in i], i[0]["bbox"]["max"][2],
                len(ok(service.get(f"/api/projects/{slug}/assembly/check"))["interferences"]))
    slug = project(service, "More part again")
    ids, height, hits = build(BOX)
    assert (height, hits) == (20, 1)
    ok(service.delete(f"/api/projects/{slug}/parts/bx"))
    assert build(SMALL) == (ids, 5, 0)
