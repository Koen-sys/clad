# Contract 35: the viewer gives memory back

User, 2026-12-26: Clad takes too much RAM. Measured (headless Chromium, software GL): empty 114 MB, desktop-cnc assembly
636 MB, and still 640 MB after going back to the start page. JS heap 35 MB plus 123 MB of typed arrays, both unchanged after leaving.

## 1. Release on leaving
- `AGEO` in `web/app.js` (assembly geometry cache) only grows. After an assembly is shown, drop every entry its current
  instances do not use (older versions, other spring lengths, other projects). On the start page or in another project,
  drop everything of the old project, including `asmRecs`, highlights, the part view's mesh and whatever else refers to it.
- One loaded geometry is stored under two keys (`geoKey` and `mesh_key`) and shared by several instances: never dispose
  what a live record still uses. Dispose GPU buffers (geo, edge, edge2, the detail levels in `edges.js`) and drop JS references.
- A load still running when the user leaves must not put its result back or draw into the next project.
- A failed load must not stay cached.
- Within one project, switching between assembly and part and back stays as fast as now (no new downloads).
## 2. No duplicate copies
- `meshload.js` already returns typed arrays; do not copy them again (`new Float32Array(mesh.positions)` and the like) when they already have the right
  type. The JSON fallback has plain arrays and still needs converting; then let the plain arrays go. First check that nobody
  writes to the shared arrays (bvh.js reordering an index, threads.js, colours).
- `edge` and `edge2` hold the same segments: drop `edge` if nothing uses it. Look for other plain duplicates in the assembly and part view.
## Limits
- No visible change: picking, measuring, section, lasso, edges, threads, highlight, comments, printlist and print-together act the same.
- No server or API change, no new dependency. Keep the diff small. Leave the other windows (sim, gen, render, print, library) alone, except for a shared helper.
## Proof
Before/after with the same script: assembly open, back on the start page, assembly again, three rounds of leaving and returning (memory must level off).
