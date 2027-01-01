"""Assembly mates (phase 1: positioning + motion). Set by the agent only (CLI / designer tools); the UI only *drives* them.

Data model
  table mates   id, project_id, name, type, alias, a_inst, a_conn, b_inst, b_conn, offset, angle, vals, limits, status, note, created
  instances.ground  (0/1) the fixed reference of a connected group of mated instances
  connector (JSON) = {kind: face|edge|vertex|frame, id, sel: anchors fingerprint, point, frame: {o, z, x} in PART coordinates,
                      flip, rot (deg about Z), off [x,y,z] in the connector frame}
  mate relation:  F_b = F_a . Tz(offset) . Rz(angle) . J(q) . Rx(180deg)   (joint axes are those of connector A)      (F = instance transform . connector frame)
  so the connector Z axes are *opposed* (face against face) at q = 0; `flip` on a connector turns its Z around.
  J(q) by type: fastened (none), revolute Rz(q0), slider Tz(q0), cylindrical Tz(q0).Rz(q1), planar Tx(q0).Ty(q1).Rz(q2),
  ball rotation vector (q0, q1, q2). Translations in mm, rotations in degrees. limits: one [min, max] (or null) per value.
Solver: pure numpy/scipy. Per connected component: root = grounded instance (else the lowest id); spanning tree composes the
transforms directly; mates that close loops (and pinned values / drag targets) go through scipy least_squares (bounded by
the travel limits). The solved transforms are written into the instances' tx..rz columns.
"""
import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from functools import lru_cache

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from . import anchors, assembly, springs

log = logging.getLogger("clad")
RS = 100.0                  # mm of residual per radian of rotation error
TOL_T, TOL_R = 0.01, 0.01   # mm / degrees: closure tolerance
RXPI = np.diag([1.0, -1.0, -1.0, 1.0])
COORDS = {"fastened": [], "revolute": [("r", 2)], "slider": [("t", 2)], "cylindrical": [("t", 2), ("r", 2)],
          "planar": [("t", 0), ("t", 1), ("r", 2)], "ball": [("r", 0), ("r", 1), ("r", 2)]}
ALIAS = {"coincident": "planar", "concentric": "cylindrical", "distance": "planar", "angle": "fastened", "rigid": "fastened",
         "fixed": "fastened", "hinge": "revolute", "pin": "revolute", "prismatic": "slider", "sliding": "slider",
         "spherical": "ball", "plane": "planar"}
TYPES = list(COORDS) + list(ALIAS)


class MateError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- math
def unit(v):
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    if n < 1e-12:
        raise ValueError("zero-length direction")
    return v / n


def Rz(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


def hom(R=None, t=None):
    M = np.eye(4)
    if R is not None:
        M[:3, :3] = R
    if t is not None:
        M[:3, 3] = t
    return M


def inv(M):
    R = M[:3, :3]
    out = np.eye(4)
    out[:3, :3] = R.T
    out[:3, 3] = -R.T @ M[:3, 3]
    return out


def rotvec(R):
    return Rotation.from_matrix(R).as_rotvec()


def perp_x(z):
    z = unit(z)
    e = np.eye(3)[int(np.argmin(np.abs(z)))]
    return unit(e - (e @ z) * z)


def euler_of(M):
    """tx..rz dict (degrees) matching assembly.matrix(): R = Rz Ry Rx."""
    R = M[:3, :3]
    sy = -R[2, 0]
    ry = math.asin(max(-1.0, min(1.0, sy)))
    if abs(sy) < 0.999999:
        rx, rz = math.atan2(R[2, 1], R[2, 2]), math.atan2(R[1, 0], R[0, 0])
    else:
        rx, rz = math.atan2(-R[1, 2], R[1, 1]), 0.0
    return {"tx": float(M[0, 3]), "ty": float(M[1, 3]), "tz": float(M[2, 3]),
            "rx": math.degrees(rx), "ry": math.degrees(ry), "rz": math.degrees(rz)}


def canon_type(t):
    t = str(t or "").strip().lower()
    if t not in TYPES:
        raise MateError(f"unknown mate type {t!r} (fastened, revolute, slider, cylindrical, planar, ball; "
                        "also coincident, concentric, distance, angle)")
    return ALIAS.get(t, t), (t if t in ALIAS else None)


def ncoords(typ):
    return len(COORDS[typ])


def joint_T(typ, q):
    M = np.eye(4)
    if typ == "revolute":
        M[:3, :3] = Rz(q[0])
    elif typ == "slider":
        M[2, 3] = q[0]
    elif typ == "cylindrical":
        M[2, 3] = q[0]
        M[:3, :3] = Rz(q[1])
    elif typ == "planar":
        M[0, 3], M[1, 3] = q[0], q[1]
        M[:3, :3] = Rz(q[2])
    elif typ == "ball":
        M[:3, :3] = Rotation.from_rotvec(np.radians(q[:3])).as_matrix()
    return M


def rel_T(m, q):
    """F_b = F_a @ rel_T(m, q)."""
    T = np.eye(4)
    T[2, 3] = m["offset"]
    return T @ hom(Rz(m["angle"])) @ joint_T(m["type"], q) @ RXPI


def conn_matrix(c):
    """The connector frame as a 4x4 in part coordinates (read only: equal connectors share one array)."""
    f = c["frame"]
    return _conn_matrix(tuple(f["o"]), tuple(f["z"]), tuple(f["x"]), tuple(c.get("off") or (0, 0, 0)), c.get("rot") or 0, bool(c.get("flip")))


@lru_cache(maxsize=2048)
def _conn_matrix(o, z, x, off, rot, flip):
    z = unit(z)
    x = np.asarray(x, dtype=float)
    x = unit(x - (x @ z) * z)
    F = np.eye(4)
    F[:3, 0], F[:3, 1], F[:3, 2], F[:3, 3] = x, np.cross(z, x), z, o
    M = F @ hom(None, off) @ hom(Rz(rot))
    return _frozen(M @ RXPI if flip else M)


def _frozen(a):
    a.flags.writeable = False
    return a


# analyze() is numeric (one pose pass per free coordinate) and the assembly is asked for far more often than it changes,
# so its last results are kept, keyed by everything it reads.
_ANALYZED, _ANALYZED_MAX, _ANALYZED_LOCK = OrderedDict(), 32, threading.Lock()


# ---------------------------------------------------------------- the network of one connected group
class Net:
    """Instances `ids` joined by `mates` (dicts with id, type, a, b, Ca, Cb, offset, angle, q, lim)."""

    def __init__(self, ids, mates, insts):
        self.ids, self.mates, self.insts = list(ids), mates, insts
        grounded = sorted(i for i in self.ids if insts[i]["ground"])
        self.root = grounded[0] if grounded else min(self.ids)
        self.pinned = grounded[1:]
        seen, self.tree, self.closure, self.parent = {self.root}, [], [], {}
        adj = {i: [] for i in self.ids}
        for m in sorted(mates, key=lambda m: m["id"]):
            adj[m["a"]].append(m)
            adj[m["b"]].append(m)
        used, dq = set(), deque([self.root])
        while dq:
            u = dq.popleft()
            for m in adj[u]:
                if m["id"] in used:
                    continue
                v = m["b"] if m["a"] == u else m["a"]
                if v in seen:
                    continue
                used.add(m["id"])
                seen.add(v)
                self.tree.append((m, v, u, m["a"] == u))
                self.parent[v] = (m, u, m["a"] == u)
                dq.append(v)
        self.closure = [m for m in mates if m["id"] not in used]
        self.mate_by_id = {m["id"]: m for m in mates}

    # variables: the coordinates of the mates in `vm` (list of mate ids) in order
    def slots(self, vm):
        s, n = {}, 0
        for mid in vm:
            k = ncoords(self.mate_by_id[mid]["type"])
            s[mid] = (n, k)
            n += k
        return s, n

    def poses(self, qd):
        T = {self.root: self.insts[self.root]["T"]}
        for m, child, parent, fwd in self.tree:
            Rl = rel_T(m, qd[m["id"]])
            if fwd:
                T[child] = T[parent] @ m["Ca"] @ Rl @ m["iCb"]
            else:
                T[child] = T[parent] @ m["Cb"] @ inv(Rl) @ m["iCa"]
        return T

    def closure_res(self, T, qd):
        out = []
        for m in self.closure:
            D = inv(T[m["b"]] @ m["Cb"]) @ (T[m["a"]] @ m["Ca"] @ rel_T(m, qd[m["id"]]))
            out.append((m, D[:3, 3].copy(), rotvec(D[:3, :3])))
        for i in self.pinned:
            D = inv(self.insts[i]["T"]) @ T[i]
            out.append((("pin", i), D[:3, 3].copy(), rotvec(D[:3, :3])))
        return out

    def path_up(self, iid):
        """[(mate, parent, fwd)] from iid up to the root."""
        out = []
        while iid != self.root:
            m, par, fwd = self.parent[iid]
            out.append((m, par, fwd))
            iid = par
        return out

    def descendants(self, mid):
        for m, child, parent, fwd in self.tree:
            if m["id"] == mid:
                top = child
                break
        else:
            return set()
        out, dq = {top}, deque([top])
        kids = {}
        for m, c, p_, f in self.tree:
            kids.setdefault(p_, []).append(c)
        while dq:
            for c in kids.get(dq.popleft(), []):
                out.add(c)
                dq.append(c)
        return out

    # ---- solving
    def solve(self, var, q0, pins=None, targets=None, strict=True):
        """Return (T, qd). var = mate ids whose coordinates may change; others stay at q0. pins {mate: values} and
        targets {inst: 4x4} are soft objectives (pins heavy, targets weight 1)."""
        qd = {mid: list(map(float, v)) for mid, v in q0.items()}
        slots, n = self.slots(var)
        pins = pins or {}
        targets = targets or {}
        need = bool(self.closure or self.pinned or targets or pins)
        if n == 0 or not need:
            return self.poses(qd), qd
        lo, hi, x0 = np.full(n, -np.inf), np.full(n, np.inf), np.zeros(n)
        for mid, (s, k) in slots.items():
            m = self.mate_by_id[mid]
            for j in range(k):
                x0[s + j] = qd[mid][j]
                lim = (m["lim"] or [None] * k)[j] if j < len(m["lim"] or []) else None
                if lim:
                    lo[s + j] = lim[0] if lim[0] is not None else -np.inf
                    hi[s + j] = lim[1] if lim[1] is not None else np.inf
        x0 = np.minimum(np.maximum(x0, lo), hi)
        W = 100.0

        def unpack(x):
            d = dict(qd)
            for mid, (s, k) in slots.items():
                d[mid] = list(x[s:s + k])
            return d

        def res(x):
            d = unpack(x)
            T = self.poses(d)
            r = []
            for _, t, rv in self.closure_res(T, d):
                r.extend(W * t)
                r.extend(W * RS * rv)
            for mid, vals in pins.items():
                if mid in slots:
                    s, k = slots[mid]
                    r.extend(W * (x[s:s + k] - np.asarray(vals[:k], dtype=float)))
            for iid, Tt in targets.items():
                r.extend(T[iid][:3, 3] - Tt[:3, 3])
                r.extend(RS * rotvec(T[iid][:3, :3] @ Tt[:3, :3].T))
            return np.asarray(r) if r else np.zeros(1)

        sol = least_squares(res, x0, bounds=(lo, hi), method="dogbox", xtol=1e-13, ftol=1e-13, gtol=1e-13, max_nfev=400)
        if not (targets or pins) and self.bad(*self._state(unpack(sol.x))):          # stalled: try the other method
            sol = least_squares(res, x0, bounds=(lo, hi), x_scale="jac", xtol=1e-13, ftol=1e-13, gtol=1e-13, max_nfev=400)
        d = unpack(sol.x)
        return self.poses(d), d

    def _state(self, qd):
        return self.poses(qd), qd

    def bad(self, T, qd):
        out = []
        for key, t, rv in self.closure_res(T, qd):
            et, er = float(np.linalg.norm(t)), math.degrees(float(np.linalg.norm(rv)))
            if et > TOL_T or er > TOL_R:
                out.append({"mate": key["id"] if isinstance(key, dict) else None, "instance": key[1] if isinstance(key, tuple) else None,
                            "mm": round(et, 4), "deg": round(er, 4)})
        return out

    # ---- degrees of freedom
    def analyze(self, T0, qd):
        """-> (dof per instance, mechanism dof, nullspace N, var slots, Jp per instance) at the current state.
        The result is shared between calls with the same state: read it, don't change it."""
        key = (tuple(self.ids), self.root, tuple(self.insts[i]["T"].tobytes() for i in (self.root, *self.pinned)),
               tuple((m["id"], m["type"], m["a"], m["b"], m["Ca"].tobytes(), m["Cb"].tobytes(), m["offset"], m["angle"],
                      tuple(qd[m["id"]])) for m in self.mates))
        with _ANALYZED_LOCK:
            hit = _ANALYZED.get(key)
            if hit:
                _ANALYZED.move_to_end(key)
                return hit
        out = self._analyze(qd)
        for a in (out[2], *out[4].values()):
            _frozen(a)
        with _ANALYZED_LOCK:
            _ANALYZED[key] = out
            while len(_ANALYZED) > _ANALYZED_MAX:
                _ANALYZED.popitem(last=False)
        return out

    def _analyze(self, qd):
        var = [m["id"] for m in self.mates if ncoords(m["type"])]
        slots, n = self.slots(var)
        if n == 0:
            return {i: 0 for i in self.ids}, 0, np.zeros((0, 0)), slots, {}

        def flat(d):
            x = np.zeros(n)
            for mid, (s, k) in slots.items():
                x[s:s + k] = d[mid][:k]
            return x

        def un(x):
            d = dict(qd)
            for mid, (s, k) in slots.items():
                d[mid] = list(x[s:s + k])
            return d

        def state(x):
            d = un(x)
            T = self.poses(d)
            c = []
            for _, t, rv in self.closure_res(T, d):
                c.extend(t)
                c.extend(RS * rv)
            return T, np.asarray(c)
        x0 = flat(qd)
        Tb, c0 = state(x0)
        eps = 1e-4
        Jc = np.zeros((len(c0), n))
        Jp = {i: np.zeros((6, n)) for i in self.ids}
        for j in range(n):
            x = x0.copy()
            x[j] += eps
            T, c = state(x)
            if len(c0):
                Jc[:, j] = (c - c0) / eps
            for i in self.ids:
                Jp[i][:3, j] = (T[i][:3, 3] - Tb[i][:3, 3]) / eps
                Jp[i][3:, j] = RS * rotvec(T[i][:3, :3] @ Tb[i][:3, :3].T) / eps
        if len(c0):
            U, S, Vt = np.linalg.svd(Jc)
            rank = int((S > 1e-3).sum())
            N = Vt[rank:].T
        else:
            N = np.eye(n)
        dof = {}
        for i in self.ids:
            if i == self.root or N.shape[1] == 0:
                dof[i] = 0
                continue
            sv = np.linalg.svd(Jp[i] @ N, compute_uv=False)
            dof[i] = int((sv > 1e-3).sum())
        return dof, N.shape[1], N, slots, Jp


# ---------------------------------------------------------------- loading the state of a project
def prune(con, pid):
    con.execute("DELETE FROM mates WHERE project_id=? AND (a_inst NOT IN (SELECT id FROM instances) "
                "OR b_inst NOT IN (SELECT id FROM instances))", (pid,))


def mate_from_row(r):
    m = {"id": r["id"], "name": r["name"] or "", "type": r["type"], "alias": r["alias"], "a": r["a_inst"], "b": r["b_inst"],
         "ac": json.loads(r["a_conn"]), "bc": json.loads(r["b_conn"]), "offset": float(r["offset"]), "angle": float(r["angle"]),
         "q": json.loads(r["vals"] or "[]"), "lim": json.loads(r["limits"] or "[]"), "status": r["status"], "note": r["note"] or ""}
    return finish_mate(m)


def finish_mate(m):
    k = ncoords(m["type"])
    m["q"] = (list(map(float, m["q"])) + [0.0] * k)[:k]
    m["lim"] = (list(m["lim"]) + [None] * k)[:k]
    m["Ca"], m["Cb"] = conn_matrix(m["ac"]), conn_matrix(m["bc"])
    m["iCa"], m["iCb"] = inv(m["Ca"]), inv(m["Cb"])
    return m


def load(con, pid):
    prune(con, pid)
    rows = assembly.inst_rows(con, pid)
    insts = {r["id"]: {"T": assembly.matrix(assembly.trow(r)), "ground": bool(r["ground"]), "row": r} for r in rows}
    mates = [mate_from_row(r) for r in con.execute("SELECT * FROM mates WHERE project_id=? ORDER BY id", (pid,))]
    return insts, mates


def nets_of(insts, mates):
    """Connected groups of the ok mates -> list of Net."""
    ok = [m for m in mates if m["status"] == "ok"]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for m in ok:
        parent[find(m["a"])] = find(m["b"])
    groups = {}
    for m in ok:
        groups.setdefault(find(m["a"]), []).append(m)
    nets = []
    for ms in groups.values():
        ids = sorted({m["a"] for m in ms} | {m["b"] for m in ms})
        nets.append(Net(ids, ms, insts))
    return nets


def solve_all(insts, mates, pins=None, extra_ground=()):
    """Solve every group. -> {"T": {inst: 4x4 of the grouped instances}, "q": {mate: values}, "bad": [...], "nets": [...]}"""
    for i in extra_ground:
        insts[i]["ground"] = True
    out = {"T": {}, "q": {m["id"]: m["q"] for m in mates}, "bad": [], "nets": []}
    for net in nets_of(insts, mates):
        q0 = {m["id"]: m["q"] for m in net.mates}
        T, qd = net.solve([m["id"] for m in net.mates if ncoords(m["type"])], q0, pins={k: v for k, v in (pins or {}).items() if k in q0})
        out["T"].update(T)
        out["q"].update(qd)
        out["bad"].extend(net.bad(T, qd))
        out["nets"].append(net)
    return out


# ---------------------------------------------------------------- connectors (geometric references on a part)
def parse_ref(ref):
    """'3:face:6' | '3:edge:2@x,y,z' | '3:vertex:1' | '3:frame:x,y,z[:dx,dy,dz[:ax,ay,az]]' (or a dict) -> dict."""
    if isinstance(ref, dict):
        d = dict(ref)
        d["inst"] = int(d.get("inst", d.get("instance")))
        return d
    parts = str(ref).strip().split(":")
    try:
        inst = int(parts[0])
        kind = parts[1]
        if kind == "frame":
            vec = [[float(x) for x in p.split(",")] for p in parts[2:]]
            if not vec or len(vec[0]) != 3 or any(len(v) != 3 for v in vec) or len(vec) > 3:
                raise ValueError
            return {"inst": inst, "kind": "frame", "o": vec[0], "z": vec[1] if len(vec) > 1 else [0, 0, 1],
                    "x": vec[2] if len(vec) > 2 else None}
        if kind in ("face", "edge", "vertex"):
            rest, _, pt = parts[2].partition("@")
            if len(parts) > 3:
                raise ValueError
            out = {"inst": inst, "kind": kind, "id": int(rest)}
            if pt:
                out["point"] = [float(x) for x in pt.split(",")]
                if len(out["point"]) != 3:
                    raise ValueError
            return out
    except (ValueError, IndexError):
        pass
    raise MateError(f"bad reference {ref!r} (use INSTANCE:face:6, INSTANCE:edge:3, INSTANCE:vertex:2, "
                    "INSTANCE:face:6@x,y,z or INSTANCE:frame:x,y,z[:dx,dy,dz])")


def frame_from_mesh(mesh, kind, idx, point=None, prev=None):
    """Local frame {o, z, x} of a face / edge / vertex of a part mesh (part coordinates)."""
    z = None
    if kind == "face":
        if not 0 <= idx < len(mesh["faces"]):
            raise MateError(f"face:{idx} does not exist")
        f = mesh["faces"][idx]
        c, t = np.array(f["center"]), f["type"]
        if t == "PLANE":
            z = unit(f["normal"])
            o = c if point is None else np.array(point) - ((np.array(point) - c) @ z) * z
        elif t in ("CYLINDER", "CONE"):
            ax = f.get("axis")
            if not ax:
                raise MateError(f"face:{idx} is a {t.lower()} without a stored axis (rebuild the part)")
            d, p0 = unit(ax["dir"]), np.array(ax["origin"])
            q = c if point is None else np.array(point)
            o, z = p0 + d * ((q - p0) @ d), d
        else:
            raise MateError(f"face:{idx} is a {t.lower()} face: use a planar or cylindrical face, a circular edge, a vertex or a frame")
    elif kind == "edge":
        if not 0 <= idx < len(mesh["edges"]):
            raise MateError(f"edge:{idx} does not exist")
        e = mesh["edges"][idx]
        if e["type"] == "CIRCLE" and e.get("center"):
            o, pts = np.array(e["center"]), np.array(e["points"])
            z = np.cross(pts[0] - o, pts[len(pts) // 4] - o)
            if np.linalg.norm(z) < 1e-9:
                z = np.cross(pts[0] - o, pts[len(pts) // 2] - o)
            z = unit(z)
        elif e["type"] == "LINE":
            s, en = np.array(e["start"]), np.array(e["end"])
            o, z = (s + en) / 2, unit(en - s)
            if point is not None:
                o = s + z * ((np.array(point) - s) @ z)
        else:
            raise MateError(f"edge:{idx} is a {e['type'].lower()} edge: use a circle, a line, a face, a vertex or a frame")
    elif kind == "vertex":
        if not 0 <= idx < len(mesh["vertices"]):
            raise MateError(f"vertex:{idx} does not exist")
        o, z = np.array(mesh["vertices"][idx]["pos"]), np.array([0, 0, 1.0])
        return {"o": [round(float(v), 5) for v in o], "z": [0, 0, 1], "x": [1, 0, 0]}
    else:
        raise MateError(f"bad kind {kind!r}")
    if prev is not None and kind != "face" or (prev is not None and mesh["faces"][idx]["type"] != "PLANE"):
        if float(np.dot(z, prev["z"])) < 0:           # axis direction is arbitrary: stay continuous with the previous frame
            z = -z
        x = np.array(prev["x"], dtype=float)
        x = x - (x @ z) * z
        x = unit(x) if np.linalg.norm(x) > 1e-6 else perp_x(z)
    else:
        x = perp_x(z)
    return {"o": [round(float(v), 5) for v in o], "z": [round(float(v), 6) for v in z], "x": [round(float(v), 6) for v in x]}


_meshes = {}


def mesh_of(con, part_id):
    v, vd = assembly.version_dir(con, part_id)
    if vd is None or not (vd / "mesh.json").exists():
        raise MateError("that part has no successful build yet", 409)
    key = (str(vd), (vd / "mesh.json").stat().st_mtime)
    if key not in _meshes:
        if len(_meshes) > 16:
            _meshes.clear()
        _meshes[key] = json.loads((vd / "mesh.json").read_text())
    return _meshes[key]


def make_connector(con, p, ref, flip=False, rot=0.0, off=None):
    r = parse_ref(ref)
    row = con.execute("SELECT * FROM instances WHERE id=? AND project_id=?", (r["inst"], p["id"])).fetchone()
    if not row:
        raise MateError(f"instance {r['inst']} not found in this project", 404)
    c = {"inst": r["inst"], "kind": r["kind"], "flip": bool(flip), "rot": float(rot or 0), "off": [float(v) for v in (off or [0, 0, 0])]}
    if r["kind"] == "frame":
        try:
            z = unit(r["z"])
            x = unit(r["x"]) if r.get("x") else perp_x(z)
        except ValueError:
            raise MateError("a frame needs a non-zero Z direction")
        c["frame"] = {"o": [float(v) for v in r["o"]], "z": z.tolist(), "x": x.tolist()}
        c["sel"] = None
    else:
        mesh = mesh_of(con, row["part_id"])
        c["id"] = int(r["id"])
        c["point"] = r.get("point")
        c["frame"] = frame_from_mesh(mesh, r["kind"], c["id"], c["point"])
        c["sel"] = anchors.fingerprint({"kind": r["kind"], "id": c["id"]}, mesh)
    return c


def conn_text(c):
    if c["kind"] == "frame":
        f = c["frame"]
        return f"{c['inst']}:frame:" + ":".join(",".join(f"{v:g}" for v in f[k]) for k in ("o", "z"))
    return f"{c['inst']}:{c['kind']}:{c['id']}" + ("@" + ",".join(f"{v:g}" for v in c["point"]) if c.get("point") else "")


# ---------------------------------------------------------------- writing results
def write_results(con, pid, insts, res, mates_before=None):
    """Write solved transforms (non-root instances of every group) and values. -> ids of the instances that moved."""
    moved = []
    for net in res["nets"]:
        for i in net.ids:
            if i == net.root:
                continue
            T = res["T"][i]
            if np.abs(T - insts[i]["T"]).max() < 1e-9:
                continue
            e = euler_of(T)
            con.execute("UPDATE instances SET tx=?,ty=?,tz=?,rx=?,ry=?,rz=? WHERE id=?",
                        (e["tx"], e["ty"], e["tz"], e["rx"], e["ry"], e["rz"], i))
            insts[i]["T"] = assembly.matrix(e)
            moved.append(i)
    for mid, q in res["q"].items():
        con.execute("UPDATE mates SET vals=? WHERE id=? AND project_id=?", (json.dumps([round(float(v), 6) for v in q]), mid, pid))
    return moved + [i for i in springs.update(con, pid) if i not in moved]      # springs follow their seats


def explain_bad(bad, mates):
    names = {m["id"]: m for m in mates}
    out = []
    for b in bad:
        if b["mate"] is not None:
            m = names[b["mate"]]
            out.append(f"mate #{m['id']}{' ' + m['name'] if m['name'] else ''} ({m['type']}) conflicts with the other mates "
                       f"(off by {b['mm']} mm / {b['deg']} deg)")
        else:
            out.append(f"grounded instance #{b['instance']} cannot stay where it is (off by {b['mm']} mm / {b['deg']} deg)")
    return "; ".join(out)


def resolve(con, p, pins=None, strict=True):
    """Re-solve the whole project and write the transforms. Raises MateError(409) when a group is inconsistent
    (strict) -- nothing is written then. -> list of moved instance ids."""
    insts, mates = load(con, p["id"])
    res = solve_all(insts, mates, pins)
    if res["bad"] and strict:
        raise MateError("mates are inconsistent: " + explain_bad(res["bad"], mates), 409)
    return write_results(con, p["id"], insts, res)


# ---------------------------------------------------------------- analysis / listing
def analysis(insts, mates):
    """Per instance {mated, root, ground, dof} + total dof for the ok mates."""
    out = {i: {"mated": False, "root": False, "ground": insts[i]["ground"], "dof": None} for i in insts}
    total = 0
    for net in nets_of(insts, mates):
        qd = {m["id"]: m["q"] for m in net.mates}
        T = net.poses(qd)
        dof, k, N, slots, Jp = net.analyze(T, qd)
        total += k
        for i in net.ids:
            out[i].update(mated=True, root=(i == net.root), dof=dof[i])
    return out, total


def world_axes(insts, m):
    """Free coordinates of mate m in world coordinates [{kind, axis, point, value, limits}]."""
    Fa = insts[m["a"]]["T"] @ m["Ca"] @ np.eye(4)
    Fj = Fa @ hom(None, [0, 0, m["offset"]]) @ hom(Rz(m["angle"]))
    out = []
    for (kind, ax), v, lim in zip(COORDS[m["type"]], m["q"], m["lim"]):
        out.append({"kind": "trans" if kind == "t" else "rot", "axis": [round(float(x), 6) for x in Fj[:3, ax]],
                    "point": [round(float(x), 5) for x in Fj[:3, 3]], "value": round(float(v), 5), "limits": lim})
    return out


def mate_json(insts, m):
    Fa, Fb = insts[m["a"]]["T"] @ m["Ca"], insts[m["b"]]["T"] @ m["Cb"]

    def fr(F):
        return {"origin": [round(float(v), 4) for v in F[:3, 3]], "z": [round(float(v), 5) for v in F[:3, 2]],
                "x": [round(float(v), 5) for v in F[:3, 0]]}
    return {"id": m["id"], "name": m["name"], "type": m["type"], "alias": m["alias"], "status": m["status"], "note": m["note"],
            "a": {"instance": m["a"], "ref": conn_text(m["ac"]), "flip": m["ac"].get("flip", False), "rot": m["ac"].get("rot", 0),
                  "frame": fr(Fa)},
            "b": {"instance": m["b"], "ref": conn_text(m["bc"]), "flip": m["bc"].get("flip", False), "rot": m["bc"].get("rot", 0),
                  "frame": fr(Fb)},
            "offset": m["offset"], "angle": m["angle"], "values": [round(float(v), 5) for v in m["q"]], "limits": m["lim"],
            "units": ["mm" if k == "t" else "deg" for k, _ in COORDS[m["type"]]],
            "free": world_axes(insts, m) if m["status"] == "ok" else []}


def listing(con, p):
    insts, mates = load(con, p["id"])
    an, total = analysis(insts, mates)
    return {"mates": [mate_json(insts, m) for m in mates], "total_dof": total,
            "instances": {i: {"name": insts[i]["row"]["name"], **an[i]} for i in insts if an[i]["mated"] or insts[i]["ground"]},
            "problems": problems(mates)}


def problems(mates):
    return [{"mate": m["id"], "name": m["name"], "status": m["status"], "note": m["note"]}
            for m in mates if m["status"] != "ok" or m["note"]]


def instance_block(con, p):
    """{inst id: {mated, root, ground, dof}} for the instances that take part in mates (asm listing)."""
    insts, mates = load(con, p["id"])
    if not mates:
        return {}
    an, _ = analysis(insts, mates)
    return {i: a for i, a in an.items() if a["mated"] or a["ground"]}


def group_size(con, p, iid):
    """Number of instances in iid's mated group (1 = not mated)."""
    insts, mates = load(con, p["id"])
    net = next((n for n in nets_of(insts, mates) if iid in n.ids), None)
    return len(net.ids) if net else 1


def mated_by(con, p, iid):
    """Mates that determine the position of instance iid, or [] (unmated, or the root of its group = movable)."""
    insts, mates = load(con, p["id"])
    for net in nets_of(insts, mates):
        if iid in net.ids and iid != net.root:
            return [m for m in net.mates]
    return []


# ---------------------------------------------------------------- create / update / delete
def check_springs(con, *ids):
    for i in ids:
        r = con.execute("SELECT flex FROM instances WHERE id=?", (i,)).fetchone()
        if r and springs.is_between(r):
            raise MateError(f"instance {i} is a spring between two seats: it follows them and cannot be mated "
                            f"(release it with spring_set free=true, or `clad spring PROJECT {i} --free`)", 409)


def parse_limits(lim, typ):
    k = ncoords(typ)
    if lim is None:
        return [None] * k
    if isinstance(lim, str):
        lim = [[float(x) if x.strip() not in ("", "none", "-", "inf") else None for x in part.split(":")] if part.strip() not in ("", "none") else None
               for part in lim.split(",")]
    try:
        if lim and not isinstance(lim[0], (list, tuple, type(None))):
            lim = [lim]
        out = []
        for e in list(lim)[:k]:
            if e is None:
                out.append(None)
                continue
            lo, hi = (None if e[0] is None else float(e[0])), (None if e[1] is None else float(e[1]))
            if lo is not None and hi is not None and lo > hi:
                raise MateError(f"limits: min {lo:g} is above max {hi:g}")
            out.append([lo, hi])
        return out + [None] * (k - len(out))
    except (TypeError, ValueError, IndexError):
        raise MateError("limits must be min:max per free value, e.g. 0:300 or 0:90,-5:5")


def check_values(m):
    for j, (v, lim) in enumerate(zip(m["q"], m["lim"])):
        if lim and ((lim[0] is not None and v < lim[0] - 1e-9) or (lim[1] is not None and v > lim[1] + 1e-9)):
            raise MateError(f"value {v:g} is outside the limits {lim[0]}..{lim[1]} (value {j + 1} of mate {m['type']})")


def parse_values(v, typ):
    k = ncoords(typ)
    if v is None:
        return None
    if isinstance(v, str):
        v = [float(x) for x in v.split(",") if x.strip()]
    elif isinstance(v, (int, float)):
        v = [float(v)]
    v = [float(x) for x in v]
    if len(v) != k:
        raise MateError(f"a {typ} mate has {k} value(s), got {len(v)}")
    return v


def _ground_choice(insts, mates, a, b):
    """Auto-ground: when neither group of the new mate has a grounded instance, ground a."""
    ok = [m for m in mates if m["status"] == "ok"]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x
    for m in ok:
        parent[find(m["a"])] = find(m["b"])
    ra, rb = find(a), find(b)
    for i in insts:
        if insts[i]["ground"] and find(i) in (ra, rb):
            return []
    return [a]


def _finish_write(con, p, insts, mates, res, label):
    if res["bad"]:
        raise MateError(f"{label}: " + explain_bad(res["bad"], mates), 409)
    return write_results(con, p["id"], insts, res)


def create_mate(con, p, spec):
    typ, alias = canon_type(spec.get("type"))
    ac = make_connector(con, p, spec["a"], spec.get("flip_a"), spec.get("rotate_a"), spec.get("off_a"))
    bc = make_connector(con, p, spec["b"], spec.get("flip", spec.get("flip_b")), spec.get("rotate", spec.get("rotate_b")), spec.get("off_b"))
    if ac["inst"] == bc["inst"]:
        raise MateError("a mate joins two different instances")
    check_springs(con, ac["inst"], bc["inst"])
    offset = float(spec.get("offset") or 0)
    angle = float(spec.get("angle") or 0)
    if not all(math.isfinite(v) and abs(v) < 1e6 for v in (offset, angle)):
        raise MateError("bad offset/angle")
    lim = parse_limits(spec.get("limits"), typ)
    vals = parse_values(spec.get("values", spec.get("value")), typ)
    insts, mates = load(con, p["id"])
    m = finish_mate({"id": -1, "name": str(spec.get("name") or "")[:80], "type": typ, "alias": alias, "a": ac["inst"], "b": bc["inst"],
                     "ac": ac, "bc": bc, "offset": offset, "angle": angle,
                     "q": vals if vals is not None else [0.0] * ncoords(typ), "lim": lim, "status": "ok", "note": ""})
    if vals is None:                         # default: 0, or the nearest value inside the limits
        m["q"] = [min(max(0.0, l[0] if l and l[0] is not None else 0.0), l[1] if l and l[1] is not None else 1e18) if l else 0.0
                  for l in m["lim"]]
    check_values(m)
    grounds = _ground_choice(insts, mates, m["a"], m["b"])
    m["id"] = max([x["id"] for x in mates] + [0]) + 1000000          # temporary id for the in-memory solve
    res = solve_all(insts, mates + [m], pins={m["id"]: m["q"]} if ncoords(typ) and spec.get("value", spec.get("values")) is not None else None,
                    extra_ground=grounds)
    insts_orig = {i: dict(v) for i, v in insts.items()}
    if res["bad"]:
        raise MateError("this mate is inconsistent with the existing mates: " + explain_bad(res["bad"], mates + [m]), 409)
    cur = con.execute("INSERT INTO mates(project_id, name, type, alias, a_inst, a_conn, b_inst, b_conn, offset, angle, vals, limits, status, note, created)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (p["id"], m["name"], typ, alias, m["a"], json.dumps(ac), m["b"], json.dumps(bc), offset, angle,
                       json.dumps(m["q"]), json.dumps(m["lim"]), "ok", "", time.time()))
    mid = cur.lastrowid
    res["q"][mid] = res["q"].pop(m["id"])
    for g in grounds:
        con.execute("UPDATE instances SET ground=1 WHERE id=?", (g,))
    moved = write_results(con, p["id"], insts_orig, res)
    return mid, moved


def update_mate(con, p, mid, spec):
    row = con.execute("SELECT * FROM mates WHERE id=? AND project_id=?", (mid, p["id"])).fetchone()
    if not row:
        raise MateError(f"mate #{mid} not found", 404)
    insts, mates = load(con, p["id"])
    old = next(m for m in mates if m["id"] == mid)
    m = dict(old)
    typ = old["type"]
    if spec.get("type") is not None:
        typ, alias = canon_type(spec["type"])
        m["alias"] = alias
        if typ != old["type"]:
            m["q"], m["lim"] = [0.0] * ncoords(typ), [None] * ncoords(typ)
        m["type"] = typ
    reconnect = {k for k in ("a", "b", "flip", "rotate", "flip_a", "rotate_a") if spec.get(k) is not None}
    if reconnect:
        def side(ref_key, flip_key, rot_key, c):
            ref = spec.get(ref_key) if spec.get(ref_key) is not None else conn_text(c)
            flip = spec.get(flip_key) if spec.get(flip_key) is not None else c.get("flip")
            rot = spec.get(rot_key) if spec.get(rot_key) is not None else c.get("rot")
            return make_connector(con, p, ref, flip, rot, c.get("off"))
        m["ac"] = side("a", "flip_a", "rotate_a", old["ac"])
        m["bc"] = side("b", "flip", "rotate", old["bc"])
        m["a"], m["b"] = m["ac"]["inst"], m["bc"]["inst"]
        if m["a"] == m["b"]:
            raise MateError("a mate joins two different instances")
        check_springs(con, m["a"], m["b"])
    for k in ("offset", "angle"):
        if spec.get(k) is not None:
            m[k] = float(spec[k])
    if spec.get("name") is not None:
        m["name"] = str(spec["name"])[:80]
    if spec.get("limits") is not None:
        m["lim"] = parse_limits(spec["limits"], typ)
    vals = parse_values(spec.get("values", spec.get("value")), typ)
    if vals is not None:
        m["q"] = vals
    m = finish_mate(m)
    m["status"], m["note"] = "ok", ""
    check_values(m)
    others = [x for x in mates if x["id"] != mid] + [m]
    res = solve_all(insts, others, pins={mid: m["q"]} if vals is not None and ncoords(typ) else None)
    if res["bad"]:
        raise MateError("change rejected, inconsistent with the other mates: " + explain_bad(res["bad"], others), 409)
    con.execute("UPDATE mates SET name=?, type=?, alias=?, a_inst=?, a_conn=?, b_inst=?, b_conn=?, offset=?, angle=?, limits=?, status='ok', note='' WHERE id=?",
                (m["name"], typ, m["alias"], m["a"], json.dumps(m["ac"]), m["b"], json.dumps(m["bc"]), m["offset"], m["angle"],
                 json.dumps(m["lim"]), mid))
    return write_results(con, p["id"], insts, res)


def delete_mate(con, p, mid):
    if not con.execute("SELECT 1 FROM mates WHERE id=? AND project_id=?", (mid, p["id"])).fetchone():
        raise MateError(f"mate #{mid} not found", 404)
    con.execute("DELETE FROM mates WHERE id=?", (mid,))


def set_ground(con, p, iid, on=True):
    if not con.execute("SELECT 1 FROM instances WHERE id=? AND project_id=?", (iid, p["id"])).fetchone():
        raise MateError(f"instance {iid} not found", 404)
    if on:                                   # one grounded instance per group: moving the ground moves the others' reference
        insts, mates = load(con, p["id"])
        for net in nets_of(insts, mates):
            if iid in net.ids:
                for j in net.ids:
                    if j != iid and insts[j]["ground"]:
                        con.execute("UPDATE instances SET ground=0 WHERE id=?", (j,))
    con.execute("UPDATE instances SET ground=? WHERE id=?", (1 if on else 0, iid))
    return resolve(con, p)


# ---------------------------------------------------------------- driving (the UI drag)
def free_info(con, p, iid):
    insts, mates = load(con, p["id"])
    if iid not in insts:
        raise MateError(f"instance {iid} not found", 404)
    for net in nets_of(insts, mates):
        if iid not in net.ids:
            continue
        qd = {m["id"]: m["q"] for m in net.mates}
        T = net.poses(qd)
        dof, k, N, slots, Jp = net.analyze(T, qd)
        if iid == net.root:
            return {"mated": True, "root": True, "fixed": bool(insts[iid]["ground"]), "dof": 0, "group": [i for i in net.ids if i != iid], "chain": [i for i in net.ids if i != iid],
                    "free": []}
        if dof[iid] == 0:
            return {"mated": True, "root": False, "fixed": True, "dof": 0, "chain": [], "free": [],
                    "mates": [m["id"] for m in net.mates]}
        primary = next(((m, par, fwd) for m, par, fwd in net.path_up(iid) if ncoords(m["type"])), None)
        chain = set(net.descendants(primary[0]["id"])) if primary else set()
        if primary and N.shape[1] and slots.get(primary[0]["id"]):
            s, kk = slots[primary[0]["id"]]
            cols = [c for c in range(N.shape[1]) if np.abs(N[s:s + kk, c]).max() > 1e-6]
            if cols:
                for j in net.ids:
                    if j != net.root and np.linalg.norm(Jp[j] @ N[:, cols]) > 1e-6:
                        chain.add(j)
        chain.add(iid)
        pm = primary[0]
        free = world_axes({i: {"T": T[i]} for i in net.ids}, pm)
        return {"mated": True, "root": False, "fixed": False, "dof": dof[iid], "chain": sorted(chain), "mate": pm["id"],
                "type": pm["type"], "free": free}
    return {"mated": False, "root": False, "fixed": False, "dof": None, "chain": [], "free": []}


def drive(con, p, iid, target=None, values=None, preview=False):
    """Move a mated instance toward `target` (dict tx..rz = world transform) along its free directions, clamped at the limits,
    or set joint values {mate id: [values]} (undo). -> {moved, prev, values, instances? (ids)}; nothing is written for preview."""
    insts, mates = load(con, p["id"])
    if iid is not None and iid not in insts:
        raise MateError(f"instance {iid} not found", 404)
    before = {i: insts[i]["T"].copy() for i in insts}
    qprev = {m["id"]: list(m["q"]) for m in mates}
    if values:
        pins = {}
        for mid, v in values.items():
            m = next((x for x in mates if x["id"] == int(mid)), None)
            if m is None:
                raise MateError(f"mate #{mid} not found", 404)
            pins[m["id"]] = parse_values(v, m["type"])
            m["q"] = pins[m["id"]]
        res = solve_all(insts, mates, pins=pins)
        if res["bad"]:
            raise MateError("mates are inconsistent: " + explain_bad(res["bad"], mates), 409)
    else:
        if target is None or iid is None:
            raise MateError("drive needs a target or values")
        Tt = assembly.matrix({k: float(target[k]) for k in assembly.FIELDS})
        res = {"T": {}, "q": {m["id"]: m["q"] for m in mates}, "bad": [], "nets": []}
        net_of = next((n for n in nets_of(insts, mates) if iid in n.ids), None)
        if net_of is None:
            raise MateError("this instance has no mates; move it with PATCH", 409)
        if iid == net_of.root:
            if insts[iid]["ground"]:
                raise MateError("Grounded: this part holds the assembly in place", 409)
            insts[iid]["T"] = Tt
            res = solve_all(insts, mates)
            if res["bad"]:
                raise MateError("mates are inconsistent: " + explain_bad(res["bad"], mates), 409)
            if not preview:
                e = euler_of(Tt)
                con.execute("UPDATE instances SET tx=?,ty=?,tz=?,rx=?,ry=?,rz=? WHERE id=?", (*[e[k] for k in assembly.FIELDS], iid))
        else:
            for net in nets_of(insts, mates):
                q0 = {m["id"]: m["q"] for m in net.mates}
                if net is not net_of and net.ids != net_of.ids:
                    T, qd = net.solve([m["id"] for m in net.mates if ncoords(m["type"])], q0)
                else:
                    qd0 = q0
                    T0 = net.poses(qd0)
                    dof, k, N, slots, Jp = net.analyze(T0, qd0)
                    if dof[iid] == 0:
                        raise MateError("Fixed by mates", 409)
                    primary = next((m for m, par, fwd in net.path_up(iid) if ncoords(m["type"])), None)
                    var1 = [primary["id"]] + [m["id"] for m in net.closure if ncoords(m["type"]) and m["id"] != primary["id"]]
                    T, qd = net.solve(var1, qd0, targets={iid: Tt})
                    ok = not net.bad(T, qd) and np.linalg.norm(T[iid][:3, 3] - Tt[:3, 3]) < 0.05
                    if not ok:
                        T, qd = net.solve([m["id"] for m in net.mates if ncoords(m["type"])], qd0, targets={iid: Tt})
                    if net.bad(T, qd):
                        raise MateError("cannot move there: the other mates in the loop do not allow it", 409)
                res["T"].update(T)
                res["q"].update(qd)
                res["nets"].append(net)
    moved = []
    for net in res["nets"]:
        for i in net.ids:
            if i != net.root and np.abs(res["T"][i] - before[i]).max() > 1e-7:
                moved.append(i)
    if iid is not None and not values and iid in res["T"] and iid not in moved and net_of is not None and iid == net_of.root:
        moved = [i for i in net_of.ids if np.abs(res["T"][i] - before[i]).max() > 1e-7]
    changed = {mid: q for mid, q in res["q"].items() if mid in qprev and np.abs(np.asarray(q, dtype=float) - np.asarray(qprev[mid], dtype=float)).max(initial=0) > 1e-9}
    also = [] if preview else write_results(con, p["id"], insts, res)
    out = {"moved": moved + [i for i in also if i not in moved], "prev": {mid: qprev[mid] for mid in changed}, "values": {mid: res["q"][mid] for mid in changed},
           "transforms": {i: {**euler_of(res["T"][i]), "matrix": [[round(float(x), 6) for x in r] for r in res["T"][i]]} for i in moved}}
    return out


# ---------------------------------------------------------------- re-anchoring after a part build
def refind(c, mesh, label):
    """Re-find a connector's geometry in a new mesh -> (new connector, None, matched weakly) or (None, why it is gone, False)."""
    sel = c["sel"]
    ns, st = anchors.rematch(sel, mesh)
    same_type = (ns.get("geom") or {}).get("type") == (sel.get("geom") or {}).get("type")
    if st == "lost" or (st == "weak" and not same_type) or "id" not in ns or ns.get("id") is None:
        return None, f"{label} reference {conn_text(c)} no longer exists after the rebuild", False
    try:
        pt = c.get("point")
        if pt and sel.get("geom") and ns.get("geom") and "center" in ns["geom"] and "center" in sel["geom"]:
            pt = [pt[k] + ns["geom"]["center"][k] - sel["geom"]["center"][k] for k in range(3)]
        frame = frame_from_mesh(mesh, c["kind"], int(ns["id"]), pt, prev=c["frame"])
    except MateError as ex:
        return None, f"{label} reference {conn_text(c)}: {ex}", False
    return dict(c, id=int(ns["id"]), frame=frame, sel={**ns, "kind": c["kind"]}, point=pt), None, st == "weak"


def after_build(con, p, part_id, mesh):
    """The part got a new version: re-find the reference geometry of every mate connector on its instances and re-solve.
    A reference that cannot be found marks the mate broken (the instances stay where they were)."""
    insts, mates = load(con, p["id"])
    part_insts = {i for i, v in insts.items() if v["row"]["part_id"] == part_id}
    if not part_insts:
        return {}
    report, changed = {}, False
    for m in mates:
        newconn, notes, broken = {}, [], None
        for side in ("ac", "bc"):
            c = m[side]
            if c["inst"] not in part_insts or c["kind"] == "frame" or not c.get("sel"):
                continue
            nc, why, weak = refind(c, mesh, side[0].upper())
            if why:
                broken = why
                continue
            newconn[side] = nc
            if weak:
                notes.append(f"{side[0].upper()} reference matched weakly (geometry changed)")
        if broken:
            if m["status"] != "broken" or m["note"] != broken:
                con.execute("UPDATE mates SET status='broken', note=? WHERE id=?", (broken, m["id"]))
                report[m["id"]] = broken
                changed = True
            continue
        if newconn or m["status"] == "broken":
            for side, nc in newconn.items():
                m[side] = nc
            con.execute("UPDATE mates SET a_conn=?, b_conn=?, status='ok', note=? WHERE id=?",
                        (json.dumps(m["ac"]), json.dumps(m["bc"]), "; ".join(notes), m["id"]))
            m["status"], m["note"] = "ok", "; ".join(notes)
            changed = True
            finish_mate(m)
    if not changed:
        return report
    insts, mates = load(con, p["id"])
    res = solve_all(insts, mates)
    # a mate that cannot be satisfied together with the others after the rebuild is marked broken (positions stay)
    guard = 0
    while res["bad"] and guard < 10:
        guard += 1
        bad_ids = {b["mate"] for b in res["bad"] if b["mate"] is not None}
        if not bad_ids:
            break
        for mid in bad_ids:
            msg = "inconsistent with the other mates after the rebuild: " + explain_bad([b for b in res["bad"] if b["mate"] == mid], mates)
            con.execute("UPDATE mates SET status='broken', note=? WHERE id=?", (msg, mid))
            report[mid] = msg
            for m in mates:
                if m["id"] == mid:
                    m["status"] = "broken"
        res = solve_all(insts, mates)
    write_results(con, p["id"], insts, res)
    if report:
        lines = [f"mate #{mid}: {msg}" for mid, msg in report.items()]
        con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created)"
                    " VALUES(?,?,?,?,?,?,?)", (p["id"], "system", "Mates need attention after a rebuild: " + "; ".join(lines)[:600],
                                              "[]", None, 0, time.time()))
    return report


def safe_after_build(con, p, part, mesh):
    try:
        return after_build(con, p, part["id"], mesh)
    except Exception:
        log.exception("mate re-anchoring failed (part %s)", part["id"])
        return {}


# ---------------------------------------------------------------- routes
def register(app, m):
    from fastapi import HTTPException
    from pydantic import BaseModel

    class MateIn(BaseModel):
        type: str
        a: str | dict
        b: str | dict
        offset: float | None = None
        angle: float | None = None
        limits: list | str | None = None
        value: list[float] | float | str | None = None
        flip: bool | None = None
        rotate: float | None = None
        flip_a: bool | None = None
        rotate_a: float | None = None
        name: str | None = None

    class MatePatch(BaseModel):
        type: str | None = None
        a: str | dict | None = None
        b: str | dict | None = None
        offset: float | None = None
        angle: float | None = None
        limits: list | str | None = None
        value: list[float] | float | str | None = None
        flip: bool | None = None
        rotate: float | None = None
        flip_a: bool | None = None
        rotate_a: float | None = None
        name: str | None = None

    class DriveIn(BaseModel):
        instance: int | None = None
        target: dict | None = None
        values: dict | None = None
        preview: bool = False

    class GroundIn(BaseModel):
        ground: bool = True

    def guard(fn):
        try:
            return fn()
        except MateError as ex:
            raise HTTPException(ex.status, str(ex))

    def fresh(con, p, ids=None):
        return [assembly.instance_json(con, p, r) for r in assembly.inst_rows(con, p["id"]) if ids is None or r["id"] in ids]

    @app.get("/api/projects/{ref}/mates")
    def list_mates(ref: str):
        with m.db() as con:
            return listing(con, m.project_row(con, ref))

    @app.get("/api/projects/{ref}/mates/free")
    def mates_free(ref: str, instance: int):
        with m.db() as con:
            return guard(lambda: free_info(con, m.project_row(con, ref), instance))

    @app.post("/api/projects/{ref}/mates", status_code=201)
    def add_mate(ref: str, body: MateIn):
        with m.db() as con:
            p = m.project_row(con, ref)
            mid, moved = guard(lambda: create_mate(con, p, body.model_dump()))
            insts, mates = load(con, p["id"])
            return {"mate": mate_json(insts, next(x for x in mates if x["id"] == mid)), "moved": fresh(con, p, set(moved))}

    @app.patch("/api/projects/{ref}/mates/{mid}")
    def patch_mate(ref: str, mid: int, body: MatePatch):
        with m.db() as con:
            p = m.project_row(con, ref)
            moved = guard(lambda: update_mate(con, p, mid, body.model_dump(exclude_none=True)))
            insts, mates = load(con, p["id"])
            return {"mate": mate_json(insts, next(x for x in mates if x["id"] == mid)), "moved": fresh(con, p, set(moved))}

    @app.delete("/api/projects/{ref}/mates/{mid}", status_code=204)
    def del_mate(ref: str, mid: int):
        with m.db() as con:
            guard(lambda: delete_mate(con, m.project_row(con, ref), mid))

    @app.post("/api/projects/{ref}/mates/solve")
    def solve_route(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            moved = guard(lambda: resolve(con, p))
            return {"moved": fresh(con, p, set(moved)), **{k: v for k, v in listing(con, p).items() if k in ("total_dof", "problems")}}

    @app.put("/api/projects/{ref}/assembly/instances/{iid}/ground")
    def ground_route(ref: str, iid: int, body: GroundIn | None = None):
        with m.db() as con:
            p = m.project_row(con, ref)
            moved = guard(lambda: set_ground(con, p, iid, True if body is None else body.ground))
            return {"instance": iid, "ground": True if body is None else body.ground, "moved": fresh(con, p, set(moved))}

    @app.post("/api/projects/{ref}/mates/drive")
    def drive_route(ref: str, body: DriveIn):
        with m.db() as con:
            p = m.project_row(con, ref)
            r = guard(lambda: drive(con, p, body.instance, body.target, body.values, body.preview))
            r["instances"] = fresh(con, p, set(r["moved"]))
            return r


# ---------------------------------------------------------------- designer tools (results kept short)
def _fmt(m):
    lim = ",".join("-" if not l else f"{'' if l[0] is None else f'{l[0]:g}'}:{'' if l[1] is None else f'{l[1]:g}'}" for l in m["limits"])
    return (f"#{m['id']}{(' ' + m['name']) if m['name'] else ''} {m['type']} {m['a']['ref']} -> {m['b']['ref']} "
            f"values {m['values']} limits {lim or '-'} [{m['status']}]" + (f" NOTE {m['note']}" if m.get("note") else ""))


def tool_summary(con, p, moved=None):
    lst = listing(con, p)
    out = [_fmt(m) for m in lst["mates"]] or ["no mates"]
    out.append("DOF: " + (", ".join(f"#{i} {'root' if d['root'] else d['dof']}" for i, d in sorted(lst["instances"].items())) or "-")
               + f"; total {lst['total_dof']}")
    if moved:
        out.append("moved: " + ", ".join(f"#{i['id']}" for i in moved))
    spr = springs.tool_lines(con, p["id"])
    return "\n".join(out)[:1500] + ("\n" + spr if spr else "")


def run_tool(appmod, pid, name, inp):
    """Designer tools mate_list / mate_add / mate_update / mate_remove / instance_ground -> (text, is_error)."""
    try:
        with appmod.db() as con:
            p = appmod.project_row(con, pid)
            if name == "mate_list":
                return tool_summary(con, p), False
            if name == "mate_add":
                spec = {k: inp[k] for k in ("type", "a", "b", "offset", "angle", "limits", "value", "flip", "rotate", "flip_a", "rotate_a", "name")
                        if inp.get(k) is not None}
                mid, moved = create_mate(con, p, spec)
                return f"Created mate #{mid}.\n" + tool_summary(con, p, [{"id": i} for i in moved]), False
            if name == "mate_update":
                mid = int(inp["id"])
                spec = {k: inp[k] for k in ("type", "a", "b", "offset", "angle", "limits", "value", "flip", "rotate", "flip_a", "rotate_a", "name")
                        if inp.get(k) is not None}
                moved = update_mate(con, p, mid, spec)
                return f"Updated mate #{mid}.\n" + tool_summary(con, p, [{"id": i} for i in moved]), False
            if name == "mate_remove":
                delete_mate(con, p, int(inp["id"]))
                return "Mate removed.\n" + tool_summary(con, p), False
            if name == "instance_ground":
                moved = set_ground(con, p, int(inp["instance"]), bool(inp.get("ground", True)))
                return f"Instance #{inp['instance']} {'grounded' if inp.get('ground', True) else 'ungrounded'}.\n" + tool_summary(con, p, [{"id": i} for i in moved]), False
    except MateError as ex:
        return f"Mate error: {ex}", True
    except (KeyError, TypeError, ValueError) as ex:
        return f"Bad input: {ex}", True
    return f"unknown tool {name!r}", True
