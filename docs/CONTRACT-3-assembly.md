# Contract 3: replace build plates with assemblies

What the user said: "Let's remove the build plate idea. I just want to be able to have Claude assemble STEP file parts into one big assembly if needed. Then be able to open each part and tweak it to what it should look like."

Context: Contract 2 (docs/CONTRACT-2-plates.md) added parts, STEP import and plates. **Keep** parts, versions, comments, STEP import (single and multi-solid split) and drag-and-drop. **Remove** plates completely and add an assembly per project.

**Another agent is changing Clad at the same time** (accounts, login, Anthropic API, a new project from a prompt). Read docs/COORDINATION.md first and follow it:
- Only small, targeted Edits in the shared files. Re-read each file right before editing it. Never Write a whole shared file.
- Don't touch auth, login or new-project-dialog code.
- Log in COORDINATION.md before you restart `clad` or change the schema, and read it before you restart.

## 1. Data model

```
Project ─┬─ Parts ── Versions ── Comments
         ├─ Assembly: Instances (part_id, name, tx, ty, tz, rx, ry, rz, visible, idx)
         └─ Messages
```

- **One assembly per project.** It is implicit: the instances table is keyed by project_id.
  - An instance's transform is a translation in mm plus a rotation as XYZ Euler angles in degrees, applied in this order: rotate about X, then Y, then Z, then translate.
  - Store all six numbers. The API also returns the 4×4 matrix.
  - A part may have several instances, for example 4 identical bolts.
  - An instance always shows the part's **latest successful** version.
- **Delete the plates and placements tables.** The startup migration drops them idempotently, after a backup to `~/clad/backup-pre-assembly-<ts>/` (only if plate tables exist).
  - Existing projects with exactly 1 part need no instances. A single-part project simply has no assembly.
  - Where the old placements exist for a multi-part project, create one instance per placed part at the origin with no rotation.
- **Multi-solid STEP import becomes an assembly automatically.** Each solid becomes a part, as now.
  - The part's `part.py` must move the solid so it sits on the bed for review: min Z = 0, centred in XY. The same conventions apply as for script parts.
  - Create an instance whose transform puts the part back at its **original position in the STEP**.
  - The import must not change rotations: only translation, so the instance gets tx/ty/tz and 0 rotation.
  - Result: dropping an assembly STEP shows the assembly exactly as it was designed, and opening a part shows it alone on the bed.
  - A single-solid import into a project that already has parts also gets an instance, at its original STEP position.
  - `split=false` stays possible: one part, no instances.
- The project response gets `assembly: {instances:[...], bbox}` and drops `plates`.

## 2. API

- **Remove** every `/plates` route and `server/plates.py`. Move any helpers you still need (mesh transforms, exports) into `server/assembly.py`.
- **Instances:**
  - `GET /api/projects/{ref}/assembly` returns the instances, each with its matrix, its world bbox (computed from the part's mesh and the transform) and its part's name, slug, version and status.
  - `POST /api/projects/{ref}/assembly/instances` takes `{part, name?, tx..rz?}`.
  - `PATCH` and `DELETE` on `/api/projects/{ref}/assembly/instances/{id}`.
  - `PUT /api/projects/{ref}/assembly` replaces the whole instance list in one transaction. This is for Claude: it writes the assembly as a JSON file.
- **Interference check:** `GET /api/projects/{ref}/assembly/check`.
  - For each pair of instances whose world bboxes overlap, estimate the interference. Sample points inside one mesh, using trimesh `contains` with rtree (already installed), and test them against the other, both ways. Report the approximate volume in mm³ and the overlap bbox. Ignore overlaps under 1 mm³ or so as touching.
  - Also report parts that fail to build, and instances that don't touch any other instance. The latter are "floating" and given as a warning only, with a 0.2 mm bbox gap tolerance.
  - Keep it fast: cap the samples and cache by (version ids, transforms).
- **Export:** `GET /api/projects/{ref}/assembly/export.step` (a STEP assembly: one labelled body per instance, transformed, through a build123d Compound with labels), plus `export.3mf` and `export.stl` (all bodies transformed).
- **Measure in assembly coordinates:** `POST /api/projects/{ref}/assembly/measure` takes the same picks as the part measure, plus `instance` on each pick. It applies the transforms and reuses measure.py. Claude needs it to align parts ("distance from instance 2 face 5 to instance 3 face 1").
- **Assembly-level comments:** a comment made in the assembly view is stored as a normal comment on that part's current version (so it shows up in part view and in `clad comments` as well), with an extra nullable `instance_id` column and the world-space click point.
  - Update `clad inbox` and `clad comments` to show "(in assembly, instance #N <name>)" plus the world point.
  - Snapshots work as before. The snapshot is taken from the assembly view.
- Every import, and every assembly change made by the user, posts a system chat message as now. This is not needed for PUT calls from Claude, but the "Assembly updated (N instances)" message is fine.

## 3. UI

- **A project opens in Assembly view when it has instances, otherwise in Part view of its only part.** Hash routes:
  - `#/<project>` (default as above)
  - `#/<project>/assembly`
  - `#/<project>/part/<slug>` (already exists)
  - old `#/<project>/plate/...` links redirect to `#/<project>`
- **Assembly view:**
  - All visible instances are rendered with their transforms. There is no bed: show a subtle ground grid under the assembly bbox and the axes.
  - Each part gets a distinct, muted colour.
  - **Left panel, instance tree:** name, part, a version badge, and an eye toggle for visibility (persisted with PATCH `visible`).
    - "Isolate" hides all other instances, and "Show all" brings them back.
    - Clicking a row selects the instance (highlight it), and double-clicking opens its part.
  - **Explode slider:** moves instances outward from the assembly centre along their bbox-centre direction. Display only, not saved.
  - **Selection:** clicking a face selects the instance and the face. The comment box works there (assembly-level comments as above).
  - **Section plane and Measure mode** work in assembly view, measuring across instances in world coordinates through the assembly measure endpoint. Reuse the existing code paths with the instance transform instead of copying them.
  - **Transform panel** for the selected instance: numeric x, y, z, rx, ry, rz fields that save on change. The user mostly lets Claude assemble, but small nudges are useful. No 3D gizmo.
  - **Check panel:** the interference results. Clicking one highlights both instances and the overlap box in red.
  - "Export assembly: STEP / 3MF / STL".
  - "Open" on an instance switches to Part view, with the breadcrumb "Project › Assembly › part".
- **Part view:** unchanged. The breadcrumb links back to the assembly when the project has one.
- **Parts list:** keep it in the assembly view's left panel under the tree, with an "Add to assembly" button that creates an instance at the origin (or right next to the assembly bbox).
- **Drop STEP on a project:** import it into this project (multi-solid becomes parts plus instances).
- Remove all plate UI: tabs, bed, bed size, arrange, plate check, plate export, and R/Shift+R rotation.
- Keep the fit-to-screen layout (no page scroll), the style, and the chat panel.

## 4. CLI (bin/clad)

- Remove `clad plates` and `clad plate ...`.
- Add:
  - `clad asm <project>` lists the instances with their transforms and world bboxes.
  - `clad asm <project> add <part> [--at x,y,z] [--rot rx,ry,rz] [--name N]`
  - `clad asm <project> move <inst> [--at ...] [--rot ...]`
  - `clad asm <project> rm <inst>`
  - `clad asm <project> set assembly.json` (PUT; format `[{"part":"slug","name":..,"at":[x,y,z],"rot":[rx,ry,rz]}]`)
  - `clad asm <project> get > assembly.json` (the same format, so Claude can edit it and set it back)
  - `clad asm <project> check`
  - `clad asm <project> export out.step`
  - `clad asm <project> measure 2:face:5 3:face:1` (instance:pick)
- Update CLAUDE.md with a short "Assembling parts" section:
  - Each part is modelled on its own on the bed.
  - The assembly places instances.
  - Use `asm measure` to align faces, and run `asm check` before handing back.
  - To change a part's shape, edit its part.py and `clad build --part`. Instances follow the new version automatically.
  - Also update the README. Remove the plate text from both.

## 5. Tests (report the numbers)

1. **STEP fixtures built with build123d:** a 3-solid assembly with known positions (for example a base plate, a block on top, and a pin through a hole offset at x=40), a single solid, garbage.
2. **Import of the assembly STEP:**
   - 3 parts, each part's bbox min z = 0 and centred in XY
   - 3 instances whose world bboxes match the original solid positions within 0.01 mm
   - export.step re-imports with 3 solids at the original positions
3. **API:** instances CRUD, PUT replace, interference check, assembly measure, assembly comment.
   - check finds a deliberate 5 mm overlap with roughly the right volume, and gives 0 interference for the original assembly when the parts only touch
   - assembly measure gives a known distance between two instances
   - the assembly comment shows in the part's comments with its instance
4. **Migration** on a copy of the live data (port 8812, with copies of data and work under the scratchpad):
   - plates are gone and l-bracket-demo (single part) still opens in Part view with v1, v2 and its chat
   - `auto-onderdeel` stays intact
   - running it twice is idempotent
5. **CLI:** every new `asm` command once, and `asm get` → edit → `asm set` round-trip.
6. **Headless browser** (runner as in Contract 2 section 6; scripts `$S/p2_test.py` and `api_test.py` are references):
   - drop the assembly STEP on home → assembly view with 3 instances
   - toggle visibility, isolate, explode slider, select a face and comment, nudge a transform field (server value changed)
   - the check panel shows an overlap after nudging
   - measure across instances
   - open a part, then go back via the breadcrumb
   - single-part project opens in part view
   - no console errors apart from deliberate failed uploads, no page scroll at 1280×720 and 1920×1080
   - screenshots in `$S/p3_*.png`. Look at them yourself.
7. Run `node --check web/app.js`, with node at `$S/nodeenv/bin/node`.

Go live only when all of these pass: read COORDINATION.md, log the restart there, back up, run `systemctl --user restart clad`, then verify the live data.

## 6. Report back (under 400 words)

Files changed, test numbers, deviations and why, known limitations, and the screenshot paths.
