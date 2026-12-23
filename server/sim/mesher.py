"""Meshing worker (runs sandboxed: python -m server.sim.mesher <rundir>).

Reads  <rundir>/job.json:
  {"bodies": [{"brep", "faces", "matrix" (4x4 world transform or null), "id"}], "contacts": [{"a","b","fa","fb"}],
   "mode": "fragment"|"tie", "size": h or null, "level": "coarse|medium|fine", "max_dof": int}
and writes <rundir>/mesh.npz (nodes, tets (gmsh order, 10 nodes), tet_body, tri6 boundary triangles of every body, tri_face
(Clad face index of that body or -1), tri_body, tri_normal (outward of that body), tri_tet (owner tetrahedron), tri_sface
(CalculiX face number 1..4 of the owner)) and <rundir>/mesh_info.json. Prints progress lines; exit code 1 and an
"ERROR: ..." line on failure.

Several bodies (contract 12): the default is ONE conforming mesh: the placed bodies are fused with an OCC `fragment`, so
touching faces share their nodes (bonded contact needs no equations at all). The Clad faces of every body are tracked through
the fragment (the faces are fed to it too, the output map says which pieces came from which face). When an enabled contact
did not become conforming (small gaps, imprecise STEP), or mode is "tie", every body is meshed on its own and the solver ties
the contact surfaces with CalculiX `*TIE`. Overlapping volumes (allow_interference) belong to the body listed first.

Clad face indices are NOT assumed to equal gmsh surface tags: every gmsh surface is matched to a Clad face by centre of mass,
area, bounding box and type (greedy, best pair first).
"""
import json
import math
import sys
from pathlib import Path

import numpy as np

from .estimate import LEVELS, TET_VOL, auto_size, est_dof, est_tets  # noqa: E402,F401
GMSH_TYPES = {"plane": "PLANE", "cylinder": "CYLINDER", "cone": "CONE", "sphere": "SPHERE", "torus": "TORUS"}


def say(msg):
    print(msg, flush=True)


def fail(msg):
    print(f"ERROR: {msg}", flush=True)
    sys.exit(1)


def match_faces(gmsh, clad_faces, diag, tags=None):
    """gmsh surface tag -> Clad face id (for the surfaces `tags`, default all). Returns (map, info)."""
    surf = []
    for t in (tags if tags is not None else [t for d, t in gmsh.model.getEntities(2)]):
        c = gmsh.model.occ.getCenterOfMass(2, t)
        a = gmsh.model.occ.getMass(2, t)
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(2, t)
        surf.append((t, np.array(c), a, np.array([x0, y0, z0, x1, y1, z1]), gmsh.model.getType(2, t).lower()))
    pairs = []
    for t, c, a, bb, ty in surf:
        for f in clad_faces:
            fb = np.array(f["bbox"][0] + f["bbox"][1])
            # the bounding box is exact for cylinders and planes, the centre of mass is not defined the same way by both
            # kernels for every surface (partial cylinders): the box leads, centre and area refine
            cost = (np.abs(bb - fb).max() / diag * 8
                    + np.linalg.norm(c - np.array(f["center"])) / diag * 2
                    + abs(math.log(max(a, 1e-9) / max(f["area"], 1e-9))) * 3
                    + (0.0 if GMSH_TYPES.get(ty.split()[0], "") == f["type"] or ty.split()[0] not in GMSH_TYPES else 0.15))
            pairs.append((cost, t, f["id"]))
    pairs.sort()
    used_s, used_f, out, worst = set(), set(), {}, 0.0
    for cost, t, fid in pairs:
        if t in used_s or fid in used_f:
            continue
        if cost > 0.6:
            break
        out[t] = fid
        used_s.add(t)
        used_f.add(fid)
        worst = max(worst, cost)
    return out, {"surfaces": len(surf), "matched": len(out), "worst_cost": round(worst, 4),
                 "unmatched_surfaces": [t for t, *_ in surf if t not in out]}


def keys(a, b, c):
    s = np.sort(np.stack([a, b, c], axis=1), axis=1)
    return (s[:, 0] << 42) | (s[:, 1] << 21) | s[:, 2]


# face number of a tetrahedron in CalculiX (S1: 1-2-3, S2: 1-4-2, S3: 2-4-3, S4: 3-4-1) for my key order below
FACE_KEYS = ((0, 1, 2, 1), (0, 1, 3, 2), (0, 2, 3, 4), (1, 2, 3, 3))


def owners(nodes, tets, tri6, tet_ids):
    """For boundary triangles tri6 of the tetrahedra tet_ids: (global owner tet, ccx face number, outward normal)."""
    t4 = tets[tet_ids][:, :4]
    fk = np.concatenate([keys(t4[:, a], t4[:, b], t4[:, c]) for a, b, c, _ in FACE_KEYS])
    fnum = np.concatenate([np.full(len(t4), n, dtype=np.int32) for *_, n in FACE_KEYS])
    ordr = np.argsort(fk, kind="stable")
    fks = fk[ordr]
    tk = keys(tri6[:, 0], tri6[:, 1], tri6[:, 2])
    pos = np.minimum(np.searchsorted(fks, tk), len(fks) - 1)
    if not (fks[pos] == tk).all():
        fail("internal error: boundary triangle without a tetrahedron")
    row = ordr[pos]
    owner_local = row % len(t4)
    cen = nodes[t4[owner_local]].mean(axis=1)
    p0, p1, p2 = nodes[tri6[:, 0]], nodes[tri6[:, 1]], nodes[tri6[:, 2]]
    nrm = np.cross(p1 - p0, p2 - p0)
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-30)
    nrm[((p0 - cen) * nrm).sum(axis=1) < 0] *= -1
    return tet_ids[owner_local], fnum[row], nrm


HOLE_R = 5.0                                      # mm: screw and insert holes up to M8 with their countersinks


def fill_holes(gmsh, b, faces, vols, surfs, diag, size):
    """Vibration: remove screw holes (concave cylinders, small against the element size) before meshing; a hundred of them make most of
    the mesh and hardly change stiffness. Faces in use (b["keep"]) stay. Returns (volumes, surfaces, volume change in %, holes); None: nothing to fill, the
    shape is untouched; False: a face in use would be lost or the kernel failed, import the shape again."""
    by, keep = {f["id"]: f for f in faces}, set(b.get("keep") or [])
    smap, _ = match_faces(gmsh, faces, diag, surfs)
    r = min(HOLE_R, 0.35 * size)
    gone = {t for t, f in smap.items() if by[f]["type"] == "CYLINDER" and by[f].get("concave") and 0 < (by[f].get("radius") or 0) <= r
            and f not in keep}
    n = len(gone)
    if not gone:
        return None

    def edges(t):
        return {abs(e) for _, e in gmsh.model.getBoundary([(2, t)], oriented=False)}
    rim = set().union(*(edges(t) for t in gone))
    grow = True
    while grow:                                                   # bottoms, steps and countersinks: faces between removed faces only
        grow = False
        for t in surfs:
            e = edges(t) if t not in gone else None
            if e and e <= rim and smap.get(t) not in keep:
                gone.add(t)
                rim |= e
                grow = True
    v0 = sum(gmsh.model.occ.getMass(3, t) for t in vols)
    try:
        out = [t for d, t in gmsh.model.occ.defeature(vols, sorted(gone), True) if d == 3]
        gmsh.model.occ.synchronize()
        new = [t for d, t in gmsh.model.getBoundary([(3, t) for t in out], oriented=False)]
        v1 = sum(gmsh.model.occ.getMass(3, t) for t in out)
        after, _ = match_faces(gmsh, faces, diag, new)
        same = {f for t, f in after.items() if abs(gmsh.model.occ.getMass(2, t) / max(by[f]["area"], 1e-9) - 1) < 0.35}
        good = bool(out) and 0 <= v1 / v0 - 1 < 0.1 and keep <= same
    except Exception:
        return False
    return (out, new, (v1 / v0 - 1) * 100, n) if good else False


def mesh_group(gmsh, rundir, job, idx, sizes, say_prefix=""):
    """Mesh the bodies `idx` (job indices) together in one model (fragment when several). Returns arrays with local node
    numbering plus the set of shared (bodyA, faceA, bodyB, faceB) interface pieces."""
    gmsh.clear()
    gmsh.model.add("g")
    bodies = job["bodies"]
    info = []
    for bi in idx:
        b = bodies[bi]
        clad_faces = json.loads((rundir / b["faces"]).read_text())
        def load():
            before = set(gmsh.model.getEntities())
            gmsh.model.occ.importShapes(str(rundir / b["brep"]))
            gmsh.model.occ.synchronize()
            new = [e for e in gmsh.model.getEntities() if e not in before]
            return [t for d, t in new if d == 3], [t for d, t in new if d == 2]
        vols, surfs = load()
        if not vols:
            fail(f"body {b.get('id', bi)} has no solid volume to mesh")
        bb = np.array([gmsh.model.getBoundingBox(3, t) for t in vols])
        dims = (bb[:, 3].max() - bb[:, 0].min(), bb[:, 4].max() - bb[:, 1].min(), bb[:, 5].max() - bb[:, 2].min())
        diag = math.sqrt(sum(d * d for d in dims)) or 1.0
        filled = fill_holes(gmsh, b, clad_faces, vols, surfs, diag, sizes[bi]) if job.get("fill_holes") else None
        if filled:
            vols, surfs, grown, n = filled
            say(f"body {b.get('id', bi)}: {n} screw hole faces filled for the vibration mesh (volume +{grown:.1f}%)")
        elif filled is False:
            left = [e for e in gmsh.model.getEntities(3) if not any(e[1] in q["vols"] for q in info)]
            gmsh.model.occ.remove(left, recursive=True)
            gmsh.model.occ.synchronize()
            vols, surfs = load()
        smap, minfo = match_faces(gmsh, clad_faces, diag, surfs)
        if b.get("matrix"):
            M = np.array(b["matrix"], float)
            gmsh.model.occ.affineTransform([(3, t) for t in vols], [float(x) for x in M[:3].reshape(-1)])
            gmsh.model.occ.synchronize()
        info.append({"bi": bi, "vols": vols, "surfs": surfs, "smap": smap, "minfo": minfo, "filled": filled or None})
    h = {bi: sizes[bi] for bi in idx}
    if len(idx) > 1:
        objs = [(3, t) for q in info for t in q["vols"]] + [(2, t) for q in info for t in q["surfs"]]
        try:
            out, omap = gmsh.model.occ.fragment(objs, [])
            gmsh.model.occ.synchronize()
        except Exception as ex:
            fail(f"the bodies could not be fused into one mesh ({ex})")
        k = 0
        for q in info:
            q["out_vols"] = []
            for t in q["vols"]:
                q["out_vols"] += [x[1] for x in omap[k] if x[0] == 3]
                k += 1
        claimed = set()
        for q in info:
            q["out_vols"] = [t for t in dict.fromkeys(q["out_vols"]) if t not in claimed]
            claimed.update(q["out_vols"])
            if not q["out_vols"]:
                fail("a body was swallowed by an overlapping body: fix the overlap (allow_interference gives overlaps to the first body)")
        for q in info:
            q["tag_fid"] = {}
            for s in q["surfs"]:
                for x in omap[k]:
                    if x[0] == 2 and s in q["smap"]:
                        q["tag_fid"][x[1]] = q["smap"][s]
                k += 1
        for q in sorted(info, key=lambda q: -h[q["bi"]]):         # smaller elements win at shared points
            pts = [t for d, t in gmsh.model.getBoundary([(3, v) for v in q["out_vols"]], combined=True, oriented=False,
                                                       recursive=True)]
            gmsh.model.mesh.setSize([(0, p) for p in pts], h[q["bi"]])
    else:
        q = info[0]
        q["out_vols"], q["tag_fid"] = q["vols"], dict(q["smap"])
    for q in info:
        q["bnd"] = [t for d, t in gmsh.model.getBoundary([(3, v) for v in q["out_vols"]], combined=True, oriented=False)]
    hmax = max(h.values())
    L = LEVELS[job.get("level", "medium")]
    gmsh.option.setNumber("Mesh.MeshSizeMax", hmax)
    gmsh.option.setNumber("Mesh.MeshSizeMin", min(h.values()) / 6)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", L["curv"])
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    gmsh.option.setNumber("Mesh.Optimize", 1)
    gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
    try:
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
    except Exception as ex:
        fail(f"meshing failed: {ex}. The parts may have tiny sliver faces; try a larger element size.")
    tags, coords, _ = gmsh.model.mesh.getNodes()
    coords = np.asarray(coords, float).reshape(-1, 3)
    order = np.argsort(tags)
    tags, coords = np.asarray(tags)[order], coords[order]
    lookup = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
    lookup[tags] = np.arange(len(tags))
    all_tets, tet_body, per_body_rows = [], [], {}
    n0 = 0
    for q in info:
        rows = []
        for vt in q["out_vols"]:
            et, en = gmsh.model.mesh.getElementsByType(11, tag=vt)
            if len(et):
                rows.append(lookup[np.asarray(en, dtype=np.int64)].reshape(-1, 10))
        if not rows:
            fail("meshing produced no tetrahedra")
        t = np.vstack(rows)
        all_tets.append(t)
        tet_body.append(np.full(len(t), q["bi"], dtype=np.int32))
        per_body_rows[q["bi"]] = np.arange(n0, n0 + len(t))
        n0 += len(t)
    tets = np.vstack(all_tets).astype(np.int64)
    res = {"nodes": coords, "tets": tets, "tet_body": np.concatenate(tet_body), "tris": [], "face": [], "body": [], "nrm": [],
           "tri_tet": [], "tri_sface": [], "shared": set(), "info": info}
    seen = {}
    for q in info:
        tr_all, fid_all = [], []
        for t in q["bnd"]:
            types, _etags, enodes = gmsh.model.mesh.getElements(2, t)
            for ty, nn in zip(types, enodes):
                if ty != 9:
                    continue
                tr = lookup[np.asarray(nn, dtype=np.int64)].reshape(-1, 6)
                tr_all.append(tr)
                fid_all.append(np.full(len(tr), q["tag_fid"].get(t, -1), dtype=np.int32))
            if t in q["tag_fid"]:
                seen.setdefault(t, []).append((q["bi"], q["tag_fid"][t]))
        if not tr_all:
            fail("meshing produced no surface")
        tr = np.vstack(tr_all).astype(np.int64)
        owner, sface, nrm = owners(coords, tets, tr, per_body_rows[q["bi"]])
        res["tris"].append(tr)
        res["face"].append(np.concatenate(fid_all))
        res["body"].append(np.full(len(tr), q["bi"], dtype=np.int32))
        res["nrm"].append(nrm)
        res["tri_tet"].append(owner)
        res["tri_sface"].append(sface)
    for t, lst in seen.items():
        for (ba, fa) in lst:
            for (bb_, fb) in lst:
                if ba != bb_:
                    res["shared"].add((ba, fa, bb_, fb))
    res["h"] = h
    res["minfo"] = {q["bi"]: {**q["minfo"], "filled": q["filled"] and {"pct": round(q["filled"][2], 2), "faces": q["filled"][3]}} for q in info}
    return res


def main(rundir):
    rundir = Path(rundir)
    job = json.loads((rundir / "job.json").read_text())
    import gmsh
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 4)
    gmsh.option.setNumber("Mesh.MaxNumThreads3D", 4)
    bodies = job["bodies"]
    level, size, max_dof = job.get("level", "medium"), job.get("size"), job.get("max_dof", 400000)
    # element sizes and a size check before the (slow) meshing
    sizes, est_total, tets_total, brief = {}, 0.0, 0.0, []
    for bi, b in enumerate(bodies):
        g = b["geom"]                       # {"volume", "dims"} from the server (the same estimate as in the UI)
        diag = math.sqrt(sum(d * d for d in g["dims"])) or 1.0
        sizes[bi] = auto_size(diag, g["dims"], level, size)
        t = est_tets(g["volume"], sizes[bi])
        est_total += est_dof(t)
        tets_total += t
        brief.append(f"{b.get('id', bi)}: {sizes[bi]:.3g} mm, about {int(t)} elements")
    say("bodies: " + "; ".join(brief))
    if est_total > max_dof * 2.0:
        fail(f"the mesh would be far too big (about {int(tets_total)} elements). "
             f"Use a coarser mesh or a larger element size, or drop small bodies.")
    mode = job.get("mode", "fragment") if len(bodies) > 1 else "fragment"
    fallback = None
    for attempt in range(2):
        groups = (job.get("groups") or [list(range(len(bodies)))]) if mode == "fragment" else [[i] for i in range(len(bodies))]
        parts = [mesh_group(gmsh, rundir, job, g, sizes) for g in groups]
        if mode == "fragment" and len(bodies) > 1 and attempt == 0:
            shared = set().union(*[r["shared"] for r in parts])
            gof = {b: gi for gi, g in enumerate(groups) for b in g}
            mine = [c for c in job.get("contacts", []) if not c.get("joint") and gof.get(c["a"]) == gof.get(c["b"])]
            bad = [c for c in mine if (c["a"], c["fa"], c["b"], c["fb"]) not in shared]
            if bad and not job.get("strict_fragment"):
                fallback = (f"{len(bad)} of {len(mine)} contacts did not become conforming in the fused mesh "
                            f"(small gaps or offsets); the bodies are meshed separately and tied")
                say("note: " + fallback)
                mode = "tie"
                continue
        break
    gmsh.finalize()
    off_n = off_t = 0
    nodes, tets, tet_body, tri6, tri_face, tri_body, nrm, tri_tet, tri_sface = [], [], [], [], [], [], [], [], []
    for r in parts:
        nodes.append(r["nodes"]); tets.append(r["tets"] + off_n); tet_body.append(r["tet_body"])
        for k, dst in (("tris", tri6), ("face", tri_face), ("body", tri_body), ("nrm", nrm), ("tri_tet", tri_tet), ("tri_sface", tri_sface)):
            for x in r[k]:
                dst.append(x + off_n if k == "tris" else x + off_t if k == "tri_tet" else x)
        off_n += len(r["nodes"])
        off_t += len(r["tets"])
    nodes = np.vstack(nodes)
    tets = np.vstack(tets).astype(np.int64)
    tri6 = np.vstack(tri6).astype(np.int64)
    if (tets < 0).any() or (tri6 < 0).any():
        fail("internal error: unmapped node in the mesh")
    if len(nodes) >= 1 << 21:
        fail("the mesh has too many nodes")
    if len(nodes) * 3 > max_dof:
        fail(f"the mesh has {len(nodes) * 3} degrees of freedom, more than the limit of {max_dof}. "
             f"Use a coarser mesh or a larger element size, or drop small bodies.")
    np.savez(rundir / "mesh.npz", nodes=nodes, tets=tets.astype(np.int32), tet_body=np.concatenate(tet_body),
             tri6=tri6.astype(np.int32), tri_face=np.concatenate(tri_face), tri_body=np.concatenate(tri_body),
             tri_normal=np.vstack(nrm), tri_tet=np.concatenate(tri_tet).astype(np.int32),
             tri_sface=np.concatenate(tri_sface).astype(np.int8))
    binfo = []
    for bi in range(len(bodies)):
        minfo = next(r["minfo"][bi] for r in parts if bi in r["minfo"])
        binfo.append({"element_size": round(sizes[bi], 4), "volume": bodies[bi]["geom"]["volume"], "faces": minfo})
    info = {"nodes": int(len(nodes)), "elements": int(len(tets)), "dof": int(len(nodes) * 3), "bodies": binfo, "mode": mode,
            "fallback": fallback}
    (rundir / "mesh_info.json").write_text(json.dumps(info))
    say(f"mesh: {info['nodes']} nodes, {info['elements']} quadratic tetrahedra ({'one conforming mesh' if mode == 'fragment' else 'separate meshes, tied'})")
    for b in binfo:
        if b["faces"]["unmatched_surfaces"]:
            say(f"note: {len(b['faces']['unmatched_surfaces'])} surfaces could not be matched to Clad faces")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
