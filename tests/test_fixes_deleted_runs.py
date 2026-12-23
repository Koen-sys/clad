"""Simulation runs and project thumbnails that are still in flight when their project, study or part is deleted: they
leave nothing behind, and nothing of theirs reaches the next one that gets the same ids and paths."""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT  # noqa: F401  (sets the isolated data dir first)
from test_sim import BEAM, build, face_ids, needs_solver, wait_run

MESHER = "server.sim.mesher"


class Gate:
    """One held call: the worker reports `started` and waits for `go`."""

    def __init__(self, before=False):
        self.started, self.go, self.before = threading.Event(), threading.Event(), before

    def wait_here(self):
        self.started.set()
        assert self.go.wait(60)


def until(cond, what, seconds=90):
    end = time.time() + seconds
    while not cond():
        assert time.time() < end, what
        time.sleep(0.05)


# ---------------------------------------------------------------- simulations
@pytest.fixture
def mesher(monkeypatch):
    """The real sandbox; mesher call n waits after meshing (or before it) when a gate is set for it."""
    from server import sandbox
    real = sandbox.run
    st = SimpleNamespace(gates={}, calls=0, hold=lambda n, before=False: st.gates.setdefault(n, Gate(before)))

    def run(args, **kw):
        g = None
        if args[0] == MESHER:
            st.calls += 1
            g = st.gates.get(st.calls)
        if g and g.before:
            g.wait_here()
        res = real(args, **kw)
        if g and not g.before:
            g.wait_here()
        return res
    monkeypatch.setattr(sandbox, "run", run)
    yield st
    for g in st.gates.values():
        g.go.set()
    idle()


def idle():
    """Until the run queue is empty and the worker is between runs."""
    from server.sim import routes
    r = routes.RUNNER
    marker = threading.Event()
    real, gone = r._execute, r._not_queued
    r._execute = lambda i: marker.set() if i == -1 else real(i)
    r._not_queued = lambda i: i != -1 and gone(i)            # the marker has no row: the shared heavy lock would skip it
    try:
        r.submit(-1)
        assert marker.wait(90), "the simulation worker is stuck"
    finally:
        r._execute, r._not_queued = real, gone


def beam_project(cl, name, length):
    slug = cl.post("/api/projects", json={"name": name}).json()["slug"]
    vid = build(cl, slug, BEAM % length)
    return slug, vid


def study(cl, slug, vid):
    x0, x1, _ = face_ids(cl, vid)
    sid = cl.post(f"/api/projects/{slug}/sims", json={"name": "s"}).json()["id"]
    r = cl.patch(f"/api/sims/{sid}", json={
        "mesh": {"level": "coarse", "size": None},
        "bodies": [{"part": slug, "version": "latest", "material": {"key": "S235"}}],
        "bcs": [{"id": "f", "kind": "fixed", "face_ids": [x0], "version_id": vid},
                {"id": "l", "kind": "force", "face_ids": [x1], "version_id": vid, "magnitude": 100,
                 "dir": {"mode": "vector", "vec": [0, 0, -1]}}]})
    assert r.status_code == 200, r.text
    return sid


def start(cl, sid):
    r = cl.post(f"/api/sims/{sid}/run")
    assert r.status_code == 202, r.text
    return r.json()["n"]


def pid_of(cl, slug):
    return cl.get(f"/api/projects/{slug}").json()["id"]


def sims(appmod, pid, sid):
    return appmod.DATA / "projects" / str(pid) / "sims" / str(sid)


def check_own_run(cl, sid, n):
    """The run of the 90 mm beam: finished, meshed itself, its own deflection (the 60 mm one bends 0.3 as much)."""
    run = wait_run(cl, sid, n)
    assert run["status"] == "done", run
    assert "Mesh reused" not in run["log"]
    assert run["summary"]["max_disp"]["value"] > 3
    return run


@needs_solver
def test_runs_that_are_not_deleted_finish_and_cancel(admin, mesher):
    slug, vid = beam_project(admin, "Run normal", 90)
    sid = study(admin, slug, vid)
    g = mesher.hold(1)
    a = start(admin, sid)
    assert g.started.wait(60)
    b = start(admin, sid)
    c = start(admin, sid)
    assert admin.post(f"/api/sims/{sid}/runs/{c}/cancel").json()["cancelled"] is True
    assert admin.post(f"/api/sims/{sid}/runs/{a}/cancel").json()["cancelled"] is True
    g.go.set()
    assert wait_run(admin, sid, a)["status"] == "cancelled"
    check_own_run(admin, sid, b)
    assert wait_run(admin, sid, c)["status"] == "cancelled"


@needs_solver
@pytest.mark.parametrize("what", ["project", "study"])
def test_delete_during_run_then_a_new_one(appmod, admin, mesher, what):
    name = f"Run del {what}"
    slug, vid = beam_project(admin, name, 60 if what == "project" else 90)
    sid = study(admin, slug, vid)
    pid = pid_of(admin, slug)
    g = mesher.hold(1)
    n = start(admin, sid)
    assert g.started.wait(60)
    url = f"/api/projects/{slug}" if what == "project" else f"/api/sims/{sid}"
    assert admin.delete(url).status_code == 204
    if what == "project":
        slug, vid = beam_project(admin, name, 90)
    assert (study(admin, slug, vid), pid_of(admin, slug)) == (sid, pid)          # SQLite gave out the same ids
    assert start(admin, sid) == n
    g.go.set()
    idle()
    check_own_run(admin, sid, n)
    assert mesher.calls == 2
    assert sorted(f.name for f in (sims(appmod, pid, sid) / "runs" / str(n)).iterdir()) == ["results.json", "surface.bin"]


@needs_solver
@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("what", ["project", "study", "part"])
def test_deleted_run_leaves_no_files(appmod, admin, mesher, what, before):
    slug, vid = beam_project(admin, f"Run gone {what} {before}", 90)
    sid = study(admin, slug, vid)
    pid = pid_of(admin, slug)
    g = mesher.hold(1, before)
    start(admin, sid)
    assert g.started.wait(60)
    url = {"project": f"/api/projects/{slug}", "study": f"/api/sims/{sid}",
           "part": f"/api/projects/{slug}/parts/{slug}"}[what]
    assert admin.delete(url).status_code == 204
    g.go.set()
    idle()
    thumbs_done()                                # the render of the deleted project may still write its picture
    assert not sims(appmod, pid, sid).exists()
    d = appmod.DATA / "projects" / str(pid)
    if what == "project":                        # an empty folder may stay when a render ended just now; it may never be
        assert not list(d.rglob("*"))            # removed blindly, a new project can have this id already
    else:
        assert d.exists()


@needs_solver
def test_old_mesh_never_reaches_the_new_study(appmod, admin, monkeypatch):
    """The delete comes when the mesh is just about to be cached."""
    from server.sim.runner import Runner
    g, store = Gate(), Runner._store_cache

    def held(cdir, rdir):
        if not g.started.is_set():
            g.wait_here()
        store(cdir, rdir)
    monkeypatch.setattr(Runner, "_store_cache", staticmethod(held))
    slug, vid = beam_project(admin, "Run old mesh", 60)
    sid = study(admin, slug, vid)
    n = start(admin, sid)
    assert g.started.wait(60)
    assert admin.delete(f"/api/projects/{slug}").status_code == 204
    slug, vid = beam_project(admin, "Run old mesh", 90)
    assert study(admin, slug, vid) == sid and start(admin, sid) == n
    g.go.set()
    idle()
    check_own_run(admin, sid, n)


@needs_solver
def test_delete_project_cancels_its_runs(admin, mesher):
    from server.sim import routes
    slug, vid = beam_project(admin, "Run cancel on delete", 90)
    sid = study(admin, slug, vid)
    g = mesher.hold(1)
    start(admin, sid)
    assert g.started.wait(60)
    ctl = routes.RUNNER.current[1]
    assert admin.delete(f"/api/projects/{slug}").status_code == 204             # while the run is still held
    assert ctl.cancelled


@needs_solver
def test_delete_part_with_a_queued_run(admin, mesher):
    slug, vid = beam_project(admin, "Run queued part", 90)
    sid = study(admin, slug, vid)
    g = mesher.hold(1)
    start(admin, sid)
    assert g.started.wait(60)
    start(admin, sid)
    t = time.time()
    assert admin.delete(f"/api/projects/{slug}/parts/{slug}").status_code == 204
    assert time.time() - t < 10
    g.go.set()
    idle()
    assert mesher.calls == 1


@needs_solver
def test_left_over_cancel_flag(appmod, admin, mesher):
    """A cancel that arrives just as its run ends leaves a flag (made here with a row that no worker runs)."""
    from server.sim import routes
    slug, vid = beam_project(admin, "Run old flag", 90)
    sid = study(admin, slug, vid)
    idle()
    with appmod.db() as con:
        cur = con.execute("INSERT INTO sim_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,1,'meshing','{}',?)",
                          (sid, pid_of(admin, slug), time.time()))
        rid = cur.lastrowid
    assert routes.RUNNER.cancel(rid) is True
    with appmod.db() as con:
        con.execute("DELETE FROM sim_runs WHERE id=?", (rid,))
    n = start(admin, sid)
    with appmod.db() as con:
        assert con.execute("SELECT id FROM sim_runs WHERE study_id=?", (sid,)).fetchone()[0] == rid
    check_own_run(admin, sid, n)


# ---------------------------------------------------------------- thumbnails
class Renders:
    """Stands in for the render subprocess: call n writes the picture "n"; gated calls wait first."""

    def __init__(self):
        self.gates, self.calls = {}, 0

    def run(self, cmd, **kw):
        self.calls += 1
        n = self.calls
        if n in self.gates:
            self.gates[n].wait_here()
        out = Path(cmd[-1])
        if not out.parent.is_dir():
            return SimpleNamespace(returncode=1, stderr=b"no such directory")
        out.write_bytes(str(n).encode())
        return SimpleNamespace(returncode=0, stderr=b"")


@pytest.fixture
def renders(monkeypatch):
    from server import projthumb
    r = Renders()
    monkeypatch.setattr(projthumb, "subprocess", SimpleNamespace(run=r.run))
    yield r
    for g in r.gates.values():
        g.go.set()
    thumbs_done()


def thumbs_done():
    until(lambda: not any(t.name == "thumb" or "_run" in t.name for t in threading.enumerate()), "a render is stuck", 30)


def thumb_project(appmod, cl, name):
    slug = cl.post("/api/projects", json={"name": name}).json()["slug"]
    d = appmod.DATA / "projects" / str(pid_of(cl, slug))
    d.mkdir(parents=True, exist_ok=True)
    return slug, d


JOBS = [("unused", [[1, 0, 0, 0]])]


def test_thumbnail_of_a_project_that_stays(appmod, service, renders):
    from server import projthumb
    _, d = thumb_project(appmod, service, "Thumb stays")
    projthumb.schedule(d, "s", JOBS)
    thumbs_done()
    assert projthumb.current(d, "s") and (d / "thumb.png").read_bytes() == b"1"
    assert sorted(p.name for p in d.iterdir()) == ["thumb.png", "thumb.sig"]


@pytest.mark.parametrize("fails", [False, True])
def test_delete_during_render(appmod, service, renders, caplog, fails):
    from server import projthumb
    slug, d = thumb_project(appmod, service, f"Thumb gone {fails}")
    g = renders.gates.setdefault(1, Gate())
    projthumb.schedule(d, "s", JOBS)
    assert g.started.wait(20)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    g.go.set()
    thumbs_done()
    assert not d.exists()
    assert "thumbnail failed" not in caplog.text


def test_old_render_and_new_project(appmod, service, renders):
    from server import projthumb
    slug, d = thumb_project(appmod, service, "Thumb again")
    old = renders.gates.setdefault(1, Gate())
    projthumb.schedule(d, "s", JOBS)
    assert old.started.wait(20)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    slug, d2 = thumb_project(appmod, service, "Thumb again")
    assert d2 == d
    new = renders.gates.setdefault(2, Gate())
    projthumb.schedule(d, "s", JOBS)                  # same versions and matrices: the same signature
    assert new.started.wait(5), "the old render blocks the new one"
    old.go.set()
    until(lambda: sum(t.is_alive() for t in threading.enumerate() if "_run" in t.name) == 1, "old render", 20)
    assert not projthumb.current(d, "s") and not (d / "thumb.png").exists()
    projthumb.schedule(d, "s", JOBS)                  # the old one did not remove the new one's `_running` entry
    assert renders.calls == 2
    new.go.set()
    thumbs_done()
    assert projthumb.current(d, "s") and (d / "thumb.png").read_bytes() == b"2"


def test_old_picture_never_counts_for_the_new_project(appmod, service, renders):
    from server import projthumb
    slug, d = thumb_project(appmod, service, "Thumb stale")
    g = renders.gates.setdefault(1, Gate())
    projthumb.schedule(d, "s", JOBS)
    assert g.started.wait(20)
    assert service.delete(f"/api/projects/{slug}").status_code == 204
    assert thumb_project(appmod, service, "Thumb stale")[1] == d
    g.go.set()
    thumbs_done()
    assert not projthumb.current(d, "s") and not list(d.iterdir())


@needs_solver
def test_delete_study_with_queued_runs(appmod, admin, mesher):
    slug, vid = beam_project(admin, "Run queued study", 90)
    sid = study(admin, slug, vid)
    g = mesher.hold(1)
    start(admin, sid)
    assert g.started.wait(60)
    start(admin, sid)
    start(admin, sid)
    t = time.time()
    assert admin.delete(f"/api/sims/{sid}").status_code == 204
    assert time.time() - t < 10
    g.go.set()
    idle()
    assert mesher.calls == 1
