"""CalculiX input of a vibration run (contract 20) and its result files.

One deck: a *STATIC step per unit load case (for the static correction; left out when free motion remains), then *FREQUENCY with
displacements, stresses and the strain energy per body. Loads are written as consistent nodal forces (also the inertia load of a
shaking base), so the modal forces phi.F in vibpost.py use exactly the same vectors.

Joints and links: the face nodes of each side (of a side much larger than the other: only those next to it) are tied rigidly to
reference nodes T, R at the joint point. A blocked direction
without stiffness is a linear equation; a spring is an extra node L with L = row . (motion of B - motion of A) and a SPRING1 to
ground on it. Flexible fixtures: SPRING1 per face node by area share. Attached masses: *MASS on face nodes, or on a node at the
centre of gravity that the face nodes follow rigidly."""
import math
import re
from pathlib import Path

import numpy as np

from . import joints, materials
from .multibody import closest_dist
from .solvers import SolverError

ORDER = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]          # gmsh -> CalculiX node order of the 10-node tetrahedron


def num(v):
    return f"{v:.7E}"                            # ccx rejects forms like 1e+08


def body_volumes(mesh):
    x = mesh["nodes"][mesh["tets"][:, :4]]
    return np.abs(np.einsum("ij,ij->i", x[:, 1] - x[:, 0], np.cross(x[:, 2] - x[:, 0], x[:, 3] - x[:, 0]))) / 6


class Faces:
    """Area weights of the mid-side nodes of selected faces (corner nodes carry nothing under a constant traction)."""

    def __init__(self, mesh):
        self.mesh = mesh
        p = mesh["nodes"][mesh["tri6"]]
        sub = [(0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5)]
        self.area = sum(0.5 * np.linalg.norm(np.cross(p[:, b] - p[:, a], p[:, c] - p[:, a]), axis=1) for a, b, c in sub)

    def select(self, body, faces, name):
        sel = np.isin(self.mesh["tri_face"], faces) & (self.mesh["tri_body"] == body)
        if not sel.any():
            raise SolverError(f"{name}: none of its faces is on the mesh (pick it again or use a finer mesh)")
        return sel

    def weights(self, body, faces, name):
        """(node ids, area share of each; sums to 1)."""
        sel = self.select(body, faces, name)
        w = np.zeros(len(self.mesh["nodes"]))
        for k in (3, 4, 5):
            np.add.at(w, self.mesh["tri6"][sel][:, k], self.area[sel] / 3.0)
        ids = np.nonzero(w)[0]
        return ids, w[ids] / w[ids].sum()


def write_inp(solver, path, mesh, snap, tie=False):
    """-> what read() and vibpost need: {"nall", "static", "cases", "springs", "groups", "masses", "nmodes"}."""
    vib, bodies, bcs = snap["vib"], snap["bodies"], snap["bcs"]
    nodes, tets, tbody, tri6 = mesh["nodes"], mesh["tets"], mesh["tet_body"], mesh["tri6"]
    N = len(nodes)
    faces = Faces(mesh)
    out = ["*HEADING", "Clad vibration analysis (mm, N, MPa, tonne)", "*NODE, NSET=NALL"]
    out += [f"{i + 1}, {x:.8g}, {y:.8g}, {z:.8g}" for i, (x, y, z) in enumerate(nodes)]
    for bi, b in enumerate(bodies):
        idx = np.nonzero(tbody == bi)[0]
        m = b["material"]
        out.append(f"*ELEMENT, TYPE=C3D10, ELSET=EB{bi}")
        out += [str(i + 1) + ", " + ", ".join(str(int(n) + 1) for n in tets[i][ORDER]) for i in idx]
        out += [f"*MATERIAL, NAME=M{bi}", "*ELASTIC", f"{m['E']:.8g}, {m['nu']:.8g}", "*DENSITY", num(m['density'] * 1e-9),
                f"*SOLID SECTION, ELSET=EB{bi}, MATERIAL=M{bi}"]

    extra, eqs, elems, held = [], [], [], []      # extra nodes; equation data; spring/mass cards; spare dofs of spring nodes
    springs, groups, masses = [], [], []
    eid = [len(tets)]

    def node(p):
        extra.append([float(v) for v in p])
        return N + len(extra)                     # 1-based ccx id

    def element(kind, nid):
        eid[0] += 1
        elems.extend([f"*ELEMENT, TYPE={kind}, ELSET=X{eid[0]}", f"{eid[0]}, {nid}"])
        return f"X{eid[0]}"

    def spring(nid, dof, k, gi):
        name = element("SPRING1", nid)
        elems.extend([f"*SPRING, ELSET={name}", str(dof), num(k)])
        springs.append({"node": nid - 1, "dof": dof - 1, "k": float(k), "group": gi})

    def mass(nid, body, m):
        name = element("MASS", nid)
        elems.extend([f"*MASS, ELSET={name}", num(m)])
        masses.append({"node": nid - 1, "body": body, "m": float(m)})

    fixed = set()
    flexible = []
    for bc in bcs:
        if bc["kind"] == "fixed":
            if bc.get("stiffness") is None:
                sel = faces.select(bc["body"], bc["faces"], bc["name"])
                fixed.update(np.unique(tri6[sel]).tolist())
            else:
                flexible.append(bc)
    claimed = set(fixed)

    def face_nodes(body, fids):
        return np.unique(tri6[(mesh["tri_body"] == body) & np.isin(mesh["tri_face"], sorted(fids))]).tolist()

    def footprint(body, fids, obody, ofids):
        """Node ids of a side that is much larger than the other one, limited to the area next to it (a rail seat under a short block:
        a rigid 200 mm face would stiffen the whole beam); None = the whole side."""
        tri = lambda b, f: tri6[(mesh["tri_body"] == b) & np.isin(mesh["tri_face"], sorted(f))]  # noqa: E731
        t, o = tri(body, fids), tri(obody, ofids)
        if not len(t) or not len(o):
            return None
        ids, oids = np.unique(t), np.unique(o)
        diag = lambda n: float(np.linalg.norm(np.ptp(nodes[n], axis=0)))                        # noqa: E731
        if diag(ids) <= 1.5 * diag(oids):
            return None
        h = float(np.linalg.norm(nodes[t[:, 1]] - nodes[t[:, 0]], axis=1).mean())
        d = closest_dist(nodes[ids], nodes[np.concatenate([o[:, list(k)] for k in ((0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5))])])
        order = np.argsort(d, kind="stable")
        n = max(int((d <= d.min() + 0.35 * h).sum()), 6)
        while n < len(ids) and np.linalg.matrix_rank(nodes[ids[order[:n]]] - nodes[ids[order[:n]]].mean(axis=0), tol=0.3 * h) < 2:
            n += 1                                                      # never a line of nodes: it could not hold a moment
        return None if n >= len(ids) else set(ids[order[:n]].tolist())

    def rigid(sel_body, sel_faces, ref_t, ref_r, p, name, only=None):
        """Tie the face nodes rigidly to (T, R) at p: u = T + R x r."""
        ns = [n for n in face_nodes(sel_body, sel_faces) if n not in claimed and (only is None or n in only)]
        claimed.update(ns)
        if not ns:
            raise SolverError(f"{name} has no free face nodes on the mesh (fixed or shared with another joint): pick other faces "
                              "or use a finer mesh")
        for n in ns:
            r = nodes[n] - p
            eqs.append(solver._eq([(n + 1, 1, 1.0), (ref_t, 1, -1.0), (ref_r, 2, -r[2]), (ref_r, 3, r[1])]))
            eqs.append(solver._eq([(n + 1, 2, 1.0), (ref_t, 2, -1.0), (ref_r, 3, -r[0]), (ref_r, 1, r[2])]))
            eqs.append(solver._eq([(n + 1, 3, 1.0), (ref_t, 3, -1.0), (ref_r, 1, -r[1]), (ref_r, 2, r[0])]))

    def terms(row, TA, RA, TB, RB, sign=1.0):
        t = []
        for i in range(6):
            if abs(row[i]) > 1e-12:
                nb, na = (TB, TA) if i < 3 else (RB, RA)
                t += [(nb, i % 3 + 1, sign * row[i]), (na, i % 3 + 1, -sign * row[i])]
        return t

    def connect(p, a, fa, b, fb, rows, spr, name, b_first=False, move=False):
        """Two sides at the point p: rigid rows as equations, spr = [(row, k, group index)] as springs. move: a side limited to its
        footprint also moves the point there. -> True when a side was limited."""
        near = {a: footprint(a, fa, b, fb), b: footprint(b, fb, a, fa)}
        if move and any(near.values()):
            p = np.mean([nodes[sorted(near[x] or face_nodes(x, f))].mean(axis=0) for x, f in ((a, fa), (b, fb))], axis=0)
        p = np.array(p, float)
        TA, RA, TB, RB = [node(p) for _ in range(4)]
        sides = [(a, fa, TA, RA), (b, fb, TB, RB)]
        for body, fids, T, R in sides[::-1] if b_first else sides:            # nodes both sides share go to the first
            rigid(body, fids, T, R, p, name, near[body])
        for row in rows:
            eqs.append(solver._eq(terms(np.array(row, float), TA, RA, TB, RB)))
        for row, k, gi in spr:
            L = node(p)
            eqs.append(solver._eq([(L, 1, 1.0)] + terms(np.array(row, float), TA, RA, TB, RB, -1.0)))
            spring(L, 1, k, gi)
            held.append(L)
        return any(near.values())

    def group(**kw):
        groups.append(kw)
        return len(groups) - 1

    for j in snap.get("joints") or []:
        side = {j["a"]: set(), j["b"]: set()}
        for c in snap.get("contacts") or []:
            if c.get("joint") == j["key"]:
                side[c["a"]].add(c["fa"])
                side[c["b"]].add(c["fb"])
        gids, spr = {}, []
        for s in j["springs"]:
            key = (s["mate"], s["kind"])
            if key not in gids:
                gids[key] = group(kind="joint", id=s["mate"], what=s["kind"], k=s["k"], damping=s["damping"], basis=s["basis"])
            spr.append((s["row"], s["k"], gids[key]))
        connect(j["point"], j["a"], side[j["a"]], j["b"], side[j["b"]], j["rows"], spr, f"joint of mate {j['mates'][0]['id']}")
    for ln in vib["links"]:
        na, nb = set(face_nodes(ln["a"], ln["fa"])), set(face_nodes(ln["b"], ln["fb"]))
        if na and na == nb:                       # both sides are the same glued faces (fused mesh): nothing to stretch
            ln["glued"] = True                    # vibpost says so
            continue
        e = np.array(ln["axis"], float)
        rows = []
        gi = {what: group(kind="link", id=ln["id"], what=what, k=ln[what], damping=ln["damping"], basis=ln["sources"][what])
              for what in ("axial", "lateral", "tilt") if what == "axial" or ln[what] > 0}
        rows.append((np.r_[e, 0, 0, 0], ln["axial"], gi["axial"]))
        if ln["lateral"] > 0:
            rows += [(np.r_[d, 0, 0, 0], ln["lateral"], gi["lateral"]) for d in joints.null_basis(e[None], 3)]
        if ln["tilt"] > 0:
            rows += [(np.r_[0, 0, 0, d], ln["tilt"], gi["tilt"]) for d in np.eye(3)]
        connect(ln["point"], ln["a"], ln["fa"], ln["b"], ln["fb"], [], rows, f"link {ln['name']}",
                b_first=bool(nb) and nb < na, move=True)     # a side lying wholly on the other keeps its nodes

    for bc in flexible:
        ids, w = faces.weights(bc["body"], bc["faces"], bc["name"])
        k = bc["stiffness"] if isinstance(bc["stiffness"], list) else [bc["stiffness"]] * 3
        gi = group(kind="support", id=bc["id"], what="stiffness", k=bc["stiffness"], damping=bc.get("damping"), basis=bc.get("basis", ""))
        for n, share in zip(ids.tolist(), w):
            if n not in fixed:
                for d in range(3):
                    spring(n + 1, d + 1, k[d] * share, gi)

    for bc in bcs:
        if bc["kind"] != "mass":
            continue
        m = bc["magnitude"] * 1e-3                                  # kg -> tonne
        if bc.get("cog") is None:
            ids, w = faces.weights(bc["body"], bc["faces"], bc["name"])
            for n, share in zip(ids.tolist(), w):
                mass(n + 1, bc["body"], m * share)
        else:
            p = np.array(bc["cog"], float)
            T, R = node(p), node(p)
            rigid(bc["body"], bc["faces"], T, R, p, bc["name"])
            mass(T, bc["body"], m)

    out += ["*NODE, NSET=NEXTRA"] + [f"{N + i + 1}, {x:.8g}, {y:.8g}, {z:.8g}" for i, (x, y, z) in enumerate(extra)] if extra else []
    out += elems
    if fixed:
        fl = sorted(fixed)
        out += ["*NSET, NSET=NFIX"] + [", ".join(str(n + 1) for n in fl[i:i + 12]) for i in range(0, len(fl), 12)]
    if tie:
        out += solver._ties(mesh, snap)
    if eqs:
        out.append("*EQUATION")
        for lines in eqs:
            out += lines
    if fixed or held:
        out.append("*BOUNDARY")
        out += ["NFIX, 1, 3"] if fixed else []
        out += [f"{n}, 2, 3" for n in held]

    # ---------------- unit load cases: amplitude(f) = amp * (2 pi f) ** power
    nall = N + len(extra)
    cases = []

    def case(amp, power=0):
        cases.append({"amp": complex(amp), "power": power, "F": np.zeros((nall, 3))})
        return cases[-1]["F"]

    for bc in bcs:
        if bc["kind"] not in ("force", "unbalance", "torque"):
            continue
        ph = np.exp(1j * math.radians(bc.get("phase", 0.0)))
        sel = faces.select(bc["body"], bc["faces"], bc["name"])
        A = faces.area[sel]
        share = A / A.sum()
        if bc["kind"] == "force":
            mode = (bc.get("dir") or {}).get("mode", "normal_in")
            if mode == "vector":
                d = np.tile(joints._unit(bc["dir"]["vec"]), (len(A), 1))
            else:
                d = mesh["tri_normal"][sel] * (1.0 if mode == "normal_out" else -1.0)
            F = case(bc["magnitude"] * ph)
            for k in (3, 4, 5):
                np.add.at(F, tri6[sel][:, k], share[:, None] * d / 3.0)
        elif bc["kind"] == "unbalance":                              # rotating force m e w^2 in the plane across the axis
            e1, e2 = joints.null_basis(np.array(bc["axis"], float)[None], 3)
            if np.dot(np.cross(e1, e2), bc["axis"]) < 0:
                e2 = -e2
            me = bc["magnitude"] * 1e-6                              # g mm -> tonne mm
            for amp, e in ((me * ph, e1), (-1j * me * ph, e2)):
                F = case(amp, 2)
                for k in (3, 4, 5):
                    np.add.at(F, tri6[sel][:, k], share[:, None] * e / 3.0)
        else:                                                        # torque: tangential forces about the area centroid
            a = joints._unit(bc["axis"])
            ids, w = faces.weights(bc["body"], bc["faces"], bc["name"])
            r = nodes[ids] - (w[:, None] * nodes[ids]).sum(axis=0)
            r -= np.outer(r @ a, a)
            F = case(bc["magnitude"] * ph)
            F[ids] = w[:, None] * np.cross(a, r) / float((w * (r * r).sum(axis=1)).sum())
    if vib.get("base"):
        from .vibration import base_axis
        base = vib["base"]
        r = base_axis(base["axis"])
        value, unit = base["value"], base["unit"]
        amp, power = {"g": (value * materials.G_MM_S2, 0), "mm/s2": (value, 0), "um": (-value * 1e-3, 2)}[unit]
        F = case(amp, power)                                         # inertia load of 1 mm/s2: -M r (consistent)
        vol = body_volumes(mesh)
        dens = np.array([b["material"]["density"] * 1e-9 for b in bodies])[tbody]
        w = np.concatenate([np.full(4, -1 / 20), np.full(6, 1 / 5)])
        per = np.zeros(N)
        np.add.at(per, tets, (vol * dens)[:, None] * w[None])
        F[:N] -= per[:, None] * r
        for ms in masses:
            F[ms["node"]] -= ms["m"] * r

    static = bool(cases) and not (snap.get("mech") or {}).get("nullity")
    push = push_forces(snap, faces, nall) if static else []
    if static:
        for c in cases + [{"F": F} for F in push]:
            out += ["*STEP", "*STATIC", "*CLOAD, OP=NEW"]
            for n, d in zip(*np.nonzero(c["F"])):
                out.append(f"{n + 1}, {d + 1}, {num(c['F'][n, d])}")
            out += ["*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    nmodes = int(vib["modes"]) + int((snap.get("mech") or {}).get("nullity", 0))
    out += ["*STEP", "*FREQUENCY", str(nmodes), "*CLOAD, OP=NEW", "*NODE FILE", "U", "*EL FILE", "S"]
    for bi in range(len(bodies)):
        out += [f"*EL PRINT, ELSET=EB{bi}, TOTALS=ONLY", "ELSE"]
    if extra:                                     # the .frd only has the nodes of the solids: extra nodes come by .dat
        out += ["*NODE PRINT, NSET=NEXTRA", "U"]
    out.append("*END STEP")
    Path(path).write_text("\n".join(out) + "\n")
    return {"nall": nall, "static": static, "push": push, "cases": cases, "springs": springs, "groups": groups, "masses": masses}


def judged(vib):
    """What the goal looks at, as [(output, +1 or -1)]: a watched point, or the two of a relative pair ([] without a goal)."""
    goal = vib.get("goal")
    if not goal:
        return []
    outs, pairs = {o["id"]: o for o in vib["outputs"]}, [r for r in vib["relative"] if r["a"] != r["b"]]
    pair = next((r for r in pairs if r["name"] == goal.get("output")), None)
    one = next((o for o in vib["outputs"] if o["name"] == goal.get("output")), None)
    if not pair and not one:                                         # no name given: the main curve
        pair, one = next(iter(pairs), None), next(iter(vib["outputs"]), None)
    if pair and pair["a"] in outs and pair["b"] in outs:
        return [(outs[pair["a"]], 1.0), (outs[pair["b"]], -1.0)]
    return [(one, 1.0)] if one else []


def push_forces(snap, faces, nall):
    """The push check of the improvement loop: 1 N on the judged point along x, y and z (a pair is pushed apart) -> 3 x (nall, 3)."""
    who, out = judged(snap["vib"]), []
    for axis in range(3 if who else 0):
        F = np.zeros((nall, 3))
        for o, sign in who:
            ids, w = faces.weights(o["body"], o["faces"], f"output {o['name']}")
            F[ids, axis] += sign * w
        out.append(F)
    return out


# ---------------------------------------------------------------------- results
def _values(chunk, ncomp):
    """Data lines " -1<node 10><value 12> x ncomp" -> (node ids 0-based, values (n, ncomp))."""
    width = chunk.index(b"\n") + 1
    if len(chunk) % width == 0:
        a = np.frombuffer(chunk, np.uint8).reshape(-1, width)
        if (a[:, -1] == 10).all():
            ids = np.ascontiguousarray(a[:, 3:13]).view("S10").ravel().astype(np.int64) - 1
            vals = np.ascontiguousarray(a[:, 13:13 + 12 * ncomp]).view("S12").astype(float)
            return ids, vals
    lines = chunk.decode().splitlines()                              # odd widths (3-digit exponents): line by line
    return (np.array([int(x[3:13]) - 1 for x in lines]),
            np.array([[float(x[13 + 12 * k:25 + 12 * k]) for k in range(ncomp)] for x in lines]))


def read_frd_blocks(path, n_nodes):
    """All DISP and STRESS blocks of a .frd in file order, by fixed-width columns:
    [{"name": "DISP"|"STRESS", "mode": bool, "value": frequency (or step time), "data": (n_nodes, 3|6)}]."""
    raw = Path(path).read_bytes()
    out, prev = [], 0
    for m in re.finditer(rb"\n -4  (\w+) *", raw):
        start = m.start()
        end = raw.find(b"\n -3", start)
        name = m.group(1).decode()
        if name in ("DISP", "STRESS") and end > 0:
            head = raw[prev:start]
            at = head.rfind(b"  100C")
            value = float(head[at + 12:at + 24]) if at >= 0 else 0.0
            data = raw.find(b"\n -1", start) + 1
            ncomp = 3 if name == "DISP" else 6
            ids, vals = _values(raw[data:end + 1], ncomp)
            arr = np.zeros((n_nodes, ncomp))
            keep = ids < n_nodes
            arr[ids[keep]] = vals[keep]
            out.append({"name": name, "mode": b"1PMODE" in head, "value": value, "data": arr})
        prev = max(end, prev)
    return out


def read_energies(path, nsets):
    """Strain energy per mode and body set (modes, nsets) from the .dat file."""
    txt = Path(path).read_text(errors="replace")
    vals = [float(v) for v in re.findall(r"total internal energy for set \S+ and time\s+\S+\s+([-+0-9.E]+)", txt)]
    return np.array(vals).reshape(-1, nsets)


def read_extra(path, phi, first):
    """Mode values of the extra nodes (ids > first) from the .dat file into phi (M, nall, 3)."""
    mode, on = -1, False
    for line in Path(path).read_text(errors="replace").splitlines():
        f = line.split()
        if line.lstrip().startswith("displacements (vx,vy,vz) for set NEXTRA"):
            mode, on = mode + 1, True
        elif on and len(f) == 4 and f[0].isdigit():
            phi[mode, int(f[0]) - 1] = [float(v) for v in f[1:]]
        elif f:
            on = False
    if mode + 1 != len(phi):
        raise SolverError("the solver returned no motion of the joint and spring nodes for some modes")


def read(rundir, mesh, snap, deck):
    """-> the deck dict plus "freq" (M,), "phi" (M, nall, 3), "stress" (M, N, 6), "energy" (M, bodies),
    "static_u" (C, nall, 3) and "static_s" (C, N, 6) (None without static correction)."""
    rundir, N = Path(rundir), len(mesh["nodes"])
    blocks = read_frd_blocks(rundir / "job.frd", deck["nall"])
    disp = [b for b in blocks if b["name"] == "DISP"]
    stress = [b for b in blocks if b["name"] == "STRESS"]
    nc = len(deck["cases"]) if deck["static"] else 0
    ns = nc + len(deck["push"])                                      # the pushes come after the unit load cases
    if len(disp) <= ns or len(stress) != len(disp):
        raise SolverError("the solver finished without mode shapes (check the fixtures and joints)")
    out = dict(deck)
    out["freq"] = np.array([max(0.0, b["value"]) for b in disp[ns:]])
    out["phi"] = np.stack([b["data"] for b in disp[ns:]])
    if deck["nall"] > N:
        read_extra(rundir / "job.dat", out["phi"], N)
    out["stress"] = np.stack([b["data"][:N] for b in stress[ns:]])
    out["static_u"] = np.stack([b["data"] for b in disp[:nc]]) if nc else None
    out["static_s"] = np.stack([b["data"][:N] for b in stress[:nc]]) if nc else None
    out["push_u"] = np.stack([b["data"][:N] for b in disp[nc:ns]]) if ns > nc else None
    out["energy"] = read_energies(rundir / "job.dat", len(snap["bodies"]))
    if len(out["energy"]) != len(out["freq"]):
        raise SolverError("the solver returned no strain energies for some modes")
    for k in ("phi", "stress", "energy", "static_u", "static_s", "push_u"):
        if out[k] is not None and not np.isfinite(out[k]).all():
            raise SolverError("the solver returned invalid numbers (check fixtures, joints and mesh)")
    return out
