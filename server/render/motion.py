"""Poses of a motion clip: chosen mates run through their limits and back, through the real solver (server/mates.py).
Only reads the database: mates.load() and mates.resolve() are not used because they write (load() prunes rows)."""
import numpy as np

from .. import assembly, mates, springs
from .store import RenderError

TOL_PIN = 1e-3            # mm or degrees: a pose further from what was asked means the mate cannot get there


def read(con, pid):
    """(insts, mates) as mates.load() gives them, without touching the database."""
    rows = assembly.inst_rows(con, pid)
    insts = {r["id"]: {"T": assembly.matrix(assembly.trow(r)), "ground": bool(r["ground"]), "row": r} for r in rows}
    ms = [mates.mate_from_row(r) for r in con.execute("SELECT * FROM mates WHERE project_id=? ORDER BY id", (pid,))]
    return insts, [m for m in ms if m["a"] in insts and m["b"] in insts]


def _ranges(m):
    """{coordinate: (low, high)} of the coordinates that have both limits and room to move."""
    out = {}
    for j, lim in enumerate(m["lim"][:mates.ncoords(m["type"])]):
        if lim and lim[0] is not None and lim[1] is not None and lim[1] - lim[0] > 1e-6:
            out[j] = (float(lim[0]), float(lim[1]))
    return out


def label(m):
    return f"mate #{m['id']}{' ' + m['name'] if m['name'] else ''} ({m['type']})"


def choose(all_mates, ids=None):
    """The mates a motion clip moves: the given ones, else all that move and have limits. Raises RenderError."""
    moving = [m for m in all_mates if m["status"] == "ok" and _ranges(m)]
    have = ", ".join(f"{m['id']} {m['name']}".strip() for m in moving) or "none"
    if not ids:
        if not moving:
            raise RenderError("nothing to move: no mate has limits to run between. Give a slider or hinge limits first "
                              "(clad mate set PROJECT ID --limits=-10:10)", 409)
        return moving
    out = []
    for i in ids:
        m = next((x for x in all_mates if x["id"] == i), None)
        if m is None:
            raise RenderError(f"no mate #{i} in this project. Mates that can move: {have}", 404)
        if m["status"] != "ok":
            raise RenderError(f"{label(m)} is broken: {m['note']}", 409)
        if not mates.ncoords(m["type"]):
            raise RenderError(f"{label(m)} does not move. Mates that can move: {have}", 409)
        if not _ranges(m):
            raise RenderError(f"{label(m)} has no limits (both ends are needed): set them first", 409)
        out.append(m)
    return out


def _ease(x):
    return x * x * (3 - 2 * x)


def path(m, w):
    """Values of mate m at w in 0..1: from where it is now to the upper limit, to the lower one and back, at rest at each
    turn. Exactly where it is now at w = 0 and 1."""
    now = list(m["q"])
    ranges = _ranges(m)
    j0, (lo0, hi0) = next(iter(ranges.items()))
    cur0 = min(max(now[j0], lo0), hi0)
    up = (hi0 - cur0) / (2 * (hi0 - lo0))                 # share of the time for the first leg
    knots = (0.0, up, up + 0.5, 1.0)
    out = now[:]
    for j, (lo, hi) in ranges.items():
        cur = min(max(now[j], lo), hi)
        stops = (cur, hi, lo, cur)
        for k in range(3):
            a, b = knots[k], knots[k + 1]
            if w <= b and b - a > 1e-9:
                v = stops[k] + (stops[k + 1] - stops[k]) * _ease(max(w - a, 0.0) / (b - a))
                break
        else:
            v = cur
        out[j] = float(min(max(v, lo), hi))
    return out


def poses(insts, all_mates, chosen, frames, together, check_cancel=lambda: None):
    """-> [{instance: 4x4}] per frame, only the instances in mate groups. Raises RenderError naming the mate."""
    out, cache = [], {}
    q = {m["id"]: list(m["q"]) for m in all_mates}
    n = len(chosen)
    for k in range(frames):
        check_cancel()
        t = k / frames
        pins, active = {}, []
        for i, m in enumerate(chosen):
            w = t if together else min(max(t * n - i, 0.0), 1.0)
            pins[m["id"]] = path(m, w)
            if together or i <= t * n < i + 1:
                active.append(m)
        key = tuple(round(x, 6) for mid in pins for x in pins[mid])
        if key not in cache:
            now = [{**m, "q": list(pins.get(m["id"], q[m["id"]]))} for m in all_mates]
            res = mates.solve_all(insts, now, pins=pins)
            who = ", ".join(label(m) for m in active)
            if res["bad"]:
                raise RenderError(f"motion clip: {who} cannot run through its limits: at frame {k + 1} of {frames} "
                                  f"{mates.explain_bad(res['bad'], now)}. Narrow its limits or fix the mates", 409)
            for mid, want in pins.items():
                got = res["q"].get(mid, want)
                if np.abs(np.subtract(got, want)).max(initial=0) > TOL_PIN:
                    raise RenderError(f"motion clip: {label(next(m for m in chosen if m['id'] == mid))} cannot reach "
                                      f"{', '.join(f'{x:g}' for x in want)} at frame {k + 1} of {frames}: the other mates "
                                      "hold it. Narrow its limits or fix the mates", 409)
            q.update(res["q"])                            # the next frame starts from here (closed loops)
            cache[key] = res["T"]
        out.append(cache[key])
    return out


def _spring_poses(con, insts, frames):
    """Add the springs seated between parts to each pose: at its seats, stretched to the frame's length (within its range).
    The preview holds the shape of the spring's present length, so that is what gets stretched."""
    for iid, inst in insts.items():
        row = inst["row"]
        d = springs.data_of(row)
        if not d or d.get("mode") != "between" or d.get("broken"):
            continue
        v = assembly.version_dir(con, row["part_id"])[0]
        spec, a, b = springs.spec_of(v), d["a"]["inst"], d["b"]["inst"]
        if not spec or a not in insts or b not in insts:
            continue
        shown = springs.length_of(row, v) or spec["free"]
        for T in frames:
            M, gap, _, _ = springs._seat_pose(T.get(a, insts[a]["T"]), d["a"], T.get(b, insts[b]["T"]), d["b"])
            T[iid] = M @ np.diag([1.0, 1.0, min(max(gap, spec["min"]), spec["max"]) / shown, 1.0])


def preview(con, pid, ids, together, frames):
    """What the render window needs to show a motion clip before it is made (see routes.py). Reads only."""
    insts, all_mates = read(con, pid)
    moves = {}
    for m in all_mates:
        if m["status"] != "ok" or not _ranges(m):
            continue
        far = list(m["q"])
        for j, (lo, hi) in _ranges(m).items():
            far[j] = hi if hi - far[j] >= far[j] - lo else lo
        T = mates.solve_all(insts, [{**x, "q": list(x["q"])} for x in all_mates], pins={m["id"]: far})["T"]
        at = dict(T)
        _spring_poses(con, insts, [at])
        moves[m["id"]] = [i for i, M in at.items() if not np.allclose(M, insts[i]["T"], atol=1e-4)]
    out = {"moves": moves}
    if not frames or not moves:
        return out
    solved = poses(insts, all_mates, choose(all_mates, ids), frames, together)
    index, unique, order = {}, [], []
    for T in solved:                                       # equal frames share one dict (poses() caches them)
        if id(T) not in index:
            index[id(T)] = len(unique)
            unique.append(dict(T))
        order.append(index[id(T)])
    _spring_poses(con, insts, unique)
    out.update(order=order, poses=[{i: [round(float(x), 6) for x in M.flat] for i, M in T.items()} for T in unique])
    return out
