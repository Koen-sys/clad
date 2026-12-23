"""Generative design, geometry side (contract 19): voxels, loads, regions, and the density-to-body step."""
import json
import struct
import time
from pathlib import Path

import manifold3d as m3
import numpy as np
import pytest
import trimesh
from build123d import Align, Box, Cylinder, Pos

from server.gen import check, surface, voxel
from server.gen.voxel import GenError
from server.worker import tessellate

ROOT = Path(__file__).resolve().parent.parent
LOW = (Align.MIN, Align.MIN, Align.MIN)


def mesh(shape):
    """A build123d shape as server/worker.py writes it: -> V, T, F, faces."""
    _, m = tessellate(shape)
    V = np.array(m["positions"], float).reshape(-1, 3)
    T = np.array(m["indices"], np.int64).reshape(-1, 3)
    F = np.zeros(len(T), np.int32)
    for i, (start, n) in enumerate(m["faceRanges"]):
        F[start:start + n] = i
    return V, T, F, m["faces"]


def face(faces, **want):
    """The one face with this type / normal / a centre coordinate."""
    hits = [f for f in faces
            if f["type"] == want.get("type", "PLANE")
            and ("normal" not in want or np.allclose(f["normal"], want["normal"], atol=1e-3))
            and all(abs((f["axis"]["origin"] if "axis" in f else f["center"])["xyz".index(k)] - want[k]) < 0.6 for k in "xyz" if k in want)]
    assert len(hits) == 1, (want, [(f["id"], f["center"]) for f in hits])
    return hits[0]["id"]


@pytest.fixture(scope="module")
def bracket():
    ns = {}
    exec((ROOT / "examples/bracket.py").read_text(), ns)
    V, T, F, faces = mesh(ns["part"])
    ids = {"wall": face(faces, normal=[-1, 0, 0]), "shelf": face(faces, normal=[0, 0, 1], z=4),
           "hole": face(faces, type="CYLINDER", x=40, y=-8), "hole2": face(faces, type="CYLINDER", x=40, y=8),
           "bottom": face(faces, normal=[0, 0, -1])}
    ids["fillet"] = next(f["id"] for f in faces if f["type"] == "CYLINDER" and abs(f.get("radius", 0) - 3) < 0.1)
    return {"V": V, "T": T, "F": F, "faces": faces, "ids": ids}


def make_job(rundir, b, loads=None, supports=None, regions=(), target_cells=20000, parts=(), **settings):
    """job.json content and its files for a tessellated part; `parts` = [(file name, shape)] for regions from parts."""
    np.savez(rundir / "design.npz", V=b["V"], T=b["T"], F=b["F"])
    (rundir / "faces.json").write_text(json.dumps(b["faces"]))
    for name, shape in parts:
        V, T, _, _ = mesh(shape)
        np.savez(rundir / name, V=V, T=T)
    ids = b["ids"]
    if loads is None:
        loads = [{"id": "l1", "name": "shelf load", "kind": "force", "magnitude": 200, "faces": [ids["shelf"]],
                  "dir": {"mode": "vector", "vec": [0, 0, -1]}}]
    s = {"target": {"mode": "fraction", "fraction": 0.5}, "min_member": None, "pad": 1.0, "max_iter": 20}   # default pad: over half
    s.update(settings)
    return {"design": "design.npz", "faces": "faces.json", "regions": list(regions),
            "supports": [{"id": "s1", "name": "wall", "faces": [ids["wall"]]}] if supports is None else supports,
            "cases": [{"id": "c1", "name": "case 1", "weight": 1, "loads": loads}],
            "material": {"E": 3500, "nu": 0.36, "density": 1.24, "strength": 50}, "settings": s,
            "target_cells": target_cells, "max_cells": 300000, "mem_mb": 2560, "threads": 4}


def watertight(V, T):
    tm = trimesh.Trimesh(*voxel.weld(V, T), process=False)
    return tm.is_watertight and tm.is_winding_consistent


# ---------------------------------------------------------------------------------------------- voxels
@pytest.mark.parametrize("shape,volume", [
    (trimesh.creation.box((31.0, 17.0, 9.0)), 31 * 17 * 9),
    (trimesh.creation.icosphere(4, 12.0), None),
    (trimesh.creation.annulus(4.0, 11.0, 13.0, sections=64), None)])
def test_voxel_volume(shape, volume):
    V, T = np.asarray(shape.vertices), np.asarray(shape.faces)
    h, origin, grid = voxel.choose_cell(V, T, 60000)
    n = voxel.voxelize(V, T, origin, h, grid).sum()
    assert abs(n * h ** 3 / (volume or shape.volume) - 1) < 0.02
    assert abs(n - 60000) < 0.08 * 60000


def test_voxel_rays_through_edges_and_vertices():
    V = np.asarray(trimesh.creation.box((8.0, 8.0, 8.0)).vertices) + 4          # the face diagonals run through the cell centres
    T = np.asarray(trimesh.creation.box((8.0, 8.0, 8.0)).faces)
    cells = voxel.voxelize(V, T, np.array([-1.0, -1, -1]), 1.0, (10, 10, 10))
    want = np.zeros((10, 10, 10), bool)
    want[1:9, 1:9, 1:9] = True
    assert np.array_equal(cells, want)


def test_voxel_speed():
    s = trimesh.creation.icosphere(5, 30.0)                                     # 20,480 triangles
    V, T = np.asarray(s.vertices), np.asarray(s.faces)
    h = (s.volume / 220000) ** (1 / 3)
    n = int(np.ceil(60 / h)) + 2
    t = time.time()
    cells = voxel.voxelize(V, T, np.full(3, -30 - h), h, (n, n, n))
    took = time.time() - t
    print(f"voxelize {len(T)} triangles into {cells.sum()} cells: {took:.2f} s")
    assert 200000 < cells.sum() < 240000 and took < 2.0


# ---------------------------------------------------------------------------------------------- loads
def resultants(points, f, about):
    return f.sum(axis=0), np.cross(points - about, f).sum(axis=0)


def check_load(b, load, faces):
    """face_nodal_forces on scattered nodes near the faces has the resultants of resultant(), to 1e-6."""
    V, T, F = voxel.weld(b["V"], b["T"], b["F"])
    idx = np.isin(F, faces)
    cen, _ = voxel.tri_geometry(V, T[idx])
    rng = np.random.default_rng(1)
    lo, hi = V[np.unique(T[idx])].min(axis=0) - 0.5, V[np.unique(T[idx])].max(axis=0) + 0.5
    points = rng.uniform(lo, hi, (400, 3))
    f = voxel.face_nodal_forces(V, T, F, faces, load, b["faces"], points)
    force, moment, about = voxel.resultant(dict(load, faces=faces), V, T, F, b["faces"])
    got_f, got_m = resultants(points, f, about)
    scale_f = max(np.linalg.norm(force), np.linalg.norm(f, axis=1).sum() * 1e-3, 1.0)
    scale_m = max(np.linalg.norm(moment), scale_f * np.linalg.norm(hi - lo))
    assert np.linalg.norm(got_f - force) < 1e-6 * scale_f
    assert np.linalg.norm(got_m - moment) < 1e-6 * scale_m
    return force, moment, about


def test_load_force_and_pressure(bracket):
    ids = bracket["ids"]
    shelf = next(f for f in bracket["faces"] if f["id"] == ids["shelf"])
    force, moment, _ = check_load(bracket, {"id": "a", "kind": "force", "magnitude": 200, "dir": {"mode": "vector", "vec": [0, 0, -2]}},
                                  [ids["shelf"]])
    assert np.allclose(force, [0, 0, -200]) and np.linalg.norm(moment) < 1e-6
    force, _, _ = check_load(bracket, {"id": "b", "kind": "force", "magnitude": 50, "dir": {"mode": "normal_out"}}, [ids["shelf"]])
    assert np.allclose(force, [0, 0, 50])
    force, _, _ = check_load(bracket, {"id": "c", "kind": "pressure", "magnitude": 0.5}, [ids["shelf"]])
    assert np.allclose(force, [0, 0, -0.5 * shelf["area"]], rtol=2e-3)
    # a curved face pushes along its local normals: a quarter fillet adds up to less than the magnitude, along its bisector
    force, _, _ = check_load(bracket, {"id": "d", "kind": "force", "magnitude": 100, "dir": {"mode": "normal_in"}}, [ids["fillet"]])
    assert abs(np.linalg.norm(force) - 100 * 2 * np.sqrt(2) / np.pi) < 1 and np.allclose(force[0], force[2], rtol=1e-2)
    force, _, _ = check_load(bracket, {"id": "e", "kind": "pressure", "magnitude": 1.0}, [ids["hole"]])
    assert np.linalg.norm(force) < 1e-3                                           # all round a hole: nothing left over


def test_load_torque(bracket):
    ids = bracket["ids"]
    force, moment, about = check_load(bracket, {"id": "a", "kind": "torque", "magnitude": 2}, [ids["hole"]])
    assert np.allclose(force, 0) and np.allclose(np.abs(moment), [0, 0, 2000]) and np.allclose(about[:2], [40, -8], atol=1e-3)
    bare = dict(bracket, faces=[{k: v for k, v in f.items() if k not in ("axis", "concave", "radius")} for f in bracket["faces"]])
    _, moment2, about2 = check_load(bare, {"id": "a", "kind": "torque", "magnitude": 2}, [ids["hole"]])
    assert np.allclose(np.abs(moment2), [0, 0, 2000], atol=0.5) and np.allclose(about2[:2], [40, -8], atol=1e-2)
    _, moment, about = check_load(bracket, {"id": "b", "kind": "torque", "magnitude": 1.5}, [ids["shelf"]])
    assert np.allclose(moment, [0, 0, 1500]) and abs(about[2] - 4) < 1e-6         # flat face: its outward normal
    _, moment, about = check_load(bracket, {"id": "c", "kind": "torque", "magnitude": 3,
                                            "axis": {"mode": "vector", "vec": [1, 1, 0], "point": [1, 2, 3]}}, [ids["shelf"]])
    assert np.allclose(moment, np.array([1, 1, 0]) / np.sqrt(2) * 3000) and np.allclose(about, [1, 2, 3])


def test_load_mass_and_weight(bracket):
    ids = bracket["ids"]
    load = {"id": "m", "kind": "mass", "kg": 0.4, "point": [60, 5, 30], "g": 2}
    force, moment, about = check_load(bracket, load, [ids["shelf"]])
    assert np.allclose(force, [0, 0, -0.4 * 9.81 * 2])
    assert np.allclose(moment, np.cross(np.array([60, 5, 30]) - about, force))
    V, T, F = voxel.weld(bracket["V"], bracket["T"], bracket["F"])
    points = np.random.default_rng(2).uniform(0, 40, (200, 3))
    weight = {"id": "w", "kind": "weight", "mass_g": 25.0, "dir": [1, 0, 0]}
    f = voxel.face_nodal_forces(V, T, F, [], weight, bracket["faces"], points)
    force, moment = resultants(points, f, points.mean(axis=0))
    assert np.allclose(force, [0.025 * 9.81, 0, 0], rtol=1e-6, atol=1e-9) and np.linalg.norm(moment) < 1e-6


def test_load_on_target_triangles(bracket):
    """The check mesh case: forces on the nodes of its own loaded triangles, resultants of the design faces."""
    ids = bracket["ids"]
    V, T, F = voxel.weld(bracket["V"], bracket["T"], bracket["F"])
    load = {"id": "m", "kind": "mass", "kg": 1.0, "point": [30, 0, 40]}
    tris = T[F == ids["shelf"]]
    f = voxel.face_nodal_forces(V, T, F, [ids["shelf"]], load, bracket["faces"], V, tris)
    force, moment, about = voxel.resultant(dict(load, faces=[ids["shelf"]]), V, T, F, bracket["faces"])
    got_f, got_m = resultants(V, f, about)
    assert np.allclose(got_f, force, rtol=1e-6) and np.allclose(got_m, moment, rtol=1e-6)
    assert np.abs(f[np.setdiff1d(np.arange(len(V)), tris)]).max() == 0


# ---------------------------------------------------------------------------------------------- the problem
def test_build_problem(tmp_path, bracket):
    ids = bracket["ids"]
    loads = [{"id": "l1", "name": "push", "kind": "force", "magnitude": 200, "faces": [ids["shelf"]],
              "dir": {"mode": "vector", "vec": [0, 0, -1]}},
             {"id": "l2", "name": "twist", "kind": "torque", "magnitude": 1, "faces": [ids["hole"]]},
             {"id": "l3", "name": "own", "kind": "weight"}]
    job = make_job(tmp_path, bracket, loads=loads)
    p, meta = voxel.build_problem(job, tmp_path)
    assert p.active.shape == tuple(meta["shape"]) and p.fixed.shape == tuple(n + 1 for n in meta["shape"])
    assert abs(meta["cells"] - 20000) < 2500 and 0 < meta["solid_cells"] < 0.5 * meta["cells"] and p.fixed.any()
    assert not (p.solid & ~p.active).any() and set(meta["load_cells"]) == {"l1", "l2"}
    assert p.volfrac == 0.5 and p.rmin >= 1.2 * p.h
    case = p.cases[0]
    pos = p.origin + case.nodes * p.h
    V, T, F = voxel.weld(bracket["V"], bracket["T"], bracket["F"])
    mass = 0.5 * abs(voxel.mesh_volume(V, T)) / 1000 * 1.24        # a volume fraction is one of the exact design space
    total_f, total_m = np.zeros(3), np.zeros(3)
    for ld in loads:
        if ld["kind"] == "weight":
            continue
        f, m, a = voxel.resultant(ld, V, T, F, bracket["faces"])
        total_f += f
        total_m += m + np.cross(a, f)
    got_f = case.forces.sum(axis=0)
    assert np.allclose(got_f, total_f + [0, 0, -mass / 1000 * 9.81], rtol=1e-6, atol=1e-6)
    cells = np.argwhere(p.active) + 0.5
    weight_m = np.cross(p.origin + cells.mean(axis=0) * p.h, [0, 0, -mass / 1000 * 9.81])
    assert np.allclose(np.cross(pos, case.forces).sum(axis=0), total_m + weight_m, rtol=1e-6, atol=1e-4)


def test_mass_target(tmp_path, bracket):
    job = make_job(tmp_path, bracket, target={"mode": "mass", "mass_g": 5.0})
    p, meta = voxel.build_problem(job, tmp_path)
    exact = abs(voxel.mesh_volume(*voxel.weld(bracket["V"], bracket["T"])))
    assert abs(p.volfrac * exact / 1000 * 1.24 - 5.0) < 1e-9
    assert abs(meta["target_volume"] / 1000 * 1.24 - 5.0) < 1e-9


def test_regions(tmp_path, bracket):
    ids = bracket["ids"]
    regions = [{"id": "k1", "name": "boss", "kind": "keep", "source": "part", "file": "region_0.npz"},
               {"id": "k2", "name": "floor", "kind": "keep", "source": "faces", "faces": [ids["bottom"]], "thickness": 1.0},
               {"id": "o1", "name": "bolt", "kind": "keepout", "source": "faces", "faces": [ids["hole"]], "clearance": 1.5, "length": 10},
               {"id": "o2", "name": "tool", "kind": "keepout", "source": "faces", "faces": [ids["shelf"]], "length": 8},
               {"id": "o3", "name": "slot", "kind": "keepout", "source": "part", "file": "region_1.npz"}]
    job = make_job(tmp_path, bracket, regions=regions, pad=0,
                   parts=[("region_0.npz", Pos(15, -5, 0) * Box(10, 10, 4, align=LOW)),
                          ("region_1.npz", Pos(30, -20, -1) * Box(3, 14, 10, align=LOW))])
    design, keep, keepout = voxel.region_solids(job, tmp_path)
    assert (keep ^ keepout).volume() < 1e-6 and (keep - design).volume() < 1e-6
    r = 1.7 + 1.5
    bolt = m3.Manifold.cylinder(24, r, r, 96).translate([40, -8, -10])
    assert (bolt - keepout).volume() < 1e-3                                       # over the hole and 10 mm beyond both ends
    b = keepout.bounding_box()
    assert abs(b[2] + 10) < 1e-6 and abs(b[5] - 14) < 1e-6
    assert abs((keep ^ m3.Manifold.cube([8, 6, 1]).translate([12, 6, 0])).volume() - 48) < 1e-3      # the 1 mm layer
    assert (keep ^ m3.Manifold.cube([8, 6, 1]).translate([12, 6, 1.01])).volume() < 1e-6
    p, meta = voxel.build_problem(job, tmp_path)
    centres = p.origin + (np.argwhere(p.active) + 0.5) * p.h
    assert (np.hypot(centres[:, 0] - 40, centres[:, 1] + 8) > r).all()
    assert not ((centres[:, 0] > 30) & (centres[:, 0] < 33) & (centres[:, 1] < -6)).any()


def test_refusals(tmp_path, bracket):
    ids = bracket["ids"]

    def refused(pattern, **kw):
        job = make_job(tmp_path, bracket, **kw)
        with pytest.raises(GenError, match=pattern):
            voxel.build_problem(job, tmp_path)

    refused("no support", supports=[])
    refused("no load", loads=[])
    refused("face 999", supports=[{"id": "s", "name": "gone", "faces": [999]}])
    refused("below 2 cells", min_member=0.5)
    refused("solid regions alone.*pad behind", target={"mode": "fraction", "fraction": 0.06}, pad=3.0)
    refused("full design space", target={"mode": "mass", "mass_g": 500})
    refused("more than the 300000", cell=0.2)
    part = [("region_0.npz", Pos(-1, -16, -1) * Box(6, 32, 42, align=LOW))]
    refused("support 'wall' has no active cells",
            regions=[{"id": "o", "name": "all", "kind": "keepout", "source": "part", "file": "region_0.npz"}], parts=part, pad=0)
    cut = [("region_0.npz", Pos(12, -16, -1) * Box(5, 32, 10, align=LOW))]
    refused("shelf load.*not connected.*keep-out 'saw'",
            regions=[{"id": "o", "name": "saw", "kind": "keepout", "source": "part", "file": "region_0.npz"}], parts=cut, pad=0)
    refused("keep region 'a' and the keep-out 'b' overlap",
            regions=[{"id": "k", "name": "a", "kind": "keep", "source": "part", "file": "region_0.npz"},
                     {"id": "o", "name": "b", "kind": "keepout", "source": "part", "file": "region_1.npz"}],
            parts=[("region_0.npz", Pos(15, -5, 0) * Box(10, 10, 4, align=LOW)),
                   ("region_1.npz", Pos(20, -5, 0) * Box(10, 10, 4, align=LOW))])
    refused("keep region 'far' lies completely outside",
            regions=[{"id": "k", "name": "far", "kind": "keep", "source": "part", "file": "region_0.npz"}],
            parts=[("region_0.npz", Pos(200, 0, 0) * Box(5, 5, 5))])


def test_flat_pads_grow_sideways_inside_the_design_space(tmp_path, bracket):
    """The shelf face stops at x = 7 where the fillet starts: the pad behind it carries over the fillet, into no keep-out."""
    job = make_job(tmp_path, bracket, supports=[{"id": "s1", "name": "bolt", "faces": [bracket["ids"]["hole"]]}], pad=1.0,
                   regions=[{"id": "o", "name": "slot", "kind": "keepout", "source": "part", "file": "region_0.npz"}],
                   parts=[("region_0.npz", Pos(5, 5, -1) * Box(10, 4, 10, align=LOW))])
    design, keep, keepout = voxel.region_solids(job, tmp_path)
    over = m3.Manifold.cube([0.4, 8, 0.4]).translate([6.4, -6, 3.5])               # beside the face, on the fillet
    assert (keep ^ over).volume() > 0.99 * over.volume()
    assert (keep - design).volume() < 1e-6 and (keep ^ keepout).volume() < 1e-6
    assert (keep ^ m3.Manifold.cube([1, 8, 0.4]).translate([4.5, -6, 3.5])).volume() < 1e-6        # by about its depth, no more


def test_keepout_on_a_boss_is_refused(tmp_path):
    V, T, F, faces = mesh(Box(20, 20, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
                          + Pos(0, 0, 4) * Cylinder(4, 6, align=(Align.CENTER, Align.CENTER, Align.MIN)))
    b = {"V": V, "T": T, "F": F, "faces": faces, "ids": {"wall": face(faces, normal=[0, 0, -1]), "shelf": face(faces, z=10)}}
    boss = next(f["id"] for f in faces if f["type"] == "CYLINDER")
    job = make_job(tmp_path, b, regions=[{"id": "o", "name": "pin", "kind": "keepout", "source": "faces", "faces": [boss]}])
    with pytest.raises(GenError, match="keep-out 'pin'.*outside of a cylinder"):
        voxel.build_problem(job, tmp_path)


# ---------------------------------------------------------------------------------------------- surface
@pytest.fixture(scope="module")
def ribbed(tmp_path_factory, bracket):
    """The bracket with a made-up density (ribs along the force path), a bolt keep-out, and the extracted body."""
    d = tmp_path_factory.mktemp("ribbed")
    ids = bracket["ids"]
    regions = [{"id": "o1", "name": "bolt", "kind": "keepout", "source": "faces", "faces": [ids["hole"]], "clearance": 1.5,
                "length": 10}]
    job = make_job(d, bracket, regions=regions, target_cells=40000, pad=1.5)
    p, meta = voxel.build_problem(job, d)
    y = p.origin[1] + (np.arange(p.active.shape[1]) + 0.5) * p.h
    density = np.where(p.active, (0.5 + 0.5 * np.cos(2 * np.pi * y / 12))[None, :, None], 0).astype(np.float32)
    density[p.solid] = 1
    target = 0.55 * meta["cells"] * p.h ** 3
    t = time.time()
    r = surface.extract(density, meta, job, d, target)
    print(f"extract: {meta['cells']} cells, {len(r['T'])} triangles, {time.time() - t:.2f} s, volume {r['volume']:.0f} of {target:.0f}, "
          f"{r['warnings']}")
    return {"job": job, "dir": d, "meta": meta, "density": density, "target": target, "r": r}


def test_surface_watertight_one_body_on_target(ribbed):
    r = ribbed["r"]
    assert watertight(r["V"], r["T"])
    assert len(r["manifold"].decompose()) == 1
    assert abs(r["volume"] / ribbed["target"] - 1) < 0.05
    assert abs(voxel.mesh_volume(r["V"], r["T"]) - r["volume"]) < 1e-3 * r["volume"]


def test_surface_interfaces_exact_and_keepout_empty(ribbed, bracket):
    r, ids = ribbed["r"], bracket["ids"]
    V, T, F = r["V"], r["T"], r["F"]

    def on(fid):
        assert (F == fid).any(), fid
        return V[np.unique(T[F == fid])]

    assert np.abs(on(ids["wall"])[:, 0]).max() < 0.01
    assert np.abs(on(ids["shelf"])[:, 2] - 4).max() < 0.01
    assert np.abs(on(ids["bottom"])[:, 2]).max() < 0.01
    hole = on(ids["hole2"])
    radius = np.hypot(hole[:, 0] - 40, hole[:, 1] - 8)
    assert radius.max() < 1.71 and radius.min() > 1.7 - 0.05                      # vertices on the circle, chords as the design's
    assert (np.abs(radius - 1.7) < 0.01).sum() >= 24
    bolt = m3.Manifold.cylinder(24, 3.19, 3.19, 96).translate([40, -8, -10])
    assert (r["manifold"] ^ bolt).volume() < 1e-6
    box = r["manifold"].bounding_box()
    assert box[0] > -1e-3 and box[2] > -1e-3 and box[3] < 50.001 and box[5] < 40.001
    assert (F == -1).any()                                                        # the free-form surface and the bolt clearance


def test_surface_stays_watertight_where_sheets_touch(tmp_path):
    """A lattice-like field makes sheets that touch in points and edges: the STL (no connectivity) must still be closed."""
    V, T, F, faces = mesh(Box(60, 20, 40, align=LOW))
    b = {"V": V, "T": T, "F": F, "faces": faces, "ids": {"wall": face(faces, normal=[-1, 0, 0]), "shelf": face(faces, normal=[1, 0, 0])}}
    job = make_job(tmp_path, b, target_cells=25000, pad=None, target={"mode": "fraction", "fraction": 0.3})
    p, meta = voxel.build_problem(job, tmp_path)
    x, y, z = np.meshgrid(*[0.3 * (p.origin[i] + (np.arange(p.active.shape[i]) + 0.5) * p.h) for i in range(3)], indexing="ij")
    gyroid = np.abs(np.sin(x) * np.cos(y) + np.sin(y) * np.cos(z) + np.sin(z) * np.cos(x))
    density = np.where(p.solid, 1.0, np.clip(1.2 - 2 * gyroid, 0, 1) * p.active).astype(np.float32)
    r = surface.extract(density, meta, job, tmp_path, 0.4 * meta["cells"] * p.h ** 3)
    surface.write_stl(tmp_path / "a.stl", r["V"], r["T"])
    assert trimesh.load(tmp_path / "a.stl").is_watertight and watertight(r["V"], r["T"])


def test_surface_load_off_the_body(ribbed, tmp_path, bracket):
    job = make_job(tmp_path, bracket, target_cells=8000, pad=0, supports=[{"id": "s1", "name": "wall", "faces": [bracket["ids"]["wall"]]}])
    p, meta = voxel.build_problem(job, tmp_path)
    x = p.origin[0] + (np.arange(p.active.shape[0]) + 0.5) * p.h
    density = np.where(p.active, (x < 5)[:, None, None], 0).astype(np.float32)        # material only in the leg: the shelf starts at x = 7
    with pytest.raises(GenError, match="load 'shelf load' is not on the body"):
        surface.extract(density, meta, job, tmp_path, 0.3 * meta["cells"] * p.h ** 3)


def test_surface_says_which_support_and_pad_are_lost(tmp_path, bracket):
    """Material only low down: the upper hole is not reached, so its pad is a loose island. Both are named."""
    ids = bracket["ids"]
    hole = next(f for f in bracket["faces"] if f["type"] == "CYLINDER" and abs(f["center"][2] - 30) < 0.5)    # in the wall
    job = make_job(tmp_path, bracket, target_cells=8000, pad=1.0,
                   supports=[{"id": "s1", "name": "floor", "faces": [ids["bottom"]]}, {"id": "s2", "name": "bolt", "faces": [hole["id"]]}],
                   loads=[{"id": "l1", "name": "shelf load", "kind": "force", "magnitude": 20, "faces": [ids["shelf"]],
                           "dir": {"mode": "vector", "vec": [0, 0, -1]}}])
    p, meta = voxel.build_problem(job, tmp_path)
    z = p.origin[2] + (np.arange(p.active.shape[2]) + 0.5) * p.h
    low = hole["center"][2] - 8
    density = np.where(p.active, (z < low)[None, None, :], 0).astype(np.float32)
    r = surface.extract(density, meta, job, tmp_path, 0.4 * meta["cells"] * p.h ** 3)
    assert any(w.startswith("the support 'bolt' is not held: ") for w in r["warnings"]), r["warnings"]
    assert "the pad behind support 'bolt' was dropped as a loose island: it is not in the finished shape" in r["warnings"]
    assert not any("'floor'" in w for w in r["warnings"]), r["warnings"]


def test_stl_preview(ribbed, tmp_path):
    r = ribbed["r"]
    surface.write_stl(tmp_path / "a.stl", r["V"], r["T"])
    tm = trimesh.load(tmp_path / "a.stl")
    assert tm.is_watertight and abs(tm.volume / r["volume"] - 1) < 1e-4
    t = time.time()
    surface.write_preview(tmp_path / "preview.bin", ribbed["density"], ribbed["meta"])
    assert time.time() - t < 1.0 and not list(tmp_path.glob("*.tmp"))
    data = (tmp_path / "preview.bin").read_bytes()
    nv, nt = struct.unpack_from("<II", data)
    assert len(data) == 8 + 12 * nv + 12 * nt and 0 < nt < 60000
    V = np.frombuffer(data, "<f4", 3 * nv, 8).reshape(-1, 3)
    T = np.frombuffer(data, "<u4", 3 * nt, 8 + 12 * nv).reshape(-1, 3)
    assert T.max() < nv and voxel.mesh_volume(V, T) > 0
    assert V.min(axis=0)[0] > -1 and V.max(axis=0)[2] < 41


def test_preview_is_coarsened(tmp_path):
    z = np.indices((90, 90, 90)).sum(axis=0) % 8 < 4
    surface.write_preview(tmp_path / "p.bin", z.astype(np.float32), {"h": 1.0, "origin": [0, 0, 0]})
    assert struct.unpack_from("<II", (tmp_path / "p.bin").read_bytes())[1] < 60000


def test_sections():
    shape = Pos(1, 2, 3) * Box(20, 10, 6, align=LOW) - Pos(6, 7, 0) * Cylinder(2, 30)
    V, T, _, _ = mesh(shape)
    cut = surface.sections(V, T, "z", [5.0, 50.0])
    assert cut[1] == {"at": 50.0, "area": 0, "outlines": []}
    outer, hole = cut[0]["outlines"]
    assert not outer["hole"] and hole["hole"] and abs(outer["area"] - 200) < 0.1
    assert np.allclose(outer["centroid"], [11, 7], atol=0.01) and np.allclose(hole["centroid"], [6, 7], atol=0.05)
    assert abs(cut[0]["area"] - (200 - np.pi * 4)) < 2.5
    y = surface.sections(V, T, "y", [3.0])[0]["outlines"]                        # [x, z]
    assert len(y) == 1 and np.allclose(y[0]["centroid"], [11, 6], atol=0.01) and abs(y[0]["area"] - 120) < 0.1
    x = surface.sections(V, T, "x", [15.0])[0]["outlines"]                       # [y, z]
    assert np.allclose(x[0]["centroid"], [7, 6], atol=0.01) and abs(x[0]["area"] - 60) < 0.1


def test_a_skin_beside_a_slope_is_not_measured_thinner_than_it_is():
    """A sloping face beside an 0.8 mm skin over a void (a fillet next to a pad): the slope has 5 mm of material under it and the
    skin's underside lies only off to its side, so no wall there is below the skin's 0.8 mm."""
    profile = [(0, 0), (20, 0), (20, 1), (7.4, 1), (7.4, 3.2), (20, 3.2), (20, 4), (7, 4), (0, 6)]
    body = m3.CrossSection([profile]).extrude(12).refine_to_length(1.0)
    V, T = voxel.mesh_of(body)
    count = int(body.surface_area() / 0.115)                       # samples 0.34 mm apart, as on a bracket-sized part
    points, thick = check.wall_samples(V, T, count)
    assert check.thinnest_wall(points, thick, check.patch_count(V, T, points))[0] > 0.795


def test_short_edges_collapse_without_pinching_rims(capsys):
    """Two upright edges 0.0003 mm apart must not be merged into one with four faces, but points that are one in float32 still have to go."""
    import manifold3d as m3
    from server.gen.worker import collapse_short_edges

    def closed(V, T):                                               # as the STL holds it
        same = np.unique(V.astype(np.float32), axis=0, return_inverse=True)[1].reshape(-1)[T]
        return len(T) and (np.unique(np.sort(same[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1), axis=0, return_counts=True)[1] == 2).all()

    outer, hole = [(0, 5), (3, 0), (10, 0), (10, 10), (3, 10)], [(3e-4, 5), (4, 6), (5, 5), (4, 4)]
    m = (m3.CrossSection([outer]) - m3.CrossSection([hole[::-1]])).extrude(5).to_mesh64()
    V, T = np.asarray(m.vert_properties)[:, :3], np.asarray(m.tri_verts).astype(np.int32)
    a = int(np.argmin(np.abs(V - [10, 0, 0]).sum(1)))              # split one edge at `a` a hair away from it
    b = next(int(t[(list(t).index(a) + 1) % 3]) for t in T if a in t)
    V = np.vstack([V, V[a] + (V[b] - V[a]) * 1e-9])
    out = []
    for t in T.tolist():
        if a in t and b in t:
            out += [[len(V) - 1 if v == a else v for v in t], [len(V) - 1 if v == b else v for v in t]]
        else:
            out.append(t)
    T = np.array(out, np.int32)
    assert not closed(V, T)
    V2, T2, F2 = collapse_short_edges(V, T, np.arange(len(T)))
    assert len(F2) == len(T2) and closed(V2, T2) and "could not" not in capsys.readouterr().out
    assert np.abs(V2 - [0, 5, 0]).sum(1).min() < 1e-9 and np.abs(V2 - [3e-4, 5, 0]).sum(1).min() < 1e-9        # both rims are still there
