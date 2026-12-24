"""How a part lies on the bed, and where the parts go on the plates. Pure geometry on the exact mesh.

Candidates: the larger flat faces of the convex hull turned down, plus the pose the part was modelled in. Score (lower
is better): stair-stepping on visible shallow slopes (strongest: it is what one sees as layer lines), overhang area that
needs support, bed contact and stability, height. All parts of one kind get the same orientation."""
import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, QhullError

MAX_CANDIDATES = 12
BED_EPS = 0.05                  # mm: a triangle this close to z = 0 and facing down lies on the bed
STAIR_MIN, STAIR_MAX = 1.5, 60.0        # degrees from flat: upward surfaces in this range show steps
OVERHANG_NZ = -math.cos(math.radians(45.0))
PATCH_AREA, PATCH_SPAN = 60.0, 8.0      # mm2 / mm: a smaller overhang patch prints (bridges, hole roofs)
SAMPLES = 1000            # points under the overhangs for the support volume
GRID = 32
MARGIN, GAP, BRIM_GAP = 5.0, 6.0, 12.0  # mm: from the bed edge, between parts, between parts with a brim


def rotation_to_down(n):
    """3x3 rotation that turns the direction n into -Z."""
    n = np.asarray(n, float) / np.linalg.norm(n)
    t = np.array([0.0, 0.0, -1.0])
    v, c = np.cross(n, t), float(n @ t)
    if c > 1 - 1e-9:
        return np.eye(3)
    if c < -1 + 1e-9:
        return np.diag([1.0, -1.0, -1.0])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def rot_z(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def best_yaw(xy):
    """Rotation about Z with the smallest bounding rectangle, its long side along X."""
    try:
        h = xy[ConvexHull(xy).vertices]
    except (QhullError, ValueError):
        return 0.0
    e = np.diff(np.vstack([h, h[:1]]), axis=0)
    best = None
    for a in {round(float(-math.atan2(d[1], d[0]) % (math.pi / 2)), 6) for d in e if np.hypot(*d) > 1e-6} | {0.0}:
        q = h @ rot_z(a)[:2, :2].T
        w, d = np.ptp(q[:, 0]), np.ptp(q[:, 1])
        key = (round(float(w * d), 2), a != 0.0, a)
        if best is None or key < best[0]:
            best = (key, a + (math.pi / 2 if d > w + 1e-6 else 0.0))
    return best[1]


def directions(verts, max_n=MAX_CANDIDATES):
    """Outward normals of the convex hull's larger flat faces, largest first."""
    try:
        hull = ConvexHull(verts)
    except (QhullError, ValueError):
        return []
    tri = verts[hull.simplices]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
    groups = {}
    for n, a in zip(hull.equations[:, :3], area):
        key = tuple(np.round(n, 2))
        g = groups.setdefault(key, [np.zeros(3), 0.0])
        g[0] += n * a
        g[1] += a
    big = sorted(groups.values(), key=lambda g: -g[1])
    out = []
    for vec, a in big:
        length = np.linalg.norm(vec)
        if length < 1e-9 or a < 0.02 * big[0][1]:
            continue
        n = vec / length
        if all(n @ m < 0.995 for m in out):
            out.append(n)
        if len(out) >= max_n:
            break
    return out


class Mesh:
    def __init__(self, vertices, faces):
        self.v = np.asarray(vertices, float)
        self.f = np.asarray(faces, np.int64)
        tri = self.v[self.f]
        cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(cr, axis=1)
        self.area = ln / 2
        self.normal = cr / np.maximum(ln, 1e-30)[:, None]
        self.adj = _adjacency(self.f)
        t = self.v[self.f] - self.v[self.f].reshape(-1, 3).mean(axis=0)
        signed = float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) / 6
        self.volume = max(abs(signed), 1000.0)                  # mm3; the size of supports is judged against it


def _adjacency(f):
    e = np.sort(f[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    owner = np.repeat(np.arange(len(f)), 3)
    order = np.lexsort((e[:, 1], e[:, 0]))
    e, owner = e[order], owner[order]
    same = np.all(e[1:] == e[:-1], axis=1)
    return np.column_stack([owner[:-1][same], owner[1:][same]])


def _patches(mesh, mask, v):
    """Connected overhang patches that really need support: (area, footprint area in mm2 of the ones that do)."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return 0.0, 0
    pos = -np.ones(len(mask), np.int64)
    pos[idx] = np.arange(len(idx))
    pairs = mesh.adj[mask[mesh.adj[:, 0]] & mask[mesh.adj[:, 1]]] if len(mesh.adj) else mesh.adj
    g = coo_matrix((np.ones(len(pairs)), (pos[pairs[:, 0]], pos[pairs[:, 1]])), shape=(len(idx), len(idx)))
    _, label = connected_components(g, directed=False)
    total, count = 0.0, 0
    areas = np.bincount(label, weights=mesh.area[idx])
    for k in np.flatnonzero(areas >= PATCH_AREA):
        pts = v[mesh.f[idx[label == k]]].reshape(-1, 3)[:, :2]
        span = pts.max(axis=0) - pts.min(axis=0)
        if span.min() >= PATCH_SPAN:
            total += float(areas[k])
            count += 1
    return total, count


def support_estimate(v, faces, over, area, nz, size):
    """(volume mm3, projected area mm2 that stands on the part itself) of the space under the overhang triangles:
    straight down to the next surface of the part, else to the bed. Sampled; deterministic."""
    idx = np.flatnonzero(over)
    weight = area[idx] * -nz[idx]                                  # area seen from below
    total = float(weight.sum())
    if total <= 0:
        return 0.0, 0.0
    rng = np.random.default_rng(1)
    at = (np.arange(SAMPLES) + 0.5) / SAMPLES * total
    tri = v[faces[idx[np.minimum(np.searchsorted(np.cumsum(weight), at), len(idx) - 1)]]]
    a, b = rng.random(SAMPLES), rng.random(SAMPLES)
    flip = a + b > 1
    a[flip], b[flip] = 1 - a[flip], 1 - b[flip]
    q = tri[:, 0] + a[:, None] * (tri[:, 1] - tri[:, 0]) + b[:, None] * (tri[:, 2] - tri[:, 0])

    # triangles into a grid over XY, so that each sample is only tested against the ones above its cell
    t = v[faces]
    A, B, C = t[:, 0], t[:, 1], t[:, 2]
    den = (B[:, 1] - C[:, 1]) * (A[:, 0] - C[:, 0]) + (C[:, 0] - B[:, 0]) * (A[:, 1] - C[:, 1])
    keep = np.flatnonzero(np.abs(den) > 1e-9)
    step = np.maximum(np.asarray(size[:2]), 1e-6) / GRID
    cell = lambda p: np.clip((p / step).astype(np.int64), 0, GRID - 1)
    lo, hi = cell(t[keep, :, :2].min(axis=1)), cell(t[keep, :, :2].max(axis=1))
    wide = hi - lo + 1
    count = wide[:, 0] * wide[:, 1]
    owner = np.repeat(np.arange(len(keep)), count)
    k = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count)
    cells = (lo[owner, 0] + k % wide[owner, 0]) * GRID + lo[owner, 1] + k // wide[owner, 0]
    order = np.argsort(cells, kind="stable")
    cells, tris = cells[order], keep[owner[order]]
    qc = cell(q[:, :2])
    qc = qc[:, 0] * GRID + qc[:, 1]
    floor = np.zeros(SAMPLES)
    for c in np.unique(qc):
        s = np.flatnonzero(qc == c)
        i = tris[np.searchsorted(cells, c):np.searchsorted(cells, c, "right")]
        if not len(i):
            continue
        x, y = q[s, 0, None], q[s, 1, None]
        l1 = ((B[i, 1] - C[i, 1]) * (x - C[i, 0]) + (C[i, 0] - B[i, 0]) * (y - C[i, 1])) / den[i]
        l2 = ((C[i, 1] - A[i, 1]) * (x - C[i, 0]) + (A[i, 0] - C[i, 0]) * (y - C[i, 1])) / den[i]
        l3 = 1 - l1 - l2
        z = l1 * A[i, 2] + l2 * B[i, 2] + l3 * C[i, 2]
        inside = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9) & (z < q[s, 2, None] - 0.05)
        floor[s] = np.where(inside, z, 0.0).max(axis=1)
    height = np.maximum(q[:, 2] - floor, 0.0)
    on_part = float(((floor >= 0.3) & (height >= 0.3)).mean()) * total
    return float(height.mean()) * total, on_part


def evaluate(mesh, R):
    """The score terms of one pose. -> dict with R, offset (part mesh -> pose with its bbox corner at 0), size."""
    v = mesh.v @ R.T
    lo = v.min(axis=0)
    v = v - lo
    size = v.max(axis=0)
    nz = mesh.normal @ R[2]                       # z of the rotated normals
    zmax = v[mesh.f, 2].max(axis=1)
    bed = (zmax < BED_EPS) & (nz < -0.99)
    total = float(mesh.area.sum()) or 1.0
    slope = np.degrees(np.arccos(np.clip(nz, -1, 1)))          # 0 = flat facing up
    stair_mask = (slope > STAIR_MIN) & (slope < STAIR_MAX)
    # the flatter the slope, the wider each step: weigh shallow slopes far more than steep ones
    stair = float((mesh.area[stair_mask] * np.cos(np.radians(slope[stair_mask])) ** 3).sum())
    over_mask = (nz < OVERHANG_NZ) & ~bed
    over = float(mesh.area[over_mask].sum())
    support, patches = _patches(mesh, over_mask, v)
    volume, on_part = support_estimate(v, mesh.f, over_mask, mesh.area, nz, size) if patches else (0.0, 0.0)
    contact = float(mesh.area[bed].sum())
    footprint = max(float(size[0] * size[1]), 1e-6)
    slender = float(size[2] / math.sqrt(max(contact, 1.0)))
    score = (6.0 * stair / total + 4.0 * support / total + 1.0 * over / total
             - 0.6 * min(contact / footprint, 1.0) - 0.4 * min(contact / total, 0.5)
             + 0.1 * min(slender, 10.0) + 0.15 * size[2] / max(float(size.max()), 1e-6))
    score += 2.0 * min(volume / mesh.volume, 3.0)     # the material and time the supports cost
    if contact < 30.0:
        score += 1.0                                # nothing to stick to
    return {"R": R, "lo": lo, "size": [float(x) for x in size], "score": float(score),
            "terms": {"stair_mm2": round(stair, 1), "overhang_mm2": round(over, 1), "support_mm2": round(support, 1),
                      "contact_mm2": round(contact, 1), "height_mm": round(float(size[2]), 1),
                      "support_cm3": round(volume / 1000, 1), "support_on_part_mm2": round(on_part, 1)},
            "needs_support": patches > 0, "firm": contact >= min(MIN_CONTACT, 0.02 * total), "tall": bool(size[2] > 2.5 * math.sqrt(max(contact, 1.0)) and size[2] > 25),
            "small_foot": contact < 150.0 and size[2] > 15}


def fits(size, bed):
    x, y, z = size
    bx, by, bz = bed
    a, b = bx - 2 * MARGIN, by - 2 * MARGIN
    return z <= bz - 1.0 and ((x <= a and y <= b) or (y <= a and x <= b))


def candidates(vertices, faces, bed):
    """All poses, best first; the ones that fit the bed come before those that do not. n = stable number (1-based)."""
    mesh = Mesh(vertices, faces)
    used = mesh.v[np.unique(mesh.f)]
    # the six axis poses exactly (as modelled first), then the flat faces of the hull that are not one of them
    axes = [np.array(d, float) for d in ((0, 0, -1), (0, 0, 1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
    downs = axes + [d for d in directions(used) if max(d @ a for a in axes) < 1 - 1e-6]
    out = []
    for i, d in enumerate(downs):
        R = rotation_to_down(d)
        yaw = best_yaw((used @ R.T)[:, :2]) if i >= len(axes) else 0.0
        e = evaluate(mesh, rot_z(yaw) @ R)
        if i < len(axes) and not fits(e["size"], bed):
            e = evaluate(mesh, rot_z(best_yaw((used @ R.T)[:, :2])) @ R)
        e.update(n=i + 1, down=[round(float(x), 3) for x in d], modelled=i == 0, fits=fits(e["size"], bed))
        out.append(e)
    out.sort(key=lambda e: (not e["fits"], not e["firm"], round(e["score"], 3), not e["modelled"]))
    return out


# ------------------------------------------------------------------ measured poses (the slicer's numbers)
MAX_TRIALS = 4
TRIAL_CM3 = 30.0          # estimated support volume from which the slicer is asked
SPARSE_CM3 = 200.0        # from here the support base is printed sparser
HOUR_G = 25.0             # one hour of printing counts like 25 g of filament
COMPARABLE = 1.15         # up to 15 % more cost is paid for clearly fewer visible steps
STEPS_MM2 = 2000.0        # differences in stair-stepping area below this do not show much
MIN_CONTACT = 200.0       # mm2 (or 2 % of a small part's surface) on the bed that count as resting on a face


def stands(c):
    """It rests on a real face, not on an edge or a few points."""
    return c["firm"]


def trial_poses(cands, want=None):
    """Up to MAX_TRIALS different fitting poses worth measuring: the asked one, the best score, as modelled, the
    least support, the fewest steps, then the next best scores. Only poses that rest on a face, if there are any."""
    fit = [c for c in cands if c["fits"]]
    if not fit:
        return []
    firm = [c for c in fit if stands(c)] or fit
    order = ([c for c in fit if c["n"] == want] + firm[:1] + [c for c in firm if c["modelled"]]
             + [min(firm, key=lambda c: (c["terms"]["support_cm3"], c["score"])),
                min(firm, key=lambda c: (c["terms"]["stair_mm2"], c["score"]))] + firm)
    out = []
    for c in order:
        if len(out) < MAX_TRIALS and not any(c is x or np.dot(c["down"], x["down"]) > 0.995 for x in out):
            out.append(c)
    return out


def cost(m):
    return m["filament_g"] + HOUR_G * m["time_s"] / 3600


def choose(measured):
    """[(candidate, {filament_g, support_g, time_s})] -> the candidate to print. Visible quality first: a pose with
    much more stair-stepping than the best one is out, however cheap. Then the cheapest, unless one that costs at most
    15 % more shows clearly fewer steps."""
    def steps(x):
        return x[0]["terms"]["stair_mm2"]

    pool = [x for x in measured if stands(x[0])] or measured
    least = min(map(steps, pool))
    pool = [x for x in pool if steps(x) <= least * 1.5 + STEPS_MM2]
    cheap = min(pool, key=lambda x: cost(x[1]))
    cleaner = [x for x in pool if cost(x[1]) <= COMPARABLE * cost(cheap[1])
               and steps(x) * 1.25 + STEPS_MM2 < steps(cheap)]
    return min(cleaner, key=lambda x: (steps(x), cost(x[1])))[0] if cleaner else cheap[0]


def pose_name(c):
    z = c["down"][2]
    if c["modelled"]:
        return "as modelled"
    return "upside down" if z > 0.9 else "standing on a side" if abs(z) < 0.35 else "tilted"


def compare(c, measured):
    """What the measurement says about choosing c, as the end of a sentence."""
    mine = next(m for x, m in measured if x is c)
    others = [(x, m) for x, m in measured if x is not c]
    if not others:
        return ""
    x, m = min(others, key=lambda i: cost(i[1]))
    for key, unit, what in (("support_g", "g", "support"), ("filament_g", "g", "filament")):
        if m[key] - mine[key] >= 10:
            return f"needs {m[key] - mine[key]:.0f} {unit} less {what} than {pose_name(x)}"
    if m["time_s"] - mine["time_s"] >= 900:
        return f"prints {(m['time_s'] - mine['time_s']) / 3600:.1f} h faster than {pose_name(x)}"
    if c["terms"]["stair_mm2"] < x["terms"]["stair_mm2"]:
        return f"shows fewer layer steps than {pose_name(x)} for about the same material and time"
    return f"costs about the same as {pose_name(x)}"


def reason(c, cands, measured=None):
    """One sentence in plain words."""
    t = c["terms"]
    where = "as it was modelled" if c["modelled"] else "turned onto a flat face"
    facts = []
    if measured and any(x is c for x, _ in measured):
        said = compare(c, measured)
        if said:
            facts.append(said)
    if t["stair_mm2"] < 20:
        facts.append("no shallow slopes that would show steps")
    elif t["stair_mm2"] <= min(x["terms"]["stair_mm2"] for x in cands if x["fits"]) * 1.2 + 20:
        facts.append("the fewest visible layer steps")
    facts.append("supports needed" if c["needs_support"] else "no supports")
    if c["tall"] or c["small_foot"]:
        facts.append("a brim holds it down")
    return f"Lies {where}: {', '.join(facts)}."


def matrix(c, x, y, rot90=False):
    """4x4 part mesh -> plate mm for pose c with its bounding box corner at (x, y)."""
    R, lo = c["R"], c["lo"]
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = -lo
    if rot90:                                          # about Z, then back into the positive quadrant
        T = np.eye(4)
        T[:3, :3] = rot_z(math.pi / 2)
        T[0, 3] = c["size"][1]
        M = T @ M
    M[0, 3] += x
    M[1, 3] += y
    return M


def usable_area(machine):
    """(x0, y0, x1, y1, [excluded rectangles]) of a flat machine preset. Dual-nozzle: what both nozzles reach."""
    def box(points):
        p = [tuple(map(float, s.split("x"))) for s in points]
        return (min(q[0] for q in p), min(q[1] for q in p), max(q[0] for q in p), max(q[1] for q in p))

    x0, y0, x1, y1 = box(machine["printable_area"])
    for poly in machine.get("extruder_printable_area") or []:
        a = box(poly.split(",") if isinstance(poly, str) else poly)
        x0, y0, x1, y1 = max(x0, a[0]), max(y0, a[1]), min(x1, a[2]), min(y1, a[3])
    ex = machine.get("bed_exclude_area") or []
    return x0, y0, x1, y1, [box(ex)] if len(ex) >= 3 else []


def pack(items, area):
    """items: [(key, width, depth, gap)] -> (plates, too_big). plates: [[{key, x, y, rot90}]]. Maximal rectangles,
    largest first; every plate is filled before a new one is started; each plate's parts are centred afterwards."""
    x0, y0, x1, y1, excluded = area
    x0, y0, x1, y1 = x0 + MARGIN, y0 + MARGIN, x1 - MARGIN, y1 - MARGIN
    plates, too_big = [], []

    def split(free, box):
        bx0, by0, bx1, by1 = box
        out = []
        for fx0, fy0, fx1, fy1 in free:
            if bx0 >= fx1 or bx1 <= fx0 or by0 >= fy1 or by1 <= fy0:
                out.append((fx0, fy0, fx1, fy1))
                continue
            if bx0 > fx0:
                out.append((fx0, fy0, bx0, fy1))
            if bx1 < fx1:
                out.append((bx1, fy0, fx1, fy1))
            if by0 > fy0:
                out.append((fx0, fy0, fx1, by0))
            if by1 < fy1:
                out.append((fx0, by1, fx1, fy1))
        return [a for i, a in enumerate(out) if not any(
            j != i and b[0] <= a[0] and b[1] <= a[1] and b[2] >= a[2] and b[3] >= a[3] and (b != a or j < i)
            for j, b in enumerate(out))]

    def place(free, w, d, gap):
        best = None
        for fx0, fy0, fx1, fy1 in free:
            for rot, a, b in ((False, w, d), (True, d, w)):
                if a <= fx1 - fx0 + 1e-6 and b <= fy1 - fy0 + 1e-6:
                    score = (round(fy0 + b, 3), round(fx0 + a, 3), rot)
                    if best is None or score < best[0]:
                        best = (score, fx0, fy0, a, b, rot, gap)
        return best

    def new_plate():
        free = [(x0, y0, x1, y1)]
        for e in excluded:
            free = split(free, (e[0] - GAP, e[1] - GAP, e[2] + GAP, e[3] + GAP))
        return {"free": free, "items": []}

    for key, w, d, gap in sorted(items, key=lambda i: (-max(i[1], i[2]) * min(i[1], i[2]), str(i[0]))):
        target = hit = None
        for p in plates:
            hit = place(p["free"], w, d, gap)
            if hit:
                target = p
                break
        if not hit:
            target = new_plate()
            hit = place(target["free"], w, d, gap)
            if not hit:                              # fits the bed but not beside the excluded corner: alone, centred
                whole = [(x0, y0, x1, y1)]
                hit = place(whole, w, d, gap)
                if not hit:
                    too_big.append(key)
                    continue
                target["free"] = []
            plates.append(target)
        _, px, py, a, b, rot, g = hit
        target["items"].append({"key": key, "x": px, "y": py, "w": a, "d": b, "rot90": rot})
        target["free"] = split(target["free"], (px - g, py - g, px + a + g, py + b + g))
    out = []
    for p in plates:
        items = p["items"]
        dx = (x0 + x1 - min(i["x"] for i in items) - max(i["x"] + i["w"] for i in items)) / 2
        dy = (y0 + y1 - min(i["y"] for i in items) - max(i["y"] + i["d"] for i in items)) / 2
        moved = [(i["x"] + dx, i["y"] + dy, i["x"] + dx + i["w"], i["y"] + dy + i["d"]) for i in items]
        if any(a < e[2] and c > e[0] and b < e[3] and d > e[1] for a, b, c, d in moved for e in excluded):
            dx = dy = 0.0                            # centring would run into the excluded corner
        out.append([{"key": i["key"], "x": round(i["x"] + dx, 3), "y": round(i["y"] + dy, 3), "rot90": i["rot90"]}
                    for i in items])
    return out, too_big
