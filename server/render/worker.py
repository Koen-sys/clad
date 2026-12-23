"""Sandboxed render worker (python -m server.render.worker JOBDIR): job.json -> frame_<n>.npy, linear float32, top row
first. The only file that knows LuxCore.

A clip is rendered in chunks: chunk.json {frames: [numbers], budget_s} says which frames are still missing; the worker
stops when the budget is used and prints "END". Every frame has a new session, fixed seed and sample count: no flicker.
cut.json (from server/render/cutter.py) {frame: {object name: mesh file or null}} replaces the meshes a plane touches.
Never import manifold3d here: together with pyluxcore it aborts the process.

Light and dark: RGB. Transparent: RGBA = colour over black + the objects' coverage (the floor is hidden from the camera but
still lights them), plus frame_<n>_shadow.npy: the share of the floor's light that still arrives (1 = no shadow), from two
half-size passes, floor with the (hidden) objects divided by the empty floor. LuxCore's own shadow catcher is not used: its
alpha is speckled all over and the denoiser does not touch it.

Every output is written to <name>.tmp, synced and renamed, so a file that exists is complete (the runner accepts the
images of a worker that crashed afterwards).

stdout: "P {json}" progress lines, "T {json}" timings, "PEAK <MB>", "ERROR: ..." on failure. Always leaves with os._exit: LuxCore can segfault while the
interpreter shuts down.
"""
import json
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np

INSTALL = "uv pip install --python .venv/bin/python --no-deps pyluxcore==2.11.2"
OIDN_MEM_MB = 500
GLASS_COVER = 0.25          # how much a glass part hides of what lies behind a transparent image


def save_npy(path, array):
    """Atomic: the final name only ever holds a complete file."""
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as f:
        np.save(f, array, allow_pickle=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def report_peak():
    print(f"PEAK {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}", flush=True)


TIMES = {"sample_s": 0.0, "denoise_s": 0.0, "work": 0, "denoise_px": 0}      # what the estimate learns from


def lin(hexcolor):
    """sRGB hex -> linear 'r g b'."""
    out = []
    for i in (0, 2, 4):
        c = int(hexcolor[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return " ".join(f"{x:.6f}" for x in out)


def nums(v):
    return " ".join(f"{float(x):.9g}" for x in np.asarray(v).ravel())


def define_materials(P, job):
    for key, mat in job["materials"].items():
        base = f"scene.materials.{key}"
        if mat["type"] == "glass":
            P.SetFromString(f"{base}.type = archglass\n{base}.kr = .9 .9 .9\n{base}.kt = {lin(mat['color'])}\n"
                            f"{base}.interiorior = 1.5\n{base}.exteriorior = 1.0\n")
            continue
        P.SetFromString(f"{base}.type = disney\n{base}.basecolor = {lin(mat['color'])}\n{base}.metallic = {mat['metallic']}\n"
                        f"{base}.roughness = {mat['roughness']}\n{base}.specular = 0.5\n")


def shape_of(o):
    return o.get("shape") or f"m{o['mesh']}"


def define_mesh(sc, root, name, fname):
    with np.load(root / fname) as d:
        p, i, n = d["p"], d["i"], d["n"]
    sc.DefineMesh(name, list(map(tuple, p.tolist())), list(map(tuple, i.tolist())), list(map(tuple, n.tolist())),
                  None, None, None)


def object_props(job, hidden=False):
    text = ""
    for o in job["objects"]:
        b = f"scene.objects.{o['name']}"
        text += (f"{b}.shape = {shape_of(o)}\n{b}.material = {o['material']}\n{b}.camerainvisible = {int(hidden)}\n"
                 f"{b}.transformation = {nums(np.array(o['matrix']).T)}\n")
    return text


def floor_props(hidden):
    return (f"scene.objects.floor.shape = floor\nscene.objects.floor.material = floor\n"
            f"scene.objects.floor.camerainvisible = {int(hidden)}\n")


def parse(L, sc, text):
    P = L.Properties()
    P.SetFromString(text)
    sc.Parse(P)


def build_scene(L, job, root):
    sc, P = L.Scene(), L.Properties()
    define_materials(P, job)
    for k, fname in enumerate(job["meshes"]):
        define_mesh(sc, root, f"m{k}", fname)
    P.SetFromString(object_props(job))          # the base state; place() changes what a frame needs
    floor = job["floor"]
    if floor:
        sc.DefineMesh("floor", [tuple(map(float, q)) for q in floor["points"]], [tuple(t) for t in floor["triangles"]],
                      [tuple(map(float, q)) for q in floor["normals"]], None, None, None)
        P.SetFromString(f"scene.materials.floor.type = disney\nscene.materials.floor.basecolor = {lin(floor['color'])}\n"
                        "scene.materials.floor.roughness = 0.6\nscene.materials.floor.specular = 0.5\n")
        P.SetFromString(floor_props(hidden=job["look"] == "transparent"))
    P.SetFromString(f"scene.lights.sky.type = constantinfinite\nscene.lights.sky.color = {nums(job['sky']['color'])}\n"
                    f"scene.lights.sky.gain = {job['sky']['gain']} {job['sky']['gain']} {job['sky']['gain']}\n")
    for light in job["lights"]:
        name = "L" + light["name"]
        sc.DefineMesh(name, [tuple(map(float, q)) for q in light["quad"]], [(0, 1, 2), (0, 2, 3)], None, None, None, None)
        g = light["gain"]
        P.SetFromString(f"scene.materials.{name}.type = matte\nscene.materials.{name}.kd = 0 0 0\n"
                        f"scene.materials.{name}.emission = {g} {g} {g}\nscene.objects.{name}.shape = {name}\n"
                        f"scene.objects.{name}.material = {name}\nscene.objects.{name}.camerainvisible = 1\n")
    set_camera(P, job["frames"][0]["camera"])
    sc.Parse(P)
    return sc


def set_camera(P, cam):
    P.SetFromString(f"scene.camera.type = perspective\nscene.camera.lookat.orig = {nums(cam['orig'])}\n"
                    f"scene.camera.lookat.target = {nums(cam['target'])}\nscene.camera.up = {nums(cam['up'])}\n"
                    f"scene.camera.fieldofview = {cam['fov']}\n")


def render_config(L, job, W, H, samples, alpha=False):
    c = L.Properties()
    extra = "film.outputs.3.type = ALPHA\nfilm.outputs.3.filename = al.exr\n" if alpha else ""
    c.SetFromString(f"""renderengine.type = PATHCPU
sampler.type = SOBOL
renderengine.seed = {job['seed']}
batch.haltspp = {samples}
native.threads.count = {job['threads']}
path.pathdepth.total = 6
path.forceblackbackground.enable = {1 if alpha else 0}
film.width = {W}
film.height = {H}
film.imagepipelines.0.0.type = NOP
film.imagepipelines.0.1.type = INTEL_OIDN
film.imagepipelines.0.1.oidnmemory = {OIDN_MEM_MB}
film.imagepipelines.0.1.prefilter.enable = 0
film.outputs.0.type = RGB_IMAGEPIPELINE
film.outputs.0.filename = x.png
film.outputs.1.type = ALBEDO
film.outputs.1.filename = a.exr
film.outputs.2.type = AVG_SHADING_NORMAL
film.outputs.2.filename = n.exr
{extra}""")
    return c


def render(L, sc, job, W, H, samples, progress, alpha=False):
    """One pass in a new session (no flicker between frames) -> (H, W, 3 or 4) linear, top row first."""
    ses = L.RenderSession(L.RenderConfig(render_config(L, job, W, H, samples, alpha), sc))
    t0 = last = time.time()
    ses.Start()
    while not ses.HasDone():
        time.sleep(0.1)
        ses.UpdateStats()
        if time.time() - last > 1:
            last = time.time()
            spp = ses.GetStats().Get("stats.renderengine.pass").GetInt()
            print("P " + json.dumps({**progress, "sample": min(spp, samples), "samples": samples}), flush=True)
    t1 = time.time()
    ses.Stop()
    film = ses.GetFilm()
    out = np.zeros((H, W, 3), "f4")
    film.GetOutputFloat(L.FilmOutputType.RGB_IMAGEPIPELINE, out, 0)
    if alpha:
        a = np.zeros((H, W, 1), "f4")
        film.GetOutputFloat(L.FilmOutputType.ALPHA, a, 0)
        out = np.concatenate([out, a], axis=2)
    del film, ses
    TIMES["sample_s"] += t1 - t0
    TIMES["denoise_s"] += time.time() - t1
    TIMES["work"] += W * H * samples
    TIMES["denoise_px"] += W * H
    return out[::-1]


def coverage(L, sc, job, samples):
    """(H, W) share of each pixel covered by camera-visible objects; no denoiser needed."""
    c = render_config(L, job, job["width"], job["height"], samples, alpha=True)
    ses = L.RenderSession(L.RenderConfig(c, sc))
    t0 = time.time()
    ses.Start()
    while not ses.HasDone():
        time.sleep(0.1)
        ses.UpdateStats()
    ses.Stop()
    TIMES["sample_s"] += time.time() - t0
    TIMES["work"] += job["width"] * job["height"] * samples
    a = np.zeros((job["height"], job["width"], 1), "f4")
    ses.GetFilm().GetOutputFloat(L.FilmOutputType.ALPHA, a, 0)
    return a[::-1, :, 0]


def glass_coverage(L, sc, job):
    """Coverage with a steady value for glass (LuxCore's own is random speckle where a ray may pass through), or None
    when there is no glass. Changes the glass objects: the caller parses the scene again before the next frame."""
    glass = {k for k, m in job["materials"].items() if m["type"] == "glass"}
    names = [o for o in job["objects"] if o["material"] in glass]
    if not names:
        return None
    parse(L, sc, object_props({"objects": names}, hidden=True))
    opaque = coverage(L, sc, job, 16)
    parse(L, sc, "scene.materials.coverglass.type = matte\n"
          + object_props({"objects": [{**o, "material": "coverglass"} for o in names]}))
    full = coverage(L, sc, job, 16)
    parse(L, sc, object_props({"objects": names}))
    return opaque + np.maximum(full - opaque, 0) * GLASS_COVER


def shadow(L, sc, job, progress):
    """Share of the floor's light left by the objects, half size. Leaves the scene without the objects."""
    W, H = max(job["width"] // 2, 32), max(job["height"] // 2, 32)
    samples = max(job["samples"] * 2 // 3, 16)          # fewer leaves blotches in the empty background
    lum = np.array([.2126, .7152, .0722], "f4")
    parse(L, sc, floor_props(hidden=False) + object_props(job, hidden=True))
    with_objects = render(L, sc, job, W, H, samples, {**progress, "stage": "shadow"}) @ lum
    for o in job["objects"]:
        sc.DeleteObject(o["name"])
    empty = render(L, sc, job, W, H, samples, {**progress, "stage": "shadow"}) @ lum
    return np.clip(with_objects / np.maximum(empty, 1e-6), 0, 1).astype("f4")


def wanted(job, objects, n, cuts):
    """Object name -> (shape name, mesh file, object dict) of frame n; an object that is cut away is left out."""
    over = job["frames"][n].get("set") or {}
    cut = cuts.get(str(n)) or {}
    out = {}
    for o in objects:
        name = o["name"]
        x = {**o, **(over.get(name) or {})}
        if name in cut:
            if cut[name] is None:
                continue
            x["shape"], fname = "c" + cut[name].split(".")[0], cut[name]
        else:
            x["shape"], fname = f"m{x['mesh']}", job["meshes"][x["mesh"]]
        out[name] = (x["shape"], fname, x)
    return out


def place(L, sc, root, want, applied, defined):
    """Bring the scene's objects to `want`; applied: name -> (shape, matrix) of what is there now."""
    text = []
    for name in [k for k in applied if k not in want]:
        sc.DeleteObject(name)
        del applied[name]
    for name, (shape, fname, o) in want.items():
        key = (shape, nums(o["matrix"]))
        if applied.get(name) == key:
            continue
        if shape not in defined:
            define_mesh(sc, root, shape, fname)
            defined.add(shape)
        text.append(o)
        applied[name] = key
    if text:
        parse(L, sc, object_props({"objects": text}))
    used = {shape for shape, _ in applied.values()}
    if any(x.startswith("c") for x in defined - used):    # trimmed meshes are not used twice in a row: free them
        sc.RemoveUnusedMeshes()
        defined.intersection_update(used)


def lift(job):
    """Move the whole scene up, clear of the world origin: where a surface passes through (0, 0, 0) LuxCore darkens a small
    spot on it (a floor at z = 0 has one under the model). Changes only positions, the picture stays the same."""
    cam = job["frames"][0]["camera"]
    dz = 2 * float(np.linalg.norm(np.subtract(cam["orig"], cam["target"]))) - cam["target"][2]
    moved = [q for q in (job["floor"] or {}).get("points", [])] + [q for x in job["lights"] for q in x["quad"]]
    for q in moved:
        q[2] += dz
    for f in job["frames"]:
        f["camera"] = {**f["camera"], **{k: [*f["camera"][k][:2], f["camera"][k][2] + dz] for k in ("orig", "target")}}
        for x in (f.get("set") or {}).values():
            if "matrix" in x:
                x["matrix"] = [*x["matrix"][:2], [*x["matrix"][2][:3], x["matrix"][2][3] + dz], x["matrix"][3]]
    for o in job["objects"]:
        o["matrix"] = [*o["matrix"][:2], [*o["matrix"][2][:3], o["matrix"][2][3] + dz], o["matrix"][3]]


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def main():
    root = Path(sys.argv[1])
    job = json.loads((root / "job.json").read_text())
    try:                                                  # fewer threads also in the denoiser: less memory
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[-job["threads"]:])
    except (OSError, AttributeError):
        pass
    try:
        import pyluxcore as L
        L.Init(lambda msg: None)
    except Exception as ex:
        print(f"ERROR: the render engine pyluxcore cannot be loaded ({type(ex).__name__}: {str(ex)[:200]}). "
              f"Install it with: {INSTALL}", flush=True)
        return 1
    lift(job)
    chunk = read_json(root / "chunk.json")
    cuts = read_json(root / "cut.json") or {}
    todo = chunk["frames"] if chunk else range(len(job["frames"]))
    sc = build_scene(L, job, root)
    W, H, alpha = job["width"], job["height"], job["look"] == "transparent"
    base, camera = job["objects"], job["frames"][0]["camera"]
    applied = {o["name"]: (shape_of(o), nums(o["matrix"])) for o in base}
    defined = {f"m{k}" for k in range(len(job["meshes"]))}
    started = time.time()
    for k, n in enumerate(todo):
        t0 = time.time()
        want = wanted(job, base, n, cuts)
        place(L, sc, root, want, applied, defined)
        job["objects"] = [x for _, _, x in want.values()]           # what the passes below work on
        if job["frames"][n]["camera"] != camera:
            camera = job["frames"][n]["camera"]
            P = L.Properties()
            set_camera(P, camera)
            sc.Parse(P)
        progress = {"frame": k + 1, "frames": len(todo)}
        image = render(L, sc, job, W, H, job["samples"], progress, alpha)
        cover = glass_coverage(L, sc, job) if alpha else None
        if cover is not None:
            image = np.concatenate([image[..., :3], cover[..., None]], axis=2)
        if alpha and job["floor"]:
            save_npy(root / f"frame_{n:04d}_shadow.npy", shadow(L, sc, job, progress))
            applied = {}                                             # the shadow passes changed the scene
        save_npy(root / f"frame_{n:04d}.npy", image)
        print("T " + json.dumps(TIMES), flush=True)
        report_peak()
        if chunk:
            print(f"F {n} {time.time() - t0:.3f}", flush=True)
            if time.time() - started + (time.time() - t0) / 2 >= chunk["budget_s"]:
                break
    if chunk:
        print("END", flush=True)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as ex:                           # LuxCore may also crash while unwinding: say it first
        if isinstance(ex, MemoryError) or "bad_alloc" in str(ex):
            print("ERROR: ran out of memory: render a smaller size, or raise CLAD_RENDER_MEM_MB", flush=True)
        else:
            print(f"ERROR: rendering failed: {type(ex).__name__}: {str(ex)[:300]}", flush=True)
        code = 1
    report_peak()
    sys.stdout.flush()
    os._exit(code)
