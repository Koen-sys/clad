"""Interference check in a sandboxed worker: known overlap, bbox prefilter, memory cap -> error not crash, one check per project."""
import pytest

from test_sim import build

BOX = "from build123d import *\npart = Box(20, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"


def mk(admin, name, xs):
    slug = admin.post("/api/projects", json={"name": name}).json()["slug"]
    admin.post(f"/api/projects/{slug}/parts", json={"name": "bx"})
    build(admin, slug, BOX, part="bx")
    for i, x in enumerate(xs):
        r = admin.post(f"/api/projects/{slug}/assembly/instances", json={"part": "bx", "at": [x, 0, 0], "name": f"I{i}"})
        assert r.status_code == 201, r.text
    return slug


def test_prefilter():
    from server import asmcheck
    bb = lambda lo, hi: {"bbox": {"min": lo, "max": hi}}
    items = [bb([0, 0, 0], [10, 10, 10]), bb([5, 5, 5], [15, 15, 15]), bb([10, 0, 0], [20, 10, 10]), bb([100, 0, 0], [110, 10, 10])]
    assert asmcheck.candidate_pairs(items) == [(0, 1), (1, 2)]      # touching (0,2) and far (3) are skipped


def test_known_overlap_and_cache(admin):
    slug = mk(admin, "asmcheck known", [0, 10, 20, 200])       # I0/I1 overlap 10x20x20, I1/I2 too, I3 floats
    r = admin.get(f"/api/projects/{slug}/assembly/check")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is False and d["pairs_total"] == 2 and d["pairs_checked"] == 2
    vols = sorted(i["volume_mm3"] for i in d["interferences"])
    assert vols == pytest.approx([4000.0, 4000.0], rel=1e-3)
    i0 = next(i for i in d["interferences"] if i["a_name"] == "I0")
    assert i0["bbox"]["min"][0] == pytest.approx(0, abs=1e-2) and i0["bbox"]["max"][0] == pytest.approx(10, abs=1e-2)
    assert [f["name"] for f in d["floating"]] == ["I3"] and d["failed"] == []
    assert admin.get(f"/api/projects/{slug}/assembly/check").json() == d     # served from cache


def test_clean_assembly_ok(admin):
    slug = mk(admin, "asmcheck clean", [0, 20])
    d = admin.get(f"/api/projects/{slug}/assembly/check").json()
    assert d["ok"] is True and d["interferences"] == [] and d["pairs_total"] == 0


def test_memory_cap_is_an_error_not_a_crash(admin, monkeypatch):
    from server import asmcheck
    slug = mk(admin, "asmcheck oom", [0, 10])
    monkeypatch.setattr(asmcheck, "MEM_MB", 48)
    r = admin.get(f"/api/projects/{slug}/assembly/check")
    assert r.status_code == 507, r.text
    b = r.json()
    assert "out of memory" in b["error"] and "0 of 1 pairs" in b["error"]
    assert b["partial"]["interferences"] == [] and b["partial"]["error_kind"] == "memory"
    assert admin.get("/healthz").status_code == 200                          # server still up
    monkeypatch.setattr(asmcheck, "MEM_MB", 2048)
    assert admin.get(f"/api/projects/{slug}/assembly/check").status_code == 200   # and the next check works


def test_timeout_is_an_error(admin, monkeypatch):
    from server import sandbox
    slug = mk(admin, "asmcheck slow", [0, 10])
    monkeypatch.setattr(sandbox, "run", lambda *a, **k: sandbox.Result(-9, "", "", timed_out=True))
    r = admin.get(f"/api/projects/{slug}/assembly/check")
    assert r.status_code == 507 and "timed out" in r.json()["error"]


def test_one_check_per_project(admin):
    from server import assembly
    slug = mk(admin, "asmcheck busy", [0, 10])
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    lock = assembly._check_lock(pid)
    assert lock.acquire(blocking=False)
    try:
        r = admin.get(f"/api/projects/{slug}/assembly/check")
        assert r.status_code == 409 and "already running" in r.json()["detail"]
    finally:
        lock.release()
    assert admin.get(f"/api/projects/{slug}/assembly/check").status_code == 200
