"""What a small change would do (contract 20): reduced mass and stiffness matrices per body and per spring group on the solved
modes, and the small system solved again for a changed design.

    M_b = phi^T M_b phi (consistent tet10 mass)     K_b = phi^T K_b phi (4 Gauss points: exact for straight edges)
    (diag(w_i^2) + a K_x - w^2 (I + c M_x) + i C) q = gamma'

The damping ratio of a mode stays with its shape; the static correction of the unchanged design is kept."""
import numpy as np

from . import known

CHUNK = 2000                                     # elements at a time: about 30 MB of work arrays with 20 modes
STIFFER, HEAVIER = 0.2, 0.1
GUESS_LOW, GUESS_HIGH = 0.6, 1.6                 # a guessed stiffness is easily this far off
_A, _B = 0.5854101966249685, 0.1381966011250105
_EDGES = ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))


def _dshape():
    """dN/dL at the 4 Gauss points (4, 10, 4), gmsh node order."""
    out = np.zeros((4, 10, 4))
    for g in range(4):
        L = np.full(4, _B)
        L[g] = _A
        for i in range(4):
            out[g, i, i] = 4 * L[i] - 1
        for n, (i, j) in enumerate(_EDGES, 4):
            out[g, n, i], out[g, n, j] = 4 * L[j], 4 * L[i]
    return out


def _elasticity(E, nu):
    lam, mu = E * nu / ((1 + nu) * (1 - 2 * nu)), E / (2 * (1 + nu))
    D = np.diag([2 * mu] * 3 + [mu] * 3)
    D[:3, :3] += lam
    return D


def body_matrices(mesh, phi, bodies, Me):
    """-> (M_b, K_b), both (bodies, M, M)."""
    M, nb = len(phi), len(bodies)
    mass, stiff = np.zeros((nb, M, M)), np.zeros((nb, M, M))
    dN = _dshape()
    P = np.ascontiguousarray(phi.transpose(1, 2, 0))              # (nodes, 3, M)
    for b, body in enumerate(bodies):
        mat = body["material"]
        D, dens = _elasticity(mat["E"], mat["nu"]), mat["density"] * 1e-9
        tets = mesh["tets"][mesh["tet_body"] == b]
        for start in range(0, len(tets), CHUNK):
            t = tets[start:start + CHUNK]
            x = mesh["nodes"][t[:, :4]]
            J = (x[:, 1:] - x[:, :1]).transpose(0, 2, 1)          # dx/dL1..3 as columns
            vol = np.abs(np.linalg.det(J)) / 6
            gl = np.linalg.inv(J)
            gl = np.concatenate([-gl.sum(axis=1, keepdims=True), gl], axis=1)          # grad L0..L3 (E, 4, 3)
            u = P[t]                                              # (E, 10, 3, M)
            E = len(t)
            flat = u.reshape(E, 10, 3 * M)
            Y = (Me @ flat) * (vol * dens)[:, None, None]
            mass[b] += flat.reshape(-1, M).T @ Y.reshape(-1, M)
            dX = (dN[None] @ gl[:, None]).transpose(0, 1, 3, 2)   # (E, 4, 3, 10)
            G = (dX @ flat[:, None]).reshape(E, 4, 3, 3, M)       # G[.., i, j, mode] = du_j / dx_i
            eps = np.stack([G[:, :, 0, 0], G[:, :, 1, 1], G[:, :, 2, 2], G[:, :, 0, 1] + G[:, :, 1, 0],
                            G[:, :, 1, 2] + G[:, :, 2, 1], G[:, :, 2, 0] + G[:, :, 0, 2]], axis=2)      # (E, 4, 6, M)
            sig = (D @ eps) * (vol / 4)[:, None, None, None]
            stiff[b] += eps.reshape(-1, M).T @ sig.reshape(-1, M)
    return mass, stiff


def base_forces(mesh, phi, bodies, masses, axis):
    """Modal forces of the inertia load of 1 mm/s2 base motion, per body and per body's attached masses: two (bodies, M)."""
    M, nb, N = len(phi), len(bodies), len(mesh["nodes"])
    along = phi @ axis                                            # (M, nall)
    w = np.concatenate([np.full(4, -1 / 20), np.full(6, 1 / 5)])
    own, attached = np.zeros((nb, M)), np.zeros((nb, M))
    x = mesh["nodes"][mesh["tets"][:, :4]]
    vol = np.abs(np.linalg.det(x[:, 1:] - x[:, :1])) / 6
    for b, body in enumerate(bodies):
        sel = mesh["tet_body"] == b
        per = np.zeros(N)
        np.add.at(per, mesh["tets"][sel], (vol[sel] * body["material"]["density"] * 1e-9)[:, None] * w[None])
        own[b] = -along[:, :N] @ per
    for ms in masses:
        attached[ms["body"]] -= ms["m"] * along[:, ms["node"]]
    return own, attached


def changed(lam, zeta, K=None, M=None):
    """Modes of the changed small system in the basis of the solved ones: (fn Hz, zeta, V)."""
    n = len(lam)
    Li = np.linalg.inv(np.linalg.cholesky(np.eye(n) if M is None else np.eye(n) + M))
    A = Li @ (np.diag(lam) if K is None else np.diag(lam) + K) @ Li.T
    w2, Y = np.linalg.eigh((A + A.T) / 2)
    V = Li.T @ Y
    share = V ** 2 / (V ** 2).sum(axis=0)
    return np.sqrt(np.maximum(w2, 0)) / (2 * np.pi), share.T @ zeta, V


def push_check(mesh, push_u, F, bodies, Me):
    """How far the judged point gives way under 1 N along x, y, z -> {"um_per_n": [x, y, z], "share": {body id: largest part of the
    deforming energy it takes in any of the three pushes}}. The share says whether the push loads a part at all."""
    N = push_u.shape[1]
    moved = np.einsum("anc,bnc->ab", push_u, np.array([f[:N] for f in F]))      # (push, direction measured) in mm/N
    K = body_matrices(mesh, push_u, bodies, Me)[1]
    work = np.maximum(np.diagonal(moved), 1e-30)
    return {"um_per_n": [float(f"{x:.5g}") for x in np.linalg.norm(moved, axis=1) * 1000],
            "share": {b["id"]: float(f"{(np.diagonal(K[i]) / work).max():.3g}") for i, b in enumerate(bodies)}}


def guesses(groups, names):
    """The guessed stiffnesses, those with the same value together (the same kind of bearing or screw): [(label, [group index])], all together last.
    names: the label of each group."""
    found = {}
    for i, g in enumerate(groups):
        if known.is_guess(g["basis"]):
            k = max(g["k"]) if isinstance(g["k"], list) else g["k"]
            found.setdefault((g["what"] in known.TURNING, k), []).append(i)
    out = []
    for (turning, k), gis in sorted(found.items(), key=lambda x: (x[0][0], -len(x[1]))):
        who = list(dict.fromkeys(names[i] for i in gis))
        out.append((f"{k:g} {'N mm/rad' if turning else 'N/mm'} of " + ", ".join(who[:2]) + (f" and {len(who) - 2} more" if len(who) > 2 else ""), gis))
    return out + ([("all guessed values", [i for _, g in out for i in g])] if len(out) > 1 else [])


def predict(md, masses, phiC, statC, k, absolute, speeds, span, metric, items, body_kg, attached_kg, goal, guessed=()):
    """Effects of small changes on one judged curve. phiC (M, K, 3), statC (C, K, 3) | None; k: the curve; speeds: bands;
    span: (lo, hi); metric: at_speed | peak | margin; items: {"bodies": [(id, label, part)], "springs": [(kind, id, label, [gi])]}.
    -> {"value", "items": [{kind, id, label, change, by_pct, effect}], "reach"}. effect: % of the value (margin: points)."""
    from .vibpost import band_points, excited_modes, frequencies, peak_amplitude, respond
    from .vibration import base_axis
    mesh, bodies = md.mesh, md.snap["bodies"]
    lam = (2 * np.pi * md.fn) ** 2
    phi1 = phiC[:, k]
    static = None
    if statC is not None:                                        # the static correction of the unchanged design
        flex = md.gamma / np.where(lam > 0, lam, np.inf)[:, None]
        static = statC[:, k] - flex.T @ phi1
    moved = None
    if md.base:
        moved = base_forces(mesh, md.phi, bodies, masses, base_axis(md.base["axis"]))
    Mb, Matt, Kb, Kg = md.matrices
    if not speeds:
        metric = "peak"

    def value(K=None, M=None, load=None):
        fn, z, V = changed(lam, md.zeta, K, M)
        gamma = md.gamma
        if load is not None and md.base:                         # more mass also loads a shaking base more
            gamma = gamma.copy()
            gamma[:, -1] += load
        gamma = V.T @ gamma
        pc = V.T @ phi1
        if metric == "margin":
            excited = excited_modes(md, fn, z, gamma, np.linalg.norm(np.abs(pc), axis=1), speeds)
            d = [max(0.0, (s["fmin"] - f) / s["fmin"], (f - s["fmax"]) / s["fmax"]) * 100 for s in speeds for f in fn[excited]]
            return min(d, default=100.0)
        new = type("Modes", (), {"fn": fn, "zeta": z})
        f = frequencies(new, *span, []) if metric == "peak" else \
            np.concatenate([band_points(new, s["fmin"], s["fmax"]) for s in speeds])
        u = respond(f, fn, z, gamma, md.coef(f), pc)
        if static is not None:
            u = u + md.coef(f) @ static
        if md.base and absolute:
            u = u + md.base_motion(f)
        return float(peak_amplitude(u).max() * 1000)

    v0 = value()
    effect = lambda v: v - v0 if metric == "margin" else (v / v0 - 1) * 100 if v0 > 0 else 0.0        # noqa: E731
    out = []

    def add(kind, gid, label, change, by, **mod):
        out.append({"kind": kind, "id": gid, "label": label, "change": change, "by_pct": round(by * 100),
                    "effect": round(float(effect(value(**mod))), 2)})
    for b, (bid, label, _) in enumerate(items["bodies"]):
        add("body", bid, label, "stiffness", STIFFER, K=STIFFER * Kb[b])
        add("body", bid, label, "mass", HEAVIER, M=HEAVIER * Mb[b], load=None if moved is None else HEAVIER * moved[0][b])
        if attached_kg[b] > 0:
            add("body", bid, label, "attached mass", HEAVIER, M=HEAVIER * Matt[b],
                load=None if moved is None else HEAVIER * moved[1][b])
    for kind, gid, label, gis in items["springs"]:
        add(kind, gid, label, "stiffness", STIFFER, K=STIFFER * sum(Kg[i] for i in gis))
    guess = [{"label": label, "factor": f, "groups": [[md.groups[i][k] for k in ("kind", "id", "what")] for i in gis], "value": float(f"{value(K=(f - 1) * sum(Kg[i] for i in gis)):.4g}")}
             for label, gis in guessed for f in (GUESS_LOW, GUESS_HIGH)]
    if len(guessed) > 1:                                         # which value matters most when only all together turn the result: one known, the others off
        everything = guessed[-1][1]
        for x in guess[-2:]:
            x["without"] = {label: float(f"{value(K=(x['factor'] - 1) * sum(Kg[i] for i in everything if i not in gis)):.4g}") for label, gis in guessed[:-1]}
    return {"value": float(f"{v0:.4g}"), "guess": guess, "items": out, "reach": _reach(out, value, Mb, Kb, moved, items, body_kg, goal, metric)}


def _reach(out, value, Mb, Kb, moved, items, body_kg, goal, metric):
    """The best the judged value gets with all the parts that may change changed at once: stiffer where it helps (or
    everywhere) and their mass up to the mass limit where more helps, -10% where more hurts. Stiffer means +20%, or more where
    the mass limit is generous enough to buy more (stiffness ~ mass squared): the hint must not call a reachable target lost."""
    if not goal or goal.get("target") is None or goal.get("metric") != metric:
        return None
    allowed = [b for b, x in enumerate(items["bodies"]) if x[2] in (goal.get("parts") or [])]
    if not allowed:
        return None
    better = (lambda e: e > 0) if metric == "margin" else (lambda e: e < 0)
    fx = {(x["id"], x["change"]): x["effect"] for x in out if x["kind"] == "body"}
    stiff = [b for b in allowed if better(fx[items["bodies"][b][0], "stiffness"])]
    more = [b for b in allowed if better(fx[items["bodies"][b][0], "mass"])]
    less = [b for b in allowed if b not in more and fx[items["bodies"][b][0], "mass"] != 0]
    limit = (goal.get("limits") or {}).get("mass_pct")
    budget = (50.0 if limit is None else limit) / 100 * body_kg.sum() + HEAVIER * body_kg[less].sum()
    add = min(0.5, budget / body_kg[more].sum()) if more else 0.0
    share = {**{b: add for b in more}, **{b: -HEAVIER for b in less}}
    zero = np.zeros_like(Kb[0])
    stiffer = max(STIFFER, (1 + (50.0 if limit is None else limit) / 100) ** 2 - 1)
    got = [value()]
    for who, masses in ((stiff, {}), (stiff, share), (allowed, share), (stiff, {b: add for b in more})):
        got.append(value(K=stiffer * sum((Kb[b] for b in who), zero), M=sum((c * Mb[b] for b, c in masses.items()), zero),
                         load=None if moved is None else sum((c * moved[0][b] for b, c in masses.items()), zero[0])))
    softer = [b for b in allowed if b not in stiff]               # less stiffness can help too (above or at a resonance)
    if softer:
        got.append(value(K=stiffer * sum((Kb[b] for b in stiff), zero) - (1 - 1 / (1 + stiffer)) * sum((Kb[b] for b in softer), zero),
                         M=sum((c * Mb[b] for b, c in share.items()), zero),
                         load=None if moved is None else sum((c * moved[0][b] for b, c in share.items()), zero[0])))
    best = max(got) if metric == "margin" else min(got)
    return {"best": float(f"{best:.4g}"), "metric": metric, "stiffer_pct": round(stiffer * 100)}


def regime(md, f, phi1, static1):
    """Which modes carry the response of one curve at the frequency f: -> (kind, mode index, sentence).
    phi1 (M, 3), static1 (C, 3) | None."""
    from .vibpost import modal_coords, peak_amplitude
    q = np.abs(modal_coords(f, md.fn, md.zeta, md.gamma, md.coef(f))[0])
    part = q * peak_amplitude(phi1)
    near = np.abs(md.fn - f) <= 0.2 * f
    share = {"resonance": part[near].sum(), "stiffness": part[~near & (md.fn > f)].sum(), "mass": part[~near & (md.fn <= f)].sum()}
    if static1 is not None:                                      # the modes above the computed ones
        share["stiffness"] += float(peak_amplitude(md.coef(f)[0] @ static1))
    kind = max(share, key=share.get)
    side = {"resonance": near, "stiffness": ~near & (md.fn > f), "mass": ~near & (md.fn <= f)}[kind]
    if not side.any():
        return kind, None, "below all computed resonances: stiffness sets the level, mass matters little"
    i = int(np.argmax(np.where(side, part, -1)))
    at = f"{float(f'{md.fn[i]:.3g}'):g} Hz"
    text = {"mass": f"above the main resonance ({at}): moving mass sets the level, more stiffness brings the resonance closer",
            "stiffness": f"below the main resonance ({at}): stiffness sets the level, mass matters little",
            "resonance": f"at the main resonance ({at}, {abs(md.fn[i] - f) / f * 100:.0f}% away): move it away from the running "
                         "speed (stiffness or mass) or add damping"}[kind]
    return kind, i, text
