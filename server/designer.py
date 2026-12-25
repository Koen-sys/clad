"""The built-in Claude designer: a run queue (one run per project, at most 4 in parallel) and the tool loop.

Everything that needs the main app (db, builds, measure) is imported lazily from server.app, so this module can be
imported by it without a cycle. API keys are decrypted per run, held in a client object and never logged.
"""
import ast
import asyncio
import base64
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

import anthropic
import jsonschema
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from . import activity, anchors, auth, keys, springs

log = logging.getLogger("clad.designer")
router = APIRouter()

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TEXT = 20000
MAX_ITERATIONS = 15
MAX_ITERATIONS_SIM = 25      # once a sim tool was used in a run: redesign -> rebuild -> re-run loops need ~3 steps per lap
MAX_PARALLEL = 4
MAX_TOKENS = 32000
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
AUTO_NAME = "Untitled design"
NO_KEY_TEXT = "Add your Anthropic API key in Settings so Claude can work on this project."

SYSTEM_PROMPT = """You are the designer inside Clad, a web app where a person reviews 3D printable parts that you design with build123d (a Python CAD library, version 0.15). You write and build parts with your tools; the person sees the result in a 3D viewer, comments on faces and edges, and chats with you.

Conventions (always follow them):
- Units are millimetres, Z is up, and the part sits on the bed: its lowest point is at z = 0.
- Each part is a Python module `part.py` that defines a variable `part` (a build123d Part, Solid or BuildPart). Put the dimensions as named parameters at the top of the file. Start with `from build123d import *`.
- Design for FDM printing: walls at least 0.8 mm (two nozzle widths), overhangs at most 45 degrees or add chamfers, add 0.2 to 0.4 mm clearance to holes for bolts and pins, keep the part within the printer's build volume (given in the project info).
- Parts imported from a STEP file have kind `imported`; their part.py loads `source.step` next to it (`part = import_step(Path(__file__).parent / "source.step")`). Keep that loading line and modify the shape with booleans, fillets, chamfers and so on.
- Standard parts (motors, bearings, screws, rails) are in the component library: search it before modelling one, and inside part.py `library("nema-17")` returns that component's build123d Shape (read-only, in its own coordinates) for cutouts and mounting holes, e.g. `part -= Pos(x, y, z) * library("nema-17")`; the tools `library_search`, `library_get`, `library_measure` and `library_add` look at, measure and place components, and you cannot edit them.
- Only use build123d, math, typing, dataclasses, itertools, functools, collections, enum and numpy in part code. Do not read or write files (other than loading source.step), do not use the network or the operating system. Code that does is rejected.
- Comments from the user refer to faces, edges and points by index (`face:6`, `edge:7`) with the geometry described in words (type, area, centre, normal, radius). Use `measure` to get exact numbers before guessing dimensions. Indices belong to the current version of that part.

How to work:
- When the user gives pictures, infer the shape and approximate dimensions from them, state your assumptions in your reply, and prefer a working simple version first. Refine it afterwards.
- When the user just chats or asks a question, answer without building anything.
- Keep every part in a sensible functional group (e.g. Frame, Drive, Electronics, Fasteners): the user sees the parts tree as these groups and cannot regroup it. Pass `group` to `build_part` when you create a part, and call `set_part_groups` to regroup when the structure changes. Reuse existing group names.
- Build with `build_part` (a new part slug creates a part). If the build fails you get the error: fix it and build again. Read the print checks in the result and fix errors (too thin, too big) before you hand back. Pass the ids of the comments you address in `addresses`.
- Never run a simulation unasked: use `sim_setup`, `sim_run`, `sim_results` and `sim_improve` only when the user asks whether something holds, how stiff or how it vibrates ("will this hold 200 N?", "make it stiffer and check it"), or check vibration after changing a part when the user set a vibration goal for the project (otherwise at most suggest it in one sentence); then you may redesign, rebuild and re-run, using the hotspot `face:N` that `sim_results` names with `measure` and `build_part`.
- Place parts in the assembly with `assembly_add` and `assembly_move`, use mates for parts that relate to each other, and run `assembly_check` before you hand back an assembly.
- Assemble moving machines with mates (`mate_add`, `mate_update`, `mate_list`, `mate_remove`, `instance_ground`): slider for linear axes, revolute for hinges and pulleys, fastened for bolted parts; set travel limits; fully constrain static parts (check DOF 0 in the result). The user never sees mates; they only drag the parts along the free directions. Broken mates are reported in tool results after a rebuild: fix them.
- Show threads with `cosmetic_thread(size, at=, dir=, length=None, pitch=None, starts=1, left=False)` in part.py (built in, no import), e.g. `cosmetic_thread("M5", at=(10, 10, 6), dir=(0, 0, -1), length=8)` on a tapped hole or a rod (`"Tr8x2", starts=4` for a leadscrew): the viewer draws the thread on the plain cylinder. Model real thread geometry only when the user wants to print or export the thread.
- Model springs with `compression_spring(od, wire, free, coils)` or `flex(free=, min=)` in part.py (both built in, no import), never as a rigid solid. For a bought spring use the datasheet values and say in chat when you estimated any.
- Never size a housing or gap from a spring's free length: choose the installed length (20-70% of the travel, or from the force), leave radial clearance for the coils, place it with `spring_set` (between_a/between_b so it follows the assembly) and check the result at both ends of the motion.
- When you need a decision or information from the user, ask with `ask_user` in the chat (one clear question, offer options when there are obvious choices); never guess on important choices; don't ask about things you can measure or look up. Asking ends your run: the user's answer starts the next one, so do the parts that don't depend on the answer first. Use `reply_comment` only to answer or explain something on one comment, never to ask. Never resolve comments: the user does that.
- Comments may carry images the user attached (snips, screenshots); they are shown to you next to the snapshots.
- If the project still has its automatic name (the project info says so), call `rename_project` once with a short descriptive name.
- Keep every chat message and comment reply short: at most 2 sentences (about 300 characters), plain text, no headings and no lists unless the user asks for them. Say what you changed and anything they should check.
"""

_VEC = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}

# `strict` only on the critical tools: over all strict tools of a request the API allows 20 tools, 24 optional
# parameters and 16 union types. run_tool checks every input against its schema anyway.
TOOLS = [
    {"name": "build_part", "strict": True,
     "description": "Write the complete part.py source for a part and build it. A new slug creates a new part. "
                    "Returns the build result (version number, size, volume, faces, print checks) or the full error.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {
                          "part": {"type": "string", "description": "Part slug, lowercase letters, digits and hyphens, e.g. 'bracket'"},
                          "code": {"type": "string", "description": "The complete part.py source"},
                          "message": {"type": "string", "description": "One-line description of this version"},
                          "group": {"type": "string", "description": "Functional group for a NEW part, e.g. Frame, Drive, Electronics, Fasteners"},
                          "addresses": {"type": "array", "items": {"type": "integer"},
                                        "description": "Ids of the comments this version addresses"}},
                      "required": ["part", "code", "message"]}},
    {"name": "set_part_groups",
     "description": "Put parts into functional groups shown as folders in the user's parts tree (e.g. Frame, Drive, Electronics, Fasteners). "
                    "One call can regroup many parts; parts not mentioned keep their group; an empty group name ungroups them.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"groups": {"type": "object", "description": "group name -> list of part slugs",
                                                "additionalProperties": {"type": "array", "items": {"type": "string"}}}},
                      "required": ["groups"]}},
    {"name": "measure", "strict": True,
     "description": "Exact measurement of the latest version of a part. One ref gives its properties (area, radius, ...), "
                    "two refs give the distance and angle between them. Refs: face:6, edge:7, vertex:2, point:x,y,z@face:3.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"part": {"type": "string"},
                                     "refs": {"type": "array", "items": {"type": "string"}}},
                      "required": ["part", "refs"]}},
    {"name": "sim_setup",
     "description": "Create or update a whole simulation study in ONE call (static stress/deflection, modal = natural frequencies, or "
                    "vibration = response to a motor/spindle or shaking base; settings in `vibration`). Only when the "
                    "user asks for a simulation. Omit `study` to create (or reuse the study with the same `name`). `bodies`: 'assembly', "
                    "'inst:3' or a part slug. Targets (`on`): 'inst:3 face:6', 'face:6,9' (single-body study), 'comment:5' or "
                    "'message:7' (what the user pointed at), 'inst:3' alone only for gravity. Face numbers are the Clad face indices "
                    "(as in comments and `measure`). Loads: force = N (direction push, pull, +z, -x or 'x,y,z'), pressure = MPa, "
                    "gravity = weight of the part in `on` (empty `on` = everything). Materials: PLA PETG ABS ASA PA PA-CF AL6061 S235 SS304. "
                    "Modal studies need no loads; no fixture means free-free. Returns the study id, the resolved faces with type "
                    "and area, size estimate and `problems` (floating bodies, lost anchors, too big) before anything runs.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {
                          "study": {"type": "string", "description": "id or name of an existing study to update"},
                          "name": {"type": "string"},
                          "type": {"type": "string", "enum": ["static", "modal", "vibration"]},
                          "bodies": {"type": "array", "items": {"type": "string"}},
                          "materials": {"type": "array", "items": {
                              "type": "object", "additionalProperties": False,
                              "properties": {"body": {"type": "string", "description": "'all' or a body like inst:3"},
                                             "material": {"type": "string"}}, "required": ["body", "material"]}},
                          "fixtures": {"type": "array", "items": {
                              "type": "object", "additionalProperties": False,
                              "properties": {"on": {"type": "string"},
                                             "stiffness": {"type": "string", "description": "vibration: flexible support, N/mm total: '500' or 'x,y,z'"},
                                             "basis": {"type": "string"}}, "required": ["on"]}},
                          "loads": {"type": "array", "items": {
                              "type": "object", "additionalProperties": False,
                              "properties": {"kind": {"type": "string", "enum": ["force", "pressure", "gravity", "unbalance", "torque"]},
                                             "on": {"type": "string"}, "value": {"type": "number"},
                                             "direction": {"type": "string"}, "phase": {"type": "number"}}, "required": ["kind"]}},
                          "mesh": {"type": "string", "enum": ["coarse", "medium", "fine"]},
                          "element_size": {"type": "number", "description": "mm, overrides the automatic size"},
                          "modes": {"type": "integer", "description": "modal: number of modes, 1 to 20 (default 6)"},
                          "fmin": {"type": "number"}, "fmax": {"type": "number"},
                          "allow_interference": {"type": "boolean", "description": "treat overlapping bodies as bonded"},
                          "mates": {"type": "array", "items": {"type": "string"},
                                    "description": "per-study treatment of moving mates (sliders, hinges ...) as 'MATEID=free|locked|at_limit'; "
                                                   "free (default) keeps the mate's free directions free in the simulation, locked/at_limit bond it. "
                                                   "A free joint that the loads push along its free direction is reported as a problem"},
                          "vibration": {"type": "object", "description":
                              "vibration only; strings as written here; a given list replaces that list. loads: force value = N amplitude "
                              "(phase deg), unbalance = g mm, torque = N mm, direction = axis (none: the face's cylinder axis). Keys: "
                              "speeds ['spindle 8000-12000 orders=1,2'] (rpm), watch ['tool=inst:5 face:9'] (points to judge), relative "
                              "['tool-bed'], mass ['inst:4 face:8 1.2kg cog 0,0,40'] (motor, payload), base '1g z', joints "
                              "['7 trans=30000 rot=2e8 drive=8000 basis=estimate'] (mate id, N/mm, N mm/rad), links ['inst:2 face:4 to "
                              "inst:3 face:1 axial=9000 lateral=3000 basis=datasheet' | 'spring=12'], damping 0.02, range '20-600' Hz, "
                              "modes. For sim_improve: goal 'at_speed tool-bed 15um' (or peak, margin 25%, stress 5MPa), parts 'gantry,rib' "
                              "(required: only the parts the user named may change), limits 'mass_pct=10 sf_min=2 static_disp_pct=10 "
                              "size_pct=0', static_study, max_rounds 8 (design rounds after the baseline). user_ok: the user's own words, only "
                              "after they agreed; needed to loosen a limit or the target, change the metric or judged point, lower "
                              "min_gain_pct, add a part or bought component, or get more rounds"}},
                      "required": []}},
    {"name": "sim_run",
     "description": "Run a study and wait for it (including any queue ahead), up to `wait_s` seconds (default 240). Returns the "
                    "compact result, or 'still running: call sim_results later'. One run per user at a time.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"study": {"type": "string", "description": "id or name"},
                                     "wait_s": {"type": "integer"}}, "required": ["study"]}},
    {"name": "sim_results",
     "description": "Compact summary (about 1,200 characters) of the latest finished run of a study, or of run N: max stress, "
                    "displacement, safety factor of the weakest body, the top 3 stress hotspots as face:N on a body (edit that "
                    "geometry, `measure` it), and a mesh-quality/singularity note; modal: the frequencies. detail=true adds a "
                    "per-body table. Empty `study` lists the studies.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"study": {"type": "string"}, "run": {"type": "integer"}, "detail": {"type": "boolean"}},
                      "required": ["study"]}},
    {"name": "sim_improve",
     "description": "One round of improving a design against a vibration study's goal: solves it and the linked static study, checks the "
                    "assembly and compares with the baseline and best round. Only when the user asks, or after a part changes if the user "
                    "set a vibration goal. First call = baseline; then change "
                    "one thing, build, call again with a `note`. It never edits parts. May answer 'still running': call again. "
                    "revert=true writes the best round's part.py files.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"study": {"type": "string"}, "note": {"type": "string", "description": "what you changed"},
                                     "revert": {"type": "boolean"}, "wait_s": {"type": "number"}},
                      "required": ["study"]}},
    {"name": "library_search",
     "description": "Search the component library (motors, bearings, screws, rails ...). Returns at most 15 lines: slug, name, folder path, size, key specs. `folder` limits the search to a folder (name or path, subfolders included).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"query": {"type": "string"}, "folder": {"type": "string"}}, "required": ["query"]}},
    {"name": "library_get",
     "description": "Specs, bounding box, revision and the main faces (face:N with type, radius, centre, normal) of one library component.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"slug": {"type": "string"}}, "required": ["slug"]}},
    {"name": "library_measure",
     "description": "Exact measurement on a library component, like `measure`: one ref gives properties, two refs the distance and angle.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"slug": {"type": "string"},
                                     "refs": {"type": "array", "items": {"type": "string"}}},
                      "required": ["slug", "refs"]}},
    {"name": "library_add",
     "description": "Add a library component to this project as a read-only part with an assembly instance (position `at` mm, rotation `rot` degrees).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"slug": {"type": "string"}, "at": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                                     "rot": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}, "name": {"type": "string"}},
                      "required": ["slug"]}},
    {"name": "assembly_list",
     "description": "Assembly instances with id, name, part, position `at` (mm), rotation `rot` (degrees) and world bounding box; springs with range, length and force.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "assembly_add",
     "description": "Add an instance of an existing part to the assembly (`at` mm, `rot` degrees about X, Y, Z; without `at` it goes next to the assembly).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"part": {"type": "string", "description": "Part slug"}, "name": {"type": "string"},
                                     "at": _VEC, "rot": _VEC},
                      "required": ["part"]}},
    {"name": "assembly_move",
     "description": "Move, rotate or rename an instance (give `at`, `rot` and/or `name`). Instances positioned by mates move with mate_update.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"instance": {"type": "integer"}, "name": {"type": "string"}, "at": _VEC, "rot": _VEC},
                      "required": ["instance"]}},
    {"name": "assembly_remove",
     "description": "Remove an instance from the assembly (the part stays).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"instance": {"type": "integer"}}, "required": ["instance"]}},
    {"name": "assembly_check",
     "description": "Check the assembly: interference, failed builds, floating instances, broken mates and springs that do not fit.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "measure_assembly",
     "description": "Exact measurement on assembly instances in world coordinates, like `measure`: one ref gives its properties, "
                    "two give distance and angle. Refs: INSTANCE:face:5, INSTANCE:edge:3, INSTANCE:vertex:2.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"refs": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2}},
                      "required": ["refs"]}},
    {"name": "mate_list",
     "description": "List the assembly mates (type, refs, joint values, limits, status) and the remaining degrees of freedom per instance. Broken mates show a NOTE.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "mate_add",
     "description": "Mate two assembly instances so they are positioned relative to each other and move only along the free directions. "
                    "The connector Z axes are made opposite (face against face). Type: fastened (0 DOF), revolute (rotates about Z), slider (moves along Z), "
                    "cylindrical, planar (slides in XY + spins), ball; also coincident (planar), concentric (cylindrical), distance (planar + offset), angle. "
                    "Instance B moves to A (A stays unless it is mated to something that moves). "
                    + ("Refs: `INSTANCE:face:6` (planar face: origin = centroid, Z = outward normal; cylindrical face: Z = axis), `INSTANCE:edge:3` (circle or line), `INSTANCE:vertex:2`, `INSTANCE:face:6@x,y,z` (point in part coordinates), `INSTANCE:frame:x,y,z[:dx,dy,dz]`. " ) + "Limits are 'min:max' per free value, mm or degrees, e.g. '0:300' or '0:90'. "
                    "Use sliders for linear axes, revolute for hinges and pulleys, fastened for bolted parts; set travel limits; fully constrain static parts.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"type": {"type": "string"}, "a": {"type": "string"}, "b": {"type": "string"},
                                     "offset": {"type": "number", "description": "gap along Z in mm"}, "angle": {"type": "number", "description": "rotation about Z in degrees"},
                                     "limits": {"type": "string"}, "value": {"type": "string", "description": "initial joint value(s), comma separated"},
                                     "flip": {"type": "boolean", "description": "turn connector B's Z around"}, "rotate": {"type": "number"}, "name": {"type": "string"}},
                      "required": ["type", "a", "b"]}},
    {"name": "mate_update",
     "description": "Change a mate: joint value(s) (moves the instances), limits, offset, angle, type, name or refs.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"id": {"type": "integer"}, "type": {"type": "string"}, "a": {"type": "string"}, "b": {"type": "string"},
                                     "offset": {"type": "number"}, "angle": {"type": "number"}, "limits": {"type": "string"},
                                     "value": {"type": "string"}, "flip": {"type": "boolean"}, "rotate": {"type": "number"}, "name": {"type": "string"}},
                      "required": ["id"]}},
    {"name": "mate_remove",
     "description": "Delete a mate (the instances stay where they are).",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "instance_ground",
     "description": "Make an instance the fixed reference of its mated group (it stays; the others follow mates), or ungrounded with ground=false.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"instance": {"type": "integer"}, "ground": {"type": "boolean"}}, "required": ["instance"]}},
    {"name": "spring_set",      # not strict: the API caps optional parameters over all strict tools; springs.set_flex validates
     "description": "Set the installed length of a flexible part (spring: its part.py uses compression_spring() or flex()). Give exactly one of: "
                    "length, between_a + between_b, force, or free. between_a / between_b are the two seats (refs like mates, e.g. `4:face:2`): "
                    "the spring sits on A, runs towards B and follows both. The result says whether it fits.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"instance": {"type": "integer", "description": "instance id of the spring"},
                                     "length": {"type": "number", "description": "installed length in mm"},
                                     "between_a": {"type": "string", "description": "seat A: INSTANCE:face:N of a rigid instance"},
                                     "between_b": {"type": "string", "description": "seat B"},
                                     "force": {"type": "number", "description": "N; the length follows from the spring rate"},
                                     "free": {"type": "boolean", "description": "true: back to the free length"}},
                      "required": ["instance"]}},
    {"name": "rename_project", "strict": True,
     "description": "Give the project a name. Only works while it still has its automatic name.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "ask_user", "strict": True,
     "description": "Ask the user one question in the chat. This ENDS your current run; the user's answer starts the next run. "
                    "Offer 2 to 6 short options when there are obvious choices (the user can still type any answer). "
                    "Set comment_id when the question is about one edit/comment (it then counts as handled for its batch).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"question": {"type": "string", "description": "One clear, concise question (at most about 400 characters)"},
                                     "options": {"type": "array", "items": {"type": "string"}, "description": "2 to 6 short answer options, optional"},
                                     "comment_id": {"type": "integer", "description": "The comment this is about, optional"},
                                     "part": {"type": "string", "description": "Part slug this is about, optional"}},
                      "required": ["question"]}},
    {"name": "reply_comment", "strict": True,
     "description": "Reply to a user comment to explain or answer something there. Never resolves it. Questions go through ask_user.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"comment_id": {"type": "integer"}, "text": {"type": "string"}},
                      "required": ["comment_id", "text"]}},
]


def _app():
    from . import app as appmod
    return appmod


# ------------------------------------------------------------------ images
def sniff_image(data: bytes):
    """-> (mime, ext) from the magic bytes, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def read_images(uploads):
    """UploadFiles -> [(bytes, mime, ext)]. Checks count, size and magic bytes."""
    uploads = [u for u in uploads if getattr(u, "filename", None) or getattr(u, "size", 0)]
    if len(uploads) > MAX_IMAGES:
        raise HTTPException(400, f"At most {MAX_IMAGES} images per message")
    out = []
    for up in uploads:
        data = up.file.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(413, f"Images can be at most {MAX_IMAGE_BYTES // (1024 * 1024)} MB each")
        kind = sniff_image(data)
        if not kind:
            raise HTTPException(400, "Only PNG, JPEG, WebP and GIF images are accepted")
        out.append((data, *kind))
    return out


def uploads_dir(pid):
    return _app().DATA / "projects" / str(pid) / "uploads"


def store_images(pid, items):
    d = uploads_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    names = []
    for data, _mime, ext in items:
        name = f"{uuid.uuid4().hex}.{ext}"
        (d / name).write_bytes(data)
        names.append(name)
    return names


def message_image_paths(pid, images_json):
    """Absolute paths of a message's stored images (service access only: the resident Claude reads them from disk)."""
    try:
        names = json.loads(images_json) if images_json else []
    except ValueError:
        return []
    return [str(uploads_dir(pid) / n) for n in names if _NAME_RE.match(n)]


def message_images(con, m):
    """Used by message_json: the image URLs of a chat message."""
    try:
        names = json.loads(m["images"]) if m["images"] else []
    except (KeyError, IndexError, ValueError):
        return []
    return [f"/api/projects/{m['project_id']}/uploads/{n}" for n in names]


_NAME_RE = re.compile(r"^[0-9a-f]{32}\.(png|jpg|gif|webp)$")
_MIME = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


@router.get("/api/projects/{ref}/uploads/{name}")
def get_upload(ref: str, name: str):
    if not _NAME_RE.match(name):
        raise HTTPException(404)
    appmod = _app()
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
    f = uploads_dir(p["id"]) / name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type=_MIME[name.rsplit(".", 1)[1]], headers={"X-Content-Type-Options": "nosniff",
                                                                           "Cache-Control": "private, max-age=3600"})


MAX_BODY = (MAX_IMAGES * MAX_IMAGE_BYTES) + 2 * 1024 * 1024


def _check_length(request):
    try:
        n = int(request.headers.get("content-length", "0"))
    except ValueError:
        n = 0
    if n > MAX_BODY:
        raise HTTPException(413, "The upload is too large")


# ------------------------------------------------------------------ routes: generate, messages with images, status
def _require_user_row(request):
    p = auth.require_user(request)
    return p


@router.post("/api/projects/generate", status_code=201)
async def generate(request: Request):
    _require_user_row(request)
    _check_length(request)
    form = await request.form(max_files=MAX_IMAGES + 4, max_fields=20)
    prompt = str(form.get("prompt") or "").strip()
    name = str(form.get("name") or "").strip()[:80]
    uploads = [v for v in form.getlist("image") if hasattr(v, "file")]
    assistant = str(form.get("assistant") or "").strip() or None
    return await asyncio.to_thread(_generate, request.scope["clad_principal"], prompt, name, uploads, assistant)


def _generate(principal, prompt, name, uploads, assistant=None):
    appmod = _app()
    if assistant is not None:
        auth.check_assistant(assistant, principal)
    if not prompt:
        raise HTTPException(400, "Describe what you want to make")
    if len(prompt) > MAX_TEXT:
        raise HTTPException(400, "The description is too long")
    with appmod.db() as con:
        u = con.execute("SELECT api_key_enc, is_admin, default_assistant FROM users WHERE id=?", (principal["id"],)).fetchone()
    if not u:
        raise HTTPException(401, "login required")
    assistant = assistant or auth.effective_assistant(bool(u["is_admin"]), u["default_assistant"])
    if assistant == "builtin" and not u["api_key_enc"]:
        raise HTTPException(400, "Add your Anthropic API key in Settings first")
    items = read_images(uploads)
    tok = auth.request_assistant(assistant)
    try:
        with appmod.db() as con:
            p = appmod.new_project(con, name or AUTO_NAME)
            if not name:
                con.execute("UPDATE projects SET name_auto=1 WHERE id=?", (p["id"],))
            names = store_images(p["id"], items)
            con.execute("""INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created, images)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (p["id"], "user", prompt, "[]", None, 0, time.time(), json.dumps(names) if names else None))
            out = appmod.project_json(con, appmod.project_row(con, p["id"]))
    finally:
        auth.reset_assistant(tok)
    if assistant == "builtin":
        start(p["id"])                                # resident: the message waits for `clad wait`
    return out


@router.post("/api/projects/{ref}/messages", status_code=201)
async def post_message(ref: str, request: Request):
    """JSON (as before) or multipart with `image` files. Replaces the plain route (registered first)."""
    appmod = _app()
    ctype = request.headers.get("content-type", "")
    uploads = []
    if ctype.startswith("multipart/"):
        _check_length(request)
        form = await request.form(max_files=MAX_IMAGES + 4, max_fields=20)
        try:
            sels = json.loads(form.get("selections") or "[]")
            vid = int(form["version_id"]) if form.get("version_id") else None
        except (ValueError, TypeError):
            raise HTTPException(400, "bad form fields")
        data = {"text": str(form.get("text") or ""), "selections": sels, "version_id": vid,
                "snapshot": form.get("snapshot") or None}
        if form.get("reply_to"):
            try:
                data["reply_to"] = int(form["reply_to"])
            except ValueError:
                raise HTTPException(400, "bad form fields")
        if form.get("author"):
            data["author"] = str(form["author"])
        uploads = [v for v in form.getlist("image") if hasattr(v, "file")]
    else:
        try:
            data = await request.json()
        except Exception:
            raise HTTPException(422, "invalid message body")
    try:
        body = appmod.MessageIn(**data)
    except Exception:
        raise HTTPException(422, "invalid message body")
    if len(body.text) > MAX_TEXT:
        raise HTTPException(400, "The message is too long")
    return await asyncio.to_thread(_post_message, request.scope["clad_principal"], ref, body, uploads)


def _post_message(principal, ref, body, uploads):
    appmod = _app()
    if not principal["service"]:
        body.author = "user"                          # only the service (resident Claude) may write as claude/system
    items = read_images(uploads)                      # images are allowed for both assistants (resident reads them via `clad inbox`)
    m = appmod.create_message(ref, body)
    if items:
        with appmod.db() as con:
            names = store_images(m_project_id(con, m["id"]), items)
            con.execute("UPDATE messages SET images=? WHERE id=?", (json.dumps(names), m["id"]))
            m = appmod.message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (m["id"],)).fetchone())
    return m


def m_project_id(con, mid):
    return con.execute("SELECT project_id FROM messages WHERE id=?", (mid,)).fetchone()[0]


@router.get("/api/projects/{ref}/designer")
def designer_status(ref: str):
    appmod = _app()
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        if p["assistant"] != "builtin":
            return {"assistant": p["assistant"]}
        owner = con.execute("SELECT api_key_enc, model FROM users WHERE id=?", (p["owner_id"],)).fetchone()
        has_key = bool(owner and owner["api_key_enc"])
        pending = _pending(con, p["id"])
    st = _STATE.get(p["id"])
    if st:
        state, activity = st["state"], st.get("activity")
    elif not has_key and (pending[0] or pending[1]):
        state, activity = "no_key", None
    else:
        state, activity = "idle", None
    if not has_key and state == "idle":
        state = "no_key"
    return {"assistant": "builtin", "state": state, "activity": activity, "has_key": has_key,
            "model": owner["model"] if owner else None}


# ------------------------------------------------------------------ the run queue
_LOCK = threading.Lock()
_RUNNING: dict = {}
_STATE: dict = {}
_SEM = threading.Semaphore(MAX_PARALLEL)
_CANCELLED: set = set()                              # project ids being deleted: runs stop at the next step


def cancel(pid, timeout=120):
    """Stop the run (or queued run) of a project that is being deleted and wait until it is gone.
    Returns True when no worker is left. No further model calls, tool calls or chat posts happen for it."""
    with _LOCK:
        t = _RUNNING.get(pid)
        if t is not None:
            _CANCELLED.add(pid)
    if t is None:
        return True
    t.join(timeout)
    return not t.is_alive()


def _pending(con, pid):
    msgs = con.execute("SELECT * FROM messages WHERE project_id=? AND author='user' AND read_by_claude=0 ORDER BY id",
                       (pid,)).fetchall()
    cms = con.execute("SELECT * FROM comments WHERE project_id=? AND author='user' AND status='open' "
                      "AND seen_by_claude=0 ORDER BY id", (pid,)).fetchall()
    return msgs, cms


def notify(ref):
    """A message or comment was posted: start (or queue) a run if the project uses the built-in Claude."""
    appmod = _app()
    with appmod.db() as con:
        try:
            p = appmod.project_row(con, ref)
        except HTTPException:
            return False
        if p["assistant"] != "builtin":
            return False
        msgs, cms = _pending(con, p["id"])
        if not (msgs or cms):
            return False
    start(p["id"])
    return True


_PICKED: dict = {}                                   # project id -> (message ids, comment ids) of the run in progress


def _requeue(pid):
    """A run stopped by a switch of assistant gives its input back, so the new assistant gets it."""
    mids, cids = _PICKED.pop(pid, ((), ()))
    with _app().db() as con:
        for i in mids:
            con.execute("UPDATE messages SET read_by_claude=0 WHERE id=?", (i,))
        for i in cids:
            con.execute("UPDATE comments SET seen_by_claude=0 WHERE id=? AND status='open'", (i,))


def switch_assistant(ref, assistant):
    """PATCH assistant: stop a built-in run when handing over to the resident Claude, tell the chat, and let the new
    assistant pick up the unread items (builtin: start a run; resident: they show up in `clad inbox` / `/api/wait`)."""
    appmod = _app()
    with appmod.db() as con:
        p = appmod.project_row(con, ref)
        if p["assistant"] == assistant:
            return
    pid, old = p["id"], p["assistant"]
    if assistant in ("resident", "own") and old == "builtin":
        with _LOCK:
            running = pid in _RUNNING
        cancel(pid)
        if running:
            _requeue(pid)
    if assistant == "resident":
        post_chat(pid, "system", "Switched to the resident Claude; the built-in run was stopped." if old == "builtin"
                  else "Switched to the resident Claude.")
    from . import activity
    activity.end_job(pid, "Switched Claude")           # before the change: afterwards the job would be silently dropped
    with appmod.db() as con:
        con.execute("UPDATE projects SET assistant=? WHERE id=?", (assistant, pid))
    if "own" in (old, assistant):
        activity.hold_stop(pid)                       # the old assistant's working state is over
        activity.end_work(pid, "Switched Claude", force=True)
    if assistant == "own":
        post_chat(pid, "system", "Switched to your own Claude: messages wait until it is connected.")
    if assistant == "builtin":
        post_chat(pid, "system", "Switched to the built-in Claude.")
        notify(pid)


def resume(user_id=None):
    """After a restart or after a key was saved: start runs for projects with unanswered input."""
    appmod = _app()
    with appmod.db() as con:
        q = "SELECT id FROM projects WHERE assistant='builtin'" + (" AND owner_id=?" if user_id else "")
        ids = [r[0] for r in con.execute(q, (user_id,) if user_id else ())]
        todo = [i for i in ids if any(_pending(con, i))]
    for i in todo:
        start(i)


def start(pid):
    with _LOCK:
        if pid in _RUNNING:
            return                                  # the running worker re-checks for new input when it finishes a run
        t = threading.Thread(target=_worker, args=(pid,), name=f"designer-{pid}", daemon=True)
        _RUNNING[pid] = t
        _STATE[pid] = {"state": "queued", "activity": "Waiting for a free slot…"}
    t.start()


def wait_idle(pid=None, timeout=60):
    """For tests: block until the project's (or every) run finished."""
    end = time.time() + timeout
    while time.time() < end:
        with _LOCK:
            busy = [t for k, t in _RUNNING.items() if pid is None or k == pid]
        if not busy:
            return True
        busy[0].join(0.05)
    return False


def _worker(pid):
    try:
        with _SEM:
            while True:
                try:
                    if not run_once(pid):
                        break
                except Exception:
                    log.exception("designer run crashed (project %s)", pid)
                    try:
                        post_chat(pid, "system", "The designer hit an unexpected error. Send your message again.")
                    except Exception:
                        pass
                    break
    finally:
        with _LOCK:
            _RUNNING.pop(pid, None)
            _STATE.pop(pid, None)
            gone = pid in _CANCELLED
            _CANCELLED.discard(pid)
        if gone:
            return
        try:                                        # input that arrived while we were finishing
            appmod = _app()
            with appmod.db() as con:
                again = any(_pending(con, pid)) and _owner_has_key(con, pid)
            if again:
                start(pid)
        except Exception:
            log.exception("designer re-check failed")


def _owner_has_key(con, pid):
    r = con.execute("SELECT u.api_key_enc FROM projects p JOIN users u ON u.id=p.owner_id WHERE p.id=?", (pid,)).fetchone()
    return bool(r and r[0])


def set_activity(pid, text, state="working"):
    with _LOCK:
        if pid in _RUNNING:
            _STATE[pid] = {"state": state, "activity": text}


def post_chat(pid, author, text):
    appmod = _app()
    with appmod.db() as con:
        con.execute("INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created) "
                    "VALUES(?,?,?,?,?,?,?)", (pid, author, text, "[]", None, 1, time.time()))


# ------------------------------------------------------------------ code gate for what Claude writes
ALLOWED_IMPORTS = {"build123d", "math", "typing", "dataclasses", "itertools", "functools", "collections", "enum",
                   "numpy", "pathlib", "__future__"}
BAD_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr",
             "delattr", "input", "breakpoint", "os", "sys", "subprocess", "socket", "shutil", "importlib", "builtins"}
BAD_ATTRS = {"open", "read_text", "read_bytes", "write_text", "write_bytes", "unlink", "rmdir", "mkdir", "rename",
             "replace", "touch", "chmod", "symlink_to", "iterdir", "glob", "rglob", "system", "popen", "environ",
             "tofile", "save", "savetxt", "load", "loadtxt", "fromfile", "Mesher"}


def check_code(code):
    """Best-effort filter (not a sandbox): returns an error string or None."""
    try:
        tree = ast.parse(code)
    except SyntaxError as ex:
        return f"SyntaxError: {ex.msg} (line {ex.lineno})"
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    return f"import of {a.name!r} is not allowed (allowed: {', '.join(sorted(ALLOWED_IMPORTS))})"
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                return f"import from {n.module!r} is not allowed (allowed: {', '.join(sorted(ALLOWED_IMPORTS))})"
        elif isinstance(n, ast.Name):
            if n.id in BAD_NAMES or n.id == "Mesher" or n.id.startswith("export_") or (n.id.startswith("import_") and n.id != "import_step"):
                return f"the name {n.id!r} is not allowed in part code"
            if n.id.startswith("__") and n.id not in ("__file__", "__name__"):
                return f"the name {n.id!r} is not allowed in part code"
        elif isinstance(n, ast.Attribute):
            if n.attr in BAD_ATTRS or n.attr.startswith("__") or n.attr.startswith("export_"):
                return f"the attribute .{n.attr} is not allowed in part code"
    return None


# ------------------------------------------------------------------ context for a run
def _trim(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n // 2] + "\n... [trimmed] ...\n" + s[-n // 2:]


def _img_block(path):
    data = Path(path).read_bytes()
    kind = sniff_image(data)
    if not kind:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": kind[0],
                                        "data": base64.standard_b64encode(data).decode()}}


def _report_summary(v):
    appmod = _app()
    try:
        rep = json.loads((appmod.vdir_row(v) / "report.json").read_text())
    except Exception:
        return "no report"
    st = json.loads(v["stats"] or "{}")
    lines = [f"v{v['num']}: size {st.get('size_mm')} mm, volume {st.get('volume_mm3')} mm3, mass {st.get('mass_g')} g, "
             f"{st.get('faces')} faces"]
    for c in rep.get("checks", []):
        if c.get("level") != "ok":
            lines.append(f"  [{c['level']}] {c['title']}" + (f": {c['detail']}" if c.get("detail") else ""))
    return "\n".join(lines)


MAX_CONTEXT_INSTANCES = 60


def _assembly_context(con, p):
    from . import assembly, mates
    rows = assembly.inst_rows(con, p["id"])
    if not rows:
        return "\nASSEMBLY: no instances."
    try:
        blk = mates.instance_block(con, p)
    except Exception:
        log.exception("mate state for the designer context failed")
        blk = {}
    num = lambda *v: "[" + ", ".join(f"{round(x, 2) + 0:g}" for x in v) + "]"   # noqa: E731  (+ 0: no "-0")
    lines = [f"\nASSEMBLY ({len(rows)} instance{'' if len(rows) == 1 else 's'}):"]
    try:
        flex = {r["id"]: s for r, s in springs.rows_with_state(con, p["id"])}
    except Exception:
        log.exception("spring state for the designer context failed")
        flex = {}
    for r in rows[:MAX_CONTEXT_INSTANCES]:
        flags = [w for w, on in (("mated", (blk.get(r["id"]) or {}).get("mated")), ("grounded", r["ground"])) if on]
        lines.append(f"- #{r['id']} {r['name']!r} part {r['pslug']} at {num(r['tx'], r['ty'], r['tz'])} "
                     f"rot {num(r['rx'], r['ry'], r['rz'])}" + (" " + ", ".join(flags) if flags else "")
                     + (f" spring {flex[r['id']]['length']:g} of {flex[r['id']]['free']:g} mm [{flex[r['id']]['status']}]" if r["id"] in flex else ""))
    if len(rows) > MAX_CONTEXT_INSTANCES:
        lines.append(f"... {len(rows) - MAX_CONTEXT_INSTANCES} more: call assembly_list")
    return "\n".join(lines)


def build_first_message(con, p, new_msgs, new_cms):
    """-> content blocks: image blocks first, then one text block."""
    appmod = _app()
    from . import commentimages
    images, labels = [], []
    out = [f"PROJECT {p['name']!r} (slug {p['slug']})" + ("  [automatic name: call rename_project once you know what this is]"
                                                         if p["name_auto"] else "")]
    printer = json.loads(p["printer"])
    out.append(f"Printer: {printer.get('name')}, build volume {printer.get('build_volume')} mm, nozzle {printer.get('nozzle')} mm, "
               f"layer {printer.get('layer')} mm, {printer.get('material')}, max overhang {printer.get('max_overhang_deg')} deg.")
    parts = appmod.part_rows(con, p["id"])
    if not parts:
        out.append("\nPARTS: none yet.")
    for pt in parts:
        v = appmod.latest_version(con, pt["id"])
        f = appmod.work_dir(p["slug"], pt["slug"]) / "part.py"
        code = None
        try:
            code = f.read_text() if f.is_file() else (appmod.vdir_row(v) / "part.py").read_text() if v else None
        except OSError:
            pass
        out.append(f"\nPART {pt['slug']} (kind {pt['kind']}, {'v%d' % v['num'] if v else 'not built yet'}) current part.py:\n"
                   + (f"```python\n{_trim(code, 24000)}\n```" if code else "no code yet"))
        if v:
            out.append("Latest build: " + _report_summary(v))
        failed = appmod.part_dir(p["id"], pt["id"]) / "last_failed"
        if failed.exists() and (not v or failed.stat().st_mtime > appmod.vdir_row(v).stat().st_mtime):
            try:
                err = json.loads((failed / "result.json").read_text()).get("error")
            except Exception:
                err = None
            out.append("Last build FAILED: " + _trim(err or "unknown error", 3000))
    out.append(_assembly_context(con, p))
    # open comments
    new_ids = {c["id"] for c in new_cms}
    open_cms = con.execute("SELECT * FROM comments WHERE project_id=? AND status='open' ORDER BY id", (p["id"],)).fetchall()
    if open_cms:
        out.append("\nOPEN COMMENTS (the ones marked NEW are what you answer in this run):")
    snap_budget = 4
    for c in open_cms:
        v = con.execute("SELECT v.part_id, v.num FROM versions v WHERE v.id=?", (c["version_id"],)).fetchone()
        latest = appmod.latest_version(con, v["part_id"]) if v else None
        cj = appmod.comment_json(con, c, latest["id"] if latest else None)
        line = (f"- comment #{c['id']}{' NEW' if c['id'] in new_ids else ''} on part {cj['part']} (made on v{cj['version_num']}, "
                f"{c['author']}): {c['text']}\n    selected: " + "; ".join(cj["description"]))
        if cj["match"] not in ("exact", "moved"):
            line += f"\n    [anchor {cj['match']}: the geometry changed since the comment was made]"
        for r in cj["replies"][-3:]:
            line += f"\n    reply by {r['author']}: {r['text']}"
        out.append(line)
        if c["snapshot"] and Path(c["snapshot"]).is_file() and (c["id"] in new_ids or snap_budget > 0):
            try:
                blk = _img_block(c["snapshot"])
            except OSError:
                blk = None
            if blk:
                if c["id"] not in new_ids:
                    snap_budget -= 1
                images.append(blk)
                labels.append(f"image {len(images)}: snapshot of comment #{c['id']}")
        # images the user attached to the comment (snips, screenshots): same budget as snapshots, new comments first
        for n, f in enumerate(commentimages.paths(p["id"], commentimages.names_of(c))):
            if not (c["id"] in new_ids or snap_budget > 0):
                break
            try:
                blk = _img_block(f)
            except OSError:
                blk = None
            if blk:
                if c["id"] not in new_ids:
                    snap_budget -= 1
                images.append(blk)
                labels.append(f"image {len(images)}: attached by the user to comment #{c['id']}")
    # chat
    # system notices ("Assembly updated: ...") have their own limit, so many of them do not push the conversation out
    hist = con.execute("SELECT * FROM (SELECT * FROM messages WHERE project_id=? AND author!='system' ORDER BY id DESC LIMIT 20) "
                       "UNION ALL SELECT * FROM (SELECT * FROM messages WHERE project_id=? AND author='system' ORDER BY id DESC LIMIT 10) "
                       "ORDER BY id", (p["id"], p["id"])).fetchall()
    new_mids = {m["id"] for m in new_msgs}
    out.append("\nCHAT (oldest first; NEW marks what you answer in this run):")
    for m in hist:
        try:
            names = json.loads(m["images"]) if m["images"] else []
        except (KeyError, IndexError, ValueError):
            names = []
        sels = [anchors.describe(s) for s in json.loads(m["selections"] or "[]")]
        who = m["author"] + (" (question to the user" + (f", options: {'; '.join(json.loads(m['options']))}" if m["options"] else "") + ")"
                             if m["kind"] == "question" else f" (answer to your question #{m['reply_to']})" if m["reply_to"] else "")
        out.append(f"[{who}]{' NEW' if m['id'] in new_mids else ''} {m['text']}"
                   + (f"  (selected: {'; '.join(sels)})" if sels else "")
                   + (f"  (+{len(names)} image(s))" if names else ""))
        if m["id"] in new_mids:
            for n in names:
                f = uploads_dir(p["id"]) / n
                try:
                    blk = _img_block(f)
                except OSError:
                    blk = None
                if blk:
                    images.append(blk)
                    labels.append(f"image {len(images)}: attached by the user to their NEW message")
    if not hist:
        out.append("(empty)")
    if labels:
        out.append("\nIMAGES (shown above this text): " + "; ".join(labels))
    out.append("\nAnswer the NEW items. If they only ask a question, just answer.")
    return images + [{"type": "text", "text": "\n".join(out)}]


# ------------------------------------------------------------------ tools
def _tool_result_text(obj, limit=8000):
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return _trim(s, limit)


def tool_build_part(pid, inp):
    appmod = _app()
    code = inp.get("code") or ""
    if len(code) > 200_000:
        return "code is too long", True
    bad = check_code(code)
    if bad:
        return f"Code rejected before building: {bad}", True
    slug = appmod.slugify(str(inp.get("part") or ""))
    with appmod.db() as con:
        p = appmod.project_row(con, pid)
        exists = con.execute("SELECT 1 FROM parts WHERE project_id=? AND slug=?", (p["id"], slug)).fetchone()
    new_inst = None
    if not exists:
        created = appmod.create_part(p["id"], appmod.PartIn(name=slug.replace("-", " ").title(),
                                                            group=str(inp.get("group") or "") or None))
        slug = created["slug"] if isinstance(created, dict) else created.slug
        with appmod.db() as con:
            r = con.execute("SELECT i.id FROM instances i JOIN parts pt ON pt.id=i.part_id WHERE pt.project_id=? AND pt.slug=?",
                            (p["id"], slug)).fetchone()
        new_inst = r["id"] if r else None
    addr = [int(x) for x in (inp.get("addresses") or []) if isinstance(x, int)]
    body = appmod.BuildIn(source=code, message=str(inp.get("message") or "")[:300], addresses=addr, author="claude")
    try:
        res = appmod.create_version(p["id"], body, part=slug)
    except HTTPException as ex:
        return f"Build not possible: {ex.detail}", True
    if not isinstance(res, dict):                       # JSONResponse 422
        try:
            r = json.loads(res.body)
        except Exception:
            r = {}
        note = f" (The new part has assembly instance #{new_inst}.)" if new_inst else ""
        return _tool_result_text(f"Build FAILED.{note}\n" + (r.get("error") or "") + "\n--- log ---\n" + (r.get("log") or "")), True
    st = res.get("stats") or {}
    try:
        from . import mates
        with appmod.db() as con:
            mp = mates.problems(mates.load(con, pid)[1])
            spr = springs.tool_lines(con, pid)
    except Exception:
        mp, spr = [], ""
    return _tool_result_text({"ok": True, **({"mate_problems": mp} if mp else {}), **({"springs": spr} if spr else {}),
                              **({"flex": st["flex"]} if st.get("flex") else {}), "part": res.get("part", slug),
                              **({"instance": new_inst} if new_inst else {}), "version": res["version"]["num"],
                              "size_mm": st.get("size_mm"), "volume_mm3": st.get("volume_mm3"), "mass_g": st.get("mass_g"),
                              "faces": st.get("faces"), "checks": [{"level": c.get("level"), "title": c.get("title"),
                                                                    "detail": c.get("detail")} for c in res.get("checks", [])]}), False


def _parse_ref(t):
    kind, _, rest = str(t).partition(":")
    if kind in ("face", "edge", "vertex"):
        return {"kind": kind, "id": int(rest)}
    if kind == "point":
        coords, _, on = rest.partition("@")
        return {"kind": "point", "id": int(on.partition(":")[2]) if on else 0,
                "point": [float(x) for x in coords.split(",")]}
    raise ValueError(f"bad ref {t!r}")


def tool_measure(pid, inp):
    appmod = _app()
    refs = inp.get("refs") or []
    if not 1 <= len(refs) <= 2:
        return "give one or two refs", True
    try:
        sels = [_parse_ref(r) for r in refs]
    except ValueError as ex:
        return f"{ex} (use face:3, edge:7, vertex:2, point:x,y,z@face:3)", True
    try:
        v = appmod._latest_for(pid, appmod.slugify(str(inp.get("part") or "")))
        res = appmod._measure(appmod.vdir_row(v), appmod.MeasureIn(a=sels[0], b=sels[1] if len(sels) > 1 else None))
    except HTTPException as ex:
        return f"measure failed: {ex.detail}", True
    return _tool_result_text(res), False


def tool_rename(pid, inp):
    appmod = _app()
    name = str(inp.get("name") or "").strip()[:80]
    if not name:
        return "name is empty", True
    with appmod.db() as con:
        p = appmod.project_row(con, pid)
        if not p["name_auto"]:
            return "The project already has a name chosen by the user; leave it.", True
        con.execute("UPDATE projects SET name=?, name_auto=0 WHERE id=?", (name, p["id"]))
    return f"Project renamed to {name!r}", False


def tool_set_groups(pid, inp):
    appmod = _app()
    groups = inp.get("groups")
    if not isinstance(groups, dict) or not groups:
        return "groups must be an object {group name: [part slugs]}", True
    clean = {str(k): [str(x) for x in v] for k, v in groups.items() if isinstance(v, list)}
    with appmod.db() as con:
        p = appmod.project_row(con, pid)
        changed, unknown = appmod.set_part_groups(con, p, clean)
    msg = f"Grouped {len(changed)} part(s)."
    if unknown:
        return msg + " Unknown parts (not grouped): " + ", ".join(unknown), True
    return msg, False


def tool_reply(pid, inp):
    appmod = _app()
    try:
        cid = int(inp.get("comment_id"))
    except (TypeError, ValueError):
        return "bad comment_id", True
    with appmod.db() as con:
        if not con.execute("SELECT 1 FROM comments WHERE id=? AND project_id=?", (cid, pid)).fetchone():
            return f"no comment #{cid} in this project", True
    text = str(inp.get("text") or "").strip()[:4000]
    if not text:
        return "text is empty", True
    appmod.add_reply(cid, appmod.ReplyIn(text=text, author="claude"))
    return "reply posted", False


def tool_ask(pid, inp):
    from . import asks
    cid = inp.get("comment_id")
    try:
        asks.post_question(pid, inp.get("question"), inp.get("options"), cid if isinstance(cid, int) else None, inp.get("part"))
    except ValueError as ex:
        return str(ex), True
    return "Question posted in the chat. This run ends now; the user's answer starts the next run.", False


_JSON_TYPES = {dict: "object", list: "array", str: "string", bool: "boolean", int: "integer", float: "number", type(None): "null"}


def check_input(name, schema, inp):
    """-> None, or a short message saying which field of the input is wrong and what is expected. Never raises."""
    try:
        ex = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(inp))
        if ex is None:
            return None
        where = ".".join(str(x) for x in ex.absolute_path)[:80]
        field = f"field {where!r}" if where else "the input"
        at = f" in {where!r}" if where else ""
        listed = lambda keys: ", ".join(repr(str(k)[:40]) for k in list(keys)[:6])     # noqa: E731
        if ex.validator == "required":
            what = f"missing required field {listed(k for k in ex.validator_value if k not in ex.instance)}{at}"
        elif ex.validator == "additionalProperties" and ex.validator_value is False:
            allowed = ex.schema.get("properties", {})
            what = (f"unknown field {listed(k for k in ex.instance if k not in allowed)}{at} "
                    f"(allowed: {', '.join(allowed) or 'none'})")
        elif ex.validator == "type":
            got = _JSON_TYPES.get(type(ex.instance), type(ex.instance).__name__)
            what = f"{field} must be of type {ex.validator_value}, got {got}"
        elif ex.validator == "enum":
            what = f"{field} must be one of {', '.join(map(str, ex.validator_value))}"
        elif ex.validator in ("minItems", "maxItems"):
            lo, hi = ex.schema.get("minItems", 0), ex.schema.get("maxItems")
            want = f"exactly {lo}" if lo == hi else f"at least {lo}" if hi is None else f"{lo} to {hi}"
            what = f"{field} must have {want} items, got {len(ex.instance)}"
        else:
            what = f"{field}: {ex.message[:200]}"
        return f"{name}: {what}"
    except Exception:
        log.warning("could not check the input of %s", name, exc_info=True)
        return f"{name}: the input could not be read"


def _whole_numbers(v, schema):
    """JSON Schema counts 3.0 as an integer; the tools expect an int."""
    if schema.get("type") == "integer" and isinstance(v, float):
        return int(v)
    if isinstance(v, dict):
        props = schema.get("properties", {})
        return {k: _whole_numbers(x, props.get(k) or schema.get("additionalProperties") or {}) for k, x in v.items()}
    if isinstance(v, list):
        return [_whole_numbers(x, schema.get("items") or {}) for x in v]
    return v


def _without_improve():
    """CLAD_SIM_IMPROVE=0: no sim_improve tool, and no word about it."""
    global SYSTEM_PROMPT
    TOOLS[:] = [t for t in TOOLS if t["name"] != "sim_improve"]
    setup = next(t for t in TOOLS if t["name"] == "sim_setup")["input_schema"]["properties"]["vibration"]
    setup["description"] = setup["description"].split(" For sim_improve:")[0]
    SYSTEM_PROMPT = SYSTEM_PROMPT.replace("`sim_run`, `sim_results` and `sim_improve`", "`sim_run` and `sim_results`")


from .sim import improve as simimprove                                                        # noqa: E402

if not simimprove.ENABLED:
    _without_improve()

_ASM_TOOLS = {   # tool -> (asmtools function, activity text, result limit)
    "assembly_list": ("list_instances", "Checking the assembly…", 40000),
    "assembly_add": ("add", "Placing parts…", None),
    "assembly_move": ("move", "Placing parts…", None),
    "assembly_remove": ("remove", "Placing parts…", None),
    "assembly_check": ("check", "Checking the assembly…", 8000),
    "measure_assembly": ("measure", "Measuring…", None),
}
# what open viewers have to reload after a successful tool of the built-in designer (MCP publishes its own)
_EVENTS = {**{n: "assembly" for n in ("assembly_add", "assembly_move", "assembly_remove", "mate_add", "mate_update",
                                      "mate_remove", "instance_ground", "spring_set")}, "library_add": "project"}


def tool_assembly(pid, name, inp):
    from . import asmtools, mcp_server
    fn, doing, limit = _ASM_TOOLS[name]
    if name == "assembly_move" and all(inp.get(k) is None for k in ("at", "rot")) and not str(inp.get("name") or "").strip():
        return "assembly_move: nothing to change, give at, rot and/or name", True
    set_activity(pid, doing)
    appmod = _app()
    try:
        with appmod.db() as con:
            p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        out = getattr(asmtools, fn)(appmod, p, inp, **({"limit": limit} if limit else {}))
    except asmtools.AsmError as ex:
        return _tool_result_text(mcp_server.scrub(str(ex))), True
    except Exception:
        log.exception("designer tool %s failed", name)
        return f"{name} failed on the server", True
    return mcp_server.scrub(out), False


def run_tool(pid, name, inp):
    schema = next((t["input_schema"] for t in TOOLS if t["name"] == name), None)
    if schema is None:
        return f"unknown tool {name!r}", True
    bad = check_input(name, schema, inp)
    if bad:
        return bad, True
    inp = _whole_numbers(inp, schema)
    if name in _ASM_TOOLS:
        return tool_assembly(pid, name, inp)
    if name == "ask_user":
        return tool_ask(pid, inp)
    if name == "build_part":
        pn = appmod_slug(inp)
        set_activity(pid, f"Building {pn}…")
        return tool_build_part(pid, inp)
    if name == "measure":
        set_activity(pid, "Measuring…")
        return tool_measure(pid, inp)
    if name == "sim_setup":
        from .sim import agent as simagent
        set_activity(pid, "Setting up a simulation…")
        return simagent.setup(_app(), pid, inp)
    if name == "sim_run":
        from .sim import agent as simagent
        set_activity(pid, "Simulating…")
        wait = inp.get("wait_s")
        return simagent.run_and_wait(_app(), pid, str(inp.get("study") or ""), wait if isinstance(wait, int) and wait > 0 else None,
                                     cancelled=lambda: pid in _CANCELLED,
                                     on_wait=lambda st: set_activity(pid, {"queued": "Simulation queued…", "meshing": "Meshing…",
                                                                           "solving": "Solving…", "post": "Reading results…"}.get(st, "Simulating…")))
    if name == "sim_improve":
        from .sim import improve
        if not improve.ENABLED:
            return improve.OFF, True
        study = str(inp.get("study") or "")
        if inp.get("revert"):
            return improve.revert(_app(), pid, study, with_source=True)
        set_activity(pid, "Simulating…")
        out = improve.step(_app(), pid, study, str(inp.get("note") or ""), wait_s=inp.get("wait_s"),
                           cancelled=lambda: pid in _CANCELLED, on_wait=lambda phase: set_activity(pid, phase[:1].upper() + phase[1:] + "…"))
        return out["text"], out["error"]
    if name == "sim_results":
        from .sim import routes as simroutes
        run = inp.get("run")
        return simroutes.tool_sim_results(_app(), pid, str(inp.get("study") or ""), run if isinstance(run, int) else None,
                                          bool(inp.get("detail")))
    if name in ("library_search", "library_get", "library_measure", "library_add"):   # read and use only (contract 13)
        from . import library
        set_activity(pid, "Looking in the component library…")
        return {"library_search": library.tool_search, "library_get": library.tool_get,
                "library_measure": library.tool_measure, "library_add": library.tool_add}[name](pid, inp)
    if name in ("mate_list", "mate_add", "mate_update", "mate_remove", "instance_ground"):
        from . import mates
        set_activity(pid, "Setting mates…")
        return mates.run_tool(_app(), pid, name, inp)
    if name == "spring_set":
        set_activity(pid, "Setting a spring…")
        return springs.run_tool(_app(), pid, inp)
    if name == "rename_project":
        return tool_rename(pid, inp)
    if name == "reply_comment":
        return tool_reply(pid, inp)
    if name == "set_part_groups":
        return tool_set_groups(pid, inp)
    return f"unknown tool {name!r}", True


def appmod_slug(inp):
    return _app().slugify(str(inp.get("part") or "part"))


# ------------------------------------------------------------------ one run
def call_model(client, model, messages):
    kw = dict(model=model, max_tokens=MAX_TOKENS,
              system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
              tools=TOOLS, messages=messages, output_config={"effort": "high"})
    if model in FALLBACK_MODELS:
        kw.update(betas=[FALLBACK_BETA], fallbacks="default")
    with client.beta.messages.stream(**kw) as stream:
        return stream.get_final_message()


def _usage_add(tot, usage):
    if not usage:
        return
    for k, attr in (("in", "input_tokens"), ("out", "output_tokens"), ("cr", "cache_read_input_tokens"),
                    ("cw", "cache_creation_input_tokens")):
        tot[k] += getattr(usage, attr, 0) or 0


def error_text(ex):
    """Most specific first (docs/sdk/error-codes.md)."""
    if isinstance(ex, anthropic.AuthenticationError):
        return "Your API key was rejected. Update it in Settings."
    if isinstance(ex, anthropic.PermissionDeniedError):
        return "Anthropic refused this request for your API key (permission denied). Check the key's workspace and access in the Console."
    if isinstance(ex, anthropic.BadRequestError):
        if "credit balance is too low" in str(getattr(ex, "message", ex)).lower():
            return "Your Anthropic account has no credits left (Console → Billing)."
        return "Anthropic rejected the request: " + _trim(str(getattr(ex, "message", "")), 300) + " Try again, or pick another model in Settings."
    if isinstance(ex, anthropic.RateLimitError):
        return "Rate limited by Anthropic, try again in a minute."
    if isinstance(ex, anthropic.APIConnectionError):
        return "Could not reach Anthropic (network problem or timeout). Try again in a moment."
    if isinstance(ex, anthropic.APIStatusError):
        return f"Anthropic returned an error (HTTP {ex.status_code}). Try again in a moment."
    return None


def run_once(pid):
    """Handle everything that is pending for one project. Returns False when there was nothing to do."""
    if pid in _CANCELLED:
        return False
    appmod = _app()
    with appmod.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        if not p or p["assistant"] != "builtin":
            return False
        new_msgs, new_cms = _pending(con, pid)
        if not (new_msgs or new_cms):
            return False
        owner = con.execute("SELECT * FROM users WHERE id=?", (p["owner_id"],)).fetchone()
        key = keys.decrypt(owner["api_key_enc"]) if owner else None
        if not key:
            last = con.execute("SELECT text, author FROM messages WHERE project_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
            if not (last and last["author"] == "system" and last["text"] == NO_KEY_TEXT):
                con.execute("INSERT INTO messages(project_id, author, text, selections, read_by_claude, created) VALUES(?,?,?,?,?,?)",
                            (pid, "system", NO_KEY_TEXT, "[]", 1, time.time()))
            return False
        con.execute("UPDATE messages SET read_by_claude=1 WHERE id IN (%s)" % ",".join(str(m["id"]) for m in new_msgs)) if new_msgs else None
        con.execute("UPDATE comments SET seen_by_claude=1 WHERE id IN (%s)" % ",".join(str(c["id"]) for c in new_cms)) if new_cms else None
        content = build_first_message(con, p, new_msgs, new_cms)
        _PICKED[pid] = ([m["id"] for m in new_msgs], [c["id"] for c in new_cms])
        model = owner["model"] if owner["model"] in auth.MODELS else auth.DEFAULT_MODEL
    set_activity(pid, "Thinking…")
    tot = {"in": 0, "out": 0, "cr": 0, "cw": 0}
    from . import tokens as _tok         # token attribution per version (server/tokens.py)
    _tok.run_started(pid, tot)
    iterations, status = 0, "ok"
    log.info("designer run: user=%s project=%s model=%s", owner["id"], pid, model)
    try:
        client = keys.make_client(key)
        messages = [{"role": "user", "content": content}]
        last_summary = ""
        sim_used = False
        while iterations < (MAX_ITERATIONS_SIM if sim_used else MAX_ITERATIONS):
            iterations += 1
            if pid in _CANCELLED:
                status = "cancelled"
                break
            set_activity(pid, "Thinking…")
            msg = call_model(client, model, messages)
            _usage_add(tot, getattr(msg, "usage", None))
            if pid in _CANCELLED:
                status = "cancelled"
                break
            if msg.stop_reason == "refusal":
                post_chat(pid, "system", "Claude declined this request.")
                status = "refusal"
                break
            for b in msg.content:
                if b.type == "text" and b.text.strip():
                    post_chat(pid, "claude", b.text.strip())
            if msg.stop_reason == "max_tokens":
                post_chat(pid, "system", "Claude's answer was cut off (too long). Ask for a smaller step.")
                status = "max_tokens"
                break
            uses = [b for b in msg.content if b.type == "tool_use"]
            if msg.stop_reason == "pause_turn" or (msg.stop_reason == "tool_use" and uses):
                messages.append({"role": "assistant", "content": msg.content})
                results, asked = [], False
                for b in uses:
                    if pid in _CANCELLED:
                        break
                    sim_used = sim_used or b.name in ("sim_setup", "sim_run", "sim_improve")
                    text, is_err = run_tool(pid, b.name, b.input if isinstance(b.input, dict) else {})
                    if not is_err and b.name in _EVENTS:
                        activity.publish(pid, _EVENTS[b.name], {})
                    last_summary = f"{b.name}: {_trim(text, 160)}"
                    r = {"type": "tool_result", "tool_use_id": b.id, "content": text}
                    if is_err:
                        r["is_error"] = True
                    results.append(r)
                    if b.name == "ask_user" and not is_err:
                        asked = True
                if asked:
                    status = "asked"
                    break                                     # the answer starts the next run
                if pid in _CANCELLED:
                    status = "cancelled"
                    break
                if results:
                    messages.append({"role": "user", "content": results})
                elif msg.stop_reason == "pause_turn":
                    messages.append({"role": "user", "content": [{"type": "text", "text": "Continue."}]})
                continue
            break                                             # end_turn (or anything final)
        else:
            status = "iteration_cap"
            post_chat(pid, "system", f"I stopped after {iterations} steps. Last step: {last_summary or 'none'}. "
                                     "Send a message to let me continue.")
    except Exception as ex:
        status = "error"
        text = error_text(ex)
        if text is None:
            log.exception("designer run failed (project %s)", pid)
            text = "The designer hit an unexpected error. Try again."
        else:
            log.warning("designer run failed (project %s): %s", pid, type(ex).__name__)
        post_chat(pid, "system", text)
    finally:
        try:
            _tok.run_finished(pid, appmod.db)
        except Exception:
            log.exception("token attribution failed")
        try:
            with appmod.db() as con:
                con.execute("""INSERT INTO designer_runs(user_id, project_id, model, iterations, input_tokens, output_tokens,
                               cache_read_tokens, cache_write_tokens, status, created) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (owner["id"], pid, model, iterations, tot["in"], tot["out"], tot["cr"], tot["cw"], status, time.time()))
        except Exception:
            log.exception("could not record designer run")
        with _LOCK:
            if pid in _RUNNING:
                _STATE[pid] = {"state": "idle", "activity": None}
    return True
