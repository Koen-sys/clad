"""Server-rendered iso thumbnail of a project (cards on the home page)."""
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from conftest import BOX
from server import library_thumb, projthumb


def test_project_thumbnail_rendered_and_refreshed(service):
    slug = service.post("/api/projects", json={"name": "Thumb Project"}).json()["slug"]
    assert service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).status_code == 201
    service.get(f"/api/projects/{slug}")             # triggers the background render
    url = None
    for _ in range(60):
        url = service.get(f"/api/projects/{slug}").json()["thumbnail"]
        if url and "thumbnail?s=" in url:
            break
        time.sleep(0.5)
    assert url and url.startswith(f"/api/projects/{slug}/thumbnail?s="), url
    r = service.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    # a new version changes the signature: a new url once re-rendered
    big = BOX.replace("size = 20", "size = 40")
    assert service.post(f"/api/projects/{slug}/versions", json={"source": big, "message": "v2"}).status_code == 201
    for _ in range(60):
        u2 = service.get(f"/api/projects/{slug}").json()["thumbnail"]
        if u2 and "thumbnail?s=" in u2 and u2 != url:
            break
        time.sleep(0.5)
    assert u2 != url


def test_project_thumbnail_needs_login(appmod):
    from starlette.testclient import TestClient
    assert TestClient(appmod.app).get("/api/projects/nope/thumbnail").status_code in (401, 403)


# ---------------------------------------------------------------- the render itself (no server, no builds)
def _box(d, sx, sy, sz):
    """A box's mesh.json in directory d."""
    d.mkdir(parents=True, exist_ok=True)
    pos = [c for z in (0, sz) for y in (0, sy) for x in (0, sx) for c in (x, y, z)]
    idx = [0, 2, 1, 1, 2, 3, 4, 5, 6, 5, 7, 6, 0, 1, 4, 1, 5, 4, 2, 6, 3, 3, 6, 7, 0, 4, 2, 2, 4, 6, 1, 3, 5, 3, 7, 5]
    (d / "mesh.json").write_text(json.dumps({"positions": pos, "indices": idx}))
    return str(d)


def _at(x, y=0):
    return [[1, 0, 0, x], [0, 1, 0, y], [0, 0, 1, 0], [0, 0, 0, 1]]


def _render(tmp_path, monkeypatch, job, name="t.png"):
    (tmp_path / "job.json").write_text(json.dumps(job))
    monkeypatch.setattr(sys, "argv", ["projthumb", str(tmp_path / "job.json"), str(tmp_path / name)])
    projthumb.main()
    return Image.open(tmp_path / name).tobytes()


def _reference(job):
    """One read and one transform per instance, then concatenate: the plain way."""
    P, I, off = [], [], 0
    for vd, M in job:
        m = json.loads((Path(vd) / "mesh.json").read_text())
        pos, M = np.asarray(m["positions"], dtype=float).reshape(-1, 3), np.asarray(M, dtype=float)
        P.append(pos @ M[:3, :3].T + M[:3, 3])
        I.append(np.asarray(m["indices"], dtype=np.int64).reshape(-1, 3) + off)
        off += len(pos)
    return library_thumb.render_tris(np.concatenate(P), np.concatenate(I), 320).tobytes()


def test_each_geometry_is_parsed_once(tmp_path, monkeypatch):
    a = _box(tmp_path / "a", 10, 10, 10)
    twin = _box(tmp_path / "twin", 10, 10, 10)               # byte-identical mesh.json in another directory
    job = [[a, _at(0)], [a, _at(20)], [twin, _at(40)], [a, _at(60)]]
    reads, parsed = [], []
    read, loads = Path.read_bytes, json.loads
    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", lambda self: reads.append(self.parent.name) or read(self))
        m.setattr(projthumb.json, "loads", lambda s, **k: parsed.append(1) or loads(s, **k))
        out = _render(tmp_path, m, job)
    assert reads == ["a", "twin"] and len(parsed) == 2       # the job file and one mesh
    assert out == _reference(job)


def test_directories_of_one_part_stay_separate(tmp_path, monkeypatch):
    rest = _box(tmp_path / "v1", 10, 10, 30)
    short = _box(tmp_path / "v1" / "flex" / "12", 10, 10, 12)
    job = [[rest, _at(0)], [short, _at(20)]]
    out = _render(tmp_path, monkeypatch, job)
    assert out == _reference(job)
    assert out != _render(tmp_path, monkeypatch, [[rest, _at(0)], [rest, _at(20)]], "same.png")


def test_triangle_selection_does_not_depend_on_the_chunk_size(tmp_path, monkeypatch):
    job = [[_box(tmp_path / f"b{k}", 5 + k, 8, 3 + 2 * k), _at(15 * k, 3 * k)] for k in range(5)]
    monkeypatch.setattr(library_thumb, "MAX_TRIS", 17)
    whole = _render(tmp_path, monkeypatch, job)
    monkeypatch.setattr(library_thumb, "CHUNK", 7)
    assert _render(tmp_path, monkeypatch, job, "chunked.png") == whole == _reference(job)
