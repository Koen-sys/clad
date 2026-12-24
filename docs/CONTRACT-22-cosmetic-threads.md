# Contract 22: cosmetic threads

User request (2026-12-24): "When a thread has to show in clad, I want to make it look like a thread just not in 3D.
Just like cosmetic threads in SolidWorks." So: the geometry stays a plain cylinder; the viewer draws a thread look on it.

## Part code (worker side, new module server/threads_runtime.py, injected like `library` and `flex`)
`cosmetic_thread(size, at=(0,0,0), dir=(0,0,1), length=None, pitch=None, starts=1, left=False)`
- `size`: "M5", "M5x0.8", "Tr8x2" (pitch, not lead) or a nominal diameter in mm (then `pitch` is required). ISO coarse pitches for M1.6..M24 built in;
  an explicit `pitch` wins. Lead = starts * pitch (Tr8x8 four-start leadscrew: `cosmetic_thread("Tr8x2", starts=4, ...)`).
- `at`: a point on the axis where the thread starts, `dir`: direction it runs, both in the final part's coordinates.
  `length` None = the whole length of the matching faces.
- Returns nothing and never changes the shape. May be called any number of times. Bad input: a readable ValueError.
- After the build the worker finds the matching faces: cylinders coaxial with (at, dir), overlapping the length, radius between
  0.75 and 1.05 times the nominal radius (holes are modelled at tapping size or at nominal size). Internal/external comes from the face's
  `concave`. No match = build error naming the thread and the nearest coaxial cylinder's diameter, if any.
- Each matched face's metadata in mesh.json gets `thread`: {label ("M5x0.8", "Tr8x2, 4 starts", " LH" when left), d, pitch, starts, left, internal,
  origin, dir, from, to} (from/to along dir from origin, clipped to the face). Parts without threads: mesh.json identical to today.
  It must travel through view.bin.gz unchanged (no format change).

## Viewer (new module web/threads.js; part view and assembly view)
- Threaded faces look like a shaded thread: ridges and roots that follow a true helix with the right pitch, number of starts and hand,
  reacting to the light as the camera turns. Computed in the fragment shader from the object-space position (normal perturbation plus
  slightly darker roots), not a bitmap and not extra geometry, so it stays sharp when zoomed in.
- No moire: when a pitch covers only a few device pixels the effect fades smoothly into an even, slightly darker tone.
- Limited to from..to; a thin line marks where the thread ends when that is not already an edge of the part.
- Keeps working: part colours, hover/selection/comment visuals, section cut and its cap, x-ray/hidden instances, explode, drag, version reload,
  the working-on glow, comment snapshots, on-demand rendering. Picking still picks the plain face. Geometry and materials are disposed.
- Parts without threads: no new objects, no shader change, no cost.
- Describing a selected threaded face (UI, and what the agents get from `clad measure` / inbox if the text comes from the same metadata) names the thread.

## Unchanged on purpose
STEP/STL/3MF exports, print checks, volume, measuring, interference, mates and simulations use the plain cylinder.
Rendered images (contract 21), the simulation window and thumbnails stay plain in this contract.

## Library and guidance
- `cosmetic_thread` in the seed scripts screw.py and nut.py (and other seeds with a real thread). Installed revisions are not touched.
- One short paragraph in CLAUDE.md, one bullet each in the designer SYSTEM_PROMPT and the MCP instructions: show threads with cosmetic_thread(),
  model real thread geometry only when the user wants to print or export the thread.

## Tests
tests/test_threads.py (parser, matching, no match, internal/external, multi-start, slotted cylinder, unthreaded part unchanged, geometry unchanged,
view.bin round trip) and tests/browser_threads.py (screenshots of part and assembly view: near, far, section, selected; no console errors).
