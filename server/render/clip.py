"""The plan of a clip: what each frame shows, written as a job dir (server side, nothing is changed in the project).

plan() -> {order: [picture of output frame k], unique: n pictures, poster: picture number, info: {...}}. Equal frames (the
two halves of an explode, pauses) are rendered once. Camera, lights and floor stand still in every clip; a turntable
turns the MODEL about the vertical axis through its middle. That looks like a real turntable: highlights travel over the
parts, the shadow stays where the light puts it and the background does not move (turning camera and lights together gives
the same pictures, turning only the camera would let the shadow and the softboxes circle the model)."""
import json
import math

import numpy as np

from .. import assembly, springs
from . import motion, scene, store
from .store import RenderError

LEVELS = 12                  # built lengths per spring, at most
HOLD = 0.08                  # share of an explode or cut clip that rests at each end
CUT_LEFT = 0.04              # a cut clip stops when this share of the model is left


def pingpong(u):
    """0 -> 1 -> 0 over u = 0..1 with pauses at both ends, smooth, and exactly the same on the way back."""
    u = min(u, 1 - u)
    x = min(max((u - HOLD) / (0.5 - 2 * HOLD), 0.0), 1.0)
    return x * x * x * (x * (6 * x - 15) + 10)


def different(cfg, chosen=()):
    """How many different pictures a clip has, without solving anything (for the estimate)."""
    c = cfg["clip"]
    N, n = c["frames"], len(chosen)
    if c["type"] == "spin":
        return N
    if c["type"] != "motion":
        return len({round(pingpong(k / N), 6) for k in range(N)})
    seen = set()
    for k in range(N):
        t = k / N
        seen.add(tuple(round(x, 4) for i, m in enumerate(chosen)
                       for x in motion.path(m, t if c.get("together") else min(max(t * n - i, 0.0), 1.0))))
    return len(seen)


def _hull(points):
    return scene.hull_points(np.concatenate(points))


def _spin(model, cfg, N):
    base = model.shapes()
    all_ = np.concatenate(base)
    c = (all_.min(axis=0) + all_.max(axis=0)) / 2
    hull = _hull(base)
    states, seen = [], []
    for k in range(N):
        a = 2 * math.pi * k / N
        R = np.eye(4)
        R[:2, :2] = [[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]
        R[:3, 3] = c - R[:3, :3] @ c
        states.append({"set": {o["name"]: {"matrix": (R @ np.array(o["matrix"])).tolist()} for o in model.objects}})
        seen.append(assembly.apply(R, hull))
    return states, np.concatenate(seen), None


def _explode(model, cfg, N):
    base = model.shapes()
    if len(base) < 2:
        raise RenderError("there is only one visible part: nothing to explode", 409)
    off = scene.explode_offsets(base, cfg["explode"])
    floor = min(s[:, 2].min() for s in base)
    states, seen = [], []
    for k in range(N):
        f = pingpong(k / N)
        # the lowest part stays on the floor: the others rise above it instead of the floor being far below
        lift = np.array([0, 0, floor - min(s[:, 2].min() + f * o[2] for s, o in zip(base, off))])
        st = {}
        for o, v in zip(model.objects, off):
            M = np.array(o["matrix"])
            M[:3, 3] += f * v + lift
            st[o["name"]] = {"matrix": M.tolist()}
        states.append({"set": st})
    for f in (0.0, 1.0):                                  # parts move in straight lines: the two ends hold everything
        lift = floor - min(s[:, 2].min() + f * o[2] for s, o in zip(base, off))
        seen += [s + f * o + (0, 0, lift) for s, o in zip(base, off)]
    return states, np.concatenate(seen), floor


def _cut(model, cfg, N):
    base = model.shapes()
    points = np.concatenate(base)
    lo, hi = points.min(axis=0), points.max(axis=0)
    cut = cfg["cut"]
    normal, at = store.cut_plane(cut, lo, hi)
    proj = points @ np.array(normal)
    start = float(proj.max()) + 0.5                        # nothing cut
    end = float(proj.min()) + CUT_LEFT * float(proj.max() - proj.min())
    if ("normal" in cut or cut.get("at") is not None) and proj.min() < at < proj.max():
        end = at                                          # a given position is where the plane turns back
    states = [{"cut": {"n": normal, "d": round(start + (end - start) * pingpong(k / N), 4)}} for k in range(N)]
    return states, points, None


def _motion(m, con, pid, model, cfg, N, check_cancel):
    insts, mates_ = motion.read(con, pid)
    clip = cfg["clip"]
    chosen = motion.choose(mates_, clip.get("mates"))
    frames = motion.poses(insts, mates_, chosen, N, clip.get("together"), check_cancel)
    ids = [t[6] for t in model.todo]
    states = []
    for T in frames:
        states.append({"set": {o["name"]: {"matrix": T[i].tolist()} for o, i in zip(model.objects, ids) if i in T}})
    return states, {"mates": [{"id": x["id"], "name": x["name"], "type": x["type"]} for x in chosen]}, insts, frames


def _springs(model, con, insts, frames, states, progress, check_cancel):
    """Springs seated between parts: each frame's pose from its seats, and a shape of one of at most LEVELS built lengths
    (stretched by the small rest, so the ends touch the seats). -> notes about lengths outside a spring's range."""
    todo, notes = [], []
    for k, (name, v, vd, _, _, _, iid) in enumerate(model.todo):
        row = insts[iid]["row"] if iid in insts else None
        d, spec = springs.data_of(row) if row else None, springs.spec_of(v)
        if not spec or not d or d.get("mode") != "between" or d.get("broken"):
            continue
        a, b = d["a"]["inst"], d["b"]["inst"]
        if a not in insts or b not in insts:
            continue
        poses, gaps = [], []
        for T in frames:
            M, gap, _, _ = springs._seat_pose(T.get(a, insts[a]["T"]), d["a"], T.get(b, insts[b]["T"]), d["b"])
            poses.append(M)
            gaps.append(gap)
        lengths = [min(max(g, spec["min"]), spec["max"]) for g in gaps]
        if min(gaps) < spec["min"] - springs.EPS or max(gaps) > spec["max"] + springs.EPS:
            notes.append(f"{name}: the gap between its seats goes from {min(gaps):.2f} to {max(gaps):.2f} mm, its range is "
                         f"{spec['min']:g} to {spec['max']:g} mm: it is shown at the nearest length in range")
        levels = sorted({round(x, 2) for x in lengths})
        if len(levels) > LEVELS:
            levels = sorted({round(float(x), 2) for x in np.linspace(levels[0], levels[-1], LEVELS)})
        todo.append((k, name, vd, spec, poses, lengths, levels))
    total, done = sum(len(t[6]) for t in todo), 0
    for k, name, vd, spec, poses, lengths, levels in todo:
        meshes = []
        for L in levels:
            check_cancel()
            done += 1
            progress({"stage": "springs", "frame": done, "frames": total})
            try:
                gd = springs.ensure(vd, None if abs(L - spec["free"]) < springs.EPS else L)
            except springs.FlexError as ex:
                raise RenderError(f"{name}: {ex}", 409) from None
            meshes.append(model.add_mesh(gd))              # copied at once: the cache keeps only a few lengths
        o = model.objects[k]
        for st, M, L in zip(states, poses, lengths):
            j = int(np.argmin([abs(x - L) for x in levels]))
            S = np.diag([1.0, 1.0, L / levels[j], 1.0])
            st.setdefault("set", {})[o["name"]] = {"matrix": (M @ S).tolist(), "mesh": meshes[j]}
    return notes


def plan(m, pid, cfg, jobdir, progress=lambda d: None, check_cancel=lambda: None):
    clip = cfg["clip"]
    kind, N = clip["type"], clip["frames"]
    model = scene.Model(m, pid, cfg, jobdir, check_cancel)
    cfg = model.cfg
    info = {}
    if kind == "spin":
        states, points, floor = _spin(model, cfg, N)
    elif kind == "explode":
        states, points, floor = _explode(model, cfg, N)
    elif kind == "cut":
        states, points, floor = _cut(model, cfg, N)
    else:
        with m.db() as con:
            states, info, insts, frames = _motion(m, con, pid, model, cfg, N, check_cancel)
            notes = _springs(model, con, insts, frames, states, progress, check_cancel)
        if notes:
            info["clamped"] = notes
        seen, known = [], set()
        for st in states:
            for k, o in enumerate(model.objects):
                x = {**o, **st.get("set", {}).get(o["name"], {})}
                key = (k, x["mesh"], np.round(x["matrix"], 3).tobytes())
                if key not in known:
                    known.add(key)
                    seen.append(assembly.apply(np.array(x["matrix"]), model.hulls[x["mesh"]]))
        points, floor = np.concatenate(seen), None
    order, unique, index = [], [], {}
    for st in states:
        key = json.dumps(st, sort_keys=True)
        if key not in index:
            index[key] = len(unique)
            unique.append(st)
        order.append(index[key])
    info = {**scene.write_job(model, points, unique, floor_z=floor, clip=True), **info}
    return {"order": order, "unique": len(unique), "poster": order[N // 2 if kind in ("explode", "cut") else 0], "info": info}
