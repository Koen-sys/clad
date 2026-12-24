"""Exact measurement with the CAD kernel.

usage: python -m server.measure <version_dir> '<json request>'
request: {"a": sel, "b": sel|null}, sel = {"kind": face|edge|vertex|point, "id": int, "point": [x,y,z]?}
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


def measure(vdir, req):
    model = Model(vdir)
    ea, ka = resolve(model, req["a"])
    eb, kb = resolve(model, req["b"]) if req.get("b") else (None, None)
    return _named(_finish(ea, ka, eb, kb, req), req, lambda key: model)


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
    models, ents = {}, []
    for key in ("a", "b"):
        sel = req.get(key)
        if not sel:
            ents.append((None, None))
            continue
        model = models.setdefault(sel["vdir"], Model(sel["vdir"]))
        e, k = resolve(model, sel)
        if k != "point":                       # picked points are already world coordinates
            e = e.transform_shape(Matrix(sel["matrix"]))
        ents.append((e, k))
    return _named(_finish(ents[0][0], ents[0][1], ents[1][0], ents[1][1], req), req, lambda key: models[req[key]["vdir"]])


def _finish(ea, ka, eb, kb, req):
    res = {"exact": True, "a": props(ka, ea, req["a"]), "b": None, "distance": None, "point_a": None,
           "point_b": None, "delta": None, "angle_deg": None, "parallel": None}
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
    return res


def main():
    try:
        out = measure_world(json.loads(sys.argv[2])) if sys.argv[1] == "--world" else measure(sys.argv[1], json.loads(sys.argv[2]))
    except Exception as ex:
        out = {"error": f"{type(ex).__name__}: {ex}"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
