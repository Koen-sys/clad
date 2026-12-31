"""The design tools (TOOLS and run_tool) that MCP and other modules share, and the chat's image uploads and the
describe / message routes. No model is called here: every project is answered by the owner's own Claude (contract 26).

Everything that needs the main app (db, builds, measure) is imported lazily from server.app, so this module can be
imported by it without a cycle.
"""
import ast
import asyncio
import json
import logging
import re
import time
import uuid

import jsonschema
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from . import auth, springs

log = logging.getLogger("clad.designer")
router = APIRouter()

MAX_IMAGES = 6
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TEXT = 20000
AUTO_NAME = "Untitled design"

_VEC = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}

# run_tool checks every input against its schema.
TOOLS = [
    {"name": "build_part", "description": "Write the complete part.py source for a part and build it. A new slug creates a new part. "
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
    {"name": "measure", "description": "Exact measurement of the latest version of a part. One ref gives its properties (area, radius, ...), "
                    "two refs give the distance and angle between them (two holes: also the center distance). Refs: face:6, edge:7, vertex:2, point:x,y,z@face:3.",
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
     "description": "Exact measurement on a library component, like `measure`: one ref gives properties, two refs the distance and angle (two holes: also the center distance).",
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
                    "two give distance and angle (two holes: also the center distance). Refs: INSTANCE:face:5, INSTANCE:edge:3, INSTANCE:vertex:2.",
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
    {"name": "spring_set",      # springs.set_flex validates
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
    {"name": "rename_project", "description": "Give the project a name. Only works while it still has its automatic name.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "ask_user", "description": "Ask the user one question in the chat; the answer arrives as a chat message. "
                    "Offer 2 to 6 short options when there are obvious choices (the user can still type any answer). "
                    "Set comment_id when the question is about one edit/comment (it then counts as handled for its batch).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"question": {"type": "string", "description": "One clear, concise question (at most about 400 characters)"},
                                     "options": {"type": "array", "items": {"type": "string"}, "description": "2 to 6 short answer options, optional"},
                                     "comment_id": {"type": "integer", "description": "The comment this is about, optional"},
                                     "part": {"type": "string", "description": "Part slug this is about, optional"}},
                      "required": ["question"]}},
    {"name": "reply_comment", "description": "Reply to a user comment to explain or answer something there. Never resolves it. Questions go through ask_user.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"comment_id": {"type": "integer"}, "text": {"type": "string"}},
                      "required": ["comment_id", "text"]}},
    {"name": "guide_create",
     "description": "Only when the user asks how to assemble something: a step player for those instances, posted as a card in the chat. "
                    "steps = [{text, add:[instance ids placed in this step], move?:{inst, from:[dx,dy,dz] | along:\"inst:4 face:6\" | mate:ID, distance}, "
                    "rotate?:{deg, axis?}, fasteners?:[{inst, tool, torque?}], tools?:[..], note?, camera?:{view, target:[ids]}}]. "
                    "Leave out move and camera: they are worked out from the mates (a move without inst applies to every part of the step). instances = the parts the guide is about "
                    "(or from_message = the message whose selection asked); what they are mounted on is shown with them. Then run guide_check.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"title": {"type": "string"}, "steps": {"type": "array", "items": {"type": "object"}},
                                     "instances": {"type": "array", "items": {"type": "integer"}}, "from_message": {"type": "integer"}},
                      "required": ["title", "steps"]}},
    {"name": "guide_update",
     "description": "Change an assembly guide: title, all steps and/or its instances.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"id": {"type": "integer"}, "title": {"type": "string"},
                                     "steps": {"type": "array", "items": {"type": "object"}},
                                     "instances": {"type": "array", "items": {"type": "integer"}}},
                      "required": ["id"]}},
    {"name": "guide_list", "description": "The project's assembly guides.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {}}},
    {"name": "guide_get", "description": "One assembly guide with its steps.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "guide_check",
     "description": "Per step: does a part collide on its way in, can each fastener be reached by a straight tool. Advisory.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "guide_delete", "description": "Delete an assembly guide and its card.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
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
    """Absolute paths of a message's stored images (service access only: the host session reads them from disk)."""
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


# ------------------------------------------------------------------ routes: generate, messages with images
@router.post("/api/projects/generate", status_code=201)
async def generate(request: Request):
    auth.require_user(request)
    _check_length(request)
    form = await request.form(max_files=MAX_IMAGES + 4, max_fields=20)
    prompt = str(form.get("prompt") or "").strip()
    name = str(form.get("name") or "").strip()[:80]
    uploads = [v for v in form.getlist("image") if hasattr(v, "file")]
    return await asyncio.to_thread(_generate, prompt, name, uploads)


def _generate(prompt, name, uploads):
    """A new project whose first chat message (with the pictures) is the description: the Designer picks it up."""
    appmod = _app()
    if not prompt:
        raise HTTPException(400, "Describe what you want to make")
    if len(prompt) > MAX_TEXT:
        raise HTTPException(400, "The description is too long")
    items = read_images(uploads)
    with appmod.db() as con:
        p = appmod.new_project(con, name or AUTO_NAME)
        if not name:
            con.execute("UPDATE projects SET name_auto=1 WHERE id=?", (p["id"],))
        names = store_images(p["id"], items)
        con.execute("""INSERT INTO messages(project_id, author, text, selections, version_id, read_by_claude, created, images)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (p["id"], "user", prompt, "[]", None, 0, time.time(), json.dumps(names) if names else None))
        return appmod.project_json(con, appmod.project_row(con, p["id"]))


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
        body.author = "user"                          # only the service (host session) may write as claude/system
    elif principal.get("designer"):
        body.author = "claude"                        # contract 39: never in the user's or the system's name
    items = read_images(uploads)
    m = appmod.create_message(ref, body)
    if items:
        with appmod.db() as con:
            names = store_images(m_project_id(con, m["id"]), items)
            con.execute("UPDATE messages SET images=? WHERE id=?", (json.dumps(names), m["id"]))
            m = appmod.message_json(con, con.execute("SELECT * FROM messages WHERE id=?", (m["id"],)).fetchone())
    return m


def m_project_id(con, mid):
    return con.execute("SELECT project_id FROM messages WHERE id=?", (mid,)).fetchone()[0]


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


# ------------------------------------------------------------------ text helpers
def _trim(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n // 2] + "\n... [trimmed] ...\n" + s[-n // 2:]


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
    return "Question posted in the chat; the answer arrives as a chat message.", False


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
    TOOLS[:] = [t for t in TOOLS if t["name"] != "sim_improve"]
    setup = next(t for t in TOOLS if t["name"] == "sim_setup")["input_schema"]["properties"]["vibration"]
    setup["description"] = setup["description"].split(" For sim_improve:")[0]


from .sim import improve as simimprove                                                        # noqa: E402

if not simimprove.ENABLED:
    _without_improve()

_ASM_TOOLS = {   # tool -> (asmtools function, result limit)
    "assembly_list": ("list_instances", 40000),
    "assembly_add": ("add", None),
    "assembly_move": ("move", None),
    "assembly_remove": ("remove", None),
    "assembly_check": ("check", 8000),
    "measure_assembly": ("measure", None),
}


def tool_assembly(pid, name, inp):
    from . import asmtools, mcp_server
    fn, limit = _ASM_TOOLS[name]
    if name == "assembly_move" and all(inp.get(k) is None for k in ("at", "rot")) and not str(inp.get("name") or "").strip():
        return "assembly_move: nothing to change, give at, rot and/or name", True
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
        return tool_build_part(pid, inp)
    if name == "measure":
        return tool_measure(pid, inp)
    if name == "sim_setup":
        from .sim import agent as simagent
        return simagent.setup(_app(), pid, inp)
    if name == "sim_run":
        from .sim import agent as simagent
        wait = inp.get("wait_s")
        return simagent.run_and_wait(_app(), pid, str(inp.get("study") or ""), wait if isinstance(wait, int) and wait > 0 else None)
    if name == "sim_improve":
        from .sim import improve
        if not improve.ENABLED:
            return improve.OFF, True
        study = str(inp.get("study") or "")
        if inp.get("revert"):
            return improve.revert(_app(), pid, study, with_source=True)
        out = improve.step(_app(), pid, study, str(inp.get("note") or ""), wait_s=inp.get("wait_s"))
        return out["text"], out["error"]
    if name == "sim_results":
        from .sim import routes as simroutes
        run = inp.get("run")
        return simroutes.tool_sim_results(_app(), pid, str(inp.get("study") or ""), run if isinstance(run, int) else None,
                                          bool(inp.get("detail")))
    if name in ("library_search", "library_get", "library_measure", "library_add"):   # read and use only (contract 13)
        from . import library
        return {"library_search": library.tool_search, "library_get": library.tool_get,
                "library_measure": library.tool_measure, "library_add": library.tool_add}[name](pid, inp)
    if name in ("mate_list", "mate_add", "mate_update", "mate_remove", "instance_ground"):
        from . import mates
        return mates.run_tool(_app(), pid, name, inp)
    if name == "spring_set":
        return springs.run_tool(_app(), pid, inp)
    if name.startswith("guide_"):
        from . import guides
        return guides.run_tool(_app(), pid, name, inp)
    if name == "rename_project":
        return tool_rename(pid, inp)
    if name == "reply_comment":
        return tool_reply(pid, inp)
    if name == "set_part_groups":
        return tool_set_groups(pid, inp)
    return f"unknown tool {name!r}", True
