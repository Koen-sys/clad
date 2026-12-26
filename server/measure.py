"""Exact measurement with the CAD kernel.

usage: python -m server.measure <version_dir> '<json request>'
request: {"a": sel, "b": sel|null}, sel = {"kind": face|edge|vertex|point, "id": int, "point": [x,y,z]?}
Two hole picks also get the centre-to-centre distance (center_* keys, axis_angle_deg).
Prints one JSON object on stdout. Loads part.brep; entity indices follow faces()/edges()/vertices()
order, which is verified against mesh.json (center/area/length) and remapped if it differs.
"""
import json
import math
import sys
from pathlib import Path

TOL = 1e-3


def r3(v):
    return [round(float(v.X), 4), round(float(v.Y), 4), round(float(v.Z), 4)]


def _close(a, b, tol=TOL):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class Model:
    def __init__(self, vdir):
        from build123d import import_brep
        self.shape = import_brep(str(Path(vdir) / "part.brep"))
        self.mesh = json.loads((Path(vdir) / "mesh.json").read_text())
        self.ents = {"face": self.shape.faces(), "edge": self.shape.edges(), "vertex": self.shape.vertices()}
        self.maps = {}

    def _key(self, kind, e):
        if kind == "face":
            return [*r3(e.center()), float(e.area)]
        if kind == "edge":
            return [*r3(e.center()), float(e.length)]
        return r3(e)

    def _meshkey(self, kind, m):
        if kind == "face":
            return [*m["center"], m["area"]]
        if kind == "edge":
            return [*[(m["start"][i] + m["end"][i]) / 2 for i in range(3)], m["length"]]
        return m["pos"]

    def entity(self, kind, idx):
        """BREP entity for a mesh.json index (verified, remapped by center/area/length if needed)."""
        ents = self.ents[kind]
        meshes = self.mesh[{"face": "faces", "edge": "edges", "vertex": "vertices"}[kind]]
        if not (0 <= idx < len(meshes)):
            raise ValueError(f"{kind} #{idx} does not exist")
        if kind == "edge":
            # edge center() is the center of mass for curves, mesh uses start/end midpoint: compare length only
            ok = idx < len(ents) and abs(ents[idx].length - meshes[idx]["length"]) < TOL
        else:
            ok = idx < len(ents) and _close(self._key(kind, ents[idx]), self._meshkey(kind, meshes[idx]), 2e-3)
        if ok:
            return ents[idx]
        # order differs: robust match by geometry
        mk = self._meshkey(kind, meshes[idx])
        best, bd = None, 1e18
        for e in ents:
            if kind == "edge":
                pts = e.positions([0, 0.5, 1])
                ms = meshes[idx]
                d = abs(e.length - ms["length"]) + min(
                    sum(abs(a - b) for a, b in zip(r3(pts[0]), ms["start"])) + sum(abs(a - b) for a, b in zip(r3(pts[2]), ms["end"])),
                    sum(abs(a - b) for a, b in zip(r3(pts[2]), ms["start"])) + sum(abs(a - b) for a, b in zip(r3(pts[0]), ms["end"])))
            else:
                k = self._key(kind, e)
                d = sum(abs(a - b) for a, b in zip(k, mk))
            if d < bd:
                best, bd = e, d
        if best is None or bd > 0.05:
            raise ValueError(f"cannot map {kind} #{idx} onto the BREP")
        return best


def resolve(model, sel):
    from build123d import Vertex
    kind = sel.get("kind")
    if kind == "point" and sel.get("point"):
        p = sel["point"]
        return Vertex(*map(float, p)), "point"
    if kind in ("face", "edge", "vertex"):
        return model.entity(kind, int(sel["id"])), kind
    raise ValueError(f"bad selection {sel!r}")


def props(kind, e, sel):
    from build123d import GeomType
    out = {"kind": kind, "type": None, "area": None, "length": None, "radius": None,
           "diameter": None, "center": None}
    if kind == "point":
        out["type"] = "POINT"
        out["center"] = [round(float(x), 4) for x in sel["point"]]
    elif kind == "vertex":
        out["type"] = "VERTEX"
        out["center"] = r3(e)
    elif kind == "face":
        out["type"] = e.geom_type.name
        out["area"] = round(float(e.area), 4)
        out["center"] = r3(e.center())
        if e.geom_type in (GeomType.CYLINDER, GeomType.CONE, GeomType.SPHERE, GeomType.TORUS):
            try:
                out["radius"] = round(float(e.radius), 4)
            except Exception:
                pass
    else:
        out["type"] = e.geom_type.name
        out["length"] = round(float(e.length), 4)
        out["center"] = r3(e.center())
        if e.geom_type == GeomType.CIRCLE:
            try:
                out["radius"] = round(float(e.radius), 4)
                out["center"] = r3(e.arc_center)
            except Exception:
                pass
    if out["radius"] is not None:
        out["diameter"] = round(out["radius"] * 2, 4)
    return out


def direction(kind, e):
    """Unit vector for a planar face (normal) or a linear edge (tangent), else None."""
    from build123d import GeomType
    try:
        if kind == "face" and e.geom_type == GeomType.PLANE:
            return e.normal_at(e.center())
        if kind == "edge" and e.geom_type == GeomType.LINE:
            return e.tangent_at(0)
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- holes (centre-to-centre distance)
def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _along(o, d, t):
    return [x + y * t for x, y in zip(o, d)]


def _perp(p, o, d):
    """Offset of p from the line (o, unit d)."""
    v = _sub(p, o)
    return _sub(v, [x * _dot(v, d) for x in d])


def _norm(a):
    return math.sqrt(_dot(a, a))


def _coaxial(o1, d1, o2, d2):
    return abs(_dot(d1, d2)) > 0.999999 and _norm(_perp(o2, o1, d1)) < TOL


def _round_face(f):
    """Axis, surface signature and UV patch of an internal (hole-like) cylinder, cone or torus face, else None."""
    from build123d import GeomType
    from nanocct.BRepAdaptor import BRepAdaptor_Surface
    from nanocct.BRepTools import BRepTools
    from nanocct.gp import gp_Pnt, gp_Vec
    gt = f.geom_type
    if gt not in (GeomType.CYLINDER, GeomType.CONE, GeomType.TORUS):
        return None
    s = BRepAdaptor_Surface(f.wrapped)
    g = s.Cylinder() if gt == GeomType.CYLINDER else s.Cone() if gt == GeomType.CONE else s.Torus()
    xyz = lambda v: [v.X(), v.Y(), v.Z()]
    o, d = xyz(g.Axis().Location()), xyz(g.Axis().Direction())
    u0, u1, v0, v1 = BRepTools.UVBounds_s(f.wrapped)

    def at(u, v):
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        s.D1(u, v, p, du, dv)
        return xyz(p), xyz(du), xyz(dv)

    p, a, b = at((u0 + u1) / 2, (v0 + v1) / 2)
    n = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
    if "REVERSED" in str(f.wrapped.Orientation()):
        n = [-x for x in n]
    if _dot(n, _perp(p, o, d)) >= 0:          # outward normal points away from the axis: boss, shaft, outer fillet
        return None
    sig = None
    if gt == GeomType.CYLINDER:
        sig = [g.Radius()]
    elif gt == GeomType.CONE:
        sig = [abs(g.SemiAngle()), *xyz(g.Apex())]
    return {"type": gt, "o": o, "d": d, "sig": sig, "u": (u0, u1), "v": (v0 + v1) / 2, "at": at,
            "ends": [at(u, v)[0] for u in (u0, u1) for v in (v0, v1)]}


def _span(info, o, d):
    ts = [_dot(_sub(p, o), d) for p in info["ends"]]
    return min(ts), max(ts)


def _is_hole(info, faces):
    """Does the angle covered by this face and its siblings (same axis and surface, overlapping heights) reach 179 deg?"""
    o, d = info["o"], info["d"]
    x = _perp(info["at"](info["u"][0], info["v"])[0], o, d)
    x = [c / _norm(x) for c in x]
    y = [d[1] * x[2] - d[2] * x[1], d[2] * x[0] - d[0] * x[2], d[0] * x[1] - d[1] * x[0]]
    lo, hi = _span(info, o, d)
    arcs = []

    def add(i):
        u0, u1 = i["u"]
        ang = []
        for u in (u0, u0 + 0.01):
            q = _perp(i["at"](u, i["v"])[0], o, d)
            ang.append(math.atan2(_dot(q, y), _dot(q, x)))
        step = (ang[1] - ang[0] + math.pi) % (2 * math.pi) - math.pi
        start = ang[0] if step > 0 else ang[0] - (u1 - u0)
        start %= 2 * math.pi
        arcs.append((start, start + (u1 - u0)))
        if start + (u1 - u0) > 2 * math.pi:          # wraps past 360 deg
            arcs.append((start - 2 * math.pi, start + (u1 - u0) - 2 * math.pi))

    add(info)
    if info["u"][1] - info["u"][0] >= math.radians(179):
        return True
    for f in faces:
        if f.geom_type != info["type"]:
            continue
        i = _round_face(f)
        if not i or not _coaxial(o, d, i["o"], i["d"]) or not _close(info["sig"], i["sig"]):
            continue
        a, b = _span(i, o, d)
        if a <= hi + TOL and b >= lo - TOL:
            add(i)
    total, end = 0.0, 0.0          # union of the arcs, clipped to one turn
    for a, b in sorted(arcs):
        a, b = max(a, end, 0.0), min(b, 2 * math.pi)
        if b > a:
            total, end = total + b - a, b
    return total >= math.radians(179)


def _neighbours(faces, edges):
    return [f for f in faces if any(x.wrapped.IsSame(e.wrapped) for x in f.edges() for e in edges)]


def hole_info(model, kind, e):
    """{"o": centre, "d": unit axis} in part coordinates when the pick is a hole (face or circle edge), else None."""
    from build123d import GeomType
    try:
        faces = model.ents["face"]
        if kind == "face":
            i = _round_face(e)
            if not i or i["type"] == GeomType.TORUS or not _is_hole(i, faces):
                return None
            lo, hi = _span(i, i["o"], i["d"])
            return {"o": _along(i["o"], i["d"], (lo + hi) / 2), "d": i["d"]}
        if kind != "edge" or e.geom_type != GeomType.CIRCLE:
            return None
        c, n = e.arc_center, e.normal()
        c, n = [c.X, c.Y, c.Z], [n.X, n.Y, n.Z]
        simple = lambda i: i["type"] != GeomType.TORUS and _coaxial(c, n, i["o"], i["d"]) and _is_hole(i, faces)
        for f in _neighbours(faces, [e]):
            i = _round_face(f)
            if not i or not _coaxial(c, n, i["o"], i["d"]):
                continue
            if simple(i):
                return {"o": c, "d": n}
            if i["type"] == GeomType.TORUS:          # rounded mouth: look for the hole behind it
                if any(j and simple(j) for j in map(_round_face, _neighbours(faces, f.edges()))):
                    return {"o": c, "d": n}
    except Exception:
        return None
    return None


def _placed(h, matrix):
    """Hole centre and axis moved by a 4x4 instance transform."""
    if not h:
        return None
    rot = lambda v: [_dot(matrix[r][:3], v) for r in range(3)]
    return {"o": [a + matrix[r][3] for r, a in enumerate(rot(h["o"]))], "d": rot(h["d"])}


def centers(ha, hb):
    """center_* and axis_angle_deg for two holes; {} when there is nothing to add (also: both on one axis)."""
    if not ha or not hb:
        return {}
    ca, da, cb, db = ha["o"], ha["d"], hb["o"], hb["d"]
    ang = math.degrees(math.acos(min(1.0, abs(_dot(da, db)) / (_norm(da) * _norm(db)))))
    if ang < 0.1:
        u = [x / _norm(db) for x in db]
        cb = _along(cb, u, _dot(_sub(ca, cb), u))          # foot on b's axis at a's height
        if _norm(_sub(cb, ca)) < TOL:
            return {}
    r = lambda v: [round(x, 4) + 0.0 for x in v]
    return {"center_distance": round(_norm(_sub(cb, ca)), 4), "center_a": r(ca), "center_b": r(cb),
            "center_delta": r(_sub(cb, ca)), "axis_angle_deg": round(ang, 3)}


def measure(vdir, req):
    model = Model(vdir)
    ea, ka = resolve(model, req["a"])
    eb, kb = resolve(model, req["b"]) if req.get("b") else (None, None)
    ha, hb = (hole_info(model, ka, ea), hole_info(model, kb, eb)) if eb is not None else (None, None)
    return _named(_finish(ea, ka, eb, kb, req, (ha, hb)), req, lambda key: model)


def _named(res, req, model_of):
    """Name the cosmetic thread of a picked face (contract 22), from mesh.json."""
    for key in ("a", "b"):
        sel = req.get(key)
        if sel and res[key] and sel.get("kind") == "face":
            t = model_of(key).mesh["faces"][int(sel["id"])].get("thread")
            if t:
                res[key]["thread"] = t["label"] + (" internal" if t["internal"] else " external")
    return res


def measure_world(req):
    """Assembly measure: every pick carries "vdir" (version dir) and "matrix" (4x4 instance transform)."""
    from build123d import Matrix
    models, ents, holes = {}, [], []
    for key in ("a", "b"):
        sel = req.get(key)
        if not sel:
            ents.append((None, None))
            holes.append(None)
            continue
        model = models.setdefault(sel["vdir"], Model(sel["vdir"]))
        e, k = resolve(model, sel)
        h = hole_info(model, k, e) if req.get("b") else None          # found on the whole part, before the transform
        holes.append(_placed(h, sel["matrix"]) if h else None)
        if k != "point":                       # picked points are already world coordinates
            e = e.transform_shape(Matrix(sel["matrix"]))
        ents.append((e, k))
    return _named(_finish(ents[0][0], ents[0][1], ents[1][0], ents[1][1], req, holes), req, lambda key: models[req[key]["vdir"]])


def _finish(ea, ka, eb, kb, req, holes=(None, None)):
    res = {"exact": True, "a": props(ka, ea, req["a"]), "b": None, "distance": None, "point_a": None,
           "point_b": None, "delta": None, "angle_deg": None, "parallel": None,
           "center_distance": None, "center_a": None, "center_b": None, "center_delta": None, "axis_angle_deg": None}
    if req.get("b"):
        res["b"] = props(kb, eb, req["b"])
        from nanocct.BRepExtrema import BRepExtrema_DistShapeShape
        d = BRepExtrema_DistShapeShape(ea.wrapped, eb.wrapped)
        d.Perform()
        if not d.IsDone() or d.NbSolution() < 1:
            raise RuntimeError("distance computation failed")
        pa, pb = d.PointOnShape1(1), d.PointOnShape2(1)
        A = [pa.X(), pa.Y(), pa.Z()]
        B = [pb.X(), pb.Y(), pb.Z()]
        res["distance"] = round(float(d.Value()), 4)
        res["point_a"] = [round(x, 4) for x in A]
        res["point_b"] = [round(x, 4) for x in B]
        res["delta"] = [round(B[i] - A[i], 4) for i in range(3)]
        da, db_ = direction(ka, ea), direction(kb, eb)
        if da is not None and db_ is not None and ka == kb:
            c = max(-1.0, min(1.0, float(da.dot(db_))))
            ang = math.degrees(math.acos(c))
            if ka == "edge" and ang > 90:
                ang = 180 - ang
            res["angle_deg"] = round(ang, 3)
            res["parallel"] = bool(ang < 0.1 or ang > 179.9)
        try:
            res.update(centers(*holes))
        except Exception:
            pass
    return res


def main():
    try:
        out = measure_world(json.loads(sys.argv[2])) if sys.argv[1] == "--world" else measure(sys.argv[1], json.loads(sys.argv[2]))
    except Exception as ex:
        out = {"error": f"{type(ex).__name__}: {ex}"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
