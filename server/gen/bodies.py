"""Geometry jobs on whole bodies, run inside the sandbox (server.gen.worker stages body, match, sections). Units: mm.

body      the shape to check that did not come out of the optimiser: the full design space minus the keep-outs, or a re-modelled
          part. Its surface is refined (the check reads stresses at surface vertices, and a CAD tessellation has vertices only at
          corners) and each triangle gets the design face it lies on (or -1). Writes body.npz (V, T, F).
match     how much of every supported or loaded design face a re-modelled part still has (by position and normal, not face ids).
sections  closed outlines of a result across one axis.
"""
import json
import math
from pathlib import Path

import numpy as np

from . import surface, voxel

MATCH_TOL = 0.25                # mm: a re-modelled face this close to the design face is the same face
MATCH_COS = math.cos(math.radians(30))
MAX_REFINED = 1_500_000         # triangles


def request(rundir, name):
    return json.loads((Path(rundir) / name).read_text())


def body(rundir):
    """body.json: {source: "full"} or {source: "part", file: npz with V, T}. -> (V, T, F)"""
    rundir = Path(rundir)
    job, req = request(rundir, "job.json"), request(rundir, "body.json")
    Vd, Td, Fd, _ = voxel.load_design(job, rundir)
    try:
        h = float(request(rundir, "prep.json")["cell_mm"])
    except (OSError, ValueError, KeyError):
        h = voxel.grid_of(job, Vd, Td)[0]
    if req["source"] == "full":
        design, _, keepout = voxel.region_solids(job, rundir)
        man = design if keepout is None else design - keepout
        if man.is_empty():
            raise voxel.GenError("the keep-outs cover the whole design space")
        tol = surface.FACE_TOL
    else:
        with np.load(rundir / req["file"]) as z:
            man = voxel.manifold_of(z["V"], z["T"], "the part to verify")
        tol = MATCH_TOL
    V, T = voxel.mesh_of(man)
    area = float(np.linalg.norm(voxel.tri_geometry(V, T)[1], axis=1).sum())
    length = max(1.5 * h, math.sqrt(4 * area / MAX_REFINED))
    V, T = voxel.mesh_of(man.refine_to_length(length))
    F = surface.map_faces(V, T, Vd, Td, Fd, tol=tol)
    return V, T, F


def coverage(dV, dT, dF, face, V, T, tol=MATCH_TOL):
    """The part of design face `face` (0..1, by area) that has surface of (V, T) within tol, facing the same way."""
    tri = dT[np.asarray(dF) == face]
    if not len(tri):
        return 0.0
    total = float(np.linalg.norm(voxel.tri_geometry(dV, tri)[1], axis=1).sum())
    cen, av = voxel._subdivide(np.asarray(dV, float)[tri], max(math.sqrt(total) / 40, 2 * tol))
    area = np.linalg.norm(av, axis=1)
    pi, ti, _ = voxel.near_triangles(cen, V, T, tol)
    _, pav = voxel.tri_geometry(V, T)
    n = av / np.maximum(area, 1e-20)[:, None]
    pn = pav / np.maximum(np.linalg.norm(pav, axis=1), 1e-20)[:, None]
    hit = np.unique(pi[np.einsum("ij,ij->i", n[pi], pn[ti]) > MATCH_COS])
    return float(area[hit].sum() / max(area.sum(), 1e-20))


def match(rundir):
    """match.json: {design, faces, part: npz, items: [{name, faces: [ids]}]} -> [{name, face, covered}]"""
    rundir = Path(rundir)
    req = request(rundir, "match.json")
    dV, dT, dF, _ = voxel.load_design(req, rundir)
    with np.load(rundir / req["part"]) as z:
        V, T = voxel.weld(z["V"], z["T"])
    voxel.manifold_of(V, T, "the part to verify")
    return [{"name": it["name"], "face": f, "covered": round(coverage(dV, dT, dF, f, V, T), 4)}
            for it in req["items"] for f in it["faces"]]


def sections(rundir):
    """sections.json request: {axis, at: [..] | null, count} on result.npz -> {axis, u, v, range, sections}."""
    rundir = Path(rundir)
    req = request(rundir, "request.json")
    with np.load(rundir / "result.npz") as z:
        V, T = np.asarray(z["V"], float), np.asarray(z["T"], np.int64)
    k = "xyz".index(req["axis"])
    lo, hi = float(V[:, k].min()), float(V[:, k].max())
    at = req.get("at") or [round(lo + (i + 0.5) * (hi - lo) / req["count"], 4) for i in range(req["count"])]
    u, v = [c for c in "xyz" if c != req["axis"]]
    return {"axis": req["axis"], "u": u, "v": v, "range": [round(lo, 3), round(hi, 3)],
            "sections": surface.sections(V, T, req["axis"], at)}
