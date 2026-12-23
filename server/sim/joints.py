"""Mates in simulations (phase 2): which touching face pairs are bonded and which are joints, and the mechanism analysis.

Rules (see CLAUDE.md, "Simulations"):
  * Only mates between two *study bodies* (instances) count, directly (no chains). A contact between bodies without a mate is bonded
    (as before). A `fastened` mate, or any mate whose study treatment is `locked` / `at_limit`, bonds the contacts too.
  * Otherwise the pair becomes a **joint**: its contacts are not bonded; the bodies are meshed separately and the faces of each side
    are tied rigidly to a reference point (RBE2 style equations) at the joint origin; between the two reference points only the
    *constrained* relative motion is transmitted, the free directions of the mate stay free.
  * A joint is a set of linear constraint rows on the relative motion (dT, dTheta) of body B w.r.t. body A, both measured at the joint
    point (small displacements, 6 numbers). Several mates between the same two instances are stacked and reduced (RREF).
  * Vibration studies (vibration.py): moving mates default to `locked`; treatment `spring` gives the mate stiffness; a `link`
    between two bodies replaces their bond (contacts and fastened mate).
  * The mechanism analysis (pure numpy) treats every group of bonded bodies as a rigid cluster with a twist (6 numbers), grounds the
    clusters that carry a fixture and finds the remaining free motion (null space of the joint constraints). Free motion that the
    loads do work on is a problem (a real mechanism); free motion without load is pinned by extra rows (nothing is hidden: the
    results say so).
"""
import math

import numpy as np

TREATMENTS = ("free", "locked", "at_limit", "spring")
TOL = 1e-9
G_MM_S2 = 9806.65


# ---------------------------------------------------------------------- small linear algebra
def null_basis(A, n):
    """Orthonormal basis (k, n) of the null space of the rows A (m, n)."""
    A = np.atleast_2d(np.asarray(A, float)).reshape(-1, n) if len(A) else np.zeros((0, n))
    if not len(A):
        return np.eye(n)
    _, s, vt = np.linalg.svd(A)
    rank = int((s > 1e-9 * max(s.max(), 1e-30)).sum())
    return vt[rank:]


def rref(rows, tol=1e-9):
    """Reduced row echelon form of the rows (r, 6) -> independent rows with distinct pivot columns (pivot = 1)."""
    M = np.array(rows, float).reshape(-1, 6) if len(rows) else np.zeros((0, 6))
    out, r = M.copy(), 0
    scale = max(float(np.abs(M).max()), 1e-12) if M.size else 1.0
    for c in range(6):
        if r >= len(out):
            break
        p = r + int(np.argmax(np.abs(out[r:, c])))
        if abs(out[p, c]) <= tol * scale:
            continue
        out[[r, p]] = out[[p, r]]
        out[r] /= out[r, c]
        for i in range(len(out)):
            if i != r:
                out[i] -= out[i, c] * out[r]
        r += 1
    out = out[:r]
    out[np.abs(out) < tol * scale] = 0.0
    return out


def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 1e-12 else v


def mate_rows(free, p0):
    """Constraint rows (r, 6) of one mate on (dT, dTheta) measured at the point p0, from its free axes in world coordinates
    ([{kind: trans|rot, axis, point}]). Returns (rows, joint point)."""
    tf = [_unit(f["axis"]) for f in free if f["kind"] == "trans"]
    rf = [_unit(f["axis"]) for f in free if f["kind"] == "rot"]
    pm = np.array(free[0]["point"], float) if free else np.array(p0, float)
    s = pm - np.asarray(p0, float)
    rows = []
    for d in null_basis(np.array(tf).reshape(-1, 3), 3):          # translations the joint blocks (at its own point)
        rows.append(np.concatenate([d, np.cross(s, d)]))
    for d in null_basis(np.array(rf).reshape(-1, 3), 3):          # rotations the joint blocks
        rows.append(np.concatenate([np.zeros(3), d]))
    return np.array(rows).reshape(-1, 6), pm


# ---------------------------------------------------------------------- classification of contacts
def axis_text(v):
    v = _unit(v)
    for i, n in enumerate("XYZ"):
        if abs(abs(v[i]) - 1) < 1e-3:
            return ("-" if v[i] < 0 else "") + n
    return "(" + ",".join(f"{x:.2f}" for x in v) + ")"


def free_text(free):
    """'slide along X', 'rotate about Z' for a mate's free axes."""
    out = []
    for f in free:
        out.append(("slide along " if f["kind"] == "trans" else "rotate about ") + axis_text(f["axis"]))
    return ", ".join(out) or "nothing"


def classify(bodies, contacts, mate_list, treat, extra_links=(), vib=None):
    """bodies: [{id, instance (dict|None)}] resolved study bodies; contacts: detected contacts [{id, a, b (body ids), enabled, ...}];
    mate_list: mates.listing()["mates"]; treat: {mate id (str): free|locked|at_limit}; extra_links: [(body a, body b)] bonds from
    allowed interference.
    vib (vibration studies): {"springs": {mate id (str): stiffness entry}, "linked": {frozenset(body a, body b)}}; joints then
    also carry "springs": [{row, k, kind, mate, damping, basis}].
    -> {"mates": [per mate between two study bodies], "joints": [free joints], "groups": [[body ids]] (bonded clusters),
        "jcontacts": {contact id: joint key}}. Contacts get c["mate"] = {ids, types, treatment, joint}."""
    inst_body = {b["instance"]["id"]: b["id"] for b in bodies if b.get("instance")}
    order = [b["id"] for b in bodies]
    treat = {str(k): v for k, v in (treat or {}).items()}
    pairs = {}
    for m in mate_list or []:
        if m.get("status") != "ok":
            continue
        ba, bb = inst_body.get(m["a"]["instance"]), inst_body.get(m["b"]["instance"])
        if ba is None or bb is None or ba == bb:
            continue
        key = tuple(sorted((ba, bb), key=order.index))
        pairs.setdefault(key, []).append(m)
    by_pair = {}
    for c in contacts:
        by_pair.setdefault(tuple(sorted((c["a"], c["b"]), key=order.index)), []).append(c)
    info, joints, jcontacts = {}, [], {}
    for key, ms in pairs.items():
        cs = [c for c in by_pair.get(key, []) if c.get("enabled", True)]
        linked = bool(vib) and frozenset(key) in vib["linked"]
        if vib:
            tr = {m["id"]: treat.get(str(m["id"])) or ("spring" if str(m["id"]) in vib["springs"] else
                                                       "free" if linked else "locked") for m in ms}
        else:
            tr = {m["id"]: treat.get(str(m["id"]), "free").replace("spring", "free") for m in ms}
        note = None
        bond = False
        for m in ms:
            t = tr[m["id"]]
            if t == "spring":
                pass
            elif m["type"] == "fastened":
                bond = not linked or bond
            elif t == "locked":
                bond = True
            elif t == "at_limit":
                bond = True
                if not any(l is not None for l in (m.get("limits") or [])):
                    note = "at_limit needs limits on the mate: treated as locked at its current value"
        rows = np.zeros((0, 6))
        point = None
        spr = []
        if not bond:
            p0 = np.array(ms[0]["free"][0]["point"], float) if ms[0].get("free") else np.zeros(3)
            allrows = []
            for m in ms:
                if tr[m["id"]] == "spring":
                    from .vibration import mate_springs
                    k = vib["springs"].get(str(m["id"]), {})
                    r, sp = mate_springs(m, p0, k) if k else (mate_rows(m["free"], p0)[0], [])
                    spr += [{"row": [float(x) for x in row], "k": kk, "kind": kind, "mate": m["id"], "damping": k.get("damping"),
                             "basis": k.get("basis", "")} for row, kk, kind in sp]
                elif linked and m["type"] == "fastened":
                    note = note or "replaced by the link between these bodies"
                    continue
                else:
                    r, _ = mate_rows(m["free"], p0)
                allrows += list(r)
            rows = rref(allrows)
            point = p0
            if len(rows) >= 6 and not spr:
                bond, note = True, "the mates leave no free motion: bonded"
        for m in ms:
            info[m["id"]] = {"id": m["id"], "name": m["name"], "type": m["type"], "a": key[0], "b": key[1], "treatment": tr[m["id"]],
                             "limits": m.get("limits"), "has_limits": any(l is not None for l in (m.get("limits") or [])),
                             "values": m.get("values"), "free": free_text(m.get("free") or []), "contacts": len(cs),
                             "effect": "bonded" if bond else "joint", "note": note, "pair": list(key)}
        for c in by_pair.get(key, []):
            c["mate"] = {"ids": [m["id"] for m in ms], "types": [m["type"] for m in ms], "treatment": tr[ms[0]["id"]] if len(ms) == 1 else
                         ("free" if all(t == "free" for t in tr.values()) else "locked"), "joint": not bond, "effect": "bonded" if bond else "joint"}
        if not bond and cs and (len(rows) or spr or not linked):
            jk = f"{key[0]}~{key[1]}"
            joints.append({"key": jk, "a": key[0], "b": key[1], "mates": [{"id": m["id"], "name": m["name"], "type": m["type"],
                                                                         "free": free_text(m.get("free") or [])} for m in ms],
                           "point": [float(x) for x in point], "rows": [[float(x) for x in r] for r in rows],
                           "contacts": [c["id"] for c in cs], "free_dof": 6 - len(rows), **({"springs": spr} if vib else {})})
            for c in cs:
                jcontacts[c["id"]] = jk
        elif not bond and not cs:
            for m in ms:
                info[m["id"]]["note"] = "no enabled touching faces between the two bodies: this mate has no effect on the study"
    for pair in (vib or {}).get("linked") or ():                 # a link replaces the bond between its bodies
        for c in contacts:
            if {c["a"], c["b"]} == set(pair) and c.get("enabled", True) and not (c.get("mate") or {}).get("effect") == "bonded":
                jcontacts.setdefault(c["id"], "link")
    # a joint whose two bodies are already bonded through other contacts adds nothing but redundancy: bond it
    groups = clusters(order, [c for c in contacts if c.get("enabled", True) and c["id"] not in jcontacts], extra_links)
    keep = []
    for j in joints:
        if groups[j["a"]] == groups[j["b"]]:
            for cid in j["contacts"]:
                jcontacts.pop(cid, None)
            for m in j["mates"]:
                info[m["id"]].update(effect="bonded", note="closed by a rigid path of bonded parts: bonded")
            for c in contacts:
                if c["id"] in j["contacts"] and c.get("mate"):
                    c["mate"].update(joint=False, effect="bonded")
        else:
            keep.append(j)
    cl = {}
    for b, root in groups.items():
        cl.setdefault(root, []).append(b)
    return {"mates": sorted(info.values(), key=lambda x: x["id"]), "joints": keep, "jcontacts": jcontacts,
            "groups": [sorted(v, key=order.index) for v in sorted(cl.values(), key=lambda v: order.index(v[0]))]}


def clusters(body_ids, contacts, extra_links=()):
    parent = {b: b for b in body_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for c in contacts:
        if c["a"] in parent and c["b"] in parent:
            parent[find(c["a"])] = find(c["b"])
    for a, b in extra_links:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    return {b: find(b) for b in body_ids}


# ---------------------------------------------------------------------- loads (resultants, world frame)
def tri_world(mesh, matrix, fid):
    """Triangles (T, 3, 3) of face fid of a part mesh (mesh.json dict) in world coordinates."""
    pos = np.asarray(mesh["positions"], float).reshape(-1, 3)
    idx = np.asarray(mesh["indices"], np.int64).reshape(-1, 3)
    M = np.asarray(matrix, float)
    start, count = mesh["faceRanges"][fid]
    tri = pos[idx[start:start + count]]
    return tri @ M[:3, :3].T + M[:3, 3]


def centroid_of(mesh, matrix, fallback=None):
    """Volume centroid of a closed part mesh (world)."""
    pos = np.asarray(mesh["positions"], float).reshape(-1, 3)
    idx = np.asarray(mesh["indices"], np.int64).reshape(-1, 3)
    M = np.asarray(matrix, float)
    t = pos[idx] @ M[:3, :3].T + M[:3, 3]
    v = np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])) / 6.0
    tot = float(v.sum())
    if abs(tot) < 1e-9:
        return t.reshape(-1, 3).mean(axis=0) if fallback is None else fallback
    return (v[:, None] * (t[:, 0] + t[:, 1] + t[:, 2]) / 4.0).sum(axis=0) / tot


def resultants(nbodies, bcs, gravity, body_info, stype="static"):
    """Resultant force and moment about the origin per body index: {i: (F (3), M (3))} (world frame, N and N mm).
    bcs: snapshot bcs; body_info[i] = {"mesh": mesh.json dict, "matrix": 4x4, "mass": tonne, "com": world point}."""
    out = {i: [np.zeros(3), np.zeros(3)] for i in range(nbodies)}
    if stype != "static":
        return out

    def add(i, F, point):
        out[i][0] += F
        out[i][1] += np.cross(point, F)
    for bc in bcs:
        i = bc["body"]
        bi = body_info[i]
        if bc["kind"] == "gravity":
            v = np.array((bc.get("dir") or {}).get("vec") or [0, 0, -1], float)
            add(i, _unit(v) * float(bc.get("magnitude", 1.0)) * bi["mass"] * G_MM_S2, bi["com"])
            continue
        if bc["kind"] == "fixed":
            continue
        tris = [tri_world(bi["mesh"], bi["matrix"], fid) for fid in bc["faces"]]
        tris = [t for t in tris if len(t)]
        areas = [0.5 * np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]) for t in tris]
        total = max(sum(float(np.linalg.norm(av, axis=1).sum()) for av in areas), 1e-12)
        mode = (bc.get("dir") or {}).get("mode", "normal_in")
        for t, av in zip(tris, areas):
            ar = np.linalg.norm(av, axis=1)
            cen = t.mean(axis=1)
            for k in range(len(t)):
                if bc["kind"] == "pressure":
                    add(i, -bc["magnitude"] * av[k], cen[k])
                elif mode == "vector":
                    add(i, bc["magnitude"] * (ar[k] / total) * _unit((bc["dir"] or {}).get("vec") or [0, 0, -1]), cen[k])
                else:
                    add(i, bc["magnitude"] * (ar[k] / total) * _unit(av[k]) * (1.0 if mode == "normal_out" else -1.0), cen[k])
    if gravity and gravity.get("on"):
        g = _unit(gravity.get("dir") or [0, 0, -1])
        for i in range(nbodies):
            add(i, g * body_info[i]["mass"] * G_MM_S2, body_info[i]["com"])
    return out


# ---------------------------------------------------------------------- mechanism analysis
def _system(body_ids, groups, joints, fixed_ids, extra, L):
    """Constraint matrix over the twists (v, L*w) of the free (ungrounded) clusters. -> (C, cols {cluster root: first column}, roots)."""
    root = {}
    for g in groups:
        for b in g:
            root[b] = g[0]
    grounded = {root[b] for b in fixed_ids if b in root}
    roots = [g[0] for g in groups]
    cols = {}
    n = 0
    for r in roots:
        if r not in grounded:
            cols[r] = n
            n += 6
    rows = []

    def add(j, r6):
        r6 = np.asarray(r6, float)
        p = np.array(j["point"], float)
        rt, rr = r6[:3], r6[3:]
        wco = rr + np.cross(p, rt)
        row = np.zeros(n)
        for body, sign in ((j["b"], 1.0), (j["a"], -1.0)):
            c = cols.get(root[body])
            if c is not None:
                row[c:c + 3] += sign * rt
                row[c + 3:c + 6] += sign * wco / L
        rows.append(row)
    for j in joints:
        for r6 in j["rows"]:
            add(j, r6)
    for j, r6 in extra:
        add(j, r6)
    # n == 0: everything is grounded (e.g. a link beside a bonded path): rows without columns, nothing can move
    return (np.array(rows).reshape(len(rows), n) if rows else np.zeros((0, n))), cols, root, grounded


def analyze(body_ids, groups, joints, fixed_ids, loads=None, L=1000.0, labels=None, static=True):
    """Mechanism analysis. body_ids: all bodies; groups: bonded clusters; joints: free joints; fixed_ids: bodies with a fixture;
    loads: {body id: (F, M)} world resultants (static) or None.
    -> {"nullity", "rigid" (6 per floating connected group), "mech" (free joint motion), "problems": [str], "locks": [(joint key, row)],
        "free_joints": [...]}"""
    labels = labels or {}
    out = {"nullity": 0, "rigid": 0, "mech": 0, "problems": [], "locks": []}
    C, cols, root, grounded = _system(body_ids, groups, joints, fixed_ids, [], L)
    n = C.shape[1]
    if n == 0:
        return out
    N = null_basis(C, n).T                                      # (n, k)
    out["nullity"] = int(N.shape[1])
    # rigid-body modes: 6 per connected group of clusters that touches no fixture
    comp = {r: r for r in {g[0] for g in groups}}

    def find(x):
        while comp[x] != x:
            comp[x] = comp[comp[x]]
            x = comp[x]
        return x
    for j in joints:
        comp[find(root[j["a"]])] = find(root[j["b"]])
    ungrounded_comp = {find(r) for r in comp if r not in grounded}
    grounded_comp = {find(r) for r in grounded}
    out["rigid"] = 6 * len(ungrounded_comp - grounded_comp)
    out["mech"] = max(0, out["nullity"] - out["rigid"])
    if out["mech"] == 0 or not static:
        return out
    # loaded mechanism?
    g = np.zeros(n)
    for b, (F, M) in (loads or {}).items():
        c = cols.get(root.get(b))
        if c is not None:
            g[c:c + 3] += F
            g[c + 3:c + 6] += np.asarray(M) / L
    gn = float(np.linalg.norm(g))
    work = N.T @ g if N.shape[1] else np.zeros(0)
    if gn > 0 and float(np.linalg.norm(work)) > 1e-6 * gn + 1e-9:
        x = N @ work                                           # the motion the load drives
        out["problems"] += _loaded_problems(joints, cols, root, x, L, labels)
        return out
    # not loaded: pin the free joint motion with extra rows (reaction 0: results unchanged), greedily
    extra = []
    cur = n and N.shape[1]
    for j in joints:
        fb = null_basis(np.array(j["rows"]).reshape(-1, 6), 6) if j["rows"] else np.eye(6)
        for r6 in fb:
            if cur <= out["rigid"]:
                break
            C2, *_ = _system(body_ids, groups, joints, fixed_ids, extra + [(j, r6)], L)
            k = n - np.linalg.matrix_rank(C2, tol=1e-9 * max(1.0, np.abs(C2).max())) if C2.size else n
            if k < cur:
                extra.append((j, r6))
                cur = k
    out["locks"] = [(j["key"], [float(x) for x in r6]) for j, r6 in extra]
    return out


def _loaded_problems(joints, cols, root, x, L, labels):
    """Name the joints whose free motion the load drives (x = twist vector of the driven motion)."""
    def tw(body):
        c = cols.get(root[body])
        return (x[c:c + 3], x[c + 3:c + 6] * L) if c is not None else (np.zeros(3), np.zeros(3))
    scored = []
    for j in joints:
        vb, wb = tw(j["b"])
        va, wa = tw(j["a"])
        p = np.array(j["point"], float)
        dT = (vb + np.cross(wb, p)) - (va + np.cross(wa, p))
        dR = wb - wa
        rel = np.concatenate([dT, dR])
        fb = null_basis(np.array(j["rows"]).reshape(-1, 6), 6) if j["rows"] else np.eye(6)
        comp = fb @ rel if len(fb) else np.zeros(0)
        sc = float(np.linalg.norm(comp)) if len(comp) else 0.0
        scored.append((sc, j, fb.T @ comp if len(fb) else np.zeros(6)))
    best = max((s for s, *_ in scored), default=0.0)
    msgs = []
    for sc, j, d in sorted(scored, key=lambda t: -t[0]):
        if sc <= 0.05 * best or sc <= 1e-12:
            continue
        mate = j["mates"][0]
        move = []
        if np.linalg.norm(d[:3]) > 1e-6 * max(sc, 1e-12):
            move.append("slide along " + axis_text(d[:3]))
        if np.linalg.norm(d[3:]) > 1e-6 * max(sc, 1e-12):
            move.append("rotate about " + axis_text(d[3:]))
        la, lb = labels.get(j["a"], j["a"]), labels.get(j["b"], j["b"])
        msgs.append(f"{lb} can {' and '.join(move) or 'move'} relative to {la} (mate {mate['id']} {mate['type']}"
                    f"{' ' + mate['name'] if mate.get('name') else ''}) and the loads push it that way with nothing to stop it: add a fixture "
                    f"or a limit stop, load it in another direction, or set the mate to locked for this study (clad sim set ... --mate {mate['id']}=locked)")
    return msgs[:3]
