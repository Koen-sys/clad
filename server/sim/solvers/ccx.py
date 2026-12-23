"""CalculiX (ccx) solver: C3D10 quadratic tetrahedra, *STATIC and *FREQUENCY, *TIE for separately meshed bodies. Binary from CLAD_CCX (a path, or a name found on PATH).

Loads are applied as consistent nodal forces (constant traction on quadratic triangles: 0 on the corners and a third of the
triangle force on each mid-side node), so forces, pressures on curved faces and arbitrary directions all work the same way.
Bodies that share nodes (one conforming mesh) are bonded without any equation.
"""
import os
import re
import shutil
from pathlib import Path

import numpy as np

from .. import materials
from . import Cancelled, SolverError


def rigid_count(snap):
    """Rigid-body modes of a free-free modal study: 6 per group of bodies tied together (0 when something is fixed)."""
    if snap.get("mech"):                      # joints: the kinematic analysis knows the rigid + free-joint motions
        return int(snap["mech"]["nullity"])
    if any(bc["kind"] == "fixed" for bc in snap.get("bcs", [])):
        return 0
    parent = list(range(len(snap["bodies"])))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for c in (snap.get("links") or snap.get("contacts") or []):
        parent[find(c["a"])] = find(c["b"])
    return 6 * len({find(i) for i in range(len(parent))})


class CcxSolver:
    name = "ccx"

    def binary(self):
        b = os.environ.get("CLAD_CCX", "").strip() or "ccx"
        p = shutil.which(b) or (b if os.path.isfile(b) and os.access(b, os.X_OK) else None)
        if not p:
            raise SolverError("the CalculiX solver is not installed: set CLAD_CCX to the ccx binary "
                              "(Debian/Ubuntu: apt-get install calculix-ccx)")
        return p

    def available(self):
        try:
            return True, self.binary()
        except SolverError as ex:
            return False, str(ex)

    # ------------------------------------------------------------------ input file
    def write_inp(self, path, mesh, snap, tie=False, modal=False):
        """Write the CalculiX input. Node/element ids are index + 1. Returns the nodal loads (for the reaction check).
        tie: the bodies are separate meshes: contacts become *TIE constraints (otherwise bodies share nodes: bonded)."""
        bodies, bcs, gravity = snap["bodies"], snap["bcs"], snap.get("gravity")
        nodes, tets, tbody = mesh["nodes"], mesh["tets"], mesh["tet_body"]
        out = ["*HEADING", f"Clad {'modal' if modal else 'static'} analysis (mm, N, MPa, tonne)", "*NODE, NSET=NALL"]
        out += [f"{i + 1}, {x:.8g}, {y:.8g}, {z:.8g}" for i, (x, y, z) in enumerate(nodes)]
        order = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]          # gmsh -> CalculiX node order of the 10-node tetrahedron
        for bi, b in enumerate(bodies):
            idx = np.nonzero(tbody == bi)[0]
            out.append(f"*ELEMENT, TYPE=C3D10, ELSET=EB{bi}")
            out += [str(i + 1) + ", " + ", ".join(str(int(n) + 1) for n in tets[i][order]) for i in idx]
            m = b["material"]
            out += [f"*MATERIAL, NAME=M{bi}", "*ELASTIC", f"{m['E']:.8g}, {m['nu']:.8g}",
                    "*DENSITY", f"{m['density'] * 1e-9:.8g}", f"*SOLID SECTION, ELSET=EB{bi}, MATERIAL=M{bi}"]
        fixed = set()
        loads = np.zeros((len(nodes), 3))
        tri6, tface, tbod, tnorm = mesh["tri6"], mesh["tri_face"], mesh["tri_body"], mesh["tri_normal"]
        p = nodes[tri6]                                   # (K, 6, 3)
        sub = [(0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5)]
        area = sum(0.5 * np.linalg.norm(np.cross(p[:, b_] - p[:, a], p[:, c] - p[:, a]), axis=1) for a, b_, c in sub)
        body_g = [np.zeros(3) for _ in bodies]            # gravity (in units of g) per body
        if not modal and gravity and gravity.get("on"):
            g = np.array(gravity.get("dir") or [0, 0, -1], float)
            for bi in range(len(bodies)):
                body_g[bi] += g / (np.linalg.norm(g) or 1.0)
        for bc in bcs:
            if bc["kind"] == "gravity":
                if not modal:
                    v = np.array((bc.get("dir") or {}).get("vec") or [0, 0, -1], float)
                    body_g[bc.get("body", 0)] += v / (np.linalg.norm(v) or 1.0) * float(bc.get("magnitude", 1.0))
                continue
            sel = np.isin(tface, bc["faces"]) & (tbod == bc.get("body", 0))
            if not sel.any():
                raise SolverError(f"{bc.get('name') or bc['kind']}: none of its faces is on the mesh (the face may be too small "
                                  f"to mesh; pick it again or use a finer mesh)")
            if bc["kind"] == "fixed":
                fixed.update(np.unique(tri6[sel]).tolist())
                continue
            if modal:
                continue
            A = area[sel]
            if bc["kind"] == "pressure":
                ft = (-bc["magnitude"]) * (A[:, None] * tnorm[sel])           # positive pressure pushes into the part
            else:
                tot = float(A.sum())
                mode = (bc.get("dir") or {}).get("mode", "normal_in")
                if mode == "vector":
                    v = np.array((bc["dir"] or {}).get("vec") or [0, 0, -1], float)
                    d = np.tile(v / (np.linalg.norm(v) or 1.0), (int(sel.sum()), 1))
                else:
                    d = tnorm[sel] * (1.0 if mode == "normal_out" else -1.0)
                ft = bc["magnitude"] * (A / tot)[:, None] * d
            for k in (3, 4, 5):                                               # mid-side nodes carry a third each
                np.add.at(loads, tri6[sel][:, k], ft / 3.0)
        if not fixed and not modal:
            raise SolverError("no fixed support: the part would fly away. Add a fixture.")
        if fixed:
            out += ["*NSET, NSET=NFIX"]
            fl = sorted(fixed)
            out += [", ".join(str(n + 1) for n in fl[i:i + 12]) for i in range(0, len(fl), 12)]
        if tie:
            out += self._ties(mesh, snap)
        out += self._joints(mesh, snap, fixed)
        if fixed:
            out += ["*BOUNDARY", "NFIX, 1, 3"]
        if modal:
            mo = snap.get("modal") or {}
            line = f"{int(mo.get('modes', 6)) + rigid_count(snap)}"
            if mo.get("fmin") is not None or mo.get("fmax") is not None:
                line += f", {mo.get('fmin') if mo.get('fmin') is not None else ''}, {mo.get('fmax') if mo.get('fmax') is not None else ''}"
            out += ["*STEP", "*FREQUENCY", line, "*NODE FILE", "U", "*END STEP"]
            Path(path).write_text("\n".join(out) + "\n")
            return {"applied": [0, 0, 0], "direct": [0, 0, 0], "loaded_nodes": 0, "weight": [0, 0, 0]}
        out += ["*STEP", "*STATIC"]
        nz = np.nonzero(np.abs(loads).max(axis=1) > 0)[0]
        if len(nz):
            out.append("*CLOAD")
            for n in nz:
                for d in range(3):
                    if loads[n, d] != 0.0:
                        out.append(f"{n + 1}, {d + 1}, {loads[n, d]:.8g}")
        weight = np.zeros(3)
        fx = np.zeros(3)                    # weight carried directly by the fixed nodes (ccx's RF does not include it)
        if any(np.linalg.norm(g) > 0 for g in body_g):
            out.append("*DLOAD")
            fixed_mask = np.zeros(len(nodes), bool)
            fixed_mask[sorted(fixed)] = True
            for bi in range(len(bodies)):
                gv = body_g[bi]
                mag = float(np.linalg.norm(gv))
                if mag <= 0:
                    continue
                g = gv / mag
                out.append(f"EB{bi}, GRAV, {materials.G_MM_S2 * mag:.8g}, {g[0]:.8g}, {g[1]:.8g}, {g[2]:.8g}")
                t = tets[tbody == bi]
                x = nodes[t[:, :4]]
                vol = np.abs(np.einsum("ij,ij->i", x[:, 1] - x[:, 0], np.cross(x[:, 2] - x[:, 0], x[:, 3] - x[:, 0]))) / 6
                wt = vol * bodies[bi]["material"]["density"] * 1e-9 * materials.G_MM_S2 * mag     # N per element
                weight += wt.sum() * g
                share = np.concatenate([np.full((len(t), 4), -1 / 20), np.full((len(t), 6), 1 / 5)], axis=1)   # C3D10 consistent loads
                fx += (wt[:, None] * share * fixed_mask[t]).sum() * g
        loads_fixed = loads[sorted(fixed)].sum(axis=0)
        out += ["*NODE FILE", "U", "*EL FILE", "S", "*NODE PRINT, NSET=NFIX, TOTALS=ONLY", "RF", "*END STEP"]
        Path(path).write_text("\n".join(out) + "\n")
        return {"applied": (loads.sum(axis=0) + weight).tolist(), "direct": (loads_fixed + fx).tolist(), "loaded_nodes": int(len(nz)), "weight": weight.tolist()}

    @staticmethod
    def _ties(mesh, snap):
        """*TIE per contact for separately meshed bodies: the slave is the side with the finer elements."""
        out = []
        tface, tbod, ttet, tsf = mesh["tri_face"], mesh["tri_body"], mesh["tri_tet"], mesh["tri_sface"]
        for k, c in enumerate(snap.get("contacts") or []):
            if c.get("joint"):
                continue                                            # a free joint: no bond (see _joints)
            ea, eb = snap["bodies"][c["a"]]["est"]["element_size"], snap["bodies"][c["b"]]["est"]["element_size"]
            (sb, sf), (mb, mf) = ((c["a"], c["fa"]), (c["b"], c["fb"])) if ea <= eb else ((c["b"], c["fb"]), (c["a"], c["fa"]))
            surf = {}
            for tag, (bi, fi) in (("S", (sb, sf)), ("M", (mb, mf))):
                sel = np.nonzero((tbod == bi) & (tface == fi))[0]
                if not len(sel):
                    surf = None
                    break
                surf[tag] = sel
            if not surf:
                continue
            for tag in ("S", "M"):
                out.append(f"*SURFACE, NAME=T{tag}{k}, TYPE=ELEMENT")
                out += [f"{int(ttet[i]) + 1}, S{int(tsf[i])}" for i in surf[tag]]
            hmin = min(ea, eb)
            tol = max(1.5 * snap.get("contact_cfg", {}).get("tol", 0.05), 0.08 * hmin)
            out += [f"*TIE, NAME=TIE{k}, POSITION TOLERANCE={tol:.5g}", f"TS{k}, TM{k}"]
        return out

    @staticmethod
    def _eq(terms):
        """*EQUATION data lines for terms [(node id, dof, coefficient)] (the first term is the dependent one)."""
        terms = [t for t in terms if abs(t[2]) > 1e-12]
        lines = [str(len(terms))]
        for i in range(0, len(terms), 4):
            lines.append(", ".join(f"{n}, {d}, {c:.10g}" for n, d, c in terms[i:i + 4]))
        return lines

    def _joints(self, mesh, snap, fixed):
        """Free joints (mates, contract: server/sim/joints.py). Per joint two separately meshed bodies A and B. For each side the nodes of its
        contact faces are tied rigidly to a translation node T and a rotation-vector node R at the joint point (u = T + theta x r, linear
        equations, like an RBE2); between the two sides only the constrained relative motion is tied: for every row r of the joint,
        rt.(TB - TA) + rr.(RB - RA) = 0. Free directions have no equation. Nodes that are fixed or already used by another joint are left out."""
        js = snap.get("joints") or []
        if not js:
            return []
        nodes, tri6, tface, tbod = mesh["nodes"], mesh["tri6"], mesh["tri_face"], mesh["tri_body"]
        base = len(nodes)
        extra, eqs, claimed = [], [], set(fixed)
        for ji, j in enumerate(js):
            ids = [base + 4 * ji + k + 1 for k in range(4)]          # TA, RA, TB, RB
            p = np.array(j["point"], float)
            for nid in ids:
                extra.append(f"{nid}, {p[0]:.8g}, {p[1]:.8g}, {p[2]:.8g}")
            faces = {j["a"]: set(), j["b"]: set()}
            for c in snap.get("contacts") or []:
                if c.get("joint") == j["key"]:
                    faces[c["a"]].add(c["fa"])
                    faces[c["b"]].add(c["fb"])
            for side, (body, T, R) in enumerate(((j["a"], ids[0], ids[1]), (j["b"], ids[2], ids[3]))):
                sel = (tbod == body) & np.isin(tface, sorted(faces[body]))
                ns = [n for n in np.unique(tri6[sel]).tolist() if n not in claimed]
                claimed.update(ns)
                if not ns:
                    raise SolverError("a joint has no face nodes on the mesh: use a finer mesh")
                for n in ns:
                    r = nodes[n] - p
                    eqs.append((self._eq([(n + 1, 1, 1.0), (T, 1, -1.0), (R, 2, -r[2]), (R, 3, r[1])])))
                    eqs.append((self._eq([(n + 1, 2, 1.0), (T, 2, -1.0), (R, 3, -r[0]), (R, 1, r[2])])))
                    eqs.append((self._eq([(n + 1, 3, 1.0), (T, 3, -1.0), (R, 1, -r[1]), (R, 2, r[0])])))
            TA, RA, TB, RB = ids
            for row in j["rows"]:
                row = np.array(row, float)
                terms = []
                piv = int(np.nonzero(np.abs(row) > 1e-12)[0][0])
                order = [piv] + [i for i in range(6) if i != piv]
                for i in order:
                    if abs(row[i]) < 1e-12:
                        continue
                    nb, na = (TB, TA) if i < 3 else (RB, RA)
                    d = i % 3 + 1
                    terms += [(nb, d, row[i]), (na, d, -row[i])]
                eqs.append((self._eq(terms)))
        out = ["*NODE, NSET=NJOINT"] + extra
        out.append("*EQUATION")
        for lines in eqs:
            out += lines
        return out

    # ------------------------------------------------------------------ run
    def _run(self, rundir, ctl, timeout, mem_mb, log):
        from .. import sandbox_glue as glue
        binary = self.binary()
        cpus = str(max(1, min(4, os.cpu_count() or 1)))
        bdir = Path(binary).resolve().parent
        res = glue.run_binary([binary, "job"], rundir, exec_paths=[bdir, bdir.parent / "lib"],
                              timeout=timeout, mem_mb=mem_mb, ctl=ctl, on_line=log,
                              env={"OMP_NUM_THREADS": cpus, "CCX_NPROC_EQUATION_SOLVER": cpus, "NUMBER_OF_CPUS": cpus})
        if ctl is not None and ctl.cancelled:
            raise Cancelled()
        if res.timed_out:
            raise SolverError(f"the solver stopped after the {int(timeout)} s time limit. Use a coarser mesh.")
        if res.sandbox_error:
            raise SolverError(res.sandbox_error)
        text = res.stdout + "\n" + res.stderr
        frd = Path(rundir) / "job.frd"
        if res.returncode != 0 or not frd.is_file():
            err = [ln.strip() for ln in text.splitlines() if "*ERROR" in ln]
            tail = " ".join(err[:3]) or " ".join(ln.strip() for ln in text.strip().splitlines()[-3:])
            if res.returncode in (-9, 137) or "Killed" in text:
                raise SolverError("the solver ran out of memory. Use a coarser mesh or a larger element size.")
            raise SolverError(f"CalculiX failed: {tail[:400]}")
        return text

    def static(self, rundir, mesh, snap, ctl=None, timeout=600, mem_mb=3072, log=print, tie=False):
        rundir = Path(rundir)
        info = self.write_inp(rundir / "job.inp", mesh, snap, tie=tie)
        self._run(rundir, ctl, timeout, mem_mb, log)
        u, s = read_frd(rundir / "job.frd", len(mesh["nodes"]))
        diag = float(np.linalg.norm(mesh["nodes"].max(axis=0) - mesh["nodes"].min(axis=0))) or 1.0
        if float(np.abs(u).max()) > 50 * diag:
            raise SolverError("the solution is unstable (rigid-body motion): some body is not connected to a fixture. Check that "
                              "every body touches a fixed one through an enabled contact, or that the faces to tie are in contact.")
        rf = read_totals(rundir / "job.dat")
        if rf is not None:          # ccx's RF leaves out loads that act directly on fixed nodes: add them to get the support total
            rf = [float(r) - float(d) for r, d in zip(rf, info["direct"])]
        return {"u": u, "stress": s, "reaction": rf, "applied": info["applied"], "loaded_nodes": info["loaded_nodes"]}

    def modal(self, rundir, mesh, snap, ctl=None, timeout=600, mem_mb=3072, log=print, tie=False):
        rundir = Path(rundir)
        self.write_inp(rundir / "job.inp", mesh, snap, tie=tie, modal=True)
        self._run(rundir, ctl, timeout, mem_mb, log)
        modes = read_modes(rundir / "job.frd", len(mesh["nodes"]))
        return {"modes": modes, "dat": read_modal_dat(rundir / "job.dat")}

    def vibration(self, rundir, mesh, snap, ctl=None, timeout=600, mem_mb=3072, log=print, tie=False):
        """Unit load cases (*STATIC) and natural modes with their stresses and strain energies (vibdeck.py)."""
        from .. import vibdeck
        rundir = Path(rundir)
        deck = vibdeck.write_inp(self, rundir / "job.inp", mesh, snap, tie=tie)
        self._run(rundir, ctl, timeout, mem_mb, log)
        return vibdeck.read(rundir, mesh, snap, deck)


# ---------------------------------------------------------------------- result files
def _vals(line, n):
    return [float(line[13 + 12 * k:25 + 12 * k]) for k in range(n)]


def read_frd(path, n_nodes):
    """Nodal displacements (N,3) and stresses (N,6: xx yy zz xy yz zx) of the last increment of a .frd file."""
    u = np.zeros((n_nodes, 3))
    s = np.zeros((n_nodes, 6))
    cur, got = None, set()
    with open(path, "r", errors="replace") as f:
        for ln in f:
            if ln.startswith(" -4"):
                name = ln[5:13].strip()
                cur = {"DISP": u, "STRESS": s}.get(name)
                if cur is not None:
                    got.add(name)
                    cur[:] = 0
            elif ln.startswith(" -3"):
                cur = None
            elif cur is not None and ln.startswith(" -1"):
                try:
                    n = int(ln[3:13]) - 1
                    cur[n] = _vals(ln, cur.shape[1])
                except (ValueError, IndexError):
                    continue
    if got != {"DISP", "STRESS"}:
        raise SolverError("the solver finished without results (singular system? check the fixtures)")
    if not np.isfinite(u).all() or not np.isfinite(s).all():
        raise SolverError("the solver returned invalid numbers (check fixtures and mesh)")
    return u, s


def read_totals(path):
    """Total reaction force (fx, fy, fz) of the fixed nodes from the .dat file."""
    try:
        txt = Path(path).read_text(errors="replace")
    except OSError:
        return None
    m = re.search(r"total force \(fx,fy,fz\)[^\n]*\n\s*\n?\s*([-+0-9.Ee]+)\s+([-+0-9.Ee]+)\s+([-+0-9.Ee]+)", txt)
    return [float(m.group(i)) for i in (1, 2, 3)] if m else None


def read_modes(path, n_nodes):
    """Mode shapes of a *FREQUENCY run: [{freq (Hz), u (N,3)}] in file order."""
    out, cur, field = [], None, None
    with open(path, "r", errors="replace") as f:
        for ln in f:
            if ln.startswith("  100C"):
                m = re.match(r"\s*100C\w?\s+\d+\s+([-+0-9.Ee]+)", ln)
                cur = {"freq": float(m.group(1)) if m else 0.0, "u": np.zeros((n_nodes, 3))}
                out.append(cur)
                field = None
            elif ln.startswith(" -4"):
                field = cur["u"] if cur is not None and ln[5:13].strip() == "DISP" else None
            elif ln.startswith(" -3"):
                field = None
            elif field is not None and ln.startswith(" -1"):
                try:
                    field[int(ln[3:13]) - 1] = _vals(ln, 3)
                except (ValueError, IndexError):
                    continue
    if not out:
        raise SolverError("the solver finished without mode shapes (check the fixtures and the frequency range)")
    for m in out:
        if not np.isfinite(m["u"]).all():
            raise SolverError("the solver returned invalid numbers (check fixtures and mesh)")
    return out


def read_modal_dat(path):
    """Effective modal mass per mode from the .dat file: {"eff": [[mx, my, mz]...], "total": [mx, my, mz]} (tonne), or None."""
    try:
        txt = Path(path).read_text(errors="replace")
    except OSError:
        return None
    a = txt.find("E F F E C T I V E   M O D A L   M A S S")
    b = txt.find("T O T A L   E F F E C T I V E   M A S S")
    if a < 0 or b < 0:
        return None
    num = r"([-+]?[0-9.]+E[-+][0-9]+)"
    eff = [[float(x) for x in m.groups()[1:4]] for m in re.finditer(r"^\s*(\d+)\s+" + r"\s+".join([num] * 6), txt[a:b], re.M)]
    t = re.search(r"X-COMPONENT[^\n]*\n\s*\n?\s*" + r"\s+".join([num] * 6), txt[b:])
    if not eff or not t:
        return None
    return {"eff": eff, "total": [float(t.group(i)) for i in (1, 2, 3)]}
