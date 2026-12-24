"""Geometric comment anchors.

Face/edge IDs are not stable across rebuilds (topological naming problem), so every selection
stores a geometric fingerprint. After a rebuild, each selection is re-matched to the most
similar entity in the new mesh; poor matches are flagged as "geometry changed".
"""
import math

MATCH_OK = 0.35       # score below this: confident match
MATCH_WEAK = 0.9      # below this: weak match (shown, flagged); above: lost


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _len(a):
    return math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def model_diag(mesh):
    p = mesh["positions"]
    xs, ys, zs = p[0::3], p[1::3], p[2::3]
    return max(1e-6, _len([max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)]))


def _inside_bbox(pt, bb, pad):
    return all(bb[0][k] - pad <= pt[k] <= bb[1][k] + pad for k in range(3))


def mesh_size(mesh):
    p = mesh["positions"]
    xs, ys, zs = p[0::3], p[1::3], p[2::3]
    return [round(max(a) - min(a), 3) for a in (xs, ys, zs)]


def fingerprint(sel, mesh, ctx=None):
    """Enrich a selection from the viewer with geometry from the version it was made on.
    ctx (kind "part" only): {"part": slug, "partName", "instance": id, "instanceName", "worldBbox": [[min],[max]], "volume"}."""
    kind = sel.get("kind")
    out = dict(sel)
    if kind == "part":
        c = ctx or {}
        for k in ("part", "partName", "instance", "instanceName"):
            if c.get(k) is not None:
                out[k] = c[k]
        g = {"size": mesh_size(mesh)}
        if c.get("volume") is not None:
            g["volume"] = c["volume"]
        if c.get("worldBbox"):
            g["worldBbox"] = c["worldBbox"]
        out["geom"] = g
    elif kind == "face":
        out["geom"] = mesh["faces"][sel["id"]]
    elif kind == "edge":
        e = dict(mesh["edges"][sel["id"]])
        e.pop("points", None)
        out["geom"] = e
    elif kind == "vertex":
        out["geom"] = mesh["vertices"][sel["id"]]
    return out


def score_face(g, f, diag, point=None):
    s = 0.0 if g["type"] == f["type"] else 0.6
    s += _len(_sub(g["center"], f["center"])) / diag * 2.0
    s += abs(math.log(max(g["area"], 1e-9) / max(f["area"], 1e-9))) * 0.25
    if g.get("normal") and f.get("normal"):
        s += (1 - _dot(g["normal"], f["normal"])) * 0.3
    if "radius" in g and "radius" in f:
        s += abs(g["radius"] - f["radius"]) / max(g["radius"], 1e-6) * 0.3
    if point is not None:
        # the clicked point moves with its face; check it still lands on the candidate
        shifted = [point[k] + f["center"][k] - g["center"][k] for k in range(3)]
        if not _inside_bbox(shifted, f["bbox"], 0.02 * diag):
            s += 0.4
    return s


def score_edge(g, e, diag):
    s = 0.0 if g["type"] == e["type"] else 0.6
    mid_g = [(g["start"][k] + g["end"][k]) / 2 for k in range(3)]
    mid_e = [(e["start"][k] + e["end"][k]) / 2 for k in range(3)]
    s += _len(_sub(mid_g, mid_e)) / diag * 2.0
    s += abs(math.log(max(g["length"], 1e-9) / max(e["length"], 1e-9))) * 0.3
    if "radius" in g and "radius" in e:
        s += abs(g["radius"] - e["radius"]) / max(g["radius"], 1e-6) * 0.3
    return s


def rematch(sel, mesh):
    """Return (new_selection, status) where status is exact|moved|weak|lost."""
    kind, g = sel.get("kind"), sel.get("geom")
    diag = model_diag(mesh)
    new = {k: v for k, v in sel.items() if k != "geom"}
    if kind == "part":          # the whole part always matches while it exists; refresh its size from the new mesh
        out = dict(sel)
        out["geom"] = {**(g or {}), "size": mesh_size(mesh)}
        return out, "exact"
    if kind in ("section", "general") or g is None and kind != "point":
        return dict(sel), "exact"
    if kind == "face" or (kind == "point" and g):
        cands = [(score_face(g, f, diag, sel.get("point")), f) for f in mesh["faces"]]
    elif kind == "edge":
        cands = [(score_edge(g, e, diag), e) for e in mesh["edges"]]
    elif kind == "vertex":
        cands = [(_len(_sub(g["pos"], v["pos"])) / diag * 3, v) for v in mesh["vertices"]]
    else:
        return dict(sel), "exact"
    if not cands:
        return new, "lost"
    best_s, best = min(cands, key=lambda c: c[0])
    new["id"] = best["id"]
    new["geom"] = {k: v for k, v in best.items() if k != "points"}
    new["matchScore"] = round(best_s, 3)
    if sel.get("point") and g and "center" in g and "center" in best:
        new["point"] = [round(sel["point"][k] + best["center"][k] - g["center"][k], 4) for k in range(3)]
    status = "exact" if best_s < 0.02 else "moved" if best_s < MATCH_OK else "weak" if best_s < MATCH_WEAK else "lost"
    if status == "lost":
        # keep the last known geometry so a later version can still re-find it
        return dict(sel), status
    return new, status


def describe(sel):
    """One-line human/LLM readable description of a selection."""
    k, g = sel.get("kind"), sel.get("geom") or {}
    if "lostFrom" in sel:
        return f"[geometry no longer exists] was {describe({**{x: y for x, y in sel.items() if x != 'lostFrom'}, 'id': sel['lostFrom']})}"
    f3 = lambda v: "(" + ", ".join(f"{round(x, 3) + 0:g}" for x in v) + ")" if v else "?"
    if k != "part" and sel.get("instance") is not None:       # a pick on another instance than the comment's
        inst = f"instance #{sel['instance']} {sel.get('instanceName') or ''}".rstrip()
        rest = describe({x: y for x, y in sel.items() if x != "instance"})
        return f"on {sel.get('partName') or sel.get('part') or '?'} ({inst}): {rest}"
    if k == "face":
        extra = f", r={g['radius']:g}" if "radius" in g else ""
        hole = " (hole)" if g.get("concave") and g.get("full") else ""
        if g.get("thread"):
            extra += f", {'internal' if g['thread']['internal'] else 'external'} thread {g['thread']['label']}"
        return (f"face #{sel['id']} {g.get('type','?').lower()}{hole}{extra}, area {g.get('area',0):g} mm², "
                f"center {f3(g.get('center'))}, normal {f3(g.get('normal'))}"
                + (f", clicked at {f3(sel['point'])}" if sel.get("point") else ""))
    if k == "edge":
        extra = f", r={g['radius']:g}" if "radius" in g else ""
        return f"edge #{sel['id']} {g.get('type','?').lower()}{extra}, length {g.get('length',0):g} mm, {f3(g.get('start'))} → {f3(g.get('end'))}"
    if k == "vertex":
        return f"vertex #{sel['id']} at {f3(g.get('pos'))}"
    if k == "point":
        return f"point {f3(sel.get('point'))} on face #{sel.get('id')} ({(g.get('type') or '?').lower()})"
    if k == "part":
        name = sel.get("partName") or sel.get("part") or "?"
        f1 = lambda v: "[" + ", ".join(f"{round(x, 2) + 0:g}" for x in v) + "]"
        bits = []
        if sel.get("instance") is not None:
            bits.append(f"instance #{sel['instance']} {sel.get('instanceName') or ''}".rstrip())
        if g.get("worldBbox"):
            bits.append(f"world bbox {f1(g['worldBbox'][0])} to {f1(g['worldBbox'][1])}")
        if g.get("size"):
            bits.append(f"size {f1(g['size'])}")
        if g.get("volume") is not None:
            bits.append(f"volume {g['volume']:g} mm³")
        return f"part: {name}" + (f" ({', '.join(bits)})" if bits else "")
    if k == "section":
        return f"section plane origin {f3(sel.get('origin'))}, normal {f3(sel.get('normal'))}"
    return k or "general"
