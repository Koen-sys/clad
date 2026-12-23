"""Generative design, the CalculiX check (contract 19, section 4 step 4): a plain beam as the "result" against beam theory, one
really optimised bracket, and surfaces that cannot be meshed."""
import json
import threading
import time

import numpy as np
import pytest
import trimesh
from build123d import Pos, Align, Box

from server import sandbox
from server.gen import check, surface, tetcheck, voxel
from server.gen.engines import get_engine
from server.gen.runner import Cancelled
from server.gen.voxel import GenError
from server.sim import materials
from server.sim.solvers.ccx import CcxSolver
from test_gen_geometry import ROOT, face, make_job, mesh

pytestmark = pytest.mark.skipif(not CcxSolver().available()[0], reason="CalculiX is not installed")

L, A = 80.0, 10.0
E, NU, RHO = 3500.0, 0.36, 1.24


def solve(rundir, job, V, T, F):
    np.savez(rundir / "result.npz", V=V, T=T, F=F)
    return tetcheck.run(rundir, job, voxel.load_design(job, rundir), log=print)


@pytest.fixture(scope="module")
def beam_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("beam")


@pytest.fixture(scope="module")
def beam(beam_dir):
    d = beam_dir
    V, T, F, faces = mesh(Box(L, A, A, align=(Align.MIN, Align.CENTER, Align.CENTER)))
    ids = {"wall": face(faces, normal=[-1, 0, 0]), "end": face(faces, normal=[1, 0, 0]), "shelf": face(faces, normal=[1, 0, 0])}
    b = {"V": V, "T": T, "F": F, "faces": faces, "ids": ids}
    loads = [{"id": "f", "name": "tip", "kind": "force", "magnitude": 20, "faces": [ids["end"]],
              "dir": {"mode": "vector", "vec": [0, 0, -1]}}]
    job = make_job(d, b, loads=loads, supports=[{"id": "s1", "name": "wall", "faces": [ids["wall"]]}], cell=1.0, pad=0)
    job["material"] = materials.resolve({"key": "PLA"})
    job["cases"] += [
        {"id": "t", "name": "twist", "weight": 1, "loads": [{"id": "q", "kind": "torque", "magnitude": 0.5, "faces": [ids["end"]],
                                                           "axis": {"mode": "vector", "vec": [1, 0, 0], "point": [L, 0, 0]}}]},
        {"id": "w", "name": "sag", "weight": 1, "loads": [{"id": "g", "kind": "weight", "dir": [0, 0, -1], "g": 100}]}]
    V, T, F = voxel.weld(V, T, F)
    r = solve(d, job, V, T, F)
    print("beam:", {k: r["info"][k] for k in ("nodes", "tets", "p1_sicn", "mesh_s", "solve_s")})
    return r


def test_beam_mesh_is_good(beam):
    info = beam["info"]
    assert info["p1_sicn"] > 0.2 and info["min_sicn"] > 0 and abs(info["volume_mm3"] / (L * A * A) - 1) < 0.01
    assert beam["tets"].shape[1] == 10 and beam["tri6"].shape[1] == 6 and set(beam["tri_face"].tolist()) == set(range(6))
    tri = beam["tri6"][:, :3]
    assert abs(voxel.mesh_volume(beam["nodes"], tri) - L * A * A) < 0.01 * L * A * A          # outward, closed


def test_beam_against_theory(beam):
    x = beam["nodes"]
    G, I = E / (2 * (1 + NU)), A ** 4 / 12
    shear = G * A * A * 5 / 6
    tip = np.abs(x[:, 0] - L) < 1e-6
    deflection = -beam["u"][0][tip, 2].mean()
    want = 20 * L ** 3 / (3 * E * I) + 20 * L / shear                                          # Timoshenko cantilever
    print(f"tip deflection {deflection:.4f} mm, theory {want:.4f} ({deflection / want - 1:+.2%})")
    assert abs(deflection / want - 1) < 0.03

    def angle(at):                                            # rotation of the cross-section about the beam axis
        sel = np.abs(x[:, 0] - at) < 2.0
        r, u = x[sel, 1:], beam["u"][1][sel, 1:]
        return float((r[:, 0] * u[:, 1] - r[:, 1] * u[:, 0]).sum() / (r ** 2).sum()), float(x[sel, 0].mean())

    (a0, x0), (a1, x1) = angle(20.0), angle(60.0)
    twist, theory = (a1 - a0) / (x1 - x0), 500.0 / (G * 0.1406 * A ** 4)
    print(f"twist {twist:.6g} rad/mm, theory {theory:.6g} ({twist / theory - 1:+.2%})")
    assert abs(twist / theory - 1) < 0.05
    w = RHO * 1e-9 * 9810 * 100 * A * A                                                        # N per mm at 100 g
    sag = -beam["u"][2][tip, 2].mean()
    want = w * L ** 4 / (8 * E * I) + w * L ** 2 / (2 * shear)
    print(f"own-weight sag {sag:.4f} mm, theory {want:.4f} ({sag / want - 1:+.2%})")
    assert abs(sag / want - 1) < 0.03


def test_beam_reactions(beam):
    weight = L * A * A * RHO * 1e-9 * 9810 * 100
    for k, applied in enumerate(([0, 0, -20], [0, 0, 0], [0, 0, -weight])):
        assert np.allclose(beam["applied"][k], applied, atol=0.01 * max(np.linalg.norm(applied), 1e-3)), k
        assert np.linalg.norm(beam["reaction"][k] + beam["applied"][k]) < 0.01 * max(np.linalg.norm(applied), 1.0), k
    fixed = np.abs(beam["nodes"][:, 0]) < 1e-6
    assert np.abs(beam["u"][0][fixed]).max() < 1e-9 and beam["stress"][0].shape == (len(beam["nodes"]), 6)


def test_optimised_bracket(tmp_path):
    ns = {}
    exec((ROOT / "examples/bracket.py").read_text(), ns)
    V, T, F, faces = mesh(ns["part"])
    ids = {"wall": face(faces, normal=[-1, 0, 0]), "shelf": face(faces, normal=[0, 0, 1], z=4)}
    b = {"V": V, "T": T, "F": F, "faces": faces, "ids": ids}
    job = make_job(tmp_path, b, target_cells=25000, pad=None, max_iter=25, target={"mode": "fraction", "fraction": 0.4})
    job["material"] = materials.resolve({"key": "PLA"})
    problem, meta = voxel.build_problem(job, tmp_path)
    out = get_engine().optimize(problem, lambda d: None)
    body = surface.extract(out.density, meta, job, tmp_path, meta["target_volume"])
    (tmp_path / "prep.json").write_text(json.dumps({"cell_mm": meta["h"]}))
    r = solve(tmp_path, job, body["V"], body["T"], body["F"])
    own = dict(job, cases=job["cases"] + [{"id": "w", "name": "own weight", "weight": 1,
                                           "loads": [{"id": "g", "kind": "weight", "dir": [0, 0, -1], "g": 50}]}])
    s = tetcheck.ccx_check(tmp_path, own, body["V"], body["T"], body["F"])
    heavy = s["cases"][1]
    assert abs(heavy["reaction"]["applied"][2] / (-s["mass_g"] / 1000 * 9.81 * 50) - 1) < 0.01
    assert heavy["reaction"]["error_pct"] < 1 and heavy["reaction"]["moment_error_pct"] < 1 and heavy["max_vm"]["value"] > 0
    info = r["info"]
    print(f"bracket: {info['nodes']} nodes, {len(info['attempts'])} attempt(s), mesh {info['mesh_s']} s, solve {info['solve_s']} s")
    assert info["p1_sicn"] > 0.05 and abs(info["volume_mm3"] / info["body_volume_mm3"] - 1) < 0.01
    assert abs(info["body_volume_mm3"] / body["volume"] - 1) < 0.01
    for f in (ids["wall"], ids["shelf"]):
        area = [np.linalg.norm(voxel.tri_geometry(x, t[tag == f])[1], axis=1).sum()
                for x, t, tag in ((r["nodes"], r["tri6"][:, :3], r["tri_face"]), (body["V"], body["T"], body["F"]))]
        assert abs(area[0] / area[1] - 1) < 0.05
    assert np.linalg.norm(r["reaction"][0] + r["applied"][0]) < 0.01 * 200
    assert 0 < np.abs(r["u"][0]).max() < 40


def test_unusable_surfaces_give_up(tmp_path):
    V, T, F, faces = mesh(Box(10, 10, 10))
    b = {"V": V, "T": T, "F": F, "faces": faces, "ids": {"wall": face(faces, normal=[-1, 0, 0]),
                                                         "shelf": face(faces, normal=[1, 0, 0])}}
    job = make_job(tmp_path, b, cell=1.0, pad=0)
    job["material"] = materials.resolve({"key": "PLA"})
    V, T, F = voxel.weld(V, T, F)
    two = trimesh.util.concatenate([trimesh.Trimesh(V, T, process=False), trimesh.Trimesh(V + [4.3, 3.1, 2.2], T, process=False)])
    t = time.time()
    with pytest.raises(GenError, match="no usable tetrahedron mesh"):        # two bodies through each other
        solve(tmp_path, job, two.vertices, two.faces, np.r_[F, np.full(len(F), -1)])
    print(f"gave up after {time.time() - t:.1f} s")
    assert time.time() - t < 90
    with pytest.raises(GenError, match="is not on the body"):
        solve(tmp_path, job, V, T, np.full(len(T), -1))


def test_own_recovery_matches_calculix(beam, beam_dir):
    """With every element good, the recovered stresses are CalculiX's own nodal stresses (measured: 0.7 % apart at worst)."""
    _, stress, _ = tetcheck.read_steps(beam_dir, len(beam["nodes"]), 3)
    assert beam["info"]["excluded_elements"] == 0
    for own, ccx in zip(beam["stress"], stress):
        assert np.abs(own - ccx).max() < 0.01 * np.abs(ccx).max()


def test_left_out_elements_do_not_set_the_stress(beam):
    """Only the good elements speak; a node with none takes its neighbours' mean, never a value of its own."""
    nodes, tets, u = beam["nodes"], beam["tets"], beam["u"][0].copy()
    every = tetcheck.nodal_stress(nodes, tets, np.ones(len(tets), bool), u, E, NU)
    centre = int(np.argmin(np.linalg.norm(nodes - [40, 0, 0], axis=1)))
    around = (tets == centre).any(axis=1)                      # every element at one node is "flat"
    u[centre] += 0.05                                          # which would give a huge false stress there
    spoiled = tetcheck.nodal_stress(nodes, tets, np.ones(len(tets), bool), u, E, NU)
    cleaned = tetcheck.nodal_stress(nodes, tets, ~around, u, E, NU)
    assert np.abs(spoiled[centre]).max() > 3 * np.abs(every).max(axis=1)[centre] + 1
    near = np.unique(tets[around])
    assert np.abs(cleaned[centre]).max() <= np.abs(every[near]).max() * 1.05
    assert np.isfinite(cleaned).all()


def refined_beam(rundir):
    V, T, F, faces = mesh(Box(L, A, A, align=(Align.MIN, Align.CENTER, Align.CENTER)))
    ids = {"wall": face(faces, normal=[-1, 0, 0]), "shelf": face(faces, normal=[1, 0, 0])}
    job = make_job(rundir, {"V": V, "T": T, "F": F, "faces": faces, "ids": ids}, cell=1.0, pad=0,
                   loads=[{"id": "f", "name": "tip", "kind": "force", "magnitude": 20, "faces": [ids["shelf"]],
                           "dir": {"mode": "vector", "vec": [0, 0, -1]}}],
                   supports=[{"id": "s1", "name": "wall", "faces": [ids["wall"]]}])
    job["material"] = materials.resolve({"key": "PLA"})
    W, U = voxel.weld(V, T)
    body_v, body_t = trimesh.remesh.subdivide_to_size(W, U, 2.0, max_iter=20)
    body_v, body_t = voxel.weld(body_v, body_t)
    return job, body_v, body_t, surface.map_faces(body_v, body_t, W, U, voxel.weld(V, T, F)[2])


def test_ccx_check_files_and_safety_factor(tmp_path):
    job, V, T, F = refined_beam(tmp_path)
    s = tetcheck.ccx_check(tmp_path, job, V, T, F, log=print)
    res = json.loads((tmp_path / "results.json").read_text())
    assert not list(tmp_path.glob("job.frd")) + list(tmp_path.glob("tet*.npz"))      # no large files left behind
    assert res["check"] == s and s["method"] == "ccx" and s["approximate"] is False and s["nodes"] > 0 and s["elements"] > 0
    assert res["layout"] == {"vertices": len(V), "triangles": len(T), "has_body": True, "bodies": 1,
                             "bbox": [V.min(axis=0).round(4).tolist(), V.max(axis=0).round(4).tolist()]}
    blob = (tmp_path / "case_0.bin").read_bytes()
    n, m = len(V), len(T)
    assert len(blob) == 4 * (3 * n + 3 * n + n + n + 3 * m + m + m)
    pos = np.frombuffer(blob, "<f4", 3 * n).reshape(-1, 3)
    disp = np.frombuffer(blob, "<f4", 3 * n, 12 * n).reshape(-1, 3)
    vm = np.frombuffer(blob, "<f4", n, 24 * n)
    assert np.allclose(pos, V, atol=1e-4)
    assert vm.max() == pytest.approx(s["cases"][0]["max_vm"]["value"], rel=1e-4)       # the picture shows the maximum
    # bending stress on the top and bottom face a quarter along: M y / I (away from the clamp and the loaded end)
    sel = (np.abs(V[:, 0] - 20) < 1.5) & (np.abs(np.abs(V[:, 2]) - A / 2) < 1e-3) & (np.abs(V[:, 1]) < 2.5)
    want = 20 * (L - V[sel, 0]) * (A / 2) / (A ** 4 / 12)
    print(f"bending stress {vm[sel].mean():.3f} MPa, My/I {want.mean():.3f}")
    assert sel.sum() >= 3 and np.abs(vm[sel] / want - 1).max() < 0.10
    strength = 50 * job["material"]["knockdown"]
    clamp = strength / (20 * L * (A / 2) / (A ** 4 / 12))
    print(f"safety factor {s['safety_factor']} (beam theory at the clamp {clamp:.3f}, the clamped edge adds to it)")
    assert 0.6 * clamp < s["safety_factor"] < 1.1 * clamp
    case = s["cases"][0]
    assert case["safety_factor"] == pytest.approx(strength / case["max_vm"]["value"], rel=1e-3)
    assert case["hotspots"][0]["where"] == "support" and case["hotspots"][0]["singular"]
    assert case["reaction"]["error_pct"] < 1 and case["reaction"]["moment_error_pct"] < 1
    assert abs(np.abs(disp).max() - case["max_disp"]["value"]) < 0.01 * case["max_disp"]["value"]
    # the same keys as the voxel check, so that viewer and summary need not care which one ran
    voxel_dir = tmp_path / "voxel"
    voxel_dir.mkdir()
    job2, *_ = refined_beam(voxel_dir)
    np.savez(voxel_dir / "check_in.npz", V=V, T=T, F=F)
    other = check.voxel_check(voxel_dir, job2)
    assert set(other) <= set(s) and set(other["cases"][0]) == set(case)
    assert s["reliable"] and s["min_wall_mm"] == pytest.approx(A, rel=0.05) and len(s["min_wall_point"]) == 3
    assert set(other["cases"][0]["reaction"]) == set(case["reaction"])
    assert set(other["cases"][0]["hotspots"][0]) == set(case["hotspots"][0])


@pytest.mark.parametrize("stage", ["mesh", "solve"])
def test_cancel(tmp_path, stage):
    job, V, T, F = refined_beam(tmp_path)
    job["settings"]["cell"] = 0.7                                 # big enough that both stages take a moment
    ctl = sandbox.Control()
    seen = []

    def log(line):
        seen.append(line)
        if stage == "solve" and line == "solving with CalculiX":
            threading.Timer(0.3, ctl.cancel).start()

    if stage == "mesh":
        threading.Timer(0.2, ctl.cancel).start()
    t = time.time()
    with pytest.raises(Cancelled):
        tetcheck.ccx_check(tmp_path, job, V, T, F, ctl=ctl, log=log)
    assert time.time() - t < 20 and not (tmp_path / "results.json").exists()
    assert ("solving with CalculiX" in seen) == (stage == "solve")


@pytest.mark.parametrize("layers,low", [(4, 0.25), (8, 0.15)])
def test_voxel_check_on_an_inclined_beam(tmp_path, layers, low):
    """The beam turned 30 degrees against the grid: the surface stress may read low by the stated share, which VOXEL_MARGIN
    covers, and never far high (measured: -21..-13 % at 4 cells, -12..-6 % at 8)."""
    job, V, T, F = refined_beam(tmp_path)
    turn = trimesh.transformations.rotation_matrix(np.radians(30), [0, 1, 0])[:3, :3]
    with np.load(tmp_path / "design.npz") as z:
        design = {k: z[k] for k in z.files}
    np.savez(tmp_path / "design.npz", **dict(design, V=design["V"] @ turn.T))
    job["cases"][0]["loads"][0]["dir"] = {"mode": "vector", "vec": (turn @ [0, 0, -1]).tolist()}
    job["settings"]["cell"] = A / layers
    np.savez(tmp_path / "check_in.npz", V=V @ turn.T, T=T, F=F)
    check.FINEST, keep = 1.0, check.FINEST
    try:
        s = check.voxel_check(tmp_path, job)
    finally:
        check.FINEST = keep
    vm = np.frombuffer((tmp_path / "case_0.bin").read_bytes(), "<f4", len(V), 24 * len(V))
    sel = (np.abs(V[:, 0] - 20) < 3) & (np.abs(np.abs(V[:, 2]) - A / 2) < 1e-3) & (np.abs(V[:, 1]) < 2.5)
    err = vm[sel] / (20 * (L - V[sel, 0]) * (A / 2) / (A ** 4 / 12)) - 1
    print(f"inclined voxel beam {layers} cells: surface stress {err.min():+.1%}..{err.max():+.1%}")
    assert err.min() > -low and err.max() < 0.10
    assert check.VOXEL_MARGIN >= 1 / (1 + err.mean())
    case = s["cases"][0]
    assert s["safety_margin"] == check.VOXEL_MARGIN and any("margin" in n for n in s["notes"])
    assert case["safety_factor"] == pytest.approx(50 * job["material"]["knockdown"] / case["max_vm"]["value"] / 1.25, rel=1e-2)


def test_an_unreached_support_is_skipped_and_an_unreached_load_is_not(tmp_path):
    job, V, T, F = refined_beam(tmp_path)
    job["supports"].append({"id": "s2", "name": "spare", "faces": [99]})
    s = tetcheck.ccx_check(tmp_path, job, V, T, F)
    assert s["safety_factor"] > 0 and any("'spare' holds nothing" in n for n in s["notes"])
    with pytest.raises(GenError, match="load is not on the body"):
        tetcheck.ccx_check(tmp_path, job, V, T, np.where(F == job["cases"][0]["loads"][0]["faces"][0], -1, F))
    with pytest.raises(GenError, match="does not reach any support"):
        tetcheck.ccx_check(tmp_path, job, V, T, np.where(F == job["supports"][0]["faces"][0], -1, F))


@pytest.mark.parametrize("layers,within", [(3, 0.10), (4, 0.08), (8, 0.05)])
def test_voxel_check_bends_like_a_beam(tmp_path, layers, within):
    """Cube cells with incompatible modes and corner stresses: a beam only 3 cells thick must not read low."""
    job, V, T, F = refined_beam(tmp_path)
    job["settings"]["cell"] = A / layers
    np.savez(tmp_path / "check_in.npz", V=V, T=T, F=F)
    check.FINEST, keep = 1.0, check.FINEST                     # exactly `layers` cells through the beam
    try:
        s = check.voxel_check(tmp_path, job)
    finally:
        check.FINEST = keep
    n = len(V)
    vm = np.frombuffer((tmp_path / "case_0.bin").read_bytes(), "<f4", n, 24 * n)
    sel = (np.abs(V[:, 0] - 20) < 1.5) & (np.abs(np.abs(V[:, 2]) - A / 2) < 1e-3) & (np.abs(V[:, 1]) < 2.5)
    want = 20 * (L - V[sel, 0]) * (A / 2) / (A ** 4 / 12)
    err = vm[sel] / want - 1
    tip = s["cases"][0]["max_disp"]["value"] / (20 * L ** 3 / (3 * E * A ** 4 / 12)) - 1
    print(f"voxel beam {layers} cells: cell {s['check_cell_mm']} mm, surface stress {err.min():+.1%}..{err.max():+.1%}, "
          f"tip {tip:+.1%}, max {s['cases'][0]['max_vm']['value']} MPa")
    assert abs(s["check_cell_mm"] - A / layers) < 0.05 * A / layers and np.abs(err).max() < within and abs(tip) < within
    assert s["cases"][0]["max_vm"]["value"] == pytest.approx(float(vm.max()), rel=1e-4)     # the picture shows the maximum


def shaped_beam(rundir, change):
    """The beam of refined_beam (load still on its end face) with `change` done to its solid."""
    part = change(Box(L, A, A, align=(Align.MIN, Align.CENTER, Align.CENTER)))
    V, T, F, faces = mesh(part)
    end = max((f for f in faces if f["normal"][0] > 0.9), key=lambda f: f["center"][0])
    wall = min((f for f in faces if f["normal"][0] < -0.9), key=lambda f: f["center"][0])
    ids = {"wall": wall["id"], "end": end["id"]}
    job = make_job(rundir, {"V": V, "T": T, "F": F, "faces": faces, "ids": ids}, cell=1.0, pad=0,
                   loads=[{"id": "f", "name": "tip", "kind": "force", "magnitude": 20, "faces": [ids["end"]],
                           "dir": {"mode": "vector", "vec": [0, 0, -1]}}],
                   supports=[{"id": "s1", "name": "wall", "faces": [ids["wall"]]}])
    job["material"] = materials.resolve({"key": "PLA"})
    W, U = voxel.weld(V, T)
    body_v, body_t = voxel.weld(*trimesh.remesh.subdivide_to_size(W, U, 2.0, max_iter=20))
    np.savez(rundir / "check_in.npz", V=body_v, T=body_t, F=surface.map_faces(body_v, body_t, W, U, voxel.weld(V, T, F)[2]))
    return job


def test_voxel_check_gives_no_factor_for_a_loaded_hairline(tmp_path):
    # a gap across the beam, bridged by a 0.4 mm skin on top that holds the far part
    s = check.voxel_check(tmp_path, shaped_beam(tmp_path, lambda b: b - (Pos(20, 0, 0) * Box(2, A, A))
                                                + Pos(20, 0, A / 2 - 0.2) * Box(2, A, 0.4)))
    assert s["min_wall_mm"] == pytest.approx(0.4, abs=0.05) and 18.5 < s["min_wall_point"][0] < 21.5
    assert s["reliable"] is False and s["safety_factor"] is None and s["cases"][0]["safety_factor"] is None
    assert s["cases"][0]["max_vm"]["value"] > 0 and check.UNRELIABLE in s["notes"]


def test_an_idle_thin_fin_does_not_spoil_the_voxel_factor(tmp_path):
    fin = Pos(78, 0, A / 2 + 2) * Box(0.4, A, 4)                            # at the free end, where nothing is carried
    s = check.voxel_check(tmp_path, shaped_beam(tmp_path, lambda b: b + fin))
    assert s["min_wall_mm"] == pytest.approx(0.4, abs=0.05) and s["reliable"] is True and s["safety_factor"] > 0


def test_thin_walls_are_said_in_plain_words():
    from server.gen.runner import thin_warnings
    chk = {"reliable": False, "min_wall_mm": 0.21, "min_wall_point": [1.0, 2.5, -3.0]}
    out = thin_warnings(chk, {"nozzle": 0.4}, {"printed": True})
    assert out == [check.UNRELIABLE, "Thinnest wall 0.21 mm at (1, 2.5, -3) is below what a 0.4 mm nozzle prints reliably "
                                     "(two lines, 0.8 mm)."]
    assert thin_warnings(dict(chk, reliable=True, min_wall_mm=0.9), {"nozzle": 0.4}, {"printed": True}) == []
    assert thin_warnings(dict(chk, reliable=True), {"nozzle": 0.4}, {"printed": False}) == []
