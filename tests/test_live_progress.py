"""Live activity: a failing build or import never leaves the state stuck; STEP import progress is separate from Claude's work."""
import time

import pytest

from server import activity

TWO = ("from build123d import *\n"
       "part = Compound([Box(20, 20, 20), Pos(40, 0, 0) * Box(10, 10, 10)])\n")


def _pid(appmod, slug):
    with appmod.db() as con:
        return con.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()["id"]


def _wait(pred, timeout=1.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return time.time() - t0
        time.sleep(0.02)
    return None


@pytest.fixture()
def proj(service):
    r = service.post("/api/projects", json={"name": "Live Progress"})
    assert r.status_code == 201, r.text
    return r.json()["slug"]


def test_exception_after_build_ends_building_state(appmod, service, proj, monkeypatch):
    pid = _pid(appmod, proj)

    def boom(*a, **k):
        raise RuntimeError("anchoring exploded")
    monkeypatch.setattr(appmod, "commit_version", boom)
    c = type(service)(appmod.app, client=("127.0.0.1", 50001), raise_server_exceptions=False)
    t0 = time.time()
    r = c.post(f"/api/projects/{proj}/versions", json={"source": "from build123d import *\npart = Box(5, 5, 5)\n", "message": "x"})
    assert r.status_code == 500
    dt = _wait(lambda: activity.state_json(pid)["state"] in ("idle", "failed"), 1.0)
    assert dt is not None and time.time() - t0 < 30       # the build takes seconds; the state must clear at once, not after the timeout
    s = activity.state_json(pid)
    assert s["state"] == "idle" and s["build"] is None and s["stage"] is None
    assert s["result"]["ok"] is False and "anchoring exploded" in s["result"]["error"]


def test_failed_build_state_clears(service, appmod, proj):
    pid = _pid(appmod, proj)
    r = service.post(f"/api/projects/{proj}/versions", json={"source": "raise ValueError('nope')\n", "message": "x"})
    assert r.status_code == 422
    s = activity.state_json(pid)
    assert s["state"] == "idle" and s["result"]["ok"] is False


def _step(service, appmod, slug):
    r = service.post(f"/api/projects/{slug}/versions", json={"source": TWO, "message": "two solids"})
    assert r.status_code == 201, r.text
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
        pt = appmod.part_rows(con, p["id"])[0]
    return (appmod.vdir(p["id"], pt["id"], 1) / "part.step").read_bytes()


def test_import_reports_stages_and_does_not_touch_claude_state(appmod, service, proj):
    data = _step(service, appmod, proj)
    pid = _pid(appmod, proj)
    before = activity.state_json(pid)["state"]
    r = service.post(f"/api/projects/{proj}/import", files=[("file", ("two.step", data, "application/octet-stream"))])
    assert r.status_code == 201, r.text
    assert len(r.json()["parts"]) == 2
    s = activity.state_json(pid)
    assert s["state"] == before != "working" and s["state"] != "building"
    imp = s["import"]
    assert imp and imp["active"] is False and imp["ok"] is True and imp["n"] == 2 and imp["file"] == "two.step"
    with appmod.db() as con:
        texts = [x["text"] for x in con.execute("SELECT text FROM activity WHERE project_id=? AND kind LIKE 'import%' ORDER BY id", (pid,))]
    joined = "\n".join(texts)
    for want in ("Reading two.step", "Found 2 solids", "Building part 1 of 2", "Building part 2 of 2", "Placing in assembly", "Imported 2 parts"):
        assert want in joined, (want, texts)
    assert texts.index(next(t for t in texts if t.startswith("Found"))) < texts.index(next(t for t in texts if t.startswith("Building part 1")))


def test_import_failure_clears_state(appmod, service, proj, monkeypatch):
    data = _step(service, appmod, proj)
    pid = _pid(appmod, proj)

    def boom(*a, **k):
        raise RuntimeError("builder crashed")
    monkeypatch.setattr(appmod, "run_build", boom)
    c = type(service)(appmod.app, client=("127.0.0.1", 50001), raise_server_exceptions=False)
    t0 = time.time()
    r = c.post(f"/api/projects/{proj}/import", files=[("file", ("two.step", data, "application/octet-stream"))])
    assert r.status_code == 500 and time.time() - t0 < 10
    imp = activity.state_json(pid)["import"]
    assert imp["active"] is False and imp["ok"] is False and "builder crashed" in imp["error"]
    assert activity.state_json(pid)["state"] in ("idle", "listening")


def test_bad_step_fails_import_state(appmod, service, proj):
    pid = _pid(appmod, proj)
    r = service.post(f"/api/projects/{proj}/import", files=[("file", ("bad.step", b"ISO-10303-21;\nGARBAGE\n", "application/octet-stream"))])
    assert r.status_code >= 400
    imp = activity.state_json(pid)["import"]
    assert imp["active"] is False and imp["ok"] is False

