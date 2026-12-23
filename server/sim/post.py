"""Post-processing: von Mises, displacement, the displayed surface mesh, per-body results, hotspots and the summary.
Files per run:
  results.json   summary + layout of surface.bin
  surface.bin    little-endian: positions f32[3V] | displacement f32[3V] | von Mises f32[V] | |u| f32[V] | indices u32[3T] |
                 face i32[T] | body i32[T]   (the body section exists when layout.has_body; older runs end after `face`)
                 Vertices are per body (a node shared by two bodies is two vertices), so bodies can be hidden and exploded.
  modes.bin      modal runs: for every mode f32[3V] displacement of the surface vertices, normalised to a maximum of 1
"""
import json
import math
from pathlib import Path

import numpy as np

SUB = np.array([(0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5)])       # a 6-node triangle as four small ones
SHARP_DEG = 40.0
CAVEAT = ("Stress peaks at fixed edges, sharp corners and point loads are numerical singularities: judge the "
          "stress away from them or refine the mesh.")


def von_mises(s):
    return np.sqrt(np.maximum(0.0, 0.5 * ((s[:, 0] - s[:, 1]) ** 2 + (s[:, 1] - s[:, 2]) ** 2 + (s[:, 2] - s[:, 0]) ** 2)
                              + 3 * (s[:, 3] ** 2 + s[:, 4] ** 2 + s[:, 5] ** 2)))


def surface_vertices(mesh):
    """Per-body surface vertices. -> dict(node, body, idx (T,3) over the vertices, face (T), tri_body (T), pos)"""
    nodes, tri6, tb = mesh["nodes"], mesh["tri6"], mesh["tri_body"].astype(np.int64)
    nn = len(nodes)
    kk = tb[:, None] * nn + tri6.astype(np.int64)
    used, inv = np.unique(kk, return_inverse=True)
    inv = inv.reshape(kk.shape)
    return {"node": used % nn, "body": (used // nn).astype(np.int32), "idx": inv[:, SUB].reshape(-1, 3),
            "face": np.repeat(mesh["tri_face"], 4), "tri_body": np.repeat(tb.astype(np.int32), 4),
            "pos": nodes[used % nn]}


def hotspots(mesh, sv, vm_v, snapshot, face_info, n=3):
    """Top stress hotspots on the surface: distinct places (>= ~3 element sizes apart), each mapped to the Clad face of its body."""
    bodies = snapshot["bodies"]
    nn = len(mesh["nodes"])
    tri6 = mesh["tri6"].astype(np.int64)
    tb = mesh["tri_body"].astype(np.int64)
    # faces and normals touching each surface vertex (body, node) -> via the 6 nodes of every boundary triangle
    key_nodes = (tb[:, None] * nn + tri6).reshape(-1)
    tri_of = np.repeat(np.arange(len(tri6)), 6)
    order_k = np.argsort(key_nodes, kind="stable")
    ks = key_nodes[order_k]
    fixed = [(bc["body"], set(bc["faces"])) for bc in snapshot["bcs"] if bc["kind"] == "fixed"]
    loaded = [(bc["body"], set(bc["faces"]), bc["name"]) for bc in snapshot["bcs"] if bc["kind"] in ("force", "pressure")]
    diag = float(np.linalg.norm(sv["pos"].max(axis=0) - sv["pos"].min(axis=0))) or 1.0
    cand = np.argsort(-vm_v)[:4000]
    out, chosen = [], []
    for v in cand:
        if len(out) >= n:
            break
        b = int(sv["body"][v])
        h = bodies[b]["est"]["element_size"] if bodies[b].get("est") else diag / 50
        sep = max(3 * h, 0.04 * diag)
        if any(cb == b and np.linalg.norm(sv["pos"][v] - cp) < sep for cb, cp in chosen):
            continue
        key = b * nn + int(sv["node"][v])
        lo, hi = np.searchsorted(ks, key), np.searchsorted(ks, key, side="right")
        tris = np.unique(tri_of[order_k[lo:hi]])
        faces = [int(f) for f in np.unique(mesh["tri_face"][tris]) if f >= 0]
        nrm = mesh["tri_normal"][tris]
        sharp = False
        if len(nrm) > 1:
            cosmin = float((nrm @ nrm.T).min())
            sharp = cosmin < math.cos(math.radians(SHARP_DEG))
        # the Clad face to report: the one with most triangles at this vertex (ties: the first)
        fcount = {}
        for t in tris:
            f = int(mesh["tri_face"][t])
            if f >= 0:
                fcount[f] = fcount.get(f, 0) + 1
        face = max(fcount, key=fcount.get) if fcount else -1
        where = "smooth surface"
        if any(fb == b and set(faces) & fs for fb, fs in fixed):
            where = "fixture edge" if len(faces) > 1 or sharp else "fixed face"
        elif any(lb == b and set(faces) & fs for lb, fs, _ in loaded):
            where = "load edge" if len(faces) > 1 or sharp else "loaded face"
        elif sharp:
            where = "sharp edge or corner"
        singular = where in ("fixture edge", "load edge", "sharp edge or corner")
        fi = (face_info.get(b) or [])
        ft = fi[face]["type"].lower() if 0 <= face < len(fi) else None
        out.append({"value": float(vm_v[v]), "body": bodies[b]["id"], "body_index": b, "face": face, "face_type": ft,
                    "point": [round(float(x), 3) for x in sv["pos"][v]], "where": where, "singular": singular})
        chosen.append((b, sv["pos"][v]))
    return out


def quality_hint(spots, mesh_info):
    if not spots:
        return {"singular": False, "hint": "no stress hotspot found"}
    top = spots[0]
    if top["singular"]:
        txt = {"fixture edge": "the maximum sits at a fixture edge: a numerical singularity, so judge the stress away from it",
               "load edge": "the maximum sits at the edge of a loaded face: likely a singularity (point-load effect), judge away from it",
               "sharp edge or corner": "the maximum sits at a sharp edge or corner: stress there grows with mesh refinement, "
                                       "add a fillet or judge away from it"}[top["where"]]
        return {"singular": True, "hint": txt, "where": top["where"]}
    return {"singular": False, "hint": "the maximum is on a smooth surface (not a singularity)", "where": top["where"]}


def _body_stats(nodes_b, vm, um, pos, which):
    arr = {"vm": vm, "um": um}[which][nodes_b]
    i = int(np.argmax(arr))
    return {"value": float(arr[i]), "point": [round(float(x), 4) for x in pos[nodes_b[i]]]}


def joint_notes(snap):
    """How the study's mates were treated (for the summary): [{id, name, type, treatment, effect, note}] and counts."""
    rep = snap.get("mate_report") or []
    mech = snap.get("mech") or {}
    return {"mates": rep, "pinned": mech.get("pinned", 0), "free_motion": mech.get("mech", 0)}


def process(rundir, mesh, fields, snapshot, timings, solver_name, face_info=None):
    """Static: write results.json + surface.bin into rundir; returns the summary dict.
    face_info: {body index: [Clad face dicts]} (type, area, ...) for the hotspot descriptions."""
    face_info = face_info or {}
    nodes, tri6 = mesh["nodes"], mesh["tri6"]
    u, vm = fields["u"], von_mises(fields["stress"])
    um = np.linalg.norm(u, axis=1)
    sv = surface_vertices(mesh)
    vnode = sv["node"]
    pos = nodes[vnode].astype(np.float32)
    disp = u[vnode].astype(np.float32)
    vms, ums = vm[vnode].astype(np.float32), um[vnode].astype(np.float32)
    blob = b"".join(a.astype("<f4").tobytes() for a in (pos, disp, vms, ums)) + \
        sv["idx"].astype("<u4").tobytes() + sv["face"].astype("<i4").tobytes() + sv["tri_body"].astype("<i4").tobytes()
    (Path(rundir) / "surface.bin").write_bytes(blob)

    def at(arr, which):
        i = int(np.argmax(arr) if which == "max" else np.argmin(arr))
        return {"value": float(arr[i]), "point": [round(float(x), 4) for x in pos[i]]}

    bodies = snapshot["bodies"]
    per = []
    for bi, b in enumerate(bodies):
        nb = np.unique(mesh["tets"][mesh["tet_body"] == bi])
        mat = b["material"]
        strength = mat["strength"] * (mat["knockdown"] if mat.get("printed") else 1.0)
        mv, md = _body_stats(nb, vm, um, nodes, "vm"), _body_stats(nb, vm, um, nodes, "um")
        sf = strength / mv["value"] if mv["value"] > 1e-12 else None
        sidx = np.nonzero(sv["body"] == bi)[0]
        top = int(sidx[np.argmax(vms[sidx])]) if len(sidx) else None
        fcount = {}
        if top is not None:
            tr = np.nonzero((sv["idx"] == top).any(axis=1))[0]
            for f in sv["face"][tr]:
                if f >= 0:
                    fcount[int(f)] = fcount.get(int(f), 0) + 1
        mv["face"] = max(fcount, key=fcount.get) if fcount else None
        per.append({"id": b["id"], "index": bi, "part": b["part_name"], "part_slug": b["part"], "instance": b.get("instance"),
                    "name": b.get("instance_name") or b["part_name"],
                    "material": mat.get("name") or mat.get("key"), "printed": bool(mat.get("printed")),
                    "strength_mpa": round(strength, 3), "max_vm": mv, "max_disp": md,
                    "safety_factor": round(sf, 3) if sf is not None else None})
    sfs = [(p["safety_factor"], p["index"]) for p in per if p["safety_factor"] is not None]
    weakest = min(sfs)[1] if sfs else 0
    wb = per[weakest]
    wmat = bodies[weakest]["material"]
    vmax = float(vms.max())
    rf, applied = fields.get("reaction"), fields.get("applied")
    react = None
    if rf is not None and applied is not None:
        a, r = np.array(applied), np.array(rf)
        scale = max(np.linalg.norm(a), 1e-9)
        react = {"sum": [float(f"{x:.6g}") for x in r], "applied": [float(f"{x:.6g}") for x in a],
                 "error_pct": round(float(np.linalg.norm(r + a) / scale * 100), 3) if np.linalg.norm(a) > 1e-9 else None}
    spots = hotspots(mesh, sv, vms, snapshot, face_info)
    for s in spots:
        b = bodies[s["body_index"]]
        s["part"], s["instance"] = b["part"], b.get("instance")
        s["name"] = b.get("instance_name") or b["part_name"]
    mi = mesh.get("info") or {}
    summary = {
        "type": "static",
        "max_vm": {**at(vms, "max"), "body": spots[0]["body"] if spots else None, "face": spots[0]["face"] if spots else None},
        "min_vm": at(vms, "min"), "max_disp": at(ums, "max"), "min_disp": at(ums, "min"),
        "strength_mpa": wb["strength_mpa"], "material_strength_mpa": wmat["strength"],
        "knockdown": wmat["knockdown"] if wmat.get("printed") else None, "printed": bool(wmat.get("printed")),
        "safety_factor": wb["safety_factor"], "weakest": {"body": wb["id"], "name": wb["name"], "material": wb["material"]},
        "safety_note": ("approximate, FDM parts are anisotropic" if wmat.get("printed") else "against yield strength"),
        "bodies": per, "hotspots": spots, "quality": quality_hint(spots, mi),
        "reaction": react,
        "mesh": {"nodes": int(len(nodes)), "elements": int(len(mesh["tets"])), "element_size": mesh.get("element_size"),
                 "mode": mi.get("mode", "fragment"), "fallback": mi.get("fallback")},
        "solver": solver_name, "timings": timings, "caveat": " ".join(filter(None, [CAVEAT, snapshot.get("spring_note")])),
        "spring_note": snapshot.get("spring_note"), "joints": joint_notes(snapshot),
    }
    layout = {"vertices": int(len(pos)), "triangles": int(len(sv["idx"])), "has_body": True, "bodies": len(bodies),
              "bbox": [pos.min(axis=0).round(4).tolist(), pos.max(axis=0).round(4).tolist()]}
    (Path(rundir) / "results.json").write_text(json.dumps({"summary": summary, "layout": layout}))
    return summary


def process_modal(rundir, mesh, fields, snapshot, timings, solver_name, rigid_expected, mech=0):
    """Modal: writes surface.bin (the first mode as the displayed state), modes.bin and results.json. Returns the summary."""
    nodes = mesh["nodes"]
    sv = surface_vertices(mesh)
    vnode = sv["node"]
    pos = nodes[vnode].astype(np.float32)
    allm = fields["modes"]
    freqs = [max(0.0, float(m["freq"])) for m in allm]
    skip = rigid_expected
    kept = allm[skip:]
    if skip and not (len(allm) > skip and all(f < 0.05 * max(freqs[skip], 1.0) + 1.0 for f in freqs[:skip])):
        skip = sum(1 for f in freqs[:rigid_expected] if f < 1e-3 + 0.05 * (freqs[rigid_expected] if len(freqs) > rigid_expected else 1))
        kept = allm[skip:]
    dat = fields.get("dat") or {}
    eff, total = dat.get("eff"), dat.get("total")
    modes, shapes = [], []
    for k, m in enumerate(kept):
        u = m["u"][vnode].astype(np.float64)
        mag = np.linalg.norm(u, axis=1)
        sc = mag.max() or 1.0
        shapes.append((u / sc).astype("<f4"))
        entry = {"n": k + 1, "freq": round(float(m["freq"]), 4), "max_disp_norm": 1.0}
        if eff and total and skip + k < len(eff):
            e = eff[skip + k]
            entry["eff_mass_frac"] = [round(e[i] / total[i], 4) if total[i] > 0 else 0.0 for i in range(3)]
        modes.append(entry)
    first = shapes[0] if shapes else np.zeros((len(pos), 3), "<f4")
    mag0 = np.linalg.norm(first, axis=1).astype("<f4")
    blob = b"".join(a.astype("<f4").tobytes() for a in (pos, first.astype(np.float32), np.zeros(len(pos), np.float32), mag0)) + \
        sv["idx"].astype("<u4").tobytes() + sv["face"].astype("<i4").tobytes() + sv["tri_body"].astype("<i4").tobytes()
    (Path(rundir) / "surface.bin").write_bytes(blob)
    (Path(rundir) / "modes.bin").write_bytes(b"".join(s.tobytes() for s in shapes))
    cum = [0.0, 0.0, 0.0]
    for m in modes:
        for i in range(3):
            cum[i] += (m.get("eff_mass_frac") or [0, 0, 0])[i]
    bb = snapshot["bodies"]
    diag = float(np.linalg.norm(pos.max(axis=0) - pos.min(axis=0))) or 1.0
    summary = {
        "type": "modal", "modes": modes, "rigid_modes_skipped": skip, "rigid_freqs": [round(f, 4) for f in freqs[:skip]], "free_free": bool(rigid_expected),
        "eff_mass_cumulative": [round(min(c, 1.0), 4) for c in cum] if eff else None,
        "mechanism_modes_skipped": min(mech, skip),
        "rigid_note": ((f"free-free: the {skip - min(mech, skip)} rigid-body modes near 0 Hz are skipped" if skip > mech else "")
                       + (("; " if skip > mech else "") + f"{min(mech, skip)} mechanism mode{'s' if mech != 1 else ''} (free joints) skipped" if mech else "")
                       if rigid_expected else None),
        "bodies": [{"id": b["id"], "name": b.get("instance_name") or b["part_name"], "part": b["part"], "instance": b.get("instance"),
                    "material": b["material"].get("name") or b["material"]["key"]} for b in bb],
        "mesh": {"nodes": int(len(nodes)), "elements": int(len(mesh["tets"])), "element_size": mesh.get("element_size"),
                 "mode": (mesh.get("info") or {}).get("mode", "fragment"), "fallback": (mesh.get("info") or {}).get("fallback")},
        "solver": solver_name, "timings": timings, "joints": joint_notes(snapshot),
        "spring_note": snapshot.get("spring_note"),
        "caveat": "Mode shapes are relative: their scale is arbitrary. Natural frequencies assume the fixtures are rigid and "
                  "bodies are bonded (no joint flexibility), so real assemblies are usually a little lower."
                  + (" " + snapshot["spring_note"] if snapshot.get("spring_note") else ""),
    }
    layout = {"vertices": int(len(pos)), "triangles": int(len(sv["idx"])), "has_body": True, "bodies": len(bb), "modes": len(modes),
              "bbox": [pos.min(axis=0).round(4).tolist(), pos.max(axis=0).round(4).tolist()]}
    (Path(rundir) / "results.json").write_text(json.dumps({"summary": summary, "layout": layout}))
    return summary
