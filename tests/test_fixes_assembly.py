"""Two fixes: library_add leaves removed parts out (parts.unplaced); a spring length still building when its project or
part is deleted leaves nothing behind for the next one that gets the same ids and paths."""
import json
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT  # noqa: F401  (sets the isolated data dir first)
from test_springs import SPRING, add, build, flex, insts, new_project

ITEM = "bearing-608"
from server.sandbox import run as REAL_RUN  # noqa: E402


def part(cl, slug, name):
    r = cl.post(f"/api/projects/{slug}/parts", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["slug"]


def project(cl, name, parts=()):
    slug = cl.post("/api/projects", json={"name": name}).json()["slug"]
    for p in parts:
        part(cl, slug, p)
    return slug


@pytest.fixture(scope="module")
def item(appmod, admin):
    from server import library
    library.seed_missing([ITEM])
    return ITEM


def lib_add(cl, slug, item):
    r = cl.post(f"/api/projects/{slug}/library", json={"slug": item})
    assert r.status_code == 201, r.text


def placed(cl, slug):
    return sorted(i["part"] for i in cl.get(f"/api/projects/{slug}/assembly").json()["instances"]
                  if not i["part"].startswith("608"))


def remove(cl, slug, part_slug):
    for i in cl.get(f"/api/projects/{slug}/assembly").json()["instances"]:
        if i["part"] == part_slug:
            assert cl.delete(f"/api/projects/{slug}/assembly/instances/{i['id']}").status_code == 204


def put(cl, slug, parts):
    r = cl.put(f"/api/projects/{slug}/assembly", json=[{"part": p} for p in parts])
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- library_add and removed parts
def test_removed_by_delete_stays_out(service, item):
    slug = project(service, "Unplaced delete", ["a", "b"])
    add(service, slug, "a")
    add(service, slug, "b")
    remove(service, slug, "b")
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a"]
    add(service, slug, "b")                       # placed again ...
    remove(service, slug, "b")                    # ... and removed again
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a"]


def test_removed_by_put_stays_out(service, item):
    slug = project(service, "Unplaced put", ["a", "b"])
    put(service, slug, ["a", "b"])
    put(service, slug, ["a"])
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a"]
    put(service, slug, ["a", "b"])
    put(service, slug, ["a"])
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a"]


def test_never_placed_gets_an_instance(service, item):
    slug = project(service, "Never placed", ["a", "b"])
    put(service, slug, ["a"])                     # b was never in it
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a", "b"]


def test_one_of_two_instances_removed(service, appmod, item):
    slug = project(service, "One of two", ["a"])
    first = add(service, slug, "a")
    add(service, slug, "a")
    assert service.delete(f"/api/projects/{slug}/assembly/instances/{first}").status_code == 204
    lib_add(service, slug, item)
    assert placed(service, slug) == ["a"]
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
        assert [r["unplaced"] for r in con.execute("SELECT unplaced FROM parts WHERE project_id=? AND slug='a'", (p["id"],))] == [0]


def test_migration_old_database(appmod, tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(appmod.SCHEMA)
    con.executescript("""
      INSERT INTO projects(id, name, slug, printer, created) VALUES(901,'asm','mig-asm','{}',0), (902,'flat','mig-flat','{}',0);
      INSERT INTO parts(id, project_id, slug, name, created) VALUES(1,901,'in','in',0), (2,901,'out','out',0),
        (3,902,'x','x',0), (4,902,'y','y',0);
      INSERT INTO instances(project_id, part_id, name) VALUES(901,1,'in');""")
    con.commit()
    monkeypatch.setattr(appmod, "DB_PATH", path)

    def flags():
        return dict(con.execute("SELECT slug, unplaced FROM parts").fetchall())
    appmod.migrate()
    assert flags() == {"in": 0, "out": 1, "x": 0, "y": 0}
    con.execute("INSERT INTO parts(id, project_id, slug, name, created) VALUES(5,901,'later','later',0)")
    con.commit()
    appmod.migrate()                              # the column exists: nothing is flagged any more
    assert flags() == {"in": 0, "out": 1, "x": 0, "y": 0, "later": 0}
    con.close()


# ---------------------------------------------------------------- deleting while a length builds
def idle(seconds=60):
    from server import springs
    end = time.time() + seconds
    while springs._queue.unfinished_tasks:
        assert time.time() < end, "the length builds did not finish"
        time.sleep(0.02)


class Builds:
    """Stands in for the sandbox run of length builds: call n writes the free geometry marked n. Calls listed in
    `hold` wait for release(); `bad` calls report a failed build."""

    def __init__(self):
        self.calls, self.hold, self.bad = [], {}, set()

    def block(self, n):
        self.hold[n] = (threading.Event(), threading.Event())

    def started(self, n):
        assert self.hold[n][0].wait(20), f"build {n} did not start"

    def release(self, n=None):
        for k, (_, go) in self.hold.items():
            if n in (None, k):
                go.set()

    def run(self, args, rw_dir, **kw):
        tmp = Path(rw_dir)
        vd = tmp.parent.parent
        self.calls.append(str(vd))
        n = len(self.calls)
        mesh = json.loads((vd / "mesh.json").read_text())
        files = {f: (vd / f).read_bytes() for f in ("part.brep", "part.stl")}
        if n in self.hold:
            self.hold[n][0].set()
            assert self.hold[n][1].wait(30)
        if n not in self.bad:
            tmp.mkdir(parents=True, exist_ok=True)      # like a worker that had finished before the files went away
            for f, data in files.items():
                (tmp / f).write_bytes(data)
            (tmp / "mesh.json").write_text(json.dumps({**mesh, "marker": n}))
        if tmp.is_dir():
            (tmp / "result.json").write_text(json.dumps({"ok": n not in self.bad, "error": "it broke"}))
        return SimpleNamespace(sandbox_error=None, timed_out=False, stderr="")


@pytest.fixture
def builds(monkeypatch):
    """Install after the versions are built: it replaces the sandbox for everything."""
    from server import sandbox
    b = Builds()
    idle()

    def install():
        monkeypatch.setattr(sandbox, "run", b.run)
        return b
    yield install
    b.release()
    idle()


def spring(cl, name):
    slug = new_project(cl, name, [("spring", SPRING)])
    return slug, add(cl, slug, "spring")


def shape(cl, slug, iid):
    """-> (exact?, note, marker of the build that made the length 30 geometry)."""
    i = insts(cl, slug)[iid]
    mesh = cl.get(f"/api/versions/{i['version_id']}/mesh?length=30").json()
    return not i["geom_key"].endswith("~"), i["flex"]["note"], mesh.get("marker")


def vdir_of(appmod, cl, slug, iid):
    vid = insts(cl, slug)[iid]["version_id"]
    with appmod.db() as con:
        return appmod.vdir_row(con.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone())


def left_over(vd):
    from server import springs
    return ([k for k in springs._failed if k.startswith(str(vd))], sorted(p.name for p in (vd / "flex").glob("*")))


@pytest.mark.parametrize("old_succeeds", [False, True])
def test_delete_project_during_build(service, appmod, builds, old_succeeds):
    slug, iid = spring(service, f"Del running {old_succeeds}")
    vd = vdir_of(appmod, service, slug, iid)
    b = builds()
    b.block(1)
    if not old_succeeds:
        b.bad.add(1)
    flex(service, slug, iid, length=30)
    b.started(1)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    from server import sandbox
    fake, sandbox.run = sandbox.run, REAL_RUN
    try:
        slug, iid = spring(service, f"Del running {old_succeeds}")
    finally:
        sandbox.run = fake
    assert vdir_of(appmod, service, slug, iid) == vd          # SQLite gave out the same ids
    flex(service, slug, iid, length=30)                       # scheduled although the old build still runs
    b.release()
    idle()
    assert len(b.calls) == 2
    assert shape(service, slug, iid) == (True, "", 2)
    assert left_over(vd) == ([], ["30.00"])


def test_old_build_succeeding_leaves_nothing(service, appmod, builds):
    slug, iid = spring(service, "Del success")
    vd = vdir_of(appmod, service, slug, iid)
    b = builds()
    b.block(1)
    flex(service, slug, iid, length=30)
    b.started(1)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    b.release()
    idle()
    from server import springs
    assert springs.ready(vd, 30.0) is None and left_over(vd) == ([], [])


def test_delete_project_with_queued_build(service, appmod, builds):
    other, oid = spring(service, "Blocker")
    slug, iid = spring(service, "Del queued")
    vd = vdir_of(appmod, service, slug, iid)
    b = builds()
    b.block(1)
    flex(service, other, oid, length=30)
    b.started(1)
    flex(service, slug, iid, length=30)                       # waits behind the blocker
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    from server import sandbox
    fake, sandbox.run = sandbox.run, REAL_RUN
    try:
        slug, iid = spring(service, "Del queued")
    finally:
        sandbox.run = fake
    assert vdir_of(appmod, service, slug, iid) == vd
    flex(service, slug, iid, length=30)
    b.release()
    idle()
    assert b.calls.count(str(vd)) == 1
    assert shape(service, slug, iid) == (True, "", 2)
    assert shape(service, other, oid) == (True, "", 1)


def test_delete_part_during_build(service, appmod, builds):
    slug, iid = spring(service, "Del part")
    vd = vdir_of(appmod, service, slug, iid)
    b = builds()
    b.block(1)
    b.bad.add(1)
    flex(service, slug, iid, length=30)
    b.started(1)
    assert service.delete(f"/api/projects/{slug}/parts/spring").status_code == 204
    from server import sandbox
    fake, sandbox.run = sandbox.run, REAL_RUN
    try:
        part(service, slug, "spring")
        build(service, slug, "spring", SPRING)
    finally:
        sandbox.run = fake
    iid = next(iter(insts(service, slug)), None) or add(service, slug, "spring")
    assert vdir_of(appmod, service, slug, iid) == vd
    flex(service, slug, iid, length=30)
    b.release()
    idle()
    assert len(b.calls) == 2
    assert shape(service, slug, iid) == (True, "", 2)
    assert left_over(vd) == ([], ["30.00"])


def test_real_failure_is_remembered(service, appmod, builds):
    slug, iid = spring(service, "Fails")
    b = builds()
    b.bad.add(1)
    flex(service, slug, iid, length=30)
    idle()
    for _ in range(2):
        i = insts(service, slug)[iid]
        assert i["geom_key"].endswith("~") and "the length build failed: it broke" in i["flex"]["note"]
    idle()
    assert len(b.calls) == 1


def test_forget_cache_matches_whole_components(tmp_path):
    from server import springs
    seven, seventy = str(tmp_path / "7" / "a"), str(tmp_path / "70" / "a")
    springs._failed.update({seven: "x", seventy: "y"})
    springs.forget_cache(str(tmp_path / "7"))
    assert seven not in springs._failed and springs._failed.pop(seventy) == "y"


def test_delete_during_real_build(service, appmod):
    """The same with the real sandboxed build, over HTTP only."""
    idle()
    slug, iid = spring(service, "Real delete")
    vd = vdir_of(appmod, service, slug, iid)
    assert flex(service, slug, iid, length=30)["instance"]["geom_key"].endswith("~")
    end = time.time() + 30
    while not list((vd / "flex").glob(".build-*")):
        assert time.time() < end, "the build did not start"
        time.sleep(0.01)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    idle()
    slug, iid = spring(service, "Real delete")
    assert vdir_of(appmod, service, slug, iid) == vd
    flex(service, slug, iid, length=30)
    end = time.time() + 60
    while True:
        i = insts(service, slug)[iid]
        assert "failed" not in i["flex"]["note"], i["flex"]["note"]
        if not i["geom_key"].endswith("~"):
            break
        assert time.time() < end, "no exact shape"
        time.sleep(0.2)
