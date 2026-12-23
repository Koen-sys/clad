"""Vibration post-processing (contract 20): modal superposition with static correction, outputs, peaks, margins, stress, energy
shares and the result files.

    q_i(f) = gamma_i . coef(f) / (w_i^2 - w^2 + 2 i z_i w_i w)
    u(f)   = sum phi_i q_i + sum_c coef_c(f) (static_c - sum phi_i gamma_ic / w_i^2)

Files per run (mm, little-endian):
  results.json  summary + layout            surface.bin  like a static run: the response at the worst running speed
  modes.bin     like a modal run            vib.json     curves (see curves_json)
  vib.bin       per entry of vib.json "frames": Re(u) f32[3V] | Im(u) f32[3V] | peak von Mises f32[V]   (surface vertices)"""
import itertools
import json
import math
from pathlib import Path

import numpy as np

from . import vibeffect
from .post import surface_vertices
from .summary import body_label
from .vibration import CONN_DAMPING, FLOOR, base_axis, body_damping, locked_warnings

G = 9810.0
CAVEAT = ("Linear forced response: small motion, damping per mode (estimates), no slip, gaps, backlash, friction, preload, "
          "gyroscopic effects or cutting chatter. Touching parts count as glued; screwed joints are softer. Stress peaks at fixed edges and sharp corners are singularities; fatigue is not checked.")
N_FRAMES = 6
EXCITED = 0.05          # a mode counts as excited when its response at its own resonance is >= 5 % of the strongest one


def respond(f, fn, zeta, gamma, coef, phi, static=None):
    """Steady response to a periodic load. f: frequencies (F,) in Hz; fn, zeta: natural frequencies (Hz) and damping ratios (M,);
    gamma: modal forces of the unit load cases (M, C) = mode i . load vector c, for mass-normalised modes; coef: complex amplitude
    of every case at every frequency (F, C); phi: mode values (M, ...) (displacement, stress, anything linear); static: the static
    solution of every unit case (C, ...) or None (no correction). -> complex (F, ...). The frequencies f must not be 0."""
    f = np.atleast_1d(np.asarray(f, float))
    phi = np.asarray(phi)
    shape = phi.shape[1:]
    P = phi.reshape(len(phi), -1)
    q = modal_coords(f, fn, zeta, gamma, coef)
    u = q @ P
    if static is not None:
        w2 = (2 * np.pi * np.asarray(fn, float)) ** 2
        flex = np.asarray(gamma) / np.where(w2 > 0, w2, np.inf)[:, None]                  # (M, C)
        u = u + np.asarray(coef) @ (np.asarray(static).reshape(len(static), -1) - flex.T @ P)
    return u.reshape((len(f),) + shape)


def modal_coords(f, fn, zeta, gamma, coef):
    """q (F, M) of respond()."""
    W = 2 * np.pi * np.atleast_1d(np.asarray(f, float))[:, None]
    w = 2 * np.pi * np.asarray(fn, float)[None]
    return (np.asarray(coef) @ np.asarray(gamma).T) / (w ** 2 - W ** 2 + 2j * np.asarray(zeta)[None] * w * W)


def peak_amplitude(u):
    """Largest distance from rest over a cycle of complex vectors (..., 3): the semi-major axis of the ellipse."""
    return np.sqrt(((np.abs(u) ** 2).sum(-1) + np.abs((u * u).sum(-1))) / 2)


def _q(s, t):
    """von Mises as a bilinear form on stresses (..., 6: xx yy zz xy yz zx)."""
    d = lambda a, i, j: a[..., i] - a[..., j]                                                   # noqa: E731
    return 0.5 * (d(s, 0, 1) * d(t, 0, 1) + d(s, 1, 2) * d(t, 1, 2) + d(s, 2, 0) * d(t, 2, 0)) + 3 * (s[..., 3:] * t[..., 3:]).sum(-1)


def peak_von_mises(s):
    """Largest von Mises over a cycle of complex stresses (..., 6)."""
    return np.sqrt(np.maximum(0.0, (_q(np.conj(s), s).real + np.abs(_q(s, s))) / 2))


def _mass_matrix():
    """Consistent mass matrix of a straight-edged 10-node tetrahedron (gmsh node order) for unit mass (exact)."""
    one = lambda *i: tuple(sum(1 for k in i if k == j) for j in range(4))                        # noqa: E731
    N = [{one(i, i): 2.0, one(i): -1.0} for i in range(4)]
    N += [{one(i, j): 4.0} for i, j in ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))]
    fac = math.factorial

    def integral(e):                             # of L1^a L2^b L3^c L4^d over the tetrahedron, per volume
        return 6 * math.prod(fac(x) for x in e) / fac(sum(e) + 3)
    return np.array([[sum(ca * cb * integral(tuple(x + y for x, y in zip(ea, eb)))
                          for (ea, ca), (eb, cb) in itertools.product(a.items(), b.items())) for b in N] for a in N])


def _sig(a, d=6):
    return [float(f"{x:.{d}g}") for x in np.asarray(a, float).ravel()]


def _r(x, d=4):
    return float(f"{float(x):.{d}g}")


class Model:
    """The modes, loads and damping of one solved run."""

    def __init__(self, mesh, fields, snap):
        vib = snap["vib"]
        self.mesh, self.snap, self.vib = mesh, snap, vib
        self.fn, self.phi = fields["freq"], fields["phi"]
        self.N = len(mesh["nodes"])
        cases = fields["cases"]
        F = np.stack([c["F"] for c in cases])                                  # (C, nall, 3)
        M = len(self.fn)
        self.gamma = self.phi.reshape(M, -1) @ F.reshape(len(F), -1).T         # (M, C)
        self.amp = np.array([c["amp"] for c in cases])
        self.power = np.array([c["power"] for c in cases])
        self.static_u, self.static_s = fields["static_u"], fields["static_s"]
        self.stress = fields["stress"]
        self.base = vib.get("base")
        self._energies(fields)

    def coef(self, f):
        W = 2 * np.pi * np.atleast_1d(f)[:, None]
        return self.amp[None] * W ** self.power[None]

    def base_motion(self, f):
        """Displacement amplitude of the shaking base (F, 3), complex."""
        W = 2 * np.pi * np.atleast_1d(f)
        return (self.coef(f)[:, -1] / -W ** 2)[:, None] * base_axis(self.base["axis"])[None]     # the base case is the last

    def respond(self, f, phi, static):
        return respond(f, self.fn, self.zeta, self.gamma, self.coef(f), phi, static)

    def displacement(self, f, nodes):
        """Absolute complex motion of the mesh nodes at one frequency (len(nodes), 3)."""
        u = self.respond(f, self.phi[:, nodes], None if self.static_u is None else self.static_u[:, nodes])[0]
        return u + self.base_motion(f)[0] if self.base else u

    def von_mises(self, f):
        return peak_von_mises(self.respond(f, self.stress, self.static_s)[0])

    def _energies(self, fields):
        """Strain energy per mode of bodies and spring groups, kinetic energy per body, damping and the two self-checks."""
        mesh, bodies = self.mesh, self.snap["bodies"]
        M, nb = len(self.fn), len(bodies)
        self.body_E = fields["energy"]                                          # (M, nb)
        self.groups = fields["groups"]
        self.group_E = np.zeros((M, len(self.groups)))
        for s in fields["springs"]:
            self.group_E[:, s["group"]] += 0.5 * s["k"] * self.phi[:, s["node"], s["dof"]] ** 2
        from .vibdeck import body_volumes
        vol = body_volumes(mesh)
        tets, tb = mesh["tets"], mesh["tet_body"]
        dens = np.array([b["material"]["density"] * 1e-9 for b in bodies])
        self.body_kg = np.array([vol[tb == b].sum() * dens[b] * 1000 for b in range(nb)])
        Me = _mass_matrix()
        self.kin = np.zeros((M, nb))                                            # phi^T M phi per body
        self.kin_attached = np.zeros((M, nb))
        for b in range(nb):
            t = tets[tb == b]
            m = vol[tb == b] * dens[b]
            for i in range(M):
                pe = self.phi[i][t]                                             # (E, 10, 3)
                self.kin[i, b] = float((m * ((Me @ pe) * pe).sum(axis=(1, 2))).sum())
        self.attached_kg = np.zeros(nb)
        for ms in fields["masses"]:
            e = ms["m"] * (self.phi[:, ms["node"]] ** 2).sum(axis=1)
            self.kin[:, ms["body"]] += e
            self.kin_attached[:, ms["body"]] += e
            self.attached_kg[ms["body"]] += ms["m"] * 1000
        w2 = (2 * np.pi * self.fn) ** 2
        total = self.body_E.sum(axis=1) + self.group_E.sum(axis=1)
        elastic = self.fn > 0.5
        self.res_kinetic = float(np.abs(self.kin.sum(axis=1) - 1).max() * 100)
        self.res_strain = float(np.abs(total[elastic] / (w2[elastic] / 2) - 1).max() * 100) if elastic.any() else 0.0
        zk = np.r_[[body_damping(b["material"]) for b in bodies],
                   [CONN_DAMPING if g["damping"] is None else g["damping"] for g in self.groups]]
        E = np.concatenate([self.body_E, self.group_E], axis=1)
        self.zeta = np.where(elastic, E @ zk / np.maximum(total, 1e-30), FLOOR)
        self.zeta = np.maximum(self.zeta, FLOOR)
        if self.vib["damping"] is not None:
            self.zeta = np.full(M, float(self.vib["damping"]))


def frequencies(model, lo, hi, bands):
    """200 log-spaced points, 21 within +-5 half-bandwidths of each mode, and the running speeds."""
    pts = [np.geomspace(lo, hi, 200)]
    for fn, z in zip(model.fn, model.zeta):
        if fn > 0:
            pts.append(fn * (1 + z * np.linspace(-5, 5, 21)))
    pts += [np.linspace(a, b, 11) for a, b in bands]
    f = np.unique(np.concatenate(pts))
    return f[(f >= lo * (1 - 1e-9)) & (f <= hi * (1 + 1e-9))]


def excited_modes(model, fn, zeta, gamma, size, speeds=()):
    """Which modes (fn, zeta, gamma) the load really excites: a peak of at least EXCITED of the strongest one, or most of the response at a
    running speed; size: how much each moves the watched points."""
    elastic = fn > 0.5
    strength = np.zeros(len(fn))
    for i in np.nonzero(elastic)[0]:
        wi = 2 * np.pi * fn[i]
        strength[i] = abs(model.coef(fn[i])[0] @ gamma[i]) / (2 * zeta[i] * wi ** 2) * size[i]
    main = np.zeros(len(fn), bool)
    w2 = (2 * np.pi * fn) ** 2
    for s in speeds:
        for i in np.nonzero(elastic)[0]:                          # at the running speed closest to the mode
            f = float(np.clip(fn[i], s["fmin"], s["fmax"]))
            w = 2 * np.pi * f
            part = np.abs((model.coef(f)[0] @ gamma.T) / (w2 - w ** 2 + 2j * zeta * np.sqrt(w2) * w + 1e-30)) * size
            main[i] |= part[i] > 0.5 * part[elastic].sum()
    return elastic & (strength > 0) & ((strength >= EXCITED * strength.max()) | main)


def band_points(model, a, b):
    """Frequencies to search inside a running speed band (a == b: one point)."""
    if b - a < 1e-9:
        return np.array([a])
    near = (model.fn[:, None] * (1 + model.zeta[:, None] * np.linspace(-5, 5, 21))).ravel()
    return np.unique(np.concatenate([np.linspace(a, b, 41), near[(near > a) & (near < b)]]))


def process(rundir, mesh, fields, snapshot, timings, solver_name):
    """Writes the result files into rundir and returns the summary."""
    rundir = Path(rundir)
    vib, bodies = snapshot["vib"], snapshot["bodies"]
    md = Model(mesh, fields, snapshot)
    lo, hi = vib["range"]
    speeds = [{"name": s["name"], "order": o, "rpm": [s["min_rpm"], s["max_rpm"]], "fmin": o * s["min_rpm"] / 60,
               "fmax": o * s["max_rpm"] / 60} for s in vib["speeds"] for o in s["orders"]]

    # ---------------- curves: area-weighted mean motion of the watched faces, then the relative pairs
    from .vibdeck import Faces, body_volumes
    faces = Faces(mesh)
    curves, phiC, statC = [], [], []
    for o in vib["outputs"]:
        ids, w = faces.weights(o["body"], o["faces"], f"output {o['name']}")
        curves.append({"id": o["id"], "name": o["name"], "kind": "output"})
        phiC.append(np.einsum("mnc,n->mc", md.phi[:, ids], w))
        statC.append(None if md.static_u is None else np.einsum("mnc,n->mc", md.static_u[:, ids], w))
    pos_of = {c["id"]: i for i, c in enumerate(curves)}
    for i, r in enumerate(vib["relative"]):
        a, b = pos_of.get(r["a"]), pos_of.get(r["b"])
        if a is None or b is None:
            continue
        curves.append({"id": f"r{i + 1}", "name": r["name"], "kind": "relative"})
        phiC.append(phiC[a] - phiC[b])
        statC.append(None if statC[a] is None else statC[a] - statC[b])
    phiC = np.stack(phiC, axis=1)                                             # (M, K, 3)
    statC = None if md.static_u is None else np.stack(statC, axis=1)
    primary = next((k for k, c in enumerate(curves) if c["kind"] == "relative"), 0)
    absolute = np.array([c["kind"] == "output" for c in curves])

    def motion(f):
        u = md.respond(f, phiC, statC)
        if md.base:
            u[:, absolute] += md.base_motion(f)[:, None, :]
        return u

    def transmissibility(f, amp):
        return amp / peak_amplitude(md.base_motion(f))

    f = frequencies(md, lo, hi, [(s["fmin"], s["fmax"]) for s in speeds])
    u = motion(f)
    amp = peak_amplitude(u) * 1000                                            # um, (F, K)
    size = peak_amplitude(phiC)                                               # (M, K)

    def mode_at(freq, k):
        q = np.abs(modal_coords(freq, md.fn, md.zeta, md.gamma, md.coef(freq))[0])
        return int(np.argmax(q * size[:, k]))

    results = []
    for k, c in enumerate(curves):
        a = amp[:, k]
        local = [i for i in range(1, len(f) - 1) if a[i] > a[i - 1] and a[i] >= a[i + 1]]
        def point(i):
            m = mode_at(f[i], k)
            p = {"freq": _r(f[i], 6), "amp_um": _r(a[i]), "mode": m + 1, "damping": _r(md.zeta[m], 3)}
            if i in (0, len(f) - 1):                    # highest where the range stops, still rising: no resonance peak
                p["edge"] = True
            return p
        top = int(np.argmax(a))
        peaks = [point(i) for i in sorted(local, key=lambda i: -a[i])[:5] or [top]]
        results.append({**c, "peak": point(top), "peaks": peaks, "speeds": []})
    for s in speeds:
        g = band_points(md, s["fmin"], s["fmax"])
        ug = motion(g)
        A = peak_amplitude(ug)                                                # mm
        W = 2 * np.pi * g[:, None]
        vel = W * np.sqrt((np.abs(ug) ** 2).sum(-1) / 2)
        acc = W ** 2 * A / G
        for k, res in enumerate(results):
            i = int(np.argmax(A[:, k]))
            row = {"speed": s["name"], "order": s["order"], "freq": _r(g[i], 6), "rpm": _r(g[i] * 60 / s["order"], 6),
                   "amp_um": _r(A[i, k] * 1000), "velocity_mm_s": _r(vel[:, k].max()), "accel_g": _r(acc[:, k].max())}
            if md.base and res["kind"] == "output":
                row["transmissibility"] = _r(transmissibility(g[i], A[i, k])[0])
            res["speeds"].append(row)
    if md.base:
        for k, res in enumerate(results):
            if res["kind"] == "output":
                res["peak"]["transmissibility"] = _r(transmissibility(res["peak"]["freq"], res["peak"]["amp_um"] / 1000)[0])

    rows = results[primary]["speeds"]
    worst = dict(max(rows, key=lambda r: r["amp_um"]), curve=results[primary]["id"]) if rows else None
    f_worst = worst["freq"] if worst else results[primary]["peak"]["freq"]
    f_peak = results[primary]["peak"]["freq"]

    for k, res in enumerate(results):                # x / y / z amplitude at the worst speed (else at the peak)
        row = max(res["speeds"], key=lambda r: r["amp_um"]) if res["speeds"] else res["peak"]
        res["xyz_um"] = [_r(x) for x in np.abs(motion(np.array([row["freq"]]))[0, k]) * 1000]

    # ---------------- which modes the load really excites, and how far the running speeds are from them
    elastic = md.fn > 0.5
    excited = excited_modes(md, md.fn, md.zeta, md.gamma, size.max(axis=1), speeds)
    margins = []
    for s in speeds:
        best = None
        for i in np.nonzero(excited)[0]:
            fi = md.fn[i]
            d = max(0.0, (s["fmin"] - fi) / s["fmin"], (fi - s["fmax"]) / s["fmax"]) * 100
            if best is None or d < best[0]:
                best = (d, int(i))
        weak = None                                  # a nearby mode that this load hardly excites must not be hidden
        for i in np.nonzero(elastic & ~excited)[0]:
            fi = md.fn[i]
            d = max(0.0, (s["fmin"] - fi) / s["fmin"], (fi - s["fmax"]) / s["fmax"]) * 100
            if d < min(20, 100 if best is None else best[0]) and (weak is None or d < weak["margin_pct"]):
                weak = {"mode": int(i) + 1, "freq": _r(fi, 6), "margin_pct": _r(d, 3)}
        margins.append({"speed": s["name"], "order": s["order"], "band": [_r(s["fmin"], 6), _r(s["fmax"], 6)], "weak": weak,
                        "mode": None if best is None else best[1] + 1,
                        "mode_freq": None if best is None else _r(md.fn[best[1]], 6),
                        "margin_pct": None if best is None else _r(best[0], 3),
                        "too_close": bool(best is not None and best[0] < 20)})

    # ---------------- stress at the worst running speed and at the highest peak
    sv = surface_vertices(mesh)
    vnode = sv["node"]
    nodes = mesh["nodes"]
    nb = len(bodies)
    body_nodes = [np.unique(mesh["tets"][mesh["tet_body"] == b]) for b in range(nb)]
    face_of_node = [{} for _ in range(nb)]
    for t, fid, b in zip(mesh["tri6"], mesh["tri_face"], mesh["tri_body"]):
        if fid >= 0:
            for n in t.tolist():
                face_of_node[b].setdefault(n, int(fid))
    vm_at = {}

    def stress_at(freq):
        vm = vm_at.setdefault(freq, md.von_mises(freq))
        per = []
        for b in range(nb):
            n = int(body_nodes[b][np.argmax(vm[body_nodes[b]])])
            per.append({"value": float(vm[n]), "node": n, "face": face_of_node[b].get(n)})
        b = max(range(nb), key=lambda b: per[b]["value"])
        return {"freq": _r(freq, 6), "value": _r(per[b]["value"]), "body": bodies[b]["id"], "face": per[b]["face"],
                "point": [round(float(x), 3) for x in nodes[per[b]["node"]]]}, per

    sw, per_w = stress_at(f_worst)
    sp, per_p = stress_at(f_peak)
    strengths = [b["material"]["strength"] * (b["material"]["knockdown"] if b["material"].get("printed") else 1.0) for b in bodies]
    sfs = [(strengths[b] / max(per_w[b]["value"], per_p[b]["value"]), b) for b in range(nb)
           if max(per_w[b]["value"], per_p[b]["value"]) > 1e-12]
    sf, weak_body = min(sfs) if sfs else (None, 0)
    at_speed = [strengths[b] / per_w[b]["value"] for b in range(nb) if per_w[b]["value"] > 1e-12] if rows else []
    stress = {"worst_speed": sw, "peak": sp, "safety_factor": None if sf is None else _r(sf), "body": bodies[weak_body]["id"],
              "safety_factor_speed": _r(min(at_speed)) if at_speed else None,
              "strength_mpa": _r(strengths[weak_body]),
              "note": "peak over one cycle against static strength; fatigue is not checked"}

    # ---------------- weak spots of the mode that dominates the response at the worst speed
    dom = mode_at(f_worst, primary)
    mates = {m["id"]: f"mate {m['id']} {m['type']}" for m in snapshot.get("mate_report") or []}
    links = {ln["id"]: ln["name"] for ln in vib["links"]}
    supports = {bc["id"]: bc["name"] for bc in snapshot["bcs"] if bc["kind"] == "fixed"}
    total = md.body_E[dom].sum() + md.group_E[dom].sum()
    strain = []
    for b in range(nb):
        strain.append({"kind": "body", "id": bodies[b]["id"], "label": body_label(bodies[b]),
                       "share": md.body_E[dom, b] / max(total, 1e-30), "face": per_w[b]["face"], "stress_mpa": _r(per_w[b]["value"], 3)})
    merged = {}
    for gi, g in enumerate(md.groups):
        merged.setdefault((g["kind"], g["id"]), []).append(gi)
    for (kind, gid), gis in merged.items():
        top = max(gis, key=lambda i: md.group_E[dom, i])
        g = md.groups[top]
        label = mates.get(gid, f"mate {gid}") if kind == "joint" else f"link '{links[gid]}'" if kind == "link" else f"support '{supports[gid]}'"
        strain.append({"kind": kind, "id": gid, "label": label, "share": md.group_E[dom, gis].sum() / max(total, 1e-30),
                       "what": g["what"], "k": g["k"], "basis": g["basis"]})
    all_strain = list(strain)
    kin_total = md.kin[dom].sum()
    kinetic = [{"body": bodies[b]["id"], "label": body_label(bodies[b]), "share": md.kin[dom, b] / kin_total,
                "attached_share": _r(md.kin_attached[dom, b] / kin_total, 3)} for b in range(nb)]
    motion_of = []
    for b in range(nb):
        t = mesh["tets"][mesh["tet_body"] == b]
        pe = md.phi[dom][t]
        e = ((_mass_matrix() @ pe) * pe).sum(axis=1)                              # (E, 3)
        per = (body_volumes(mesh)[mesh["tet_body"] == b] * bodies[b]["material"]["density"] * 1e-9) @ e
        for ms in fields["masses"]:
            if ms["body"] == b:
                per = per + ms["m"] * md.phi[dom][ms["node"]] ** 2
        order = np.argsort(-per)
        along = "xyz"[order[0]] + ("+" + "xyz"[order[1]] if per[order[1]] > 0.5 * per[order[0]] else "")
        motion_of.append({"body": bodies[b]["id"], "label": body_label(bodies[b]), "axis": along, "share": _r(per.sum() / kin_total, 3)})
    motion_of = [x for x in sorted(motion_of, key=lambda x: -x["share"]) if x["share"] >= 0.05][:3]
    strain = [dict(x, share=_r(x["share"], 3)) for x in sorted(strain, key=lambda x: -x["share"])[:3]]
    kinetic = [dict(x, share=_r(x["share"], 3)) for x in sorted(kinetic, key=lambda x: -x["share"])[:3]]

    # ---------------- what small changes would do, and whether stiffness, resonance or mass sets the level
    goal = vib.get("goal")
    names = [c["name"] for c in curves]
    jk = names.index(goal["output"]) if goal and goal.get("output") in names else primary
    metric = goal["metric"] if goal and goal.get("metric") in ("peak", "margin") else "at_speed"
    mb, kb = vibeffect.body_matrices(mesh, md.phi[:, :len(nodes)], bodies, _mass_matrix())
    matt, kg_ = np.zeros_like(mb), np.zeros((len(md.groups), len(md.fn), len(md.fn)))
    for ms in fields["masses"]:
        at = md.phi[:, ms["node"]]
        matt[ms["body"]] += ms["m"] * at @ at.T
    for sp_ in fields["springs"]:
        at = md.phi[:, sp_["node"], sp_["dof"]]
        kg_[sp_["group"]] += sp_["k"] * np.outer(at, at)
    md.matrices = (mb, matt, kb, kg_)
    w2 = (2 * np.pi * md.fn) ** 2
    res_effect = 0.0
    if elastic.any():                                        # K_b must give the solver's strain energies
        off = np.abs(np.diagonal(kb, axis1=1, axis2=2).T - 2 * md.body_E)
        res_effect = float((off[elastic].max(axis=1) / w2[elastic]).max() * 100)
    springs_ = [(kind, gid, next(x["label"] for x in all_strain if (x["kind"], x["id"]) == (kind, gid)), gis)
                for (kind, gid), gis in merged.items()]
    items = {"bodies": [(b["id"], body_label(b), b.get("part")) for b in bodies], "springs": springs_}
    names_of = {(kind, gid): next(x["label"] for x in all_strain if (x["kind"], x["id"]) == (kind, gid)) for kind, gid in merged}
    group_names = [names_of.get((g["kind"], g["id"]), str(g["id"])) for g in md.groups]
    effects = vibeffect.predict(md, fields["masses"], phiC, statC, jk, bool(absolute[jk]), speeds, (lo, hi), metric, items,
                                md.body_kg, md.attached_kg, goal, vibeffect.guesses(md.groups, group_names))
    push = None if fields.get("push_u") is None else vibeffect.push_check(mesh, fields["push_u"], fields["push"], bodies, _mass_matrix())
    effects.update(output=names[jk], metric=metric if speeds else "peak")
    regime = regime_note = None
    if worst:
        regime, _, regime_note = vibeffect.regime(md, f_worst, phiC[:, primary],
                                                  None if statC is None else statC[:, primary] - (
                                                      md.gamma / np.where(w2 > 0, w2, np.inf)[:, None]).T @ phiC[:, primary])
        unbalance = sum(bc["magnitude"] for bc in snapshot["bcs"] if bc["kind"] == "unbalance")
        total_kg = float(md.body_kg.sum() + md.attached_kg.sum())
        if regime == "mass" and unbalance:
            regime_note += (f"; estimate: even well tuned, about unbalance / moving mass = {float(f'{unbalance / total_kg:.2g}'):g} um "
                            f"({total_kg:.3g} kg in all) remains")

    # ---------------- estimates and warnings
    estimates = []
    if vib["damping"] is not None:
        estimates.append(f"damping {vib['damping']:g} on every mode (given)")
    else:
        for name, z in sorted({(b["material"].get("name") or b["material"]["key"], body_damping(b["material"])) for b in bodies}):
            estimates.append(f"damping of {name}: {z:g} (default estimate)")
        if any(g["damping"] is None for g in md.groups):
            estimates.append(f"damping of joints, links and flexible supports: {CONN_DAMPING:g} (default estimate)")
    for g in md.groups:
        k = g["k"] if not isinstance(g["k"], list) else "/".join(f"{x:g}" for x in g["k"])
        k = k if isinstance(k, str) else f"{k:g}"
        unit = "N mm/rad" if g["what"] in ("rot", "drive_rot", "tilt") else "N/mm"
        label = mates.get(g["id"], f"mate {g['id']}") if g["kind"] == "joint" else (
            f"link '{links[g['id']]}'" if g["kind"] == "link" else f"support '{supports[g['id']]}'")
        estimates.append(f"{label}: {g['what']} {k} {unit} ({g['basis'] or 'no basis given'})")
    warnings = locked_warnings(snapshot.get("mate_report"))
    warnings += [f"link '{ln['name']}' has no effect: both its sides are the same bonded faces, which are glued rigidly"
                 for ln in vib["links"] if ln.get("glued")]
    warnings += [f"mate {m['id']} {m['type']}: {m['note']}" for m in snapshot.get("mate_report") or [] if m.get("note")]
    if len(md.fn) >= vib["modes"] and md.fn.max() < 1.5 * hi:
        warnings.append(f"the highest mode ({md.fn.max():.4g} Hz) is below 1.5 x the end of the range ({hi:.4g} Hz): raise modes")
    if md.static_u is None:
        warnings.append("no static correction (free motion remains): modes above the computed ones are missing")
    if md.res_kinetic > 2:
        warnings.append(f"kinetic energy check off by {md.res_kinetic:.2g}%: treat the energy shares and damping with care")
    if md.res_strain > 2:
        warnings.append(f"strain energy check off by {md.res_strain:.2g}%: treat the energy shares and damping with care")
    if res_effect > 2:
        warnings.append(f"stiffness check of the predicted effects off by {res_effect:.2g}%: treat them with care")

    # ---------------- files
    V = len(vnode)
    pos = nodes[vnode].astype(np.float32)
    tail = sv["idx"].astype("<u4").tobytes() + sv["face"].astype("<i4").tobytes() + sv["tri_body"].astype("<i4").tobytes()
    frames, picks = [], [(r["freq"], f"{r['speed']}{'' if r['order'] == 1 else ' x%g' % r['order']}", "speed") for r in rows]
    picks += [(p["freq"], f"peak {p['freq']:.4g} Hz", "peak") for p in results[primary]["peaks"]]
    for c, res in enumerate(results):
        picks += [(p["freq"], f"peak {p['freq']:.4g} Hz", "peak") for p in res["peaks"]] if c != primary else []
    blob = []
    for freq, label, kind in picks:
        if len(frames) >= N_FRAMES or any(abs(freq - x["freq"]) <= 0.005 * x["freq"] for x in frames):
            continue
        uu = md.displacement(freq, vnode)
        vm = (vm_at[freq] if freq in vm_at else md.von_mises(freq))[vnode]
        blob += [uu.real.astype("<f4").tobytes(), uu.imag.astype("<f4").tobytes(), vm.astype("<f4").tobytes()]
        frames.append({"freq": freq, "label": label, "kind": kind, "max_disp_um": _r(peak_amplitude(uu).max() * 1000),
                       "max_vm": _r(vm.max())})
    (rundir / "vib.bin").write_bytes(b"".join(blob))

    uw = md.displacement(f_worst, vnode)
    am = peak_amplitude(uw)
    top = int(np.argmax(am))
    theta = -0.5 * np.angle((uw[top] * uw[top]).sum())
    disp = (uw * np.exp(1j * theta)).real.astype("<f4")
    vms = vm_at[f_worst][vnode].astype("<f4")
    (rundir / "surface.bin").write_bytes(b"".join(a.tobytes() for a in (pos.astype("<f4"), disp, vms, am.astype("<f4"))) + tail)

    shapes = []
    for i in range(len(md.fn)):
        s = md.phi[i][vnode]
        shapes.append((s / (np.linalg.norm(s, axis=1).max() or 1.0)).astype("<f4").tobytes())
    (rundir / "modes.bin").write_bytes(b"".join(shapes))

    modes = [{"n": i + 1, "freq": round(float(x), 4), "damping": _r(z, 3), "excited": bool(e)}
             for i, (x, z, e) in enumerate(zip(md.fn, md.zeta, excited))]
    curves_json = {
        "fmin": lo, "fmax": hi, "freq": _sig(f),
        "curves": [{**c, "amp_um": _sig(amp[:, k], 5),
                    **({"transmissibility": _sig(transmissibility(f, amp[:, k] / 1000), 5)} if md.base and c["kind"] == "output" else {})}
                   for k, c in enumerate(curves)],
        "primary": curves[primary]["id"], "speeds": speeds, "modes": modes,
        "peaks": [{"curve": r["id"], **p} for r in results for p in r["peaks"]], "frames": frames,
    }
    (rundir / "vib.json").write_text(json.dumps(curves_json, separators=(",", ":")))

    mass = [{"id": b["id"], "label": body_label(b), "kg": _r(md.body_kg[i]), "attached_kg": _r(md.attached_kg[i])}
            for i, b in enumerate(bodies)]
    mi = mesh.get("info") or {}
    summary = {
        "type": "vibration", "range": [_r(lo, 6), _r(hi, 6)],
        "damping": {"mode": "auto" if vib["damping"] is None else "explicit", "min": _r(md.zeta.min(), 3), "max": _r(md.zeta.max(), 3)},
        "results": results, "primary": curves[primary]["id"], "worst": worst,
        "peak_um": results[primary]["peak"]["amp_um"], "margins": margins, "stress": stress,
        "safety_factor": stress["safety_factor"], "max_vm": max((sw, sp), key=lambda x: x["value"]),
        "max_disp": {"value": float(am.max())},
        "weak_spots": {"mode": dom + 1, "freq": round(float(md.fn[dom]), 4), "at_freq": f_worst, "strain": strain, "kinetic": kinetic,
                       "motion": motion_of},
        "effects": effects, "push": push, "regime": regime, "regime_note": regime_note,
        "modes": modes, "mass": {"bodies": mass, "total_kg": _r(md.body_kg.sum() + md.attached_kg.sum())},
        "estimates": estimates, "warnings": warnings,
        "checks": {"kinetic_residual_pct": _r(md.res_kinetic, 3), "strain_residual_pct": _r(md.res_strain, 3),
                   "effect_residual_pct": _r(res_effect, 3)},
        "bodies": [{"id": b["id"], "name": b.get("instance_name") or b["part_name"], "part": b["part"], "instance": b.get("instance"),
                    "material": b["material"].get("name") or b["material"]["key"]} for b in bodies],
        "mesh": {"nodes": int(len(nodes)), "elements": int(len(mesh["tets"])), "element_size": mesh.get("element_size"),
                 "mode": mi.get("mode", "fragment"), "fallback": mi.get("fallback")},
        "solver": solver_name, "timings": timings, "spring_note": snapshot.get("spring_note"),
        "joints": {"mates": snapshot.get("mate_report") or [], "pinned": 0, "free_motion": (snapshot.get("mech") or {}).get("mech", 0)},
        "caveat": " ".join(filter(None, [CAVEAT, snapshot.get("spring_note")])),
    }
    layout = {"vertices": V, "triangles": int(len(sv["idx"])), "has_body": True, "bodies": nb, "modes": len(modes),
              "frames": len(frames), "bbox": [pos.min(axis=0).round(4).tolist(), pos.max(axis=0).round(4).tolist()]}
    (rundir / "results.json").write_text(json.dumps({"summary": summary, "layout": layout}))
    return summary
