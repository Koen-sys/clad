# Clad: plan

**Clad** is a web app where Claude designs 3D-printable parts and a person reviews them by
pointing at the model itself: faces, edges, points, regions and cross-sections, each with a
comment. Later it adds generative design (the person marks loads and supports, and a
solver grows the optimal shape) and runs on each person's own Claude.

*Plan v1, 2026-12-19*

*Status, 2026-12-22:* phases 1, 2 and 4 are done, and phase 3 is in progress. The text below is the
original plan. Main deviations: the viewer is a custom three.js one, print checks and the printer
profile were removed from the UI, both the MCP server and a built-in designer were built, and
resolving comments stays with the user. See `README.md` for the current state.

---

## 1. Core idea

```
 ┌──────────┐  part.py (build123d)  ┌──────────────┐  STEP + mesh + face map  ┌─────────────┐
 │  Claude  │ ────────────────────▶ │ Clad server  │ ───────────────────────▶ │  Browser    │
 │          │ ◀──────────────────── │ (Python)     │ ◀─────────────────────── │  viewer     │
 └──────────┘  comments + snapshots └──────────────┘  picks, sections, notes  └─────────────┘
```

- **Parts are code, not meshes.** Claude writes build123d (Python CAD on the OpenCascade
  kernel). Each face is a real face, such as a plane, cylinder or fillet with exact
  dimensions, so there's something meaningful to select. The output is exact STEP plus
  print-ready STL/3MF.
- **Comments are anchored by geometry**, not only by face ID. Face IDs change when the model
  is rebuilt (the "topological naming problem"), so each comment also stores:
  - the 3D click point and surface normal
  - the face type (plane, cylinder, ...) and key dimensions (radius, area)
  - the face's center point and bounding box
  - the camera view
  - a screenshot with the selection highlighted

  After a rebuild, Clad re-attaches each comment to the closest matching face. If none
  matches well, the comment is flagged *geometry changed*.
- **Claude never edits by hand in the viewer.** The person comments and Claude changes the
  code. This keeps Clad a review tool rather than a CAD editor, which keeps the scope
  manageable.

## 2. Selection and comment types

| Type | How the person makes it | What Claude receives |
|---|---|---|
| **Face** | Click | Face type, dimensions, normal, center, area, screenshot |
| **Edge** | Click (edge mode) | Line/circle/spline, length, radius, endpoints |
| **Point** | Click on a vertex or any surface point | XYZ, the face it lies on |
| **Region** | Lasso or box-select, or shift-click several faces | List of faces, combined bounding box |
| **Section** | Drag a clipping plane (X/Y/Z or custom); comment on the cut | Plane origin and normal, 2D cut profile (SVG), wall thicknesses at the cut |
| **General** | Comment with no selection | Text plus camera view |

Each comment has a status: `open → addressed (Claude) → resolved (person) / reopened`.

## 3. 3D-printing focus (phase 1 scope)

- **Printer profile:** build volume, nozzle diameter, layer height, material (PLA/PETG/ABS/TPU).
- **Printability checks** that run on every build and appear as automatic comments:
  - fits the build volume
  - watertight / manifold mesh
  - minimum wall thickness (at least about 2× nozzle diameter)
  - overhangs past 45° (heat-map overlay)
  - tiny features below printer resolution
  - holes that may need a clearance offset (+0.2 mm)
- **Exports:** STL, 3MF (with units), STEP. A print-orientation suggestion follows later.

## 4. Architecture

| Part | Choice | Why |
|---|---|---|
| CAD kernel | **build123d** (OCP/OpenCascade) in a Python venv | Best-documented Python CAD library, and slightly better AI results than CadQuery |
| Viewer | **three-cad-viewer** (three.js, MIT) | Already has face/edge/vertex picking, clipping planes and measuring |
| Tessellation | `ocp_tessellate` / ocp_viewer `face_ids` helpers | Maps viewer IDs to build123d faces |
| Backend | FastAPI + SQLite | Projects, versions, comments, snapshots |
| Build sandbox | Run each `part.py` in a subprocess with time and memory limits | AI-written code shouldn't be able to hang or crash the server |
| Claude interface (now) | `clad` CLI on the VM: `clad comments`, `clad build`, `clad resolve` | Works with Claude Code today |
| Deployment | Regular app on **:8801** (default) plus a Portainer stack | Follows the standing rule |

**Data model:** Project → Version (part.py, STEP, STL, mesh, build log, printability report) →
Comment (anchor, text, snapshot, status, version it was made on, version that addressed it).

## 5. Phases

### Phase 1: review loop (MVP)
- Upload or build a part, view it, and pick faces, edges and points.
- Comment panel with 3D pins, snapshots, and an open/resolved status.
- `clad` CLI so Claude reads comments with screenshots and publishes new versions.
- Printability checks plus STL/3MF/STEP download.
- **Done when:** the person comments on a part, Claude fixes it, and v2 shows the comments
  as resolved and still attached to the right faces.

### Phase 2: sections, regions and versions
- Clipping-plane sections with a 2D profile and wall-thickness readout.
- Lasso/box region selection.
- Version timeline, side-by-side or overlay diff (added and removed material in color).
- Re-anchoring comments across versions, with a "geometry changed" flag.

### Phase 3: generative design
See section 6.

### Phase 4: bring your own Claude
See section 7.

## 6. Generative design (phase 3)

**Workflow**
1. Claude builds a **design space**: a rough envelope of where material may go, plus
   **keep** regions (mounting holes, contact faces) and **keep-out** regions (bolt access,
   clearance volumes).
2. The person marks boundary conditions in the same viewer, using new selection types:
   - **Fixed support** on a face (bolted, glued)
   - **Load**: force (N) on a face or point, with a direction arrow, and multiple load cases
   - **Pressure, torque or thrust** (thrust is a force with a direction on a mount face)
   - **Weight**: gravity on the part or a point mass (for example a motor of 0.4 kg at a point)
3. Settings: material (from the printer profile), target mass or volume fraction, safety
   factor, minimum member size (at least the nozzle width), print direction (for overhang
   control).
4. A **solver** computes the optimal material layout. The result is converted to a smooth
   mesh, then STL.
5. **Check:** an FEA run on the result (stress and displacement heat-map, safety factor), shown
   in the viewer.
6. Optionally, Claude **re-models** the organic result as clean parametric build123d code
   when the person wants editable CAD.

**"Some other model that's good at generative design"**: in practice this is a physics solver
(topology optimization), not a language model. Neural generative-design models are still
research quality, while solvers are exact. Clad defines a **solver plug-in interface**
(input: design space, conditions and settings; output: density field or mesh), so engines
can be swapped:

| Engine | Type | Notes |
|---|---|---|
| **Clad's own SIMP solver** | Part of Clad, 3D SIMP, Python | First engine, in progress. Supports keep and keep-out regions |
| **TOF3D** | Open source (MIT), 3D, GPU | Much faster, but needs a GPU. This VM has none |
| CalculiX / scikit-fem | Open source FEA | For the verification step (stress and safety factor) |
| Fusion / nTop / Altair (later) | Commercial | Cloud generative design. Their APIs are limited, so integrate only if needed |
| AI surrogate models (later) | Research | Pluggable once something production-grade exists |

**Hardware reality:** this VM has 12 CPUs, 5.3 GB RAM and no GPU. CPU topology optimization
is feasible at moderate resolution, roughly 100k–300k voxels, taking minutes per run. That's
enough for brackets and mounts. Bigger parts need more RAM or a GPU host. Solver jobs run in
a background queue with live progress.

## 7. Bring your own Claude (phase 4)

There are two complementary routes:

**A. Clad as an MCP server (the person's own Claude app).** Clad exposes tools such as
`list_comments`, `get_snapshot`, `build_part`, `resolve_comment` and `run_optimization`. Anyone
connects it to *their own* Claude Code or Claude Desktop, and their own subscription does the
work. This is the most direct reading of "runs with a user's own Claude application", and it
generalizes the phase 1 `clad` CLI.

**B. Built-in chat using the Claude API (the person's own API key).** A chat panel inside Clad.
The person enters their Anthropic API key in settings (stored encrypted on their own
instance, never shared). Technical choices:
- Python `anthropic` SDK, model `claude-opus-5-5` with adaptive thinking.
- Streaming responses.
- Screenshots of the selected faces are sent as images. Claude uses vision to see exactly
  what was clicked.
- Tools the model can call: `write_part_code`, `build`, `read_comments`, `resolve_comment`.
- The agent loop runs either through the Messages API tool runner or through Managed
  Agents with custom tools. Builds always run locally on the Clad server, which holds the
  CAD kernel.

**Recommendation:** build A first. It costs nothing extra and reuses the CLI tools. Add B
for people who want everything inside one page.

## 8. Risks

| Risk | Mitigation |
|---|---|
| Face IDs change between versions | Geometric anchors plus matching, and a "geometry changed" flag (section 1) |
| AI-written code hangs or crashes | Subprocess sandbox with timeouts and memory limits |
| OCP wheels vs Python 3.13 | Check at setup. Fall back to a pinned Python with `uv` if needed |
| Topology optimization too slow on CPU | Coarse-to-fine resolution, background jobs, optional GPU solver later |
| Scope creep toward a full CAD editor | Hard rule: the person comments, Claude edits code |

## 9. Next step

Start phase 1:
1. Set up the venv with build123d and check OCP on Python 3.13.
2. Viewer with picking.
3. Comment storage with geometric anchors.
4. `clad` CLI.
5. Printability checks.
6. Portainer bundle.

Test part: a parametric mounting bracket.

---
**Sources:**
- [three-cad-viewer](https://github.com/bernhard-42/three-cad-viewer)
- [ocp_viewer changelog (face_ids)](https://github.com/bernhard-42/ocp_viewer/blob/main/CHANGELOG.md)
- [build123d selectors](https://build123d.readthedocs.io/en/latest/tutorial_selectors.html)
- [build123d #1454](https://github.com/gumyr/build123d/issues/1454)
- [TOF3D](https://arxiv.org/html/2611.12027v1)
- [CADDesigner](https://arxiv.org/html/2508.01031v5)
- [CADGenBench](https://digg.com/ai/rqpb2baa)
