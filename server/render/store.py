"""Renders (contract 21): tables, limits, validation of a render request.

A render's `config` JSON (normalize() fills it):
  target "assembly" | "part", part (slug, for "part"), look "light"|"dark"|"transparent", width, height, explode (0..2),
  quality "draft"|"standard"|"high" ("custom" when samples is given), samples, view = {"name": "iso"} | {"az": deg, "el": deg} | {"camera": {position, target, up, fov}}  (viewer camera, mm, deg)
  cut: None | {"axis": "x"|"y"|"z", "at": mm or None (the middle), "flip": bool} | {"normal": [..], "origin": [..]}
       (the viewer's section plane: what lies on the normal's side is cut away)
  clip (kind "clip" only): {type "spin"|"explode"|"motion"|"cut", seconds, fps, frames, format "mp4"|"gif", mates [ids], together}
Files: data/projects/<pid>/renders/<id>/ : job.json + mesh_<k>.npz + frame_<n>.npy while running, render.png afterwards.
Stills are one frame; clips (kind "clip") use the same table and job format with several frames (server/render/clip.py).
"""
import json
import math
import os
import re
import shutil

SCHEMA = """
CREATE TABLE IF NOT EXISTS renders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, config TEXT NOT NULL, status TEXT NOT NULL, progress TEXT, error TEXT, files TEXT, stats TEXT,
  created REAL NOT NULL, started REAL, finished REAL);
CREATE TABLE IF NOT EXISTS render_materials(
  part_id INTEGER PRIMARY KEY REFERENCES parts(id) ON DELETE CASCADE, preset TEXT, color TEXT);
CREATE INDEX IF NOT EXISTS ix_renders_project ON renders(project_id);
"""
FINAL = ("done", "failed", "cancelled")
LOOKS = ("light", "dark", "transparent")
# the viewer's named views (web/nav.js): direction from the model to the camera, up
VIEWS = {"front": ((0, -1, 0), (0, 0, 1)), "back": ((0, 1, 0), (0, 0, 1)), "left": ((-1, 0, 0), (0, 0, 1)),
         "right": ((1, 0, 0), (0, 0, 1)), "top": ((0, 0, 1), (0, 1, 0)), "bottom": ((0, 0, -1), (0, -1, 0)),
         "iso": ((1, -1.2, 0.9), (0, 0, 1))}
SIZES = {"small": (960, 600), "medium": (1600, 1000), "large": (2400, 1500), "fullhd": (1920, 1080), "4k": (3840, 2160)}
MAX_SIDE, MAX_PIXELS, MIN_SIDE = 3840, 3840 * 2160, 64
MAX_EXPLODE = 2.0
MAX_QUEUED = 10                # waiting or running renders per project
# preset: (sRGB hex or None = the part's colour, metallic, roughness, label)
PRESETS = {"print": (None, 0.0, 0.5, "3D print (any colour)"), "aluminium": ("d6d8da", 1.0, 0.38, "Aluminium"),
           "steel": ("c9ccd0", 1.0, 0.22, "Steel"), "brass": ("d1a24c", 1.0, 0.28, "Brass"),
           "rubber": ("101011", 0.0, 0.85, "Rubber"), "glass": ("f2f6f7", 0.0, 0.0, "Glass"),
           "wood": ("b98a56", 0.0, 0.6, "Wood"), "black_plastic": ("17181a", 0.0, 0.4, "Black plastic")}


class RenderError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def env_int(name, default):
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


# samples per pixel; the denoiser does the rest
QUALITIES = {"draft": 8, "standard": 24, "high": 96}
CLIP_QUALITIES = {"draft": 8, "standard": 16, "high": 32}      # measured: see docs/CONTRACT-21-renders.md section 9
CLIP_TYPES = ("spin", "explode", "motion", "cut")
CLIP_SIZE = (960, 600)
CLIP_MAX_SIDE = 1920, 1080
MAX_FRAMES = 240
CLIP_EXPLODE = 0.6             # used when an explode clip gives no factor
GIF_WIDTH = 640


def cut_plane(cut, lo, hi):
    """(unit normal, d): what is kept satisfies n.p <= d. lo, hi: the model's bounding box."""
    if "normal" in cut:
        return list(cut["normal"]), sum(a * b for a, b in zip(cut["normal"], cut["origin"]))
    k = "xyz".index(cut["axis"])
    at = cut["at"] if cut.get("at") is not None else (float(lo[k]) + float(hi[k])) / 2
    s = -1.0 if cut.get("flip") else 1.0
    return [s if j == k else 0.0 for j in range(3)], s * at


def limits():
    return {"threads": env_int("CLAD_RENDER_THREADS", 4), "mem_mb": env_int("CLAD_RENDER_MEM_MB", 2048),
            "timeout_s": env_int("CLAD_RENDER_TIMEOUT", 600), "samples": env_int("CLAD_RENDER_SAMPLES", QUALITIES["standard"]),
            "kept": env_int("CLAD_RENDER_KEPT", 20)}


def migrate(con):
    con.executescript(SCHEMA)


def renders_dir(m, pid):
    return m.DATA / "projects" / str(pid) / "renders"


def run_dir(m, pid, rid):
    return renders_dir(m, pid) / str(int(rid))


def remove_run_files(m, pid, rid):
    """Remove one render's files, and the folders above that are left empty (a deleted project leaves nothing behind)."""
    d = run_dir(m, pid, rid)
    shutil.rmtree(d, ignore_errors=True)
    for x in (d.parent, d.parent.parent):
        try:
            x.rmdir()                       # only succeeds when empty
        except OSError:
            break


def parse_color(c):
    mm = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(c).strip())
    if not mm:
        raise RenderError(f"colour {c!r}: give it as #RRGGBB, e.g. #e8895a")
    return mm.group(1).lower()


def _num(v, what, lo=-1e7, hi=1e7):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise RenderError(f"{what} must be a number from {lo:g} to {hi:g}")
    return float(v)


def _vec(v, what):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise RenderError(f"{what} must be [x, y, z]")
    return [_num(x, what) for x in v]


def parse_size(size):
    """'1600x1000', a preset name or (w, h) -> (w, h)."""
    if isinstance(size, str):
        s = size.strip().lower()
        if s in SIZES:
            return SIZES[s]
        mm = re.fullmatch(r"(\d{1,5})\s*[x×*]\s*(\d{1,5})", s)
        if not mm:
            raise RenderError(f"size {size!r}: give WIDTHxHEIGHT (e.g. 1600x1000) or one of {', '.join(SIZES)}")
        size = (int(mm.group(1)), int(mm.group(2)))
    w, h = (int(_num(x, "size", 0, 1e6)) for x in size)
    if not (MIN_SIDE <= w <= MAX_SIDE and MIN_SIDE <= h <= MAX_SIDE and w * h <= MAX_PIXELS):
        raise RenderError(f"size {w}x{h} is not possible: sides {MIN_SIDE} to {MAX_SIDE} px, at most 3840x2160 pixels")
    return w, h


def parse_view(view):
    """None / 'iso' / 'AZ,EL' / {name} / {az, el} / {camera} -> the stored form."""
    if view is None:
        return {"name": "iso"}
    if isinstance(view, str):
        s = view.strip().lower()
        if s in VIEWS:
            return {"name": s}
        try:
            az, el = (float(x) for x in s.split(","))
        except ValueError:
            raise RenderError(f"view {view!r}: give one of {', '.join(VIEWS)} or AZIMUTH,ELEVATION in degrees") from None
        view = {"az": az, "el": el}
    if not isinstance(view, dict):
        raise RenderError("view must be a name, 'AZ,EL' or an object")
    if "camera" in view:
        c = view["camera"]
        if not isinstance(c, dict):
            raise RenderError("camera must be {position, target, up, fov}")
        out = {"position": _vec(c.get("position"), "camera position"), "target": _vec(c.get("target"), "camera target"),
               "up": _vec(c.get("up", [0, 0, 1]), "camera up"), "fov": _num(c.get("fov", 35), "camera fov", 1, 120)}
        d = [a - b for a, b in zip(out["position"], out["target"])]
        u = out["up"]
        cross = (d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0])
        if math.hypot(*cross) <= 1e-6 * math.hypot(*d) * math.hypot(*u):
            raise RenderError("camera: position, target and up do not give a direction")
        return {"camera": out}
    if "name" in view:
        return parse_view(str(view["name"]))
    return {"az": _num(view.get("az"), "azimuth", -3600, 3600), "el": _num(view.get("el"), "elevation", -90, 90)}


def parse_cut(cut):
    """'x', 'x=20', '-x=20' (cut away the low side) or an object -> the stored form, or None."""
    if cut is None or cut == "":
        return None
    if isinstance(cut, str):
        mm = re.fullmatch(r"\s*([+-]?)([xyz])\s*(?:=\s*(\S+))?\s*", cut.lower())
        if not mm:
            raise RenderError(f"cut {cut!r}: give an axis and a position, e.g. x=20, z or -y=0 (- cuts the low side away)")
        at = mm.group(3)
        if at is not None:
            try:
                at = float(at)
            except ValueError:
                raise RenderError(f"cut position {at!r} is not a number") from None
        cut = {"axis": mm.group(2), "at": at, "flip": mm.group(1) == "-"}
    if not isinstance(cut, dict):
        raise RenderError("cut must be like 'x=20' or {axis, at, flip} or {normal, origin}")
    if "normal" in cut:
        n, o = _vec(cut.get("normal"), "cut normal"), _vec(cut.get("origin"), "cut origin")
        length = math.hypot(*n)
        if length < 1e-9:
            raise RenderError("cut normal must not be zero")
        return {"normal": [x / length for x in n], "origin": o}
    if cut.get("axis") not in ("x", "y", "z"):
        raise RenderError("cut axis must be x, y or z")
    at = cut.get("at")
    return {"axis": cut["axis"], "at": None if at is None else _num(at, "cut position"), "flip": bool(cut.get("flip"))}


def parse_clip(clip, quality_body):
    """The clip part of a request -> (clip config, size default). Raises RenderError."""
    if not isinstance(clip, dict):
        clip = {"type": clip}
    kind = clip.get("type")
    if kind not in CLIP_TYPES:
        raise RenderError(f"clip must be one of {', '.join(CLIP_TYPES)}")
    seconds = _num(4 if clip.get("seconds") is None else clip["seconds"], "seconds", 1, 15)
    fps = int(_num(16 if clip.get("fps") is None else clip["fps"], "fps", 10, 30))
    frames = int(round(seconds * fps))
    if frames > MAX_FRAMES:
        raise RenderError(f"{seconds:g} s at {fps} fps are {frames} frames: at most {MAX_FRAMES} (fewer seconds or fps)")
    fmt = clip.get("format") or ("gif" if clip.get("gif") else "mp4")
    if fmt not in ("mp4", "gif"):
        raise RenderError("format must be mp4 or gif")
    mates = clip.get("mates")
    if mates is not None and mates != []:
        if kind != "motion":
            raise RenderError("mates are only for a motion clip")
        if isinstance(mates, str):
            mates = [x for x in mates.split(",") if x.strip()]
        try:
            mates = list(dict.fromkeys(int(str(x).strip().lstrip("#")) for x in mates))
        except (ValueError, TypeError):
            raise RenderError("mates must be mate numbers, e.g. 43,51") from None
    out = {"type": kind, "seconds": seconds, "fps": fps, "frames": frames, "format": fmt}
    if kind == "motion":
        out.update(mates=mates or None, together=bool(clip.get("together")))
    return out


def normalize(body):
    """The request body -> a complete config. Raises RenderError."""
    clip = body.get("clip")
    clip = parse_clip(clip, body) if clip else None
    cut = parse_cut(body.get("cut"))
    look = body.get("look") or "light"
    if look not in LOOKS:
        raise RenderError(f"look must be {', '.join(LOOKS)}")
    size = body.get("size")
    dw, dh = CLIP_SIZE if clip else (1600, 1000)
    if size is None:
        size = (body.get("width") or dw, body.get("height") or dh)
    w, h = parse_size(size)
    if clip:
        if look == "transparent":
            raise RenderError(f"{clip['format'].upper()} has no transparent background here: use the light or dark look "
                              "(transparent is for stills)")
        if max(w, h) > CLIP_MAX_SIDE[0] or min(w, h) > CLIP_MAX_SIDE[1]:
            raise RenderError(f"clips are at most 1920x1080, not {w}x{h}")
        if clip["format"] == "gif" and w > GIF_WIDTH:
            h, w = max(MIN_SIDE, round(h * GIF_WIDTH / w)), GIF_WIDTH
        w, h = w - w % 2, h - h % 2                       # H.264 needs even sides
    part = body.get("part") or None
    explode = _num(body.get("explode") or 0, "explode", 0, MAX_EXPLODE)
    if part and explode:
        raise RenderError("explode works on an assembly, not on a single part")
    if clip:
        if clip["type"] == "explode":
            explode = explode or CLIP_EXPLODE
            if part:
                raise RenderError("explode works on an assembly, not on a single part")
        elif explode and clip["type"] != "spin":
            raise RenderError(f"a {clip['type']} clip takes no explode factor")
        if clip["type"] == "motion" and part:
            raise RenderError("motion works on an assembly, not on a single part")
        if clip["type"] == "cut":
            cut = cut or {"axis": "x", "at": None, "flip": False}
        elif cut and clip["type"] == "motion":
            raise RenderError("a motion clip takes no cut")
    quality = body.get("quality") or "standard"
    if quality not in QUALITIES:
        raise RenderError(f"quality must be {', '.join(QUALITIES)}")
    samples = body.get("samples")
    if samples is None:
        if clip:
            samples = CLIP_QUALITIES[quality]
        else:
            samples = limits()["samples"] if quality == "standard" else QUALITIES[quality]
    else:
        samples, quality = int(_num(samples, "samples", 1, 256)), "custom"
    out = {"target": "part" if part else "assembly", "part": part, "look": look, "width": w, "height": h,
           "explode": explode, "quality": quality, "samples": samples, "view": parse_view(body.get("view"))}
    if cut:
        out["cut"] = cut
    if clip:
        out["clip"] = clip
    return out


def files_of(row):
    try:
        return json.loads(row["files"]) if row["files"] else []
    except ValueError:
        return []


def render_json(row):
    out = {"id": row["id"], "kind": row["kind"], "status": row["status"], "config": json.loads(row["config"]),
           "progress": json.loads(row["progress"]) if row["progress"] else None, "error": row["error"],
           "files": files_of(row),                  # while a clip is being made, stats holds the server's plan for resuming
           "stats": json.loads(row["stats"]) if row["stats"] and row["status"] in FINAL else None,
           "created": row["created"], "started": row["started"], "finished": row["finished"]}
    return out
