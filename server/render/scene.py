"""A render request -> a self-contained job dir: mesh_<k>.npz (positions, indices, normals) + job.json.

The job dir is all the sandboxed worker sees. job.json:
  {width, height, samples, seed, threads, look, meshes: [file], materials: {key: {type, color, metallic, roughness}},
   objects: [{name, label, mesh (index), material, matrix 4x4}], lights: [{name, quad, gain}],
   floor: {z, color, points, triangles, normals} | null,
   sky: {color, gain}, frames: [{camera: {orig, target, up, fov}, set?: {object name: {matrix?, mesh?}},
                                 cut?: {n, d}}], clip: bool}
Stills have one frame; clips (server/render/clip.py) one per different picture. `cut` keeps what satisfies n.p <= d; the
trimmed meshes are made by server/render/cutter.py before the render.
"""
import json
import logging
import math
import re

import numpy as np

from .. import assembly, library, springs
from . import store
from .store import RenderError

log = logging.getLogger("clad.render")
PALETTE = ("9fb4d0", "a8c9a0", "d8b98a", "c59fc0", "93c9c4", "d6a3a3")     # web/app.js: part colours in an assembly
PART_COLOR = "cfc8bf"                                                      # web/app.js: COL.base (part view)
EXPLODE_K = 1.5                  # web/sim.js explodeOffsets(): offset = (centre - common centre) * factor * 1.5
FOV_V = 24.0                     # vertical field of view of automatic framing (a viewer camera keeps its own)
MARGIN = 0.86                    # the model fills this much of the frame
SEED = 7
# floor: sRGB; sky: linear colour and gain. Light strengths calibrated with the tone curve in tone.py.
STUDIO = {"floor": "d9dadd", "sky": (0.92, 0.95, 1.0), "gain": 1.639, "boxes": 1.0}
LOOK = {"light": STUDIO, "transparent": STUDIO,
        "dark": {"floor": "24272e", "sky": (0.0144, 0.0168, 0.0232), "gain": 1.537, "boxes": 1.0}}
LIGHT = 4.827                    # softbox emission = LIGHT * power / (4 * size^2)
# softboxes: name, azimuth from the camera, elevation, distance and size (in model radii), power
SOFTBOXES = (("key", -50, 50, 3.2, 1.6, 62), ("fill", 60, 25, 3.5, 2.5, 16), ("rim", 180, 45, 3.2, 1.5, 34))

# ---------------------------------------------------------------- materials
# A word that says what a part is MADE of wins; hardware words only count when the name does not say "printed bracket".
MADE_OF = (("rubber", r"rubber|foot|feet|gasket|grommet|tpu|oring"), ("glass", r"glass|acrylic|window|lens"),
           ("wood", r"wood|wooden|mdf|plywood|spoilboard|spoil"), ("brass", r"brass"), ("steel", r"steel|stainless"),
           ("aluminium", r"alu|aluminium|aluminum"))
PRINTED = r"mount|cover|bracket|holder|lid|case|clip|spacer|guard|carriage|frame|base|plate|adapter|cap|knob|handle|tray|duct|shroud"
HARDWARE = (("steel", r"rails?|screws?|bolts?|washers?|bearings?|brg|springs?|shafts?|rods?|bk\d+|bf\d+|lm\d+uu|mgn\w*|hgr\w*"),
            ("brass", r"nuts?|inserts?"), ("aluminium", r"heatsink|spindle|coupling|coupler|psu|extrusion|pulley"),
            ("black_plastic", r"motors?|nema\d*|fans?|controller|rpi|pcb|board|connector"))
# Linear guide blocks are metal although "carriage" is a printed-part word and "block" says nothing: only the two words
# side by side ("MGN12H carriage", "linear block"), or a bought reference part that is just called "ref-block".
GUIDE_BLOCK = r"(?:^| )(?:(?:mgn\d+[a-z]?|hg[hw]\d+[a-z]*|linear) (?:block|carriage))(?: |$)|^ref block\d*$"
METALS = {"AL6061": "aluminium", "S235": "steel", "SS304": "steel"}


def guess(*texts):
    """Material preset guessed from a part name and its library folder, or None."""
    for text in texts:
        words = [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w]
        if not words:
            continue
        has = lambda pat: any(re.fullmatch(pat, w) for w in words)
        for preset, pat in MADE_OF:
            if has(pat):
                return preset
        if re.search(GUIDE_BLOCK, " ".join(words)):
            return "steel"
        if has(PRINTED):
            return None
        for preset, pat in HARDWARE:
            if has(pat):
                return preset
    return None


def sim_materials(con, pid):
    """{part slug: preset} from the simulation studies: metals only (every body starts as PLA, which says nothing)."""
    out = {}
    try:
        rows = con.execute("SELECT config FROM sim_studies WHERE project_id=? ORDER BY id", (pid,)).fetchall()
    except Exception:
        return out
    for r in rows:
        try:
            for b in json.loads(r["config"]).get("bodies", []):
                preset = METALS.get((b.get("material") or {}).get("key"))
                if preset and isinstance(b.get("part"), str):
                    out[b["part"]] = preset
        except (ValueError, AttributeError, TypeError):
            continue
    return out


def _folder_name(con, part):
    try:
        if part["library_ref"] is None:
            return ""
        it = con.execute("SELECT folder_id FROM library_items WHERE id=?", (part["library_ref"],)).fetchone()
        return library.folder_path(library.folder_map(con), it["folder_id"]) if it else ""
    except Exception:
        return ""


def part_materials(con, p):
    """[{part, part_id, name, preset, color (hex), source: set|simulation|guess|default}] in the parts' order.
    Order: set by the user or agent, simulation material, guess from name / library folder, print in the viewer's colour."""
    sims = sim_materials(con, p["id"])
    chosen = {r["part_id"]: r for r in con.execute(
        "SELECT rm.* FROM render_materials rm JOIN parts pt ON pt.id=rm.part_id WHERE pt.project_id=?", (p["id"],))}
    out = []
    for n, part in enumerate(con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id", (p["id"],)).fetchall()):
        c = chosen.get(part["id"])
        preset, color, source = (c["preset"], c["color"], "set") if c else (None, None, None)
        if not preset:
            preset = sims.get(part["slug"])
            source = source or ("simulation" if preset else None)
        if not preset:
            preset = guess(part["slug"]) or guess(part["name"]) or guess(_folder_name(con, part))
            source = source or ("guess" if preset else "default")
        preset = preset if preset in store.PRESETS else "print"
        out.append({"part": part["slug"], "part_id": part["id"], "name": part["name"], "preset": preset,
                    "color": "#" + (color or store.PRESETS[preset][0] or PALETTE[n % len(PALETTE)]), "set_color": color,
                    "source": source})
    return out


def material_of(info):
    preset = info["preset"]
    _, metallic, rough, _ = store.PRESETS[preset]
    return {"type": "glass" if preset == "glass" else "disney", "color": info["color"].lstrip("#"),
            "metallic": metallic, "roughness": rough}


# ---------------------------------------------------------------- geometry
def normals(p, i):
    """Area-weighted normal per vertex. Vertices are not shared between CAD faces, so sharp edges stay sharp."""
    fn = np.cross(p[i[:, 1]] - p[i[:, 0]], p[i[:, 2]] - p[i[:, 0]])
    n = np.zeros(p.shape, dtype=np.float64)
    for k in range(3):
        for a in range(3):
            n[:, a] += np.bincount(i[:, k], weights=fn[:, a], minlength=len(p))
    length = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(length > 1e-30, n / np.maximum(length, 1e-30), (0.0, 0.0, 1.0))
    return n.astype(np.float32)


def hull_points(p):
    """The points that can touch the frame: the convex hull's vertices (all points for flat or tiny shapes)."""
    if len(p) > 16:
        try:
            from scipy.spatial import ConvexHull
            return p[ConvexHull(p).vertices]
        except Exception:
            pass
    return p


def load_mesh(vdir, out_file):
    """mesh.json of a geometry dir -> npz for the worker; -> hull points, triangle count."""
    try:
        mesh = json.loads((vdir / "mesh.json").read_text())
        p = np.asarray(mesh["positions"], dtype=np.float32).reshape(-1, 3)
        i = np.asarray(mesh["indices"], dtype=np.int64).reshape(-1, 3)
    except (OSError, ValueError, KeyError) as ex:
        raise RenderError(f"a part's mesh cannot be read ({type(ex).__name__}): build that part again", 409) from None
    if not len(i) or i.min() < 0 or i.max() >= len(p) or not np.isfinite(p).all():
        raise RenderError("a part has an empty or broken mesh: build that part again", 409)
    np.savez(out_file, p=p, i=i.astype(np.uint32), n=normals(p.astype(np.float64), i))
    return hull_points(p.astype(np.float64)), len(i)


# ---------------------------------------------------------------- camera
def unit(v):
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def view_direction(view):
    """(direction from the model to the camera, up) of a named view or azimuth / elevation."""
    if "name" in view:
        d, up = store.VIEWS[view["name"]]
        return unit(d), unit(up)
    a, e = math.radians(view["az"]), math.radians(view["el"])
    d = np.array([math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)])
    if abs(view["el"]) > 89.9:          # straight down / up: up = away from the azimuth
        s = 1 if view["el"] > 0 else -1
        return unit(d), unit((-math.sin(a) * s, math.cos(a) * s, 0))
    return unit(d), np.array([0.0, 0.0, 1.0])


def basis(d, up):
    """Camera right and up vectors for the direction d (model -> camera)."""
    x = unit(np.cross(up, d))
    return x, np.cross(d, x)


def fit(points, d, up, tan_h, tan_v, margin=MARGIN):
    """-> (target, distance): a perspective camera along d at which the points fill `margin` of the frame, centred."""
    x, y = basis(d, up)
    T = (points.min(axis=0) + points.max(axis=0)) / 2
    D = 0.0
    for _ in range(20):
        q = points - T
        dep, X, Y = q @ d, q @ x, q @ y
        D = max((np.abs(X) / (tan_h * margin) + dep).max(), (np.abs(Y) / (tan_v * margin) + dep).max())
        sx, sy = X / (D - dep), Y / (D - dep)
        T = T + x * (sx.max() + sx.min()) / 2 * D + y * (sy.max() + sy.min()) / 2 * D
    return T, float(D)


def camera(view, points, width, height):
    """-> {orig, target, up, fov} with fov = the angle over the LONGER side of the image (LuxCore's convention)."""
    aspect = width / height
    if "camera" in view:                                   # the viewer's camera: its fov is vertical (three.js)
        c = view["camera"]
        tan_v = math.tan(math.radians(c["fov"]) / 2)
        orig, target, up = (np.asarray(c[k], dtype=float) for k in ("position", "target", "up"))
        d = unit(orig - target)
        x, y = basis(d, unit(up))
    else:
        tan_v = math.tan(math.radians(FOV_V) / 2)
        d, up = view_direction(view)
        target, dist = fit(points, d, up, tan_v * aspect, tan_v)
        orig = target + d * dist
        x, y = basis(d, up)
    tan_long = tan_v * max(aspect, 1.0)
    return {"orig": orig.tolist(), "target": target.tolist(), "up": y.tolist(),
            "fov": math.degrees(2 * math.atan(tan_long))}


def floor_mesh(cam, center, radius, z, width, height, sweep):
    """The studio floor. From a low camera its far edge would show as a horizon: then (sweep) it curves up into a wall
    behind the model, like a photo studio's backdrop."""
    d = unit(np.subtract(cam["orig"], cam["target"]))
    flat = math.hypot(d[0], d[1])
    long = math.tan(math.radians(cam["fov"]) / 2)
    half_v = math.degrees(math.atan(long * min(height / width, 1.0) if width >= height else long))
    low = sweep and flat > 1e-3 and math.degrees(math.asin(d[2])) - half_v < 4.0
    back = np.array([-d[0], -d[1], 0.0]) / flat if flat > 1e-3 else np.array([0.0, 1.0, 0.0])
    side = np.array([-back[1], back[0], 0.0])
    base = np.array([center[0], center[1], z])
    s0, bend, far = 9.0, 6.0, 60.0                           # in model radii
    profile = [(-far, 0.0, 0.0, 1.0)]                        # (towards the back, up, normal back, normal up)
    if low:
        for a in np.linspace(0, math.pi / 2, 25):
            profile.append((s0 + bend * math.sin(a), bend * (1 - math.cos(a)), -math.sin(a), math.cos(a)))
        profile.append((s0 + bend, far, -1.0, 0.0))
    else:
        profile.append((far, 0.0, 0.0, 1.0))
    points, norms, tris = [], [], []
    for s, up, ns, nu in profile:
        for w in (-far, far):
            points.append((base + radius * (back * s + side * w + np.array([0, 0, up]))).tolist())
            norms.append((back * ns + np.array([0, 0, nu])).tolist())
    for k in range(len(profile) - 1):
        a = 2 * k
        tris += [(a, a + 1, a + 3), (a, a + 3, a + 2)]
    return {"z": z, "points": points, "triangles": tris, "normals": norms}


def softboxes(center, radius, cam, strength=1.0):
    d = unit(np.subtract(cam["orig"], cam["target"]))
    if math.hypot(d[0], d[1]) < 1e-3:                      # top / bottom view: take "front" as the camera azimuth
        base = 0.0
    else:
        base = math.degrees(math.atan2(d[0], -d[1]))
    out = []
    for name, az, el, dist, size, power in SOFTBOXES:
        a, e = math.radians(base + az), math.radians(el)
        v = np.array([math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)])
        ux = np.array([math.cos(a), math.sin(a), 0.0])
        uy = np.cross(v, ux)
        c, h = center + v * dist * radius, size * radius / 2
        quad = [(c + ux * h * i + uy * h * j).tolist() for i, j in ((-1, -1), (-1, 1), (1, 1), (1, -1))]
        out.append({"name": name, "quad": quad, "gain": strength * LIGHT * power / (4 * size * size)})
    return out


# ---------------------------------------------------------------- the job
def _items(m, p, cfg):
    """What is rendered: [(name, version row, geometry dir, length or None, 4x4 matrix, part id, instance id or None)],
    plus skipped names."""
    skipped, todo = [], []
    with m.db() as con:
        rows = assembly.inst_rows(con, p["id"])
        parts = con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id", (p["id"],)).fetchall()
        if cfg["target"] == "assembly" and not rows:
            if len(parts) != 1:
                raise RenderError("this project has no assembly: name one part to render (--part SLUG)" if parts
                                  else "this project has no parts to render", 409)
            cfg = {**cfg, "target": "part", "part": parts[0]["slug"]}
        if cfg["target"] == "part":
            part = next((x for x in parts if x["slug"] == cfg["part"] or str(x["id"]) == str(cfg["part"])), None)
            if part is None:
                raise RenderError(f"no part {cfg['part']!r} in this project. Parts: " +
                                  (", ".join(x["slug"] for x in parts) or "none"), 404)
            v, vd = assembly.version_dir(con, part["id"])
            if vd is None:
                raise RenderError(f"part {part['slug']} has no successful build yet", 409)
            todo.append((part["slug"], v, vd, None, np.eye(4), part["id"], None))
        else:
            for r in rows:
                if not r["visible"]:
                    continue
                v, vd = assembly.version_dir(con, r["part_id"])
                if vd is None:
                    skipped.append(r["name"])
                    continue
                todo.append((r["name"], v, vd, springs.length_of(r, v), assembly.matrix(assembly.trow(r)), r["part_id"], r["id"]))
    if not todo:
        raise RenderError("nothing to render: every instance is hidden or has no successful build", 409)
    return cfg, todo, skipped


class Model:
    """The base state of a job: its meshes (written into the job dir), objects and materials."""

    def __init__(self, m, project_id, cfg, jobdir, check_cancel=lambda: None):
        with m.db() as con:
            p = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if not p:
                raise RenderError("the project was deleted", 404)
            mats = {x["part_id"]: x for x in part_materials(con, p)}
        self.cfg, self.todo, self.skipped = _items(m, p, cfg)
        self.jobdir, self.check_cancel = jobdir, check_cancel
        jobdir.mkdir(parents=True, exist_ok=True)
        self.meshes, self.cache, self.objects, self.materials = [], {}, [], {}
        self.hulls, self.bounds, self.triangles = [], [], 0
        for k, (name, v, vd, length, M, part_id, _) in enumerate(self.todo):
            check_cancel()
            try:
                gd = springs.ensure(vd, length)          # a flexed spring: the exact shape at its length, built if needed
            except springs.FlexError as ex:
                raise RenderError(f"{name}: {ex}", 409) from None
            idx = self.add_mesh(gd)
            info = mats[part_id]
            if self.cfg["target"] == "part" and info["preset"] == "print" and not info["set_color"]:
                info = {**info, "color": "#" + PART_COLOR}
            key = f"p{part_id}"
            self.materials[key] = material_of(info)
            self.objects.append({"name": f"o{k}", "label": name, "mesh": idx, "material": key, "matrix": M.tolist()})
            self.triangles += self.cache[str(gd)][1]

    def add_mesh(self, gd):
        """Geometry dir -> index of its mesh in the job."""
        if str(gd) not in self.cache:
            fname = f"mesh_{len(self.meshes)}.npz"
            hull, n = load_mesh(gd, self.jobdir / fname)
            self.cache[str(gd)] = (len(self.meshes), n)
            self.meshes.append(fname)
            self.hulls.append(hull)
        return self.cache[str(gd)][0]

    def points(self, k, M=None, mesh=None):
        """Hull points of object k in the world."""
        o = self.objects[k]
        return assembly.apply(np.array(o["matrix"]) if M is None else M, self.hulls[o["mesh"] if mesh is None else mesh])

    def shapes(self):
        return [self.points(k) for k in range(len(self.objects))]

    def info(self, floor):
        return {"objects": len(self.objects), "triangles": self.triangles, "skipped": self.skipped, "floor": floor}


def explode_offsets(shapes, factor):
    """Offset of every object, the viewer's explode: from the common centre, times factor * 1.5."""
    cen = np.array([(s.min(axis=0) + s.max(axis=0)) / 2 for s in shapes])
    common = (cen.min(axis=0) + cen.max(axis=0)) / 2
    return (cen - common) * factor * EXPLODE_K


def write_job(model, points, frames, floor_z=None, clip=False):
    """Camera, lights and floor from `points` (everything that is ever seen), then job.json. -> info."""
    cfg = model.cfg
    lo, hi = points.min(axis=0), points.max(axis=0)
    center, radius = (lo + hi) / 2, max(float(np.linalg.norm(hi - lo)) / 2, 1e-3)
    cam = camera(cfg["view"], points, cfg["width"], cfg["height"])
    style = LOOK[cfg["look"]]
    floor_z = float(lo[2] if floor_z is None else floor_z) - radius * 1e-4
    floor = None
    if cam["orig"][2] > floor_z + radius * 0.02:          # seen from below, the floor would hide the model
        floor = {**floor_mesh(cam, center, radius, floor_z, cfg["width"], cfg["height"], cfg["look"] != "transparent"),
                 "color": style["floor"]}
    job = {"width": cfg["width"], "height": cfg["height"], "samples": cfg["samples"], "seed": SEED,
           "threads": store.limits()["threads"], "look": cfg["look"], "meshes": model.meshes, "materials": model.materials,
           "objects": model.objects, "lights": softboxes(center, radius, cam, style["boxes"]), "floor": floor,
           "sky": {"color": style["sky"], "gain": style["gain"]}, "frames": [{**f, "camera": cam} for f in frames],
           "clip": clip}
    (model.jobdir / "job.json").write_text(json.dumps(job))
    return model.info(floor is not None)


def prepare(m, project_id, cfg, jobdir, check_cancel=lambda: None):
    """Write the job dir of a still. -> {objects, triangles, skipped, floor (True when there is one)}."""
    model = Model(m, project_id, cfg, jobdir, check_cancel)
    cfg, shapes = model.cfg, model.shapes()
    if cfg["explode"] and len(shapes) > 1:
        for k, off in enumerate(explode_offsets(shapes, cfg["explode"])):
            M = np.array(model.objects[k]["matrix"])
            M[:3, 3] += off
            model.objects[k]["matrix"] = M.tolist()
            shapes[k] = shapes[k] + off
    points = np.concatenate(shapes)
    frame = {}
    if cfg.get("cut"):
        n, d = store.cut_plane(cfg["cut"], points.min(axis=0), points.max(axis=0))
        frame["cut"] = {"n": n, "d": d}
    return write_job(model, points, [frame])
