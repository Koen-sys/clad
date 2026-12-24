"""cosmetic_thread() for part code (contract 22). Worker side only (inside the sandbox).

A cosmetic thread changes no geometry: the calls are collected while part.py runs, and after tessellation the coaxial
cylindrical faces get a `thread` entry in mesh.json, which the viewer draws as a shaded thread.
"""
import math
import re

ISO_COARSE = {1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5, 3.5: 0.6, 4: 0.7, 5: 0.8, 6: 1, 7: 1, 8: 1.25, 10: 1.5, 12: 1.75,
              14: 2, 16: 2, 18: 2.5, 20: 2.5, 22: 2.5, 24: 3}
SIZE_RE = re.compile(r"^\s*(M|TR)\s*(\d+(?:\.\d+)?)(?:\s*[X×]\s*(\d+(?:\.\d+)?))?\s*$", re.I)
R_MIN, R_MAX = 0.75, 1.05           # face radius / nominal radius (tapping size .. nominal size)


def _finite(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _vec(name, v):
    if all(hasattr(v, k) for k in "XYZ"):
        v = (v.X, v.Y, v.Z)
    if not (isinstance(v, (tuple, list)) and len(v) == 3 and all(_finite(x) for x in v)):
        raise ValueError(f"cosmetic_thread: {name} must be three finite numbers (x, y, z), not {v!r}")
    return [float(x) for x in v]


def parse_size(size, pitch=None):
    """-> (family "M"/"Tr"/"" for a plain diameter, nominal diameter, pitch)."""
    bad = f'cosmetic_thread: size must be like "M5", "M5x0.8", "Tr8x2" or a diameter in mm, not {size!r}'
    family, own = "", None
    if isinstance(size, str):
        m = SIZE_RE.match(size)
        if not m:
            raise ValueError(bad)
        family = "Tr" if m[1].upper() == "TR" else "M"
        d, own = float(m[2]), float(m[3]) if m[3] else None
    elif _finite(size):
        d = float(size)
    else:
        raise ValueError(bad)
    if pitch is not None and not (_finite(pitch) and pitch > 0):
        raise ValueError(f"cosmetic_thread: pitch must be a positive number of mm, not {pitch!r}")
    p = pitch if pitch is not None else own if own is not None else ISO_COARSE.get(d) if family == "M" else None
    if p is None:
        raise ValueError(f"cosmetic_thread({size!r}): no standard pitch for this size, give pitch=")
    if not (d > 0 and 0 < p < d):
        raise ValueError(f"cosmetic_thread({size!r}): need a diameter > pitch > 0, got diameter {d:g} and pitch {p:g}")
    return family, d, float(p)


class Threads:
    def __init__(self):
        self.calls = []

    def globals(self):
        return {"cosmetic_thread": self.cosmetic_thread}

    def cosmetic_thread(self, size, at=(0, 0, 0), dir=(0, 0, 1), length=None, pitch=None, starts=1, left=False):
        """Show a thread on the cylinder(s) coaxial with (at, dir). Draws only: the shape is not changed."""
        family, d, p = parse_size(size, pitch)
        at, axis = _vec("at", at), _vec("dir", dir)
        n = math.hypot(*axis)
        if n < 1e-9:
            raise ValueError("cosmetic_thread: dir must not be zero")
        if length is not None and not (_finite(length) and length > 0):
            raise ValueError(f"cosmetic_thread: length must be a positive number of mm or None, not {length!r}")
        if not (_finite(starts) and starts == int(starts) and 1 <= starts <= 32):
            raise ValueError(f"cosmetic_thread: starts must be a whole number from 1 to 32, not {starts!r}")
        label = f"{family}{d:g}x{p:g}" if family else f"{d:g}x{p:g}"
        if starts > 1:
            label += f", {int(starts)} starts"
        if left:
            label += " LH"
        self.calls.append({"label": label, "d": d, "pitch": p, "starts": int(starts), "left": bool(left),
                           "at": at, "dir": [x / n for x in axis], "length": None if length is None else float(length)})

    def apply(self, mesh):
        """mesh = the mesh.json dict: add `thread` to the faces each call matches. No match is an error."""
        for c in self.calls:
            self._apply(c, mesh)

    def _apply(self, c, mesh):
        o, d, R = c["at"], c["dir"], c["d"] / 2
        dot = lambda a, b: sum(x * y for x, y in zip(a, b))
        coaxial = []
        for f, (start, count) in zip(mesh["faces"], mesh["faceRanges"]):
            if f["type"] != "CYLINDER" or "axis" not in f or "radius" not in f or not count:
                continue
            a = f["axis"]["dir"]
            rel = [x - y for x, y in zip(f["axis"]["origin"], o)]
            off = math.dist(rel, [dot(rel, d) * x for x in d])
            if abs(dot(a, d)) / math.hypot(*a) > 1 - 1e-5 and off < max(0.02, 0.002 * R):
                coaxial.append((f, start, count))
        sized = [x for x in coaxial if R_MIN * R - 0.001 <= x[0]["radius"] <= R_MAX * R + 0.001]
        hits = []
        for f, start, count in sized:
            P = mesh["positions"]
            t = [dot([P[3 * v + k] - o[k] for k in range(3)], d) for v in mesh["indices"][3 * start:3 * (start + count)]]
            lo, hi = min(t), max(t)
            if c["length"] is not None:
                lo, hi = max(lo, 0.0), min(hi, c["length"])
            if hi - lo > 0.001:
                hits.append((f, [round(lo, 4), round(hi, 4)]))
        if not hits:
            where = "({}) along ({})".format(*(", ".join(f"{round(x, 3) + 0:g}" for x in v) for v in (o, d)))
            if sized:
                why = f"the cylinder(s) on the axis through {where} do not reach into the {c['length']:g} mm from there"
            else:
                why = f"no cylinder on the axis through {where} has a diameter of {2 * R_MIN * R:g} to {2 * R_MAX * R:g} mm"
                if coaxial:
                    near = min(coaxial, key=lambda x: abs(x[0]["radius"] - R))[0]
                    why += f" (nearest coaxial cylinder: {2 * near['radius']:g} mm)"
                else:
                    why += " (no coaxial cylinder at all)"
            raise ValueError(f"cosmetic_thread {c['label']}: {why}")
        for f, span in hits:
            self._mark(f, c, span)

    def _mark(self, f, c, span):
        new = {"label": c["label"], "d": c["d"], "pitch": c["pitch"], "starts": c["starts"], "left": c["left"],
               "internal": bool(f.get("concave")), "origin": [round(x, 4) for x in c["at"]],
               "dir": [round(x, 6) for x in c["dir"]], "from": span[0], "to": span[1]}
        old = f.get("thread")
        if old is None:
            f["thread"] = new
            return
        # a second call on the same face (a stud threaded at both ends): same thread, its range in the first one's terms
        dot = sum(a * b for a, b in zip(old["dir"], new["dir"]))
        shift = sum((a - b) * d for a, b, d in zip(new["origin"], old["origin"], old["dir"]))
        lo, hi = sorted(shift + (1 if dot > 0 else -1) * x for x in span)
        if any(old[k] != new[k] for k in ("label", "d", "pitch", "starts", "left")):
            raise ValueError(f"cosmetic_thread: {old['label']} and {new['label']} are both on face #{f['id']}; "
                             "one cylindrical face can carry one thread size")
        spans = []
        for a, b in sorted([[old["from"], old["to"]], *old.pop("more", []), [round(lo, 4), round(hi, 4)]]):
            if spans and a <= spans[-1][1] + 0.001:
                spans[-1][1] = max(spans[-1][1], b)
            else:
                spans.append([a, b])
        if len(spans) > 2:
            raise ValueError(f"cosmetic_thread: more than two separate {new['label']} lengths on face #{f['id']}")
        old["from"], old["to"] = spans[0]
        if spans[1:]:
            old["more"] = spans[1:]
