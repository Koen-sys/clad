"""Sandboxed entry point of generative design: python -m server.gen.worker <stage> <rundir>.

Stages: optimize   prepare + optimise + smooth: job.json and the npz inputs -> density.npz, result.npz (V, T, F),
                   result.stl, preview.bin, prep.json
        voxelcheck voxel FEA of the body in check_in.npz for every load case -> case_<i>.bin, results.json
        body | match | sections   see bodies.py
Stdout: "P {json}" progress (stage, iteration, max_iter, compliance, volume, change), "ERROR: text" = readable failure,
other lines are the log. Units mm, N, MPa; arrays are indexed [x, y, z].

preview.bin: little-endian u32 V, u32 T, f32[3V], u32[3T]; written to a temporary name and renamed.
"""
import os
import sys

_THREADS = os.environ.get("CLAD_GEN_THREADS", "4")             # before numpy loads its BLAS
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, _THREADS)

import json  # noqa: E402
import resource  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402

PREVIEW_EVERY = 2.0


def progress(**d):
    print("P " + json.dumps(d, separators=(",", ":")), flush=True)


def _num(x):
    import numpy as np
    if x is None:
        return None
    if isinstance(x, (list, tuple)):
        x = sum(x)
    x = float(x)
    return float(f"{x:.6g}") if np.isfinite(x) else None


def collapse_short_edges(V, T, F, shortest=5e-4):
    """STL holds float32: two vertices a fraction of a micrometre apart become one there and the shell is no longer watertight.
    Collapse edges shorter than `shortest` mm here, so that the STL, the check and the preview all see the same closed body.
    Where that would pinch two rims together, shorter limits are tried. -> (V, T, F), unchanged when no limit gives a closed surface"""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    e = T[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    length = np.linalg.norm(V[e[:, 0]] - V[e[:, 1]], axis=1)
    for limit in (shortest, shortest / 5, shortest / 25):
        short = e[length < limit]
        _, label = connected_components(coo_matrix((np.ones(len(short), np.int8), (short[:, 0], short[:, 1])), shape=(len(V), len(V))),
                                        directed=False)
        _, first = np.unique(label, return_index=True)             # one original vertex per group
        _, first32, same = np.unique(V[first].astype(np.float32), axis=0, return_index=True, return_inverse=True)     # one place in the STL
        first, T2 = first[first32], same.reshape(-1)[label][T]
        keep = (T2[:, 0] != T2[:, 1]) & (T2[:, 1] != T2[:, 2]) & (T2[:, 2] != T2[:, 0])
        T2, F2 = T2[keep], F[keep]
        # a sliver folded flat leaves two triangles on the same three vertices with nothing between them: drop both
        _, twin, count = np.unique(np.sort(T2, axis=1), axis=0, return_inverse=True, return_counts=True)
        lone = count[twin.reshape(-1)] != 2
        T2, F2 = T2[lone], F2[lone]
        edges = np.sort(T2[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
        if len(T2) and (np.unique(edges, axis=0, return_counts=True)[1] == 2).all():
            used, T3 = np.unique(T2, return_inverse=True)
            return V[first][used], T3.reshape(-1, 3).astype(T.dtype), F2
    print("warning: the surface has very short edges that could not be collapsed")
    return V, T, F


def write_mesh_preview(path, V, T):
    """The final shape in the preview layout."""
    import numpy as np
    tmp = Path(str(path) + ".tmp")
    tmp.write_bytes(np.array([len(V), len(T)], "<u4").tobytes() + np.asarray(V, "<f4").tobytes() + np.asarray(T, "<u4").tobytes())
    os.replace(tmp, path)


def optimize(rundir):
    import numpy as np

    from . import surface, voxel
    from .engines import get_engine
    job = json.loads((rundir / "job.json").read_text())
    st = job["settings"]
    progress(stage="preparing", iteration=0, max_iter=st["max_iter"])
    t0 = time.time()
    problem, meta = voxel.build_problem(job, rundir)
    for w in meta.get("warnings") or []:
        print("warning: " + w)
    h = float(meta["h"])
    print(f"grid {'x'.join(str(s) for s in problem.active.shape)}, cell {h:.2f} mm, {int(problem.active.sum())} active cells "
          f"({int(problem.solid.sum())} solid), target volume fraction {problem.volfrac:.3f}")
    if job.get("start") and (rundir / job["start"]).is_file():
        with np.load(rundir / job["start"]) as z:
            if z["density"].shape == problem.active.shape:
                problem.start = z["density"]
    engine = get_engine()
    ok, msg = engine.available()
    if not ok:
        raise voxel.GenError(f"the solver is not available: {msg}")
    engine.check(problem)
    need = engine.estimate_mb(problem)
    if need > job["mem_mb"]:
        raise voxel.GenError(f"this needs about {need} MB (limit {job['mem_mb']} MB): use a coarser quality")
    print(f"prepared in {time.time() - t0:.1f} s")
    progress(stage="optimizing", iteration=0, max_iter=problem.max_iter)
    last = [0.0]

    def on_iteration(d):
        progress(stage="optimizing", iteration=int(d["iteration"]), max_iter=int(d.get("max_iter") or problem.max_iter),
                 compliance=_num(d.get("compliance")), volume=_num(d.get("volume")), change=_num(d.get("change")))
        dens = d.get("density")
        if dens is not None and time.time() - last[0] >= PREVIEW_EVERY:
            try:
                surface.write_preview(rundir / "preview.bin", dens, meta)
            except Exception as ex:                             # the live picture must never stop a run
                print(f"preview skipped: {ex}")
            last[0] = time.time()

    t0 = time.time()
    out = engine.optimize(problem, on_iteration)
    print(f"optimised: {out.iterations} iterations, {'converged' if out.converged else 'stopped at the limit'}, "
          f"{time.time() - t0:.1f} s")
    np.savez_compressed(rundir / "density.npz", density=np.asarray(out.density, np.float32), h=h,
                        origin=np.asarray(meta["origin"], float))
    progress(stage="smoothing")
    t0 = time.time()
    res = surface.extract(out.density, meta, job, rundir, float(meta["target_volume"]))          # of the exact design space
    V, T, F = np.asarray(res["V"], np.float64), np.asarray(res["T"], np.int32), np.asarray(res["F"], np.int32)
    if not len(T):
        raise voxel.GenError("the result is empty: raise the volume target")
    V, T, F = collapse_short_edges(V, T, F)
    np.savez_compressed(rundir / "result.npz", V=V, T=T, F=F)
    surface.write_stl(rundir / "result.stl", V, T)
    write_mesh_preview(rundir / "preview.bin", V, T)
    print(f"surface: {len(T)} triangles, {res['volume']:.6g} mm3, {time.time() - t0:.1f} s")
    warnings = list(dict.fromkeys(list(meta.get("warnings") or []) + list(res.get("warnings") or [])))
    for w in res.get("warnings") or []:
        print("warning: " + w)
    (rundir / "prep.json").write_text(json.dumps({
        "cells": int(problem.active.sum()), "solid_cells": int(problem.solid.sum()), "cell_mm": round(h, 5),
        "shape": list(problem.active.shape), "min_member": round(float(meta.get("min_member") or 0), 4),
        "pad": round(float(meta.get("pad") or 0), 4), "volfrac": round(float(problem.volfrac), 5), "iterations": int(out.iterations),
        "converged": bool(out.converged), "compliance": [_num(c) for c in out.compliance][-300:], "warnings": warnings}))


def voxelcheck(rundir):
    from . import check
    progress(stage="checking")
    check.voxel_check(rundir, json.loads((rundir / "job.json").read_text()))


def body(rundir):
    """A body that did not come out of the optimiser (bodies.py): body.npz, and the result files when it is the run's shape."""
    import numpy as np

    from . import bodies, surface, voxel
    progress(stage="preparing")
    V, T, F = bodies.body(rundir)
    V, T, F = collapse_short_edges(V, T, F)
    np.savez_compressed(rundir / "body.npz", V=V, T=T, F=F)
    if bodies.request(rundir, "body.json")["source"] == "part":
        np.savez_compressed(rundir / "result.npz", V=V, T=T, F=F)
        surface.write_stl(rundir / "result.stl", V, T)
        write_mesh_preview(rundir / "preview.bin", V, T)
    print(f"body: {len(T)} triangles, {abs(voxel.mesh_volume(V, T)):.6g} mm3")


def match(rundir):
    from . import bodies
    (rundir / "matched.json").write_text(json.dumps(bodies.match(rundir)))


def sections(rundir):
    from . import bodies
    (rundir / "sections.json").write_text(json.dumps(bodies.sections(rundir), separators=(",", ":")))


STAGES = {"optimize": optimize, "voxelcheck": voxelcheck, "body": body, "match": match, "sections": sections}


def main(argv):
    if len(argv) != 3 or argv[1] not in STAGES:
        print(f"usage: python -m server.gen.worker {'|'.join(STAGES)} <rundir>", file=sys.stderr)
        return 2
    try:
        STAGES[argv[1]](Path(argv[2]))
        print(f"{argv[1]}: peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB", flush=True)
    except MemoryError:
        print("ERROR: ran out of memory, use a coarser quality", flush=True)
        return 1
    except Exception as ex:
        if type(ex).__name__ in ("GenError", "EngineError"):
            print(f"ERROR: {' '.join(str(ex).split())}", flush=True)
            return 1
        traceback.print_exc()
        print(f"ERROR: internal error: {type(ex).__name__}: {' '.join(str(ex).split())[:200]}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
