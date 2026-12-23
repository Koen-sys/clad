# Contract 16: section profile with wall thickness, and lasso selection

Finishes phase 2. Work ONLY in the worktree `~/clad-phase2` (branch `phase2-section-lasso`). `~/clad` is LIVE and serves
its web files directly: do not edit anything there, except appending log lines to `~/clad/docs/COORDINATION.md`
(gitignored, so not in the worktree). Do not commit, push, or restart the live service. The manager reviews and deploys.

User decisions that bind this work: dark-only UI in the existing palette; no extra toolbar buttons; no floating section
chip or pop-up (both were removed on request); no UI to attach the section plane to a comment. Client-side only: no server,
schema or dependency changes. Use the vendored three.js.

## A. Section profile
New module `web/sectionprofile.js` with pure geometry functions (no DOM, separately testable) plus the drawing code.
1. **Slice.** Cut the displayed mesh(es) with the section plane into segments, and chain them into closed loops in plane 2D
   coordinates. Handle vertices/edges/coplanar triangles lying exactly on the plane, holes, several bodies, and open or broken
   meshes (draw what chains; never hang or throw). In assembly, slice each visible instance separately with its world matrix.
   Preview the slice live while dragging the plane, throttled to animation frames; if one slice takes > 30 ms, slice on release
   instead. Cache the result until plane, geometry, instance transform or visibility changes. No work when section is off.
2. **In the 3D view:** draw the cut outline on the section plane, legible against the red cap.
3. **Thickness at the pointer.** With section on and the pointer over cut material (ray/plane hit inside the loops, and not hidden
   behind kept geometry), draw a thin dimension line across the wall there and prepend `wall 2.4 mm` to the existing `#tip`.
   Hover highlight and click behaviour stay exactly as they are. Not while measuring or dragging a gizmo.
   Definition: take the nearest boundary point q of the same body, go from q along the inward normal through the material to the
   first opposite boundary; thickness is that chord. Holes are boundaries. Touching instances are separate walls.
4. **2D profile panel.** A `Section profile` block in the LEFT SIDEBAR, present only while section is on, in Part and Assembly views.
   - SVG or canvas drawing of the profile, filled with even-odd holes, fitted, equal scale on both axes, in a stable orientation
     (for an axis-aligned plane, horizontal/vertical are world axes, labelled). Wheel zooms, drag pans, double-click fits.
   - Hover shows the same wall thickness and dimension line; mirror the position in the 3D view if simple.
   - Under it: overall width x height, cut area, and `thinnest wall`, marked in the drawing.
     Thinnest wall: sample the boundary densely (cap the total), use the definition above, and count only opposite boundaries whose
     normal is within 30 degrees of antiparallel, so corners, chamfers and fillets do not give false near-zero values. Show `-` when
     nothing qualifies.
   - The values come from the display mesh: exact on flat walls, approximate on curves. Say so in the panel's title attribute.
   - Plane misses the part: the panel says `The plane does not cut the part`.

## B. Lasso selection
New module `web/lasso.js`.
1. **Gesture.** SolidWorks navigation mode: a left-drag (> 6 px) draws a freehand lasso. In Part view it may start anywhere; in
   Assembly only on empty space, since dragging an instance moves it. In trackpad mode left-drag already rotates, so there the key
   **L** arms one lasso drag (L also works in SolidWorks mode, and then may start on an instance). Crosshair while armed. Esc
   cancels an armed or running lasso without clearing the selection. Never starts while measuring, on a gizmo, during snip, or
   while a dialog is open. The click that ends a drag must not also select or clear.
2. **What it selects**, by the current mode: Face, Edge, Vertex: items that are visible from the camera and lie entirely inside the
   lasso (test tessellated outlines, not just centres). Part: in Assembly, visible instances entirely inside; in Part view, the part.
   Point: no lasso. Respect the section cut and hidden instances with the existing visibility helpers.
   Test occlusion on a few representative points per item and keep a release under about 300 ms on the largest live project.
3. **Selection rules** match clicking: replaces the selection, Shift adds; keep the `section` entries. Shift keeps everything already selected,
   of any type and instance. In Assembly, one lasso takes Face/Edge/Vertex picks from one instance: when Shift adds, the first
   already selected instance among the enclosed items, otherwise the instance with the most enclosed items. (The edit tray's lasso adds from all.)
   Selections must have the same shape as those from `pick()` (faces need a `point` ON the visible surface), so comments, anchors,
   chat attachments and the edit tray work. With the edit tray open and adding, the lasso adds to it (never removes).
   Cap at 40 items with a toast stating how many were left out. Empty lasso: clear unless Shift, as a click on nothing does.
   Fold long selections in the chips row if 40 chips would break the layout.
4. Update the navigation help in `web/nav.js` (both modes) and `#hint`, briefly.

## Tests
- **Limit: each test may be run at most 20 times** while working on this task (a full-suite run counts as one run of every test).
  Iterate on single tests. If something still fails after 20 runs, stop and report it.
- Geometry: test the pure functions with known answers: hollow box with 2.4 mm walls, tube, plate with holes, solid with filleted and
  chamfered corners (no false thin wall), tilted plane, plane exactly on a face, two bodies. Lasso polygon tests too.
- Browser (Playwright if already available here; look at tests/browser_sim2.py and how earlier screenshots were made): both views,
  dragging the plane, panel hover, lasso in every mode, Shift, Esc, trackpad mode, edit tray, creating a comment from a lasso, and
  that click-select, gizmo drag, instance drag, measure and snip still work. No console errors.
  Screenshots in `~/clad-phase2/docs/screens/phase2-*.png`.
- Run the independent test files at the same time where memory allows (VM has 5 GB RAM), but sandbox tests alone (they flake when
  another pytest runs). Full pytest once at the end, with the env from contract 14's Rules section.
- Test server on port **8832**, with a COPY of the live data (use sqlite's backup for clad.db), its own CLAD_DATA and a clean
  shutdown afterwards. Stop only processes you started. The interpreter is `~/clad/.venv/bin/python`; symlink ignored folders
  such as syslibs if needed. Never write to `~/clad/data` or the live server on 8801.

## Also
- Add a short feature description to README.md and adjust its phase 2 line.
- Questions about this work go in the report to the manager; do not post in any live Clad project.
- Report: files changed, test results with real output, timing on the largest project, screenshots, known gaps.
