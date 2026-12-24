"""Clad build worker. Runs in a separate process with resource limits.

usage: python -m server.worker <part.py> <outdir> <printer.json>

Executes part.py, finds the resulting shape, and writes into outdir:
  part.step, part.brep, part.stl, part.3mf  - exports (brep is used by server.measure)
  mesh.json                      - per-face triangles + metadata, edges, vertices (viewer + anchoring)
  report.json                    - printability checks
  result.json                    - {"ok": bool, "error": str|None, "stats": {...}}
"""
import json
import math
import runpy
import sys
import traceback
from pathlib import Path

import numpy as np

LIN_TOL = 0.05      # mm, tessellation chordal tolerance
ANG_TOL = 0.2       # rad


def r3(v):
    return [round(float(v.X), 4), round(float(v.Y), 4), round(float(v.Z), 4)]


def find_shape(ns):
    from build123d import Shape, Compound, BuildPart
    for key in ("part", "result", "model", "shape"):
        obj = ns.get(key)
        if isinstance(obj, BuildPart):
            return obj.part
        if isinstance(obj, Shape):
            return obj
    cands = [v.part if isinstance(v, BuildPart) else v for v in ns.values()
             if isinstance(v, (Shape, BuildPart))]
    cands = [c for c in cands if c is not None and c.volume > 0]
    if not cands:
        raise RuntimeError("part.py must define a variable `part` (a build123d Part/Solid/BuildPart)")
    return max(cands, key=lambda c: c.volume)


def face_meta(i, f):
    from build123d import GeomType
    gt = f.geom_type.name if hasattr(f.geom_type, "name") else str(f.geom_type)
    c = f.center()
    try:
        n = f.normal_at(c)
    except Exception:
        n = None
    bb = f.bounding_box()
    m = {"id": i, "type": gt, "area": round(float(f.area), 4), "center": r3(c),
         "normal": r3(n) if n is not None else None,
         "bbox": [r3(bb.min), r3(bb.max)]}
    if f.geom_type in (GeomType.CYLINDER, GeomType.CONE, GeomType.SPHERE, GeomType.TORUS):
        try:
            m["radius"] = round(float(f.radius), 4)
        except Exception:
            pass
    if f.geom_type == GeomType.CYLINDER:
        try:
            ax = f.axis_of_rotation
            p, d = ax.position, ax.direction
            m["axis"] = {"origin": r3(p), "dir": r3(d)}
            # concave (hole) if normal points toward the axis
            v = c - p
            radial = v - d * v.dot(d)
            m["concave"] = bool(n is not None and radial.length > 1e-9 and n.dot(radial) < 0)
            # a full 360° cylinder (closed circular edge) is a hole/boss, otherwise a fillet/arc
            m["full"] = any(e.is_closed for e in f.edges())
        except Exception:
            pass
    if f.geom_type == GeomType.CONE:
        try:
            ax = f.axis_of_rotation
            m["axis"] = {"origin": r3(ax.position), "dir": r3(ax.direction)}      # mates: conical faces mate on their axis
        except Exception:
            pass
    return m


def edge_meta(i, e):
    from build123d import GeomType
    gt = e.geom_type.name if hasattr(e.geom_type, "name") else str(e.geom_type)
    L = float(e.length)
    n = 2 if e.geom_type == GeomType.LINE else int(min(200, max(12, L / 0.5)))
    pts = e.positions([k / (n - 1) for k in range(n)])
    m = {"id": i, "type": gt, "length": round(L, 4), "points": [r3(p) for p in pts],
         "start": r3(pts[0]), "end": r3(pts[-1])}
    if e.geom_type == GeomType.CIRCLE:
        try:
            m["radius"] = round(float(e.radius), 4)
            m["center"] = r3(e.arc_center)
        except Exception:
            pass
    return m


def tessellate(shape):
    faces = shape.faces()
    positions, indices, ranges, metas = [], [], [], []
    vofs = 0
    for i, f in enumerate(faces):
        verts, tris = f.tessellate(LIN_TOL, ANG_TOL)
        start = len(indices) // 3
        positions.extend(c for v in verts for c in (round(v.X, 5), round(v.Y, 5), round(v.Z, 5)))
        indices.extend(vofs + k for t in tris for k in t)
        vofs += len(verts)
        ranges.append([start, len(tris)])
        metas.append(face_meta(i, f))
    edges = [edge_meta(i, e) for i, e in enumerate(shape.edges())]
    verts = [{"id": i, "pos": r3(v.center())} for i, v in enumerate(shape.vertices())]
    return faces, {"positions": positions, "indices": indices, "faceRanges": ranges,
                   "faces": metas, "edges": edges, "vertices": verts}


# ---------------------------------------------------------------- printability
def printability(shape, faces, mesh, printer, stl_path):
    import trimesh
    nozzle = float(printer.get("nozzle", 0.4))
    vol = printer.get("build_volume", [220, 220, 250])
    overhang_deg = float(printer.get("max_overhang_deg", 45))
    checks = []

    def add(cid, level, title, detail, anchors=None):
        checks.append({"id": cid, "level": level, "title": title, "detail": detail,
                       "anchors": anchors or []})

    bb = shape.bounding_box()
    size = [bb.size.X, bb.size.Y, bb.size.Z]
    # XY may be rotated on the bed, Z is fixed by print orientation
    fits = all(s <= v for s, v in zip(sorted(size[:2]), sorted(vol[:2]))) and size[2] <= vol[2]
    add("build_volume", "ok" if fits else "error", "Fits build volume" if fits else "Too big for build volume",
        f"Part {size[0]:.1f} × {size[1]:.1f} × {size[2]:.1f} mm, printer {vol[0]} × {vol[1]} × {vol[2]} mm")

    tm = trimesh.load_mesh(stl_path)
    valid = bool(shape.is_valid) and bool(tm.is_watertight)
    add("watertight", "ok" if valid else "error",
        "Solid is valid and watertight" if valid else "Mesh is not watertight / solid invalid",
        f"BREP valid: {shape.is_valid}, watertight: {tm.is_watertight}, bodies: {len(shape.solids())}")

    # Overhangs: downward-facing area steeper than the limit, excluding the bed contact layer.
    zmin = bb.min.Z
    limit = -math.cos(math.radians(90 - overhang_deg))  # normal.z below this = overhang
    over_faces = []
    fn = tm.face_normals
    tri_z = tm.triangles[:, :, 2].min(axis=1)
    mask = (fn[:, 2] < limit) & (tri_z > zmin + 0.05)
    over_area = float(tm.area_faces[mask].sum())
    # map overhang to BREP faces via the per-face tessellation (normal check per face triangles)
    pos = np.array(mesh["positions"], dtype=float).reshape(-1, 3)
    idx = np.array(mesh["indices"], dtype=np.int64).reshape(-1, 3)
    tri = pos[idx]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ar = np.linalg.norm(nrm, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        nz = nrm[:, 2] / np.where(ar == 0, 1, ar)
    lowz = tri[:, :, 2].min(axis=1)
    tri_over = (nz < limit) & (lowz > zmin + 0.05) & (ar > 0)
    overhang_tris = np.nonzero(tri_over)[0].tolist()
    for fid, (start, count) in enumerate(mesh["faceRanges"]):
        sel = tri_over[start:start + count]
        a = float(ar[start:start + count][sel].sum() / 2)
        if a > 0.5:
            over_faces.append({"face": fid, "area": round(a, 2)})
    over_faces.sort(key=lambda x: -x["area"])
    lvl = "ok" if over_area < 1 else ("warn" if over_area < 0.05 * tm.area else "error")
    add("overhang", lvl, "No significant overhangs" if lvl == "ok" else f"Overhangs > {overhang_deg:.0f}°",
        f"{over_area:.1f} mm² of downward surface steeper than {overhang_deg:.0f}° (needs supports or re-orientation)",
        [{"kind": "face", "id": f["face"], "note": f"{f['area']} mm² overhang"} for f in over_faces[:8]])

    # Minimum wall thickness: cast rays inward from sample points.
    min_wall = 2 * nozzle
    thin = []
    try:
        n_samples = min(3000, max(400, int(tm.area / 4)))
        pts, fidx = trimesh.sample.sample_surface_even(tm, n_samples, seed=1) if hasattr(trimesh.sample, "sample_surface_even") else trimesh.sample.sample_surface(tm, n_samples)
        dirs = -tm.face_normals[fidx]
        origins = pts + dirs * 1e-3
        locs, ray_i, _ = tm.ray.intersects_location(origins, dirs, multiple_hits=False)
        d = np.full(len(pts), np.inf)
        d[ray_i] = np.linalg.norm(locs - origins[ray_i], axis=1)
        thin_i = np.nonzero(d < min_wall)[0]
        # cluster thin points to BREP faces
        by_face = {}
        for k in thin_i:
            fid = nearest_face(faces, pts[k])
            if fid is None:
                continue
            e = by_face.setdefault(fid, {"face": fid, "min": 1e9, "point": None, "n": 0})
            e["n"] += 1
            if d[k] < e["min"]:
                e["min"], e["point"] = float(d[k]), [round(float(x), 3) for x in pts[k]]
        thin = sorted(by_face.values(), key=lambda e: e["min"])
        lvl = "ok" if not thin else ("error" if thin[0]["min"] < nozzle else "warn")
        add("min_wall", lvl,
            f"Walls ≥ {min_wall:.1f} mm" if not thin else f"Thin walls (< {min_wall:.1f} mm = 2× nozzle)",
            "No thin regions found" if not thin else
            f"Thinnest {thin[0]['min']:.2f} mm, {len(thin)} face(s) affected",
            [{"kind": "point", "id": t["face"], "point": t["point"],
              "note": f"{t['min']:.2f} mm wall"} for t in thin[:8]])
    except Exception as ex:  # ray engine issues shouldn't fail the build
        add("min_wall", "info", "Wall thickness not checked", str(ex))

    # Small features & holes
    from build123d import GeomType
    holes, tiny = [], []
    for m in mesh["faces"]:
        if m["type"] == "CYLINDER" and m.get("concave") and m.get("full") and "radius" in m:
            holes.append(m)
            if m["radius"] * 2 < 2 * nozzle:
                tiny.append(m)
    short_edges = [e for e in mesh["edges"] if e["length"] < nozzle]
    if tiny or short_edges:
        add("small_features", "warn", "Features below printer resolution",
            f"{len(tiny)} hole(s) under {2*nozzle:.1f} mm Ø, {len(short_edges)} edge(s) shorter than nozzle ({nozzle} mm)",
            [{"kind": "face", "id": m["id"], "note": f"Ø{2*m['radius']:.2f} mm"} for m in tiny[:8]] +
            [{"kind": "edge", "id": e["id"], "note": f"{e['length']:.2f} mm edge"} for e in short_edges[:8]])
    else:
        add("small_features", "ok", "No features below printer resolution", "")
    if holes:
        diam = sorted({round(2 * h["radius"], 2) for h in holes})
        add("hole_clearance", "info", f"{len(holes)} hole(s): Ø " + ", ".join(f"{d:g}" for d in diam) + " mm",
            "FDM holes typically print ~0.1–0.2 mm undersized; add clearance for bolts/pins (e.g. M3 → Ø3.3–3.4).",
            [{"kind": "face", "id": h["id"], "note": f"Ø{2*h['radius']:g} mm"} for h in holes[:12]])

    return {"printer": printer, "checks": checks, "overhangTris": overhang_tris,
            "stats": {"volume_mm3": round(float(shape.volume), 2), "area_mm2": round(float(shape.area), 2),
                      "size_mm": [round(s, 3) for s in size],
                      "bbox_mm": [r3(bb.min), r3(bb.max)],
                      "mass_g": round(float(shape.volume) / 1000 * float(printer.get("density", 1.24)), 2),
                      "faces": len(mesh["faces"]), "edges": len(mesh["edges"]),
                      "triangles": len(mesh["indices"]) // 3}}


_face_cache = {}


def nearest_face(faces, p):
    from build123d import Vector
    v = Vector(*map(float, p))
    best, bd = None, 1e9
    for i, f in enumerate(faces):
        bb = _face_cache.get(i)
        if bb is None:
            bb = _face_cache[i] = f.bounding_box()
        if not (bb.min.X - .1 <= v.X <= bb.max.X + .1 and bb.min.Y - .1 <= v.Y <= bb.max.Y + .1
                and bb.min.Z - .1 <= v.Z <= bb.max.Z + .1):
            continue
        d = f.distance_to(v)
        if d < bd:
            best, bd = i, d
            if d < 1e-4:
                break
    return best


def inspect_step(path):
    """usage: python -m server.worker --inspect file.step  -> one JSON line {ok, solids, faces} or {ok: false, error}"""
    try:
        from build123d import import_step
        shape = import_step(path)
        solids = shape.solids()
        if not solids:
            print(json.dumps({"ok": False, "error": "no solids found in the STEP file"}))
        else:
            def bb(sh):
                b = sh.bounding_box()
                return [[round(b.min.X, 6), round(b.min.Y, 6), round(b.min.Z, 6)], [round(b.max.X, 6), round(b.max.Y, 6), round(b.max.Z, 6)]]
            print(json.dumps({"ok": True, "solids": len(solids), "faces": [len(s.faces()) for s in solids],
                              "bboxes": [bb(s) for s in solids], "bbox": bb(shape)}))
    except BaseException as ex:
        print(json.dumps({"ok": False, "error": f"not a valid STEP file ({str(ex)[:200]})"}))


def main():
    if sys.argv[1] == "--inspect":
        return inspect_step(sys.argv[2])
    part_py, outdir, printer_json = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    outdir.mkdir(parents=True, exist_ok=True)
    printer = json.loads(Path(printer_json).read_text())
    result = {"ok": False, "error": None}
    try:
        from server import libruntime              # library("slug") for part code (contract 13)
        from server import springs_runtime         # flex() / compression_spring() (contract 18)
        flex = springs_runtime.Flex(Path(part_py).resolve().parent)
        from server import threads_runtime         # cosmetic_thread() (contract 22)
        threads = threads_runtime.Threads()
        ns = runpy.run_path(part_py, init_globals={**libruntime.init_globals(part_py), **flex.globals(), **threads.globals()},
                            run_name="__clad__")
        shape = find_shape(ns)
        length_build = flex.request is not None     # a compressed shape of an already built version: viewer/check geometry only
        print("@@stage exporting", flush=True)      # progress lines for the live activity UI (server/activity.py)
        from build123d import export_step, export_stl, Mesher
        if not length_build:
            export_step(shape, str(outdir / "part.step"))
        try:
            from build123d import export_brep
            export_brep(shape, str(outdir / "part.brep"))
        except Exception as ex:
            print("brep export failed:", ex, file=sys.stderr)
        # a spring's sweep at the usual tolerances is ~350k triangles and slow everywhere: coarser for flexible parts
        lin, ang = (0.02, 0.3) if flex.spec else (0.01, 0.1)
        export_stl(shape, str(outdir / "part.stl"), tolerance=lin, angular_tolerance=ang)
        if not length_build:
            try:
                m = Mesher()
                m.add_shape(shape, linear_deflection=lin, angular_deflection=ang)
                m.write(str(outdir / "part.3mf"))
            except Exception as ex:
                print("3mf export failed:", ex, file=sys.stderr)
        print("@@stage meshing", flush=True)
        faces, mesh = tessellate(shape)
        threads.apply(mesh)
        (outdir / "mesh.json").write_text(json.dumps(mesh, separators=(",", ":")))
        if flex.spec:
            flex.check(mesh["positions"])
        if length_build:
            result.update(ok=True, stats={})
        else:
            print("@@stage checks", flush=True)
            report = printability(shape, faces, mesh, printer, str(outdir / "part.stl"))
            (outdir / "report.json").write_text(json.dumps(report, separators=(",", ":")))
            result.update(ok=True, stats={**report["stats"], **({"flex": flex.spec} if flex.spec else {})})
    except BaseException:
        result["error"] = traceback.format_exc(limit=8)
    (outdir / "result.json").write_text(json.dumps(result))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
