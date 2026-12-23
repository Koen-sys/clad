"""Not part of the suite (slow): the whole generative pipeline on the example bracket, with times and memory.
    TMPDIR=<a dir on the main disk> flock ~/.cache/clad-heavy.lock .venv/bin/python -m pytest -q -s tests/bench_gen.py [-k step|normal|fine]
step: a STEP-imported bracket (draft), its sections, a re-modelled part built and verified. normal / fine: the native part."""
import json
import time

import pytest

from conftest import ROOT
from test_gen_api import build, faces_of, start, wait

SRC = (ROOT / "examples/bracket.py").read_text()
REMODEL = SRC + "\npart = part - Pos(22, 0, 2) * Box(16, 14, 10) - Pos(2, 0, 17) * Box(10, 14, 12)\n"


def pick(client, vid):
    """(back face of the wall, top face of the shelf) by geometry: indices may differ after a STEP round trip"""
    F = [f for f in faces_of(client, vid) if f.get("normal")]
    back = min((f for f in F if f["normal"][0] < -0.99), key=lambda f: f["center"][0])
    top = min((f for f in F if f["normal"][2] > 0.99), key=lambda f: f["center"][2])
    return back["id"], top["id"]


def run(admin, slug, vid, name, **settings):
    back, top = pick(admin, vid)
    sid = admin.post(f"/api/projects/{slug}/gens", json={"name": name}).json()["id"]
    r = admin.patch(f"/api/gens/{sid}", json={
        "supports": [{"id": "w", "name": "Wall", "face_ids": [back], "version_id": vid}],
        "cases": [{"id": "c", "name": "Shelf", "loads": [{"id": "f", "kind": "force", "name": "Load", "face_ids": [top], "version_id": vid,
                                                         "magnitude": 30, "dir": {"mode": "vector", "vec": [0, 0, -1]}}]}],
        "settings": {"material": {"key": "PLA"}, "safety_factor": 2, "target": {"mode": "fraction", "fraction": 0.4}, **settings}})
    assert r.status_code == 200, r.text
    t = time.time()
    n = start(admin, sid)
    out = wait(admin, sid, n, timeout=1700)
    print(f"\n### {name}: {out['status']} in {time.time() - t:.0f} s", out.get("error") or "")
    s = out.get("summary") or {}
    for k, v in s.items():
        if k not in ("cases", "config", "print_notes"):
            print(f"  {k}: {json.dumps(v)[:400]}")
    print("  log:", "\n       ".join(str(out["log"]).split("\n"))[-2500:])
    assert out["status"] == "done"
    stl = admin.get(f"/api/gens/{sid}/runs/{n}/stl")
    if stl.status_code == 200:
        (ROOT / ".tmp").mkdir(exist_ok=True)
        (ROOT / f".tmp/{name}.stl").write_bytes(stl.content)
    else:
        print("  stl:", stl.status_code)
    return sid, n, s


@pytest.fixture(scope="module")
def native(admin):
    slug = admin.post("/api/projects", json={"name": "Bench native"}).json()["slug"]
    return slug, build(admin, slug, SRC)


def test_step(admin, native, tmp_path):
    from build123d import export_step
    ns = {}
    exec(SRC, ns)
    export_step(ns["part"], str(tmp_path / "bracket.step"))
    r = admin.post("/api/projects/import", files={"file": ("bracket.step", (tmp_path / "bracket.step").read_bytes())}, data={"name": "Bench step"})
    assert r.status_code == 201, r.text
    print(str(r.json())[:300])
    slug = r.json().get("slug") or r.json()["project"]["slug"]
    parts = admin.get(f"/api/projects/{slug}/parts").json()
    part = (parts["parts"] if isinstance(parts, dict) else parts)[0]
    vs = admin.get(f"/api/projects/{slug}/parts/{part['slug']}/versions").json()
    vs = vs.get("versions", vs) if isinstance(vs, dict) else vs
    print("  version:", json.dumps(vs[0])[:200])
    sid, n, s = run(admin, slug, vs[0]["id"], "step-draft", quality="draft")
    sec = admin.get(f"/api/gens/{sid}/runs/{n}/sections?axis=z&count=4")
    print("  sections", sec.status_code, sec.text[:200])
    assert sec.status_code == 200
    r = admin.post(f"/api/projects/{slug}/parts", json={"name": "Remodel"})
    print("  part", r.status_code)
    build(admin, slug, REMODEL + "part = Pos(-25, 0, 0) * part        # an imported part is centred on the bed\n", part="remodel")
    v = admin.post(f"/api/gens/{sid}/verify", json={"part": "remodel"})
    assert v.status_code == 202, v.text
    v = wait(admin, sid, v.json()["n"])
    print("  verify", v["status"], json.dumps({k: v["summary"].get(k) for k in ("mass_g", "safety_factor", "method", "comparison", "warnings")}))
    assert v["status"] == "done"


@pytest.mark.parametrize("quality", ["normal", "fine"])
def test_quality(admin, native, quality):
    run(admin, *native, quality, quality=quality)
