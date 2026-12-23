"""The binary view mesh (server/viewmesh.py, web/meshload.js) and the re-tessellation of old versions."""
import gzip
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from conftest import ROOT, new_user

# a box with a hole and a curved boss: has reversed faces (winding) and curved edges; also tries to plant a sidecar
PART = """from pathlib import Path
from build123d import *
(Path(__file__).parent / "view.bin.gz").write_bytes(b"planted by part code")
part = Box(40, 30, 10, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cylinder(8, 30) + Pos(12, 0, 10) * Sphere(5)
"""


@pytest.fixture(scope="module")
def built(appmod, service):
    slug = service.post("/api/projects", json={"name": "View mesh"}).json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": PART, "message": "v1"})
    assert r.status_code == 201, r.text
    vid = r.json()["version"]["id"]
    with appmod.db() as con:
        vdir = appmod.vdir_row(appmod.live_version(con, vid))
    return {"slug": slug, "vid": vid, "dir": vdir, "stats": r.json()["stats"]}


def volume(mesh):
    p = np.asarray(mesh["positions"], float).reshape(-1, 3)[np.asarray(mesh["indices"]).reshape(-1, 3)]
    return float(np.einsum("ij,ij->i", p[:, 0], np.cross(p[:, 1], p[:, 2])).sum() / 6)


def fetch(client, vid, **headers):
    return client.get(f"/api/versions/{vid}/mesh.bin", headers=headers)


def decoded(response):
    from server import viewmesh
    return viewmesh.decode(gzip.compress(response.content))      # the test client has already un-gzipped it


def check_same(got, want):
    assert set(got) == set(want)
    for k in ("faces", "vertices", "indices", "faceRanges"):
        assert got[k] == want[k], k
    assert np.allclose(got["positions"], want["positions"], atol=1e-5, rtol=0)
    assert len(got["positions"]) == len(want["positions"])
    assert got["edges"] == want["edges"]          # ids, order, metadata and points (exact after rounding)


def test_round_trip_and_winding(service, built):
    from server import viewmesh
    want = service.get(f"/api/versions/{built['vid']}/mesh").json()
    r = fetch(service, built["vid"])
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    check_same(decoded(r), want)
    assert [f["id"] for f in want["faces"]] == list(range(len(want["faces"])))
    assert viewmesh.read_header(built["dir"] / viewmesh.SIDECAR)[1] == viewmesh.REMESHED
    assert volume(want) == pytest.approx(built["stats"]["volume_mm3"], rel=0.02)     # outward winding on every face
    assert len(want["indices"]) // 3 == built["stats"]["triangles"]


def test_javascript_decoder(service, built, tmp_path):
    node = shutil.which("node") or next(iter(ROOT.glob(".pwenv/lib/*/site-packages/playwright/driver/node")), None)
    if not node:
        pytest.skip("no node")
    want = service.get(f"/api/versions/{built['vid']}/mesh").json()
    (tmp_path / "m.bin").write_bytes(fetch(service, built["vid"]).content)
    (tmp_path / "meshload.mjs").write_text((ROOT / "web/meshload.js").read_text())
    (tmp_path / "t.mjs").write_text("""import { readFileSync } from 'node:fs';
import { decodeMesh } from './meshload.mjs';
const b = readFileSync(new URL('./m.bin', import.meta.url));
const m = decodeMesh(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength));
console.log(JSON.stringify({ ...m, positions: [...m.positions], indices: [...m.indices] }));
""")
    r = subprocess.run([str(node), str(tmp_path / "t.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    check_same(json.loads(r.stdout), want)


def test_etag_and_304(service, built):
    r = fetch(service, built["vid"])
    etag = r.headers["etag"]
    assert r.headers["cache-control"] == "private, no-cache"
    again = fetch(service, built["vid"], **{"If-None-Match": f'"other", W/{etag}'})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
    plain = fetch(service, built["vid"], **{"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.headers["etag"] != etag and plain.content == r.content
    assert fetch(service, 999999).status_code == 404


def test_other_users_get_404(appmod, built, admin):
    stranger = new_user(appmod, "viewmesh-stranger@example.com")
    assert fetch(stranger, built["vid"]).status_code == 404
    assert fetch(admin, built["vid"]).status_code == 200


def test_mesh_key_and_lazy_creation(service, built):
    from server import viewmesh
    path = built["dir"] / viewmesh.SIDECAR
    etag = fetch(service, built["vid"]).headers["etag"]
    service.post(f"/api/projects/{built['slug']}/assembly/instances", json={"part": built["slug"]})
    service.get(f"/api/projects/{built['slug']}")       # first view: the server writes geom.json into the version dir
    path.unlink()
    before = built["dir"].stat().st_mtime_ns, (built["dir"] / "mesh.json").read_bytes()
    inst = service.get(f"/api/projects/{built['slug']}").json()["assembly"]["instances"]
    assert inst and all(f'"{i["mesh_key"]}"' == etag for i in inst)
    assert path.is_file()
    assert (built["dir"].stat().st_mtime_ns, (built["dir"] / "mesh.json").read_bytes()) == before


def test_concurrent_first_requests(service, built, monkeypatch):
    from server import viewmesh
    (built["dir"] / viewmesh.SIDECAR).unlink(missing_ok=True)
    calls, real = [], viewmesh.encode
    monkeypatch.setattr(viewmesh, "encode", lambda *a: (calls.append(1), real(*a))[1])
    with ThreadPoolExecutor(8) as pool:
        out = list(pool.map(lambda _: fetch(service, built["vid"]), range(8)))
    assert [r.status_code for r in out] == [200] * 8 and len({r.content for r in out}) == 1
    assert len(calls) == 1
    assert not list(built["dir"].glob(".view*"))


# ------------------------------------------------------------------ the HEAVY_TRIS threshold
# The constant is patched; the sandboxed remesh worker gets it as an argument.
LIGHT_PART = "from build123d import *\npart = Box(30, 30, 8, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cylinder(6, 30)\n"
needs_base = pytest.mark.skipif(not (ROOT / ".base/server/worker.py").is_file(), reason="no copy of the original code in .base")


def build_with_worker(root, out):
    """server.worker of the tree at `root`, run directly (trusted code)."""
    out.mkdir(parents=True)
    (out / "part.py").write_text(LIGHT_PART)
    (out / "printer.json").write_text("{}")
    r = subprocess.run([sys.executable, "-m", "server.worker", str(out / "part.py"), str(out), str(out / "printer.json")],
                       cwd=root, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(root)},
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads((out / "mesh.json").read_text())


def geometry(mesh):
    return [mesh[k] for k in ("positions", "indices", "faceRanges")]


def metadata(mesh):
    return [mesh[k] for k in ("faces", "edges", "vertices")]


@pytest.fixture(scope="module")
def fine(tmp_path_factory):
    d = tmp_path_factory.mktemp("heavy") / "v1"
    mesh = build_with_worker(ROOT, d)
    return {"dir": d, "mesh": mesh, "tris": len(mesh["indices"]) // 3}


def server_build(appmod, service, name):
    slug = service.post("/api/projects", json={"name": name}).json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": LIGHT_PART, "message": "v1"})
    assert r.status_code == 201, r.text
    vid = r.json()["version"]["id"]
    with appmod.db() as con:
        d = appmod.vdir_row(appmod.live_version(con, vid))
    return d, json.loads((d / "mesh.json").read_text()), fetch(service, vid)


@needs_base
@pytest.mark.parametrize("over", [False, True])
def test_new_build_on_both_sides_of_the_threshold(appmod, service, fine, tmp_path, monkeypatch, over):
    """mesh.json and report.json are the original code's either way; only a heavy part's sidecar is lighter."""
    from server import viewmesh
    monkeypatch.setattr(viewmesh, "HEAVY_TRIS", fine["tris"] - over)         # over=False: exactly at it
    d, mesh, response = server_build(appmod, service, f"Threshold {over}")
    base = tmp_path / "base"
    build_with_worker(ROOT / ".base", base)
    (base / "printer.json").write_bytes((d / "printer.json").read_bytes())
    r = subprocess.run([sys.executable, "-m", "server.worker", str(base / "part.py"), str(base), str(base / "printer.json")],
                       cwd=ROOT / ".base", env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT / ".base")},
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert (d / "mesh.json").read_bytes() == (base / "mesh.json").read_bytes()
    assert (d / "report.json").read_bytes() == (base / "report.json").read_bytes()
    view = decoded(response)
    assert metadata(view) == metadata(mesh)
    assert viewmesh.read_header(d / viewmesh.SIDECAR)[1] == viewmesh.REMESHED
    if over:
        assert len(view["indices"]) < len(mesh["indices"])
        assert volume(view) == pytest.approx(volume(mesh), rel=0.02)          # reversed faces (the hole) wound outward
    else:
        check_same(view, mesh)


@pytest.mark.parametrize("how", ["timeout", "raises"])
def test_a_failed_lighter_step_keeps_the_build_and_the_full_mesh(appmod, service, fine, monkeypatch, caplog, how):
    from server import sandbox, viewmesh
    real = sandbox.run

    def run(args, **kw):
        if args[0] != "server.viewmesh":
            return real(args, **kw)
        if how == "raises":
            raise OSError("no sandbox")
        return sandbox.Result(-9, "", "", timed_out=True)
    monkeypatch.setattr(sandbox, "run", run)
    monkeypatch.setattr(viewmesh, "HEAVY_TRIS", 1)
    d, mesh, response = server_build(appmod, service, f"Failed lighten {how}")
    check_same(decoded(response), mesh)
    assert viewmesh.read_header(d / viewmesh.SIDECAR)[1] == 0                 # --remesh will try again
    assert "view mesh" in caplog.text


@pytest.mark.parametrize("over", [False, True])
def test_remesh_on_both_sides_of_the_threshold(fine, tmp_path, monkeypatch, over):
    from server import viewmesh
    d = tmp_path / "v1"
    shutil.copytree(fine["dir"], d)
    before = (d / "mesh.json").read_bytes()
    monkeypatch.setattr(viewmesh, "HEAVY_TRIS", fine["tris"] - over)
    viewmesh.ensure(d)                                        # lazily made sidecar: the full mesh, not yet decided
    lazy = (d / viewmesh.SIDECAR).read_bytes()
    assert viewmesh.decode(lazy)["indices"] == fine["mesh"]["indices"]
    want = "remeshed" if over else "unchanged"
    assert viewmesh.remesh_version(d, tmp_path / "scratch", dry_run=True)["status"] == want
    assert (d / viewmesh.SIDECAR).read_bytes() == lazy
    res = viewmesh.remesh_version(d, tmp_path / "scratch")
    assert res["status"] == want and (res["after"] < res["before"]) == over, res
    new = viewmesh.decode((d / viewmesh.SIDECAR).read_bytes())
    assert metadata(new) == metadata(fine["mesh"])
    assert (new["indices"] == fine["mesh"]["indices"]) == (not over)
    if not over:
        assert new["faceRanges"] == fine["mesh"]["faceRanges"]
        assert np.array_equal(np.float32(new["positions"]), np.float32(fine["mesh"]["positions"]))
    sidecar = (d / viewmesh.SIDECAR).read_bytes()
    assert viewmesh.remesh_version(d, tmp_path / "scratch")["status"] == "done"
    assert (d / viewmesh.SIDECAR).read_bytes() == sidecar and (d / "mesh.json").read_bytes() == before


def test_a_format_1_sidecar_is_replaced(fine, tmp_path):
    """Sidecars of the earlier rule (every part lightened) are never served: they are made again from mesh.json."""
    from server import viewmesh
    d = tmp_path / "v1"
    shutil.copytree(fine["dir"], d)
    viewmesh.ensure(d)
    raw = bytearray(gzip.decompress((d / viewmesh.SIDECAR).read_bytes()))
    raw[4] = 1
    (d / viewmesh.SIDECAR).write_bytes(gzip.compress(bytes(raw)))
    assert viewmesh.read_header(d / viewmesh.SIDECAR) is None
    viewmesh.ensure(d)
    assert viewmesh.decode((d / viewmesh.SIDECAR).read_bytes())["indices"] == fine["mesh"]["indices"]


@pytest.mark.parametrize("damage", ["area", "order", "edge"])
def test_remesh_rejects_a_mismatch(fine, tmp_path, monkeypatch, damage):
    from server import viewmesh
    monkeypatch.setattr(viewmesh, "HEAVY_TRIS", 1)
    d = tmp_path / "v1"
    shutil.copytree(fine["dir"], d)
    mesh = json.loads((d / "mesh.json").read_text())
    if damage == "area":
        mesh["faces"][1]["area"] += 1
    elif damage == "order":
        mesh["faces"][0], mesh["faces"][1] = mesh["faces"][1], mesh["faces"][0]
    else:
        mesh["edges"].pop()
    (d / "mesh.json").write_text(json.dumps(mesh))
    (d / viewmesh.SIDECAR).unlink(missing_ok=True)
    res = viewmesh.remesh_version(d, tmp_path / "scratch")
    assert res["status"] == "kept" and ("differs" in res["why"] or "edges" in res["why"]), res
    assert not (d / viewmesh.SIDECAR).exists()
