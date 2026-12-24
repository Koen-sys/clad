# Contract 23: Print window (replaces the 3MF export button)

Goal: from a part or an assembly to a sliced Bambu Lab project with the cleanest layer lines that a reasonable print time allows.
The user picks a printer and says what material everything is; Clad and Claude choose orientation, plates and slicer settings.
Lab evidence and reference code: `~/clad-slicer-lab/{prof,job,exp}.py` (preset flattening, a working headless slice). Read them first.

## Facts measured in the lab (Bambu Studio 02.09.02.65, headless, no display)
- A slice takes 3-5 s and about 300 MB. Exit code + `result.json` (`error_string`, `sliced_plates[]`: `main_predication` s, `total_predication`,
  `filaments[].total_used_g`, `objects[].bbox` {x,y,z,width,depth,height}, `feature_type_times`, `warning_message`). `prediction` is estimated time.
- Presets must be flattened: `inherits` chain plus `include` templates. Preset names differ per printer: select by `compatible_printers`, never by string building
  (H2D has no "0.12mm High Quality", only "Fine"; X1E shares X1C filaments).
- `--load-assemble-list` works with one filament. Two filaments on separate plates in one job FAIL ("grouping result does not cover filament 1"), and
  `print_params` / `height_ranges` per object appear to be ignored. So **one job = one material + one process preset**; a job may have several plates.
- glfw errors in the log (no thumbnails) are harmless. A part that doesn't fit gives -21 (arrange failed): check sizes before slicing.
- "floating regions ... enable support" in `warning_message` = supports are needed.
- Hidden features can print fast at no visible cost. Screen bracket, X1C, PLA: 0.20 Standard 2.26 h; 0.16 HQ 4.43 h; 0.12 HQ 5.60 h; 0.12 HQ with the *Standard*
  preset's `inner_wall_speed, sparse_infill_speed, internal_solid_infill_speed, gap_infill_speed, default_acceleration, travel_speed` 4.55 h with the same outer wall time (131 min).

## Recipe (rule engine, `server/print/recipe.py`)
1. Base = the printer's "High Quality" preset at that layer height, else Fine/Balanced/Optimal/Standard. Take the six hidden-feature keys above from the printer's 0.20 Standard.
   Never speed up: outer wall, top surface, overhang, bridge, first layer, outer wall acceleration.
2. Seam `back` or `aligned`; supports only when needed after orientation (tree, sensible interface); brim only for tall/small-footprint parts or warping materials.
3. Layer heights for a 0.4 nozzle: slice 0.08, 0.12, 0.16, 0.20 with the recipe plus plain 0.20 Standard as the reference. **Recommended = the finest whose total time is
   <= 2.2x the reference** (constant, documented). All candidates stay selectable in the window with their time. Other nozzles: the heights their presets have.
   Reuse results by content hash (geometry, transforms, printer, material, settings, slicer version).
4. Material rules: use the filament preset's own temperatures and speeds; warn for ABS/ASA/PA/PC on open printers (A1, A1 mini, P1P, A2L), for abrasive CF/GF filaments (hardened nozzle),
   TPU in the AMS. Never invent temperatures.
## Orientation (`orient.py`)
Candidates: the six axis poses of the part exactly (as modelled first) plus the larger flat faces of its convex hull down. Must fit the bed.

First a geometric score for every candidate: stair-stepping on shallow slopes (strongest term, it is what the user sees as layer lines), supported overhang area, **support volume** (under each overhang down to the part below or the bed, sampled), bed contact, stability, height. Poses resting on an edge or a few points (less than 200 mm2 or 2 % of the surface on the bed) rank after all the others.

When the best pose needs supports and they are not small (>= 30 cm3 estimated), **the slicer decides**: the part is sliced alone at Standard 0.20 in up to 4 different poses that rest on a face, and for parts up to 120 mm the chosen pose also with normal instead of tree supports. Cost of a pose = filament g + 25 g per printing hour. Rule, in this order:
1. A pose that rests on an edge or points is out (if any pose rests on a face).
2. A pose whose stair-stepping area is above 1.5x the cleanest measured pose + 2000 mm2 is out, however cheap.
3. The cheapest wins, unless a pose costing at most 15 % more has clearly fewer steps (below the cheapest's / 1.25 - 2000 mm2).

Trials are cached by content. `orientations[part].candidates[].measured` = `{filament_g, support_g, time_s, support}` or null; `terms` also has `support_cm3`, `support_on_part_mm2`. The reason sentence says what the measurement showed. Same part = same orientation for all copies. Use the exact mesh (`springs.instance_dir`), never the lighter viewer mesh.

Support settings: supports estimated >= 200 cm3 get `support_base_pattern_spacing` 5 (measured on a closed base quarter: 462 -> 303 g of support); build plate only when no overhang stands over the part. Support filament is read from the G-code: `filament_support_g` per plate, material total and totals; above 25 % of the filament the warnings say "About N g of this is supports."

## What gets printed
Assembly: each part once with quantity = number of instances. Default excluded, but shown and switchable: `library` parts, springs, and slugs starting with `ref-` ("bought part").
Hidden instances count as normal. Single part (`part=slug`): that part, quantity editable. Quantities 0-99. A part larger than the bed in every orientation: a clear per-part problem, the rest still slices.

## Slicer install
`tools/install_slicer.sh [target]`: downloads the pinned AppImage (Ubuntu 24.04 build), checks the sha256 (7a94fed5e851157dd6ec18877a7657dd6d6407284c592736d3144555ed5bc04c), extracts it, puts
only the shared libraries it needs (ldd closure, no sudo, `apt-get download`) next to it; default target `~/clad/slicer` (gitignored). For the build reuse
`~/clad-slicer-lab/dl` and `/libs` instead of downloading again. Env `CLAD_SLICER` (dir), `CLAD_SLICE_TIMEOUT` (300), `CLAD_SLICE_MEM_MB` (2048), `CLAD_SLICE_PARALLEL` (2).
Dockerfile: same script or apt packages; also docker-compose.yml and README with the Portainer steps. Without a slicer Clad runs normally and the print window says what is missing.
Slices run under the existing sandbox (see how `server/sim` runs ccx): no network, rw only the job dir, memory and time caps, inside `heavy.slot`.
**Security:** agent/user setting overrides go through an allowlist of keys with types and ranges (layer height, walls, infill density/pattern, speeds, supports, brim, seam, ironing, ...).
Never `post_process`, any `*_gcode`, paths, or unknown keys. Part names never reach a file name or command line unsanitised.

## Data (additive tables, created on start)
`print_prefs(project_id, part_id, material, include, qty)`; `print_jobs(id, project_id, part_id null, status queued|slicing|ready|failed|cancelled, printer, nozzle, config json, result json,
review, review_note, created, ...)`. Files in `data/projects/<id>/prints/<job>/`. Cascade with the project (`projectdelete.py`, like renders); keep the newest 10 jobs per project; restart resumes or fails cleanly.

## API (all under `/api/projects/{ref}/` so `auth.py` covers ownership)
- `GET /api/print-status` -> `{ok, message, version, printers: [{model, nozzles: ["0.2",...], bed: [x,y,z], enclosed}], materials: [{key, name, printed}]}`. Printers and the materials offered for one
  come from the preset files; `GET /api/print-materials?printer=&nozzle=` -> the filament presets usable there, grouped `{type, name, id}`.
- `GET prints/setup[?part=slug]` -> `{parts: [{part, name, group, qty, include, why_excluded, material, size}]}` (material null = never answered).
- `PUT prints/setup` `{parts: [{part, material, include, qty}]}`.
- `POST prints` `{part?, printer, nozzle, materials_confirmed: true}` -> job. **400 when an included part has no material or `materials_confirmed` is not true.**
- `GET prints`, `GET prints/{id}` -> `{id, status, progress: {done, total, text}, printer, nozzle, problems: [], warnings: [], options: [{key, layer_height, label, time_s, filament_g, recommended}],
  chosen, plates: [{n, material, time_s, filament_g, filament_m, objects: [{part, name, matrix (4x4, part mesh -> plate mm), bbox, reason}], settings: [{label, value, why}]}], totals, summary, review: none|waiting|done, review_note}`
- `POST prints/{id}/choose {option}`; `POST prints/{id}/cancel`; `GET prints/{id}/mesh/{part}` (compact binary STL); `GET prints/{id}/file` (.3mf, or a zip when there are several jobs/materials; 409 unless ready).
- The old `assembly/export.3mf` route and `part.3mf` files stay (CLI, compatibility); only the buttons go.

Changes made while building (server):
- One slicer run per plate (lower memory, cached per plate); the download is a second, unsliced run with all plates of a material, so Studio slices it on the user's computer.
- Parts that need supports get their own plates; in the download supports are switched on per object. Parts beyond 120 mm get normal supports (tree supports of such parts take minutes per plate to calculate); smaller ones tree supports unless the measured trial shows normal ones are cheaper.
- While `status` is `slicing`, `options`, `plates` and `totals` fill in as soon as the Standard reference and the likely recommendation (0.12) are sliced; no file until `ready`. An option that equals the Standard reference is not listed twice.
- `PUT prints/setup?part=slug` (also: a list naming one part of a several-part project) keeps the single-part quantity apart from the assembly's and leaves `include` alone.
- Defaults `CLAD_SLICE_TIMEOUT` 900 (per plate and quality), `CLAD_SLICE_MEM_MB` 3072; a plate that runs out of memory is tried once more with no other slicer beside it and `CLAD_SLICE_MEM_RETRY_MB` 4608.

Exact answer shapes: `server/print/sample_{status,materials,setup,job}.json`. Details fixed there:
- A material **id** is the filament preset's name without the printer suffix (`Bambu PLA Basic`), so a saved answer survives a printer change. `print-materials` answers a plain list sorted by type.
  `print-status.materials` lists all ids known; `printed: true` = already used in a ready job (offer first).
- Setup parts also carry `instances`. `PUT` takes `material: null` to forget an answer.
- Job: `printer` is the model name; also `bed`, `enclosed`, `part`, `materials: [{key,name,type,parts}]`, `parts_changed`, `file: {name, zip}` (null unless ready), `error`, `created`.
  `plates[].material` = `{key,name,type}`; `plates[].warnings`; `objects[]` also has `copy` (0-based); `matrix` is row-major nested; `bbox` = `{min,max,size}` in plate mm (plate origin = front left corner).
  `totals.materials[]` has time/g/m per material. `options[].key` is what `choose` takes; `"standard"` is the reference.
- `choose` answers the job (status `slicing` while it re-slices, unless cached). `cancel` answers `{cancelled}`.

## Claude's review
The rule engine answers first, so the window never waits on a model. For projects whose assistant is `resident` and connected, a ready job sets `review: waiting` and wakes `clad wait` with one `print` event.
Claude reads `clad print show PROJECT JOB` (compact: parts, size, orientation candidates with scores, options, settings, warnings, plate picture path when available), may change things with
`clad print set PROJECT JOB [--part SLUG --orient N] [--material M] [--layer 0.12] [--set key=value ...] --why "..."` (re-slices, new result replaces the job's, old kept if slicing fails) and ends with
`clad print done PROJECT JOB "one or two sentences"`. Also `clad print PROJECT [--part S] --printer P --nozzle 0.4 --material all=PLA`, `clad print list`, `-o file`. After 5 min without `done` the review ends quietly.
Other assistants (`builtin`, `own`): `review: none` in this version. The download is never blocked by a review.

## Window (`web/print.html|js|css`, `web/printentry.js`), style and code patterns of the render window
- Entry: in `renderAsmExport` (web/app.js) the 3MF link becomes a **Print** button, first in the row; the part view's 3MF download becomes Print too. Opens `/print.html#/<slug>[/<part>]` in its own window. STEP and STL stay.
- Step 1 "What is it made of?": printer (remembered in localStorage) + nozzle; one material for everything, then "Some parts use another material" opens the list by group with material, quantity and include
  per part. Nothing is preselected the first time; later visits show the saved answer and still ask to confirm. Excluded bought parts sit in a collapsed line. Main button "Prepare print".
- Step 2: 3D view of the print bed(s) with the parts on them (three.js, real bed size, plate tabs when several), beside it: total time, filament in g and m, per plate and per material; quality options with their
  time; short list "What was chosen and why"; warnings; Claude's review line ("Claude is checking the settings", then the note). Main button "Download for Bambu Studio" and a one-line hint: open it, check the filament, print.
  Changing material or printer goes back to step 1 with the answers kept.
- States: slicer missing, slicing with progress, failed with the reason and Retry, part too big, nothing to print, job from an older version of the parts ("The parts have changed" + Prepare again).
- Plain language, no jargon without explanation, light text amounts, keyboard and phone usable. Escape every name.
- Every slicer's cap is also limited to its share of the memory free at that moment minus `CLAD_SLICE_MEM_RESERVE_MB` (768); the second try gets all of it. A plate that needs more fails for that quality only.
