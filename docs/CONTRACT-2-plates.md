# Contract 2: STEP import, drag-and-drop, multiple parts and build plates

What the user asked for: "I want to be able to import step files and drag and drop them into projects. Projects can have multiple build plates."

Read `~/clad/CLAUDE.md`, `~/clad/README.md` and the current code (server/app.py, worker.py, anchors.py, measure.py, web/*, bin/clad) before you start.

## 1. New data model

```
Project ─┬─ Parts ── Versions ── Comments (+anchors, replies)   (comments stay per version, as now)
         ├─ Plates ── Placements (part_id, x, y, rot_z)
         └─ Messages (chat stays per project)
```

- **Part:** id, project_id, slug (unique within its project), name, kind (`script` | `imported`), created, idx (order).
  - Work dir: `work/<project-slug>/<part-slug>/part.py`.
  - Build output: `data/projects/<pid>/parts/<part_id>/v<n>/`.
- **Imported part:** store the uploaded file as `source.step` in the part work dir. Generate `part.py`:
  ```python
  from pathlib import Path
  from build123d import *
  part = import_step(Path(__file__).parent / "source.step")
  ```
  Then build v1 through the normal worker pipeline. Versions, comments, anchors, checks, measure and exports therefore all work unchanged, and Claude can later edit `part.py` to modify the imported shape with booleans, fillets and so on.
  - If `part.py` needs to reference `source.step`, the worker must run with the part work dir as cwd, or `__file__` must be set. Check that runpy gives `__file__`.
- **Multi-solid STEP:** split it into one part per solid by default (named `<file>-1`, `<file>-2` and so on). Each generated part.py selects its solid with `import_step(...).solids()[i]`. The split is optional: an API param `split` (default true) and `clad import --no-split`.
- **Plate:** id, project_id, name ("Plate 1", ...), idx, bed_x, bed_y, bed_z.
  - The bed size defaults to the current printer build volume. Read the default the worker uses, `[220, 220, 250]`, and reuse it. Don't invent a second default.
  - Every project always has at least 1 plate. "Plate 1" is created together with the project.
- **Placement:** id, plate_id, part_id, x, y (mm, the centre of the part's XY footprint on the bed; the bed origin is its front-left corner), rot_z (degrees).
  - The part is always dropped onto the bed: its min Z is 0.
  - A part may be placed more than once, on one plate or on several.
  - A placement always uses the part's **latest successful** version.
- **Migration** (must be automatic and idempotent, run at startup):
  - The existing schema has projects with versions directly. Each existing project becomes a project with ONE part:
    - slug = project slug, name = project name, kind `script`
    - keeps all its versions, comments, anchors and replies
  - Move `work/<slug>/part.py` (and any other files there) into `work/<slug>/<slug>/`, and `data/projects/<pid>/v*` into `data/projects/<pid>/parts/<part_id>/`. Snapshots move along with them or keep working.
  - Create Plate 1 with that part placed in the bed centre.
  - **Back up** `data/` and `work/` to `~/clad/backup-pre-plates-<timestamp>/` before migrating the live data.
  - The live project `l-bracket-demo` (v1, v2, chat messages) must survive intact.

## 2. API (keep old endpoints working)

- **Old project-level endpoints** (`/api/projects/{ref}/versions...`, `/comments`, `/mesh`, `/files`, `/measure`, `/thumbnail`, `/last_failed` and so on) keep working. They resolve to the project's **default part**: the first part.
  - VM Manager calls `GET /api/projects`, `GET /api/projects/{slug}` (uses `.thumbnail`) and `/api/presence`. Those must keep their shape. Adding fields is fine.
- **New part-scoped equivalents** under `/api/projects/{ref}/parts/{part}/...`, where `{part}` is the id or slug.
  - Implement them once and make the old routes call into them. Don't duplicate code.
- `GET /api/projects/{ref}` adds `parts: [...]` (each with latest version info, mesh bbox and status) and `plates: [...]` (each with placements).
- **Import:**
  - `POST /api/projects/{ref}/import` (multipart: `file`, optional `name`, `split`, `plate_id`). It accepts `.step` and `.stp`, case-insensitive.
    - Max 100 MB.
    - Sanitize the filename. Never use it as a path.
    - The import and the first build run in the existing sandboxed subprocess (RLIMIT, timeout).
    - Response: the created parts, and their placements if `plate_id` was given. The new parts are auto-placed in free space on that plate.
    - On failure, return a clear error, for example "not a valid STEP file", "no solids found" or "build timed out", and leave no half-created parts behind.
  - `POST /api/projects/import` (multipart: `file`, optional `name`) creates a new project named after the file (slugified, made unique), imports into it and places on Plate 1.
  - Add a system chat message "Imported <file> as part <slug> (N faces)" so the resident Claude sees it. Messages already work as events for `clad wait`, so check that `clad wait` wakes up on it.
- **Parts:** `GET/POST /api/projects/{ref}/parts`, where POST creates an empty script part with a placeholder part.py (a 20 mm cube). PATCH to rename. DELETE also removes its placements.
- **Plates:** `GET/POST /api/projects/{ref}/plates`, plus `PATCH/DELETE /api/projects/{ref}/plates/{id}` to rename, resize the bed or delete. A project's last plate can't be deleted.
- **Placements:**
  - `POST /api/projects/{ref}/plates/{id}/placements` (part, optional x, y, rot_z; without x/y it auto-places in free space)
  - `PATCH` and `DELETE` on `.../placements/{pid}`
- **Arrange:** `POST /api/projects/{ref}/plates/{id}/arrange` uses simple shelf packing of the rotated XY footprints with a 5 mm gap. It may change rot_z by 90° if that helps the fit.
- **Plate check:** `GET /api/projects/{ref}/plates/{id}/check` returns per placement:
  - `out_of_bounds`, comparing the rotated footprint with the bed
  - `too_tall` (Z > bed_z)
  - `overlaps: [placement ids]`, a 2D convex-hull intersection of the rotated XY projections using numpy and SAT (no new dependencies)
  - `build_failed`, when the part has no successful version
- **Plate export:** `GET /api/projects/{ref}/plates/{id}/export.3mf` and `export.stl` contain all placements transformed into position. Use trimesh from the parts' latest part.stl, or build123d.

## 3. UI (web/)

- **Home:**
  - Dragging a `.step`/`.stp` file anywhere on the home page shows a full-window drop overlay ("Drop STEP to create a new project"). Dropping it calls `POST /api/projects/import`, shows progress or a spinner, then opens the new project.
  - An "Import STEP" button with a file picker does the same.
  - Several files dropped at once create one project with all of them as parts.
- **Project view: two modes, Plate view and Part view.**
  - **Plate view** (the default when a project opens):
    - Plate tabs (Plate 1, Plate 2, ..., `+`) with rename via double-click and delete via a small ×.
    - The bed is drawn as a rectangle with a 10 mm grid and an origin marker, sized from bed_x/bed_y. There is a faint bed_z volume outline.
    - All placements are rendered from each part's mesh (the latest version).
    - Clicking selects a placement (highlight it). Dragging moves it on the bed: raycast onto the z=0 plane and save on mouseup with PATCH.
    - Rotation: `R` or the buttons rotate 90°, and Shift+R rotates 15°.
    - `Del` removes the placement from the plate.
    - "Arrange" button.
    - Check results: tint out-of-bounds, overlapping or too-tall placements red and list the problems in the side panel.
    - "Export plate (3MF / STL)" links.
    - A **Parts list** panel: every part with a thumbnail or icon, its name, its kind badge (imported / script), its status, the number of placements, "Add to plate" and "Open".
    - Double-clicking a part on the bed, or "Open", switches to Part view.
  - **Part view:** the existing viewer, unchanged in behaviour: selection modes, sections, measure, comments, versions, checks and exports, scoped to that part.
    - A breadcrumb "Project › Plate 1 › part-name" with a way back to the plate.
    - The chat panel stays available in both modes. It is per project.
  - **Dropping STEP files onto the project view** (either mode) imports them into this project and places them on the current plate. An overlay says "Drop STEP to add to <plate>".
  - **URL hash:** `#/<project>` → plate view of the first plate; `#/<project>/plate/<id>`; `#/<project>/part/<slug>`. Old `#/<project>` links must still work.
  - **Layout:** keep the fit-to-screen layout (no page scroll; only lists and chat scroll). Keep the visual style of the existing UI.

## 4. CLI (bin/clad)

- `clad parts <project>`
- `clad import <project|-> <file.step...> [--name N] [--plate ID] [--no-split]`, where `-` creates a new project from the file name
- `clad part new <project> <name>`
- `clad plates <project>`
- `clad plate <project> new [name]`
- `clad plate <project> <id> add <part> [--x --y --rot]`
- `clad plate <project> <id> arrange`
- `clad plate <project> <id> check`
- `clad plate <project> <id> export out.3mf`
- **Part-scoped commands** (`build`, `comments`, `reply`, `status`, `report`, `source`, `failed`, `measure`) gain `--part <slug>`. Without it they use the only part, or error out with the list of parts if there are several. The exception is `build`, which, when `--part` is omitted, uses the part whose `part.py` path was given.
- `clad source` must print the part's work dir path so Claude knows which part.py to edit.
- Update the CLAUDE.md live-mode instructions and the README for parts, plates and imports.

## 5. Constraints

- No new system packages. New pip packages only if really needed: add them to requirements.txt pinned, and install them with `~/.local/bin/uv pip install --python ~/clad/.venv/bin/python ...`. Check how the venv is laid out first.
- The Docker bundle (Dockerfile, docker-compose.yml) must still be valid. Imported files live under the data volume, or under `work/` if that is a volume too, so check docker-compose.yml.
- Keep the security level: upload size limit, sanitized names, no path traversal, and the build runs in the subprocess with limits.
- **Develop and test against a COPY**: copy data/ and work/ to the scratchpad and run a second uvicorn on port **8811** with `CLAD_DATA` (and the work dir env, if there is one; add one if needed) pointing at the copy.
  - The systemd unit `~/.config/systemd/user/clad.service` shows the env vars needed, including `LD_LIBRARY_PATH=~/clad/syslibs/...`.
  - Only when everything passes: back up, restart the live service (`systemctl --user restart clad`) and confirm that the live migration worked.

## 6. Tests you must run and report

1. **Test STEP files** generated with build123d: a single solid (for example a box with a hole), a STEP with 3 separate solids, an inch-unit STEP if build123d can write one (otherwise skip it), a garbage file renamed `.step`, and a 0-byte file.
2. **API:**
   - import single, import multi (split into 3 parts), and no-split; garbage and empty files give clean errors with no leftovers
   - new-project import
   - plate CRUD; placements; arrange (no overlaps afterwards and everything in bounds); check detects a deliberate overlap and an out-of-bounds part; export.3mf loads back in trimesh with the right number of bodies
   - the old endpoints still work for l-bracket-demo
3. **Migration** on the copy: l-bracket-demo keeps v1, v2, comments and messages, and gets Plate 1 with 1 placement. Run startup twice to check it is idempotent.
4. **CLI:** run every new command once.
5. **Headless browser** (Playwright, already set up). Runner pattern:
   ```
   S=/tmp/claude-1000/-home-adminusr/9cec211a-7fd1-4c32-b0f2-e96606d8de3e/scratchpad
   FONTCONFIG_FILE=$S/chlibs/fonts.conf LD_LIBRARY_PATH=$S/chlibs/root/usr/lib/x86_64-linux-gnu PLAYWRIGHT_BROWSERS_PATH=$S/pw $S/nodeenv/bin/python test.py
   ```
   Launch with `chromium.launch(chromium_sandbox=False, args=["--no-sandbox","--use-angle=swiftshader","--enable-unsafe-swiftshader"])`. See `$S/layout_test.py` for an example.
   - Drop a STEP onto home: dispatch dragenter/drop with a DataTransfer built in the page, or use `set_input_files` on the picker.
   - Drop onto a project; switch plates; move a placement by mouse drag and check that the server position changed; rotate; arrange; open a part and go back; add a comment in part view.
   - There must be no console errors and no page scroll at 1280×720 and 1920×1080.
   - Save screenshots to `$S/p2_*.png`.
6. **Syntax check** with `$S/nodeenv/bin/node --check web/app.js`, if node is there; otherwise skip it.

## 7. Report back (short)

What changed (by file), the test results, any deviations from this contract and why, and known limitations.
