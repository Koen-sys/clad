"""The test print: a flat 20 x 20 x 2 mm tag with one chamfered corner, sliced with the installed Bambu Studio into
what its desktop program calls a sliced file (.gcode.3mf).

`--slice 0 --export-3mf --min-save` gives that: G-code, its md5, slice_info.config and no meshes. Headless, Studio
leaves out three things that are added here: printer_model_id, a sensible first_layer_time and the thumbnails (it has
no OpenGL; these are a simple drawing, and the pick / top-view pictures of a desktop export are not made at all)."""
import io
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from ..print import orient, profiles, recipe, slicer

SHAPE = [(0, 0), (20, 0), (20, 15), (15, 20), (0, 20)]
HEIGHT = 2.0


def choices(model, nozzle, material):
    """-> (machine preset name, filament). ValueError for what the slicer does not know."""
    presets = profiles.presets()
    machine = presets.machines().get(model, {}).get("nozzles", {}).get(nozzle)
    filament = machine and presets.filaments(machine).get(material)
    if not filament:
        raise ValueError("That material is not available for this printer and nozzle.")
    return machine, filament


def _mesh(path):
    import trimesh
    n = len(SHAPE)
    vertices = [(x - 10, y - 10, z) for z in (0, HEIGHT) for x, y in SHAPE]
    faces = [f for i in range(1, n - 1) for f in ((0, i + 1, i), (n, n + i, n + i + 1))]
    faces += [f for i in range(n) for j in [(i + 1) % n] for f in ((i, j, n + j), (i, n + j, n + i))]
    trimesh.Trimesh(vertices, faces, process=False).export(path)


def _picture(size):
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    k = size * 0.7 / 20
    ImageDraw.Draw(image).polygon([(size * 0.15 + x * k, size * 0.85 - y * k) for x, y in SHAPE], fill=(0, 174, 66, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _model_id(model):
    f = profiles.slicer_dir() / "app" / "resources" / "profiles" / "BBL" / "machine" / f"{model}.json"
    return json.loads(f.read_text())["model_id"]


def _finish(src, model_id):
    out = io.BytesIO()
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "Metadata/slice_info.config":
                text = data.decode("utf-8")
                text = re.sub(r'(key="printer_model_id" value=)""', rf'\1"{model_id}"', text)
                text = re.sub(r'(key="first_layer_time" value=)"-[^"]*"', r'\1"0"', text)
                data = text.replace('name="assemble_1"', 'name="Clad test tag"').encode()
            new.writestr(info, data)
        have = set(z.namelist())
        for name, size in (("Metadata/plate_1.png", 512), ("Metadata/plate_1_small.png", 128)):
            if name not in have:
                new.writestr(name, _picture(size))
    return out.getvalue()


def make(model, nozzle, material, scratch):
    """-> the bytes of the .gcode.3mf. scratch: a directory to make the work directory in."""
    presets = profiles.presets()
    machine_name, filament = choices(model, nozzle, material)
    machine = presets.flat("machine", machine_name)
    _, reference = recipe.layer_options(presets, machine_name, nozzle)
    process, _ = recipe.build(presets, reference, reference, standard=True, support=False, brim=False)
    x0, y0, x1, y1, _ = orient.usable_area(machine)
    work = Path(tempfile.mkdtemp(prefix="clad-printer-", dir=scratch))
    try:
        (work / "stl").mkdir()
        _mesh(work / "stl" / "tag.stl")
        job = {"machine": machine, "process": process, "filament": presets.flat("filament", filament["preset"]),
               "bed": recipe.material_info(presets, filament["preset"])["bed"],
               "plates": [[{"stl": "tag.stl", "x": (x0 + x1) / 2, "y": (y0 + y1) / 2}]]}
        slicer.run(job, work / "stl", work / "out", slicer.Controls(), extra=("--min-save",))
        return _finish(work / "out" / slicer.OUT, _model_id(model))
    finally:
        shutil.rmtree(work, ignore_errors=True)
