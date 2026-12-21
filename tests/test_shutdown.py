"""Restart behaviour: SSE streams end on shutdown; an aborted build leaves no half-written version; startup sweeps orphans."""
import asyncio
import time

import pytest

from server import activity, sandbox


@pytest.fixture()
def proj(service):
    r = service.post("/api/projects", json={"name": "Shutdown Test"})
    assert r.status_code == 201, r.text
    return r.json()["slug"]


@pytest.fixture(autouse=True)
def _reset():
    activity.SHUTDOWN.clear()
    yield
    activity.SHUTDOWN.clear()


def _stream(slug, trigger, expect_first=True):
    async def go():
        resp = await activity.events(slug, None)
        it = resp.body_iterator
        first = await asyncio.wait_for(it.__anext__(), 5)
        assert "hello" in first
        t0 = time.monotonic()
        asyncio.get_running_loop().call_later(0.3, trigger)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(it.__anext__(), 5)
        return time.monotonic() - t0
    return asyncio.run(go())


def test_sse_ends_on_shutdown_while_idle(proj):
    assert _stream(proj, activity.SHUTDOWN.set) < 1.5


def test_sse_ends_on_shutdown_with_long_keepalive(proj, monkeypatch):
    monkeypatch.setattr(activity, "KEEPALIVE", 600.0)
    assert _stream(proj, activity.SHUTDOWN.set) < 1.5


def test_sse_opened_during_shutdown_ends_after_hello(proj):
    activity.SHUTDOWN.set()

    async def go():
        resp = await activity.events(proj, None)
        out = [c async for c in resp.body_iterator]
        return out
    out = asyncio.run(asyncio.wait_for(go(), 3))
    assert len(out) <= 1


def _vdirs(appmod, slug):
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
    return list((appmod.DATA / "projects" / str(p["id"])).glob("parts/*/v[0-9]*")), p["id"]


def test_aborted_build_leaves_no_version(appmod, service, proj, monkeypatch):
    def cancelled(source, out, *a, **k):
        out.mkdir(parents=True, exist_ok=True)
        (out / "mesh.json").write_text("{}")          # half-written output
        raise asyncio.CancelledError()
    monkeypatch.setattr(appmod, "run_build", cancelled)
    with pytest.raises(BaseException):
        service.post(f"/api/projects/{proj}/versions", json={"source": "x", "message": "m"})
    dirs, pid = _vdirs(appmod, proj)
    assert dirs == []
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM versions WHERE project_id=?", (pid,)).fetchone()[0] == 0


def test_failed_commit_leaves_no_version(appmod, service, proj, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db gone")
    monkeypatch.setattr(appmod, "commit_version", boom)
    c = type(service)(appmod.app, client=("127.0.0.1", 50001), raise_server_exceptions=False)
    r = c.post(f"/api/projects/{proj}/versions", json={"source": "from build123d import *\npart = Box(5, 5, 5)\n", "message": "x"})
    assert r.status_code == 500
    assert _vdirs(appmod, proj)[0] == []


def test_startup_sweep_removes_orphans_only(appmod, service, proj, monkeypatch):
    r = service.post(f"/api/projects/{proj}/versions", json={"source": "from build123d import *\npart = Box(5, 5, 5)\n", "message": "ok"})
    assert r.status_code == 201, r.text
    dirs, pid = _vdirs(appmod, proj)
    assert len(dirs) == 1
    orphan = dirs[0].parent / "v99"
    orphan.mkdir()
    (orphan / "x").write_text("x")
    monkeypatch.setattr(sandbox, "stop_leftover_scopes", lambda: [])
    assert appmod.sweep_orphans() == 1
    assert not orphan.exists() and dirs[0].exists()
    assert appmod.sweep_orphans() == 0          # idempotent


def test_sweep_skipped_while_build_scope_still_running(appmod, service, proj, monkeypatch):
    dirs, pid = _vdirs(appmod, proj)
    part = appmod.DATA / "projects" / str(pid) / "parts" / "1"
    orphan = part / "v7"
    orphan.mkdir(parents=True)
    monkeypatch.setattr(sandbox, "stop_leftover_scopes", lambda: ["clad-build-abc.scope"])
    assert appmod.sweep_orphans() == 0
    assert orphan.exists()
    monkeypatch.setattr(sandbox, "stop_leftover_scopes", lambda: [])
    assert appmod.sweep_orphans() >= 1
    assert not orphan.exists()
