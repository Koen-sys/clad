# Contract 19: generative design (phase 3)

The user marks supports and loads on a design space; a solver computes where material is needed; the result becomes a smooth, watertight
mesh with a stress check, shown in the viewer and exported as STL. Claude can set up, run and read all of it, and re-model the result as
build123d code. Source: PLAN.md section 6. Reuses contracts 11 and 12 (`server/sim/`).

Work copy: `~/clad-generative` (test port 8835, fresh data dir). `.baseline/` holds the live files at the time of the copy: diff against it.

## 1. Engine
Clad's own SIMP solver (`simp`): regular hexahedral grid, active cells only, matrix-free conjugate gradients with a Galerkin multigrid
preconditioner, several load cases, numpy and scipy only. The prototype ran 102k cells with 2 load cases at about 0.8 s/iteration in 0.6 GB.
It is the only engine. PyTopo3D (named in PLAN.md) was tested and rejected: 2.2 GB at 28k cells, no result in 50 s at 57k, one load case,
640 MB+ of extra libraries. With no second engine to compare against, validation against theory (section 11) is required and its error
figures are reported.

New dependency: `manifold3d` (4 MB, no dependencies): guaranteed-manifold level sets, exact booleans, slices.

## 2. Units and frame
mm, N, MPa, kg for point masses, **N·m for torque** in every config, API, CLI and UI (N·mm only inside the solver). Everything is in the
design part's own coordinate frame. Region parts are used in that same frame (Claude models them around the design space).

## 3. Study config (`gen_studies.config`, JSON)
```
design:   {part: slug, version: "latest" | version id}
regions:  [{id, name, kind: "keep"|"keepout", source: "part"|"faces",
            part, version                         (source part: the whole solid)
            version_id, faces: [selection...],    (source faces: anchored like sim BCs)
            thickness: mm                         (keep, faces: depth of the solid layer behind the faces)
            clearance: mm, length: mm}]           (keepout, faces: see 4)
supports: [{id, name, version_id, faces: [selection...]}]                       fixed, shared by all load cases
cases:    [{id, name, weight: 0..100 (default 1), loads: [load...]}]            1 to 8
load:     {id, name, kind, version_id, faces, ...}
   force     magnitude N, dir {mode: normal_in|normal_out|vector, vec}          (also used for thrust)
   pressure  magnitude MPa (positive pushes into the part)
   torque    magnitude N·m, axis {mode: auto|vector, vec, point}                (auto: axis of a cylinder/circular face; else face normal
                                                                                 through the face centre)
   mass      kg, point [x,y,z] (centre of gravity), dir vec (default -Z), g factor (default 1)   weight + its moment, carried by the faces
   weight    dir vec, g factor: the part's own weight; no faces
settings: {material: {sim material spec},
           target: {mode: "fraction"|"mass", fraction: 0.05..0.9, mass_g},
           safety_factor: 2.0, auto_adjust: true,
           min_member: mm | null (null = the larger of 3 cells and 2 x the printer's nozzle),
           pad: mm | null (automatic keep layer behind support and load faces; null = the larger of 1.25 cells and 2 x the nozzle,
                never above min_member; 0 = off),
           print_dir: null | "+X".."-Z" (build direction for overhang control),
           quality: "draft"|"normal"|"fine" (about 25k / 90k / 220k active cells), cell: mm | null (overrides quality),
           max_iter: 10..300 (default 80)}
```
Anchors, `face_ids` + `version_id` input, re-matching after a rebuild and the weak/lost rules are those of contract 11
(`server/anchors.py`, and `_fp`, `_num`, `_vec`, `resolve_body_version` in `server/sim/store.py`: import them, don't copy them).

## 4. Pipeline (one run)
Statuses: `queued, preparing, optimizing, smoothing, checking, done, failed, cancelled`.
1. **Prepare.** Voxelise the design space from its tessellation (parity rays along one axis), cell centres inside = active. Keep regions and
   pads are solid; the automatic pad behind a flat face is also widened within the face's plane by its own depth (rounded corners,
   clipped to the design space, never into a keep-out), so that it carries over a fillet that starts at the face's edge. Keep-out cells are inactive; keep-out wins over pads and face-based keeps, and an explicit overlap between a keep part and
   a keep-out part is an error. Face-based keep-out on a hole (concave cylinder): a coaxial cylinder of radius + clearance over the
   hole's length extended by `length` on both sides (bolt and tool access). On a flat face: the face extruded outward by `length`.
   Loads become nodal forces on the grid nodes nearest the face, with exact force and moment resultants (area-weighted traction plus
   a linear correction). Self-weight in the optimisation is the target mass spread evenly; the check uses the real shape.
   Refuse with a clear message: no support; no load; a load or support with no active cells; a region that disconnects loads from
   supports; solid cells above the volume target; more cells than the memory estimate allows; min_member below 2 cells (warn below 3).
2. **Optimise.** Weighted sum of the compliances over the cases, density filter from min_member, Heaviside projection with continuation,
   optional overhang filter (45 degrees, layer by layer along print_dir, with adjoint sensitivities). Stops when converged or at max_iter.
3. **Smooth.** Threshold to the volume target (a volume fraction or mass is one of the exact design space less the keep-outs;
   for an optimised two-phase density the cut is never above 0.7, because a leaner one strips half a cell off every free face, so
   the volume may then stay a little above the target); keep only the body connected to the supports (it must reach every load: otherwise fail and
   say which load). The density is extended past the design boundary, turned into a level set with manifold3d, joined with the exact keep
   solids and pads, intersected with the exact design space, and the keep-outs are subtracted. So faces and holes at the interfaces
   are exact, not stair-stepped. Output: one watertight manifold body.
4. **Check** every load case on the final mesh:
   - first choice **CalculiX** on C3D10 tetrahedra: simplify the surface in steps (0.1, 0.2, 0.4 cell), mesh with gmsh, accept only a
     mesh with enough quality (99 % of minSICN above 0.05, no inverted element) and a volume within 1 %;
   - otherwise **voxel FEA** with the `simp` engine's solver on the final body, labelled `approximate`. It always works:
     a cube cut by the surface has its share of the stiffness (cubes with less than 10 % are left out); the elements carry Wilson's
     incompatible modes (no shear locking); stresses are taken at the cube corners and averaged over the cubes that share the node;
     a node with less than one cube's worth of material around it takes its neighbours' stress. The safety factor is divided by
     `safety_margin` 1.25 and a note says so. CalculiX is the reference where the two differ.
   - **Thin places (voxel):** cubes are made fine enough for the thinnest wall (two across it), but no finer than the nozzle
     width nor than 250,000 cubes (at 2560 MB). If walls thinner than two cubes still carry a quarter of the peak stress, the case
     has `reliable: false` and `safety_factor: null`, and so has the run: "Parts of the shape are too thin for this check: no
     safety factor."
   - **Wall thickness (both methods):** `min_wall_mm` and `min_wall_point`: the thinnest place, over at least 1 mm2 of surface,
     (the smallest thickness that a whole 1 mm2 patch of samples is at or below), measured across the mean of the two faces,
     between faces within 26 degrees of parallel (wedges at sharp edges are not walls); null if there is none. A printed design
     with a wall under 2 x nozzle (at the two decimals it is said in) gets a warning, not a failure.
   (Measured: gmsh rejects some of these surfaces, so the check must not depend on it.)
   Results per case: von Mises, displacement, reaction check, safety factor (strength x knock-down / max stress, as in sim), hotspots.
   Overall: worst case, mass, volume fraction, `meets_target` (false when there is no safety factor).
   A hotspot's `where` is `surface`, `support`, `load`, or (ccx) `inside` or `inside, at a closed cavity`. The summary's maxima
   are also set on the nearest vertex of the drawn surface, so the picture's legend agrees with the table.
   CalculiX is used when `tetcheck.ccx_check` and the ccx binary are there. A `GenError` or `RunError` from it removes the failed attempt's
   `results.json` and case files, logs the reason, adds one note and checks with voxels; cancel passes through.
   **A support the shape does not reach** does not fail the voxel check: it is left out with a note ("Support 'Wall' holds nothing: the
   shape does not reach it."). The check fails only when no support is reached.
   **What the user marked and the shape lost** is a warning of the run, listed first and printed by `clad gen results` ahead of
   anything its length limit could cut: a support face the finished shape does not reach ("the support 'Wall' is not held: ..." or
   "... only partly held: ... face:3 ...") and a pad or keep region dropped with a loose island ("the pad behind support 'Wall' was
   dropped as a loose island: ...").
5. **auto_adjust**: when the safety factor is below target or there is none, raise the volume fraction (at most 3 laps in total, up to 0.9) and repeat 2-4,
   starting from the previous density. The best lap is the result; the summary lists every lap with its `method`. Never lower the fraction
   by itself.
   - **Feasibility:** when lap 1 misses, the full design space (minus keep-outs; keeps are inside it) is checked with the method lap 1 used.
     If it also misses: stop, unless it is at least 1.25 times stronger than lap 1, then one last lap at 0.9. The summary has
     `full_design_safety_factor`, `full_design_method` and, when it misses, a plain note (also first in `warnings`).
   - If it passes, the next fraction is interpolated between the measured points (at least +0.05, at most 0.9).
   - **Safety factors are only compared within one method, never scaled by a ratio.** Where methods differ (ccx fell back for one of the
     bodies) every ccx body in the comparison is also checked with voxels, for the comparison only; the reported figures stay as they are.
     If the laps differ in method they are ranked by the voxel figures and a note says so.
   - Ranking: laps that meet the target (lightest first), then laps that miss it (highest factor first), then laps without a
     factor (fullest first). Without a factor the next lap is 1.25 times fuller.

Everything numeric runs through `sandbox.run()` as `server.gen.worker <rundir>` (no network, rw only in the run dir); ccx through
`sim.sandbox_glue`. Env: `CLAD_GEN_MEM_MB` (default 2560), `CLAD_GEN_TIMEOUT` (default 1800 s per stage), `CLAD_GEN_MAX_CELLS`
(default 300000), `CLAD_GEN_THREADS` (default 4).
**One heavy solve at a time server-wide**: simulation runs and generative runs share one lock (`server/heavy.py`); while waiting, a run
stays `queued` and can be cancelled.

## 5. Solver interface (`server/gen/engines/__init__.py`)
```python
@dataclass
class Case:    name: str; weight: float; nodes: np.ndarray  # (K,3) int grid node indices
               forces: np.ndarray                           # (K,3) N
@dataclass
class Problem: active: np.ndarray   # bool [x,y,z]: cells that may hold material (solid cells included)
               solid: np.ndarray    # bool [x,y,z]: always material (subset of active)
               fixed: np.ndarray    # bool [x+1,y+1,z+1]: clamped nodes
               cases: list[Case]
               h: float; origin: np.ndarray   # cell size (mm), corner of cell 0,0,0
               E: float; nu: float
               volfrac: float       # material volume / volume of the active cells (solid counted)
               rmin: float          # filter radius, mm
               build_dir: str | None; max_iter: int; start: np.ndarray | None   # start = density of an earlier lap
@dataclass
class Outcome: density: np.ndarray  # float32 [x,y,z], 0..1, physical (projected) density
               iterations: int; converged: bool; compliance: list[float]; info: dict
class Engine:  name; label; caps = {"multi_load": bool, "overhang": bool, "max_cells": int}
               def available(self) -> tuple[bool, str]
               def estimate_mb(self, problem_or_cells) -> int
               def optimize(self, p: Problem, progress: Callable[[dict], None]) -> Outcome
# progress dict: iteration, max_iter, compliance, volume, change, density (array, may be None)
def get_engine() -> Engine
```
`simp` also exposes its FEA for the voxel check: `fea.solve(active, E_cells, fixed, cases, h, nu, tol) -> (u per case, info)` and
`fea.cell_stress(...)`.

## 6. Files (new code in `server/gen/`, `web/gen.*`)
| File | Content |
|---|---|
| `server/heavy.py` | the shared lock |
| `server/gen/voxel.py` | tessellation to cells, regions, pads, face loads to nodal forces |
| `server/gen/engines/{__init__,simp,fea}.py` | interface, optimiser, multigrid FEA |
| `server/gen/surface.py` | density to the final manifold body, STL, slices |
| `server/gen/check.py` | `run_check`: CalculiX or voxel, the fallback, the voxel check itself, results |
| `server/gen/tetcheck.py` | the CalculiX check: tetrahedron mesh, deck, solve, results (`ccx_check`), sandboxed stages of its own |
| `server/gen/bodies.py` | sandboxed jobs on whole bodies: full design space / re-modelled part to a checkable mesh, face matching, sections |
| `server/gen/worker.py` | sandboxed entry point: optimise, voxel check, body, match, sections; progress lines |
| `server/gen/{store,runner,routes,agent}.py` | tables, config, queue, REST, compact text for Claude |
| `web/gen.html, gen.js, gen.css, genentry.js` | the generative window and its entry in the main app |

Run dir `data/projects/<pid>/gens/<study>/runs/<n>/`. Input: `job.json`, `design.npz` (vertices, triangles, face id per triangle),
`region_<k>.npz`. Kept after the run: `result.stl`, `result.npz` (V, T, face id of the design space per triangle or -1), `density.npz`,
`preview.bin`, `results.json`, `case_<i>.bin`, `sections/<hash>.json` (cache, at most 20). Worker stdout: `P {json}` = progress, `ERROR: text` = readable failure, other lines = log.
- `preview.bin` (live shape, written atomically about every 2 s at most): little-endian `u32 V, u32 T, f32[3V], u32[3T]`.
- `case_<i>.bin`: the same layout as sim's `surface.bin` (positions, displacement, von Mises, |u|, indices, face, body).

Tables (additive, idempotent), same shape as `sim_studies` and `sim_runs`:
`gen_studies(id, project_id, name, config, created, updated)` and
`gen_runs(id, study_id, project_id, n, status, snapshot, log, progress, timings, summary, error, created, started, finished, kind)`.
`kind` (added with ALTER TABLE) is `design` or `verify`. Pruning never removes the newest finished design run.
Deleting a project, design part or study cancels its runs and removes rows and files. At most 10 runs are kept per study.

## 7. REST (`/api/gens/{id}` gets the same owner rule as `/api/sims/{id}` in `auth.authorize`; test that others get 404)
```
GET  /api/gen-status                         engine {name, label, available, message, caps}, limits, ccx available
GET  /api/projects/{ref}/gens                list      POST: create {name?, part?, config?}
POST /api/projects/{ref}/gens/setup          one-call setup {spec} (what the CLI uses)
GET|PATCH|DELETE /api/gens/{id}              PATCH: name, or any top-level config key
POST /api/gens/{id}/duplicate | /run
GET  /api/gens/{id}/runs[/{n}]               run: status, progress {iteration, max_iter, compliance[], volume, change, lap, eta_s}, summary, log
POST /api/gens/{id}/runs/{n}/cancel          DELETE /api/gens/{id}/runs/{n}
GET  /api/gens/{id}/runs/{n}/preview | /stl | /results | /case/{i}
GET  /api/gens/{id}/runs/{n}/sections?axis=z&at=5,10,15 | &count=8     closed outlines in mm (see 9)
GET  /api/gens/{id}/brief?run=&detail=       compact text for Claude
POST /api/gens/{id}/verify {part, version? (id or "latest"), version_num?}   202: a run of kind "verify" (see 7b)
```
`GET /api/gens/{id}` returns `config`, `design_info` (mesh url, version, changed since the last run), per region/support/load
`status` (exact|moved|weak|lost|empty) and `face_ids` on the current version, `estimate` {cells, cell_mm, memory_mb, min_member_mm},
`problems` [text], `last_run` and `last_done` (design runs only) and `last_verify` (the newest verify run, or null).
Runs carry `kind` and `verify` ({part, part_name, version_id, version_num} or null); `full_design_safety_factor` is among the brief
figures of a run.

### 7a. Sections
`?axis=x|y|z` with `at=` (1 to 50 positions, comma separated) or `count=` (1 to 50 even cuts, default 8). Only for a finished run (409),
400 for a bad request. Computed sandboxed, cached per run, not behind the heavy lock.
```
{"axis": "x", "u": "y", "v": "z",            u, v: the two other axes in x,y,z order
 "range": [lo, hi],                          the shape's extent along the axis
 "sections": [{"at", "area",                 area: outers minus holes, mm2
               "outlines": [{"hole": bool, "area", "centroid": [u, v], "points": [[u, v], ...]}]}]}
```

### 7b. Verify
Checks an existing part with the study's **current** supports, loads and material. The part must be in the design space's coordinates.
- **Face matching** is by geometry, never by face id: each supported or loaded design face is sampled, and a sample counts when the part
  has surface within 0.25 mm of it facing within 30 degrees of the same way. A face with less than half its area found refuses the run
  (409, naming the support or load, the face and the share found).
- Loads are built from the design faces, so their force and moment are those of the design run.
- The run has the usual results, case files, STL, preview, sections and brief. The summary has `kind: "verify"`, `verify`,
  `design_run` {n, mass_g, safety_factor, meets_target, method} of the newest finished design run (or null) and
  `comparison` {method, design_run, this, recomputed}: both safety factors by one method. When the two runs used different methods,
  both bodies are checked with voxels for it (`recomputed: true`; a figure is null if that check failed).
- A verify run never replaces the design result (`last_run`, `last_done`, the default of `brief`, `results` and `sections`).

## 8. The generative window (`gen.html#/<project>/<study>`)
Its own window, like sim. Reuses `nav.js`, `icons.js`, `style.css` and `sim.css` (dark only, peach accent, Exo 2, outline icons). No light
theme. Any rule needed in both goes to `gen.css` under `.genpage`; `sim.js` is not edited.
- **Left:** Design space (part, version, material), Regions (+ Keep, + Keep-out: pick faces, or choose a part), Supports, Load cases (tabs or
  a list; loads inside a case: + Force, + Pressure, + Torque, + Mass, own weight), Settings (target as fraction or mass, safety factor,
  smallest member, print direction, quality), Runs.
- **Centre:** Setup (design space with coloured faces and arrow, torque and mass glyphs; keep and keep-out regions translucent),
  **Live** while running (the preview mesh inside a faint outline of the design space) and Result (shape; colour by von Mises or displacement
  per load case; deform slider; design-space outline; probe).
- **Right:** progress (stage, iteration, small compliance curve, time left), then the result card: mass and saving against the full design
  space, safety factor per case with target met or not, max deflection, print notes, whether the check is approximate, laps; Download STL.
- Unready studies say what is missing (`problems`), and Run stays disabled until then.
- Main app entry: `genentry.js`, a "Generative design" section in Part view under Simulations. One script tag in `index.html`; `app.js` is
  not touched.

## 9. For Claude
CLI (documented in CLAUDE.md, compact output):
```
clad gen list PROJECT
clad gen new|set PROJECT [STUDY] --part SLUG [--name N] [--material PLA] [--fix "face:6,face:7"]
         [--case NAME[:WEIGHT]] [--force "face:9 200N -Z"] [--pressure "face:3 0.5MPa"] [--torque "face:4 2Nm [axis x,y,z]"]
         [--mass "face:2 0.4kg at 10,0,55"] [--weight -Z]          loads belong to the last --case before them
         [--keep part:SLUG | "face:3 4mm"] [--keepout part:SLUG | "face:8 clearance 2 length 20"]
         [--fraction 0.3 | --mass-target 45g] [--sf 2] [--member 3] [--print-dir +Z] [--quality draft|normal|fine]
clad gen show|run|results|cancel PROJECT STUDY [--wait] [--run N] [--json]
clad gen stl PROJECT STUDY [-o FILE]
clad gen sections PROJECT STUDY --axis z [--at 5,10 | --count 8] [--run N] [--json]
clad gen verify PROJECT STUDY --part SLUG [--version N] [--wait]
```
Faces can also come from what the user pointed at: `comment:N`, as in `clad sim`.
**Re-modelling loop:** results → sections along one or two axes (outlines simplified to 0.2 mm, usable as `Polyline`, with area and
centroid) → build123d part in the same frame → `clad build` → `clad gen verify` → compare mass and safety factor.
Generative runs start only when the user asks. **No built-in designer tools and no MCP tools in this contract** (the designer's strict tools
already exceed the API's optional-parameter limit, contracts 17 and 18 are still settling): the manager gets a proposal instead.

## 10. Stages
1. **Bracket end to end, no UI:** voxel, `simp` (one or more cases), surface, voxel check, worker, store, runner, routes, `clad gen new/run/
   results/stl`. Acceptance: the L-bracket example, wall holes fixed, 200 N on the shelf, watertight STL and a safety factor.
2. **Viewer:** setup, live, result.
3. **Complete the physics:** ccx check, torque/mass/weight, regions from parts and faces, overhang, auto_adjust.
4. **Claude:** sections, verify, brief, docs. Docker bundle, README, CLAUDE.md, COORDINATION.md.

## 11. Tests (`tests/test_gen_*.py`; each test at most 20 runs per task)
- FEA against theory, error figures reported: uniaxial patch test; cantilever tip deflection against Timoshenko theory at 3 mesh sizes
  (within 5 % at 8+ cells of height); bending stress against My/I; torsion of a square bar; PCG against a direct solve of an independently
  assembled matrix (relative error below 1e-3) on uniform and high-contrast densities; force and moment resultants of every load kind.
- Optimiser: a case with a known optimal layout; volume target met within 1 %; solid stays solid, inactive stays empty; a mirrored problem gives a mirrored result; two
  opposite cases beat the one-case design on the second case; sensitivities against finite differences (with and without overhang);
  overhang result has no unsupported cells beyond 45 degrees at threshold.
- Surface: watertight, one body, hole radius and flat faces exact to 0.01 mm, nothing in keep-outs, volume within 5 % of the target.
- Check: a plain beam as "result": ccx and voxel against theory (10 % for voxel, away from the clamp); reactions balance loads;
  forced tet failure falls back and says `approximate`.
- API: owner isolation, anchors after a rebuild, queue shared with sim, cancel in every stage, restart marks runs failed, clean-up, CLI.
- Browser (Playwright, `docs/screens/gen-*.png`): create, pick faces, two cases, run with live preview, results, STL download, reopen.
- The existing suite stays green.

## 12. Internal interfaces (fixed, so the modules can be built in parallel)
Arrays are indexed `[x, y, z]`; node arrays have one more entry per axis; positions are `origin + index * h` for nodes.
```python
# job.json (written by runner.py, read by worker.py). Load fields are those of section 3, `faces` = plain face ids of the design part.
{"design": "design.npz", "faces": "faces.json",          # npz: V float64 (n,3), T int32 (m,3), F int32 (m) face id; faces.json = mesh.json["faces"]
 "regions": [{"id","name","kind","source":"part","file":"region_0.npz"} | {"id","name","kind","source":"faces","faces":[..],"thickness"|"clearance","length"}],
 "supports": [{"id","name","faces":[..]}], "cases": [{"id","name","weight","loads":[..]}],
 "material": {resolved sim material}, "settings": {section 3 with every null resolved except `cell`},
 "target_cells": 90000, "max_cells": 300000, "mem_mb": 2560, "threads": 4}

# server/gen/voxel.py
class GenError(Exception)                                                        # readable message for the user
def voxelize(V, T, origin, h, shape) -> bool[x,y,z]                              # cell centres inside the closed mesh
def choose_cell(V, T, target_cells, cell=None) -> (h, origin, shape)             # one empty cell of margin on every side
def face_nodal_forces(V, T, F, faces, load, faces_info, points, tris) -> F (n,3) # traction on triangles -> forces at `points`
def distribute(points, weights, force, moment, about) -> (n,3)                   # exact force and moment resultants
def resultant(load, V, T, F, faces_info, mass_g=None) -> (force N, moment N·mm, about point)
def build_problem(job, rundir) -> (Problem, meta)                                # meta: h, origin, shape, cells, solid_cells, warnings [text], load_cells {load id: bool array}
def region_solids(job, rundir) -> (design, keep, keepout)                        # manifold3d.Manifold (keep/keepout may be None); keep includes pads
def region_parts(job, rundir) -> (design, keep, keepout, [(label, solid)])      # the same, plus each keep region and pad on its own

# server/gen/surface.py
def extract(density, meta, job, rundir, target_volume) -> dict(manifold, V, T, F, volume, warnings)   # F: design face id per triangle or -1
def write_stl(path, V, T);  def write_preview(path, density, meta)               # preview = blocky or level-set shell, atomic rename
def sections(V, T, axis, at: list[float], tol=0.2) -> [{"at", "area", "outlines": [{"hole": bool, "area", "centroid", "points": [[u,v],..]}]}]

# server/gen/engines/fea.py
class Grid: Grid(active, fixed, nu, dtype=float32)                               # node numbering and multigrid levels, reusable over iterations
   .update(E_cells)   .solve(F, x0=None, tol=1e-4, maxit=300) -> (u, info)   .node_index (compact numbering)   .ndof
def solve(active, E_cells, fixed, cases, h, nu, tol=1e-6) -> (list of u (compact nodes,3), info)
def cell_stress(grid, u, E_cells, nu, h) -> (n_cells, 6)                         # xx yy zz xy yz zx at the cell centre, MPa

# server/gen/check.py
def run_check(rundir, job, V, T, F, prefer="ccx", ctl=None, log=print) -> summary dict     # server side; runs its heavy parts sandboxed
   writes case_<i>.bin and results.json; summary = {"method": "ccx"|"voxel", "approximate": bool, "cases": [{"id","name","max_vm","max_disp",
   "safety_factor" (null: none),"reliable","reaction","hotspots"}], "safety_factor" (null: none), "reliable", "safety_margin"
   (1.25 voxel, 1.0 ccx), "min_wall_mm", "min_wall_point", "worst_case", "mass_g", "volume_mm3", "notes": [text]}
   # METHODS["ccx" | "voxel"]; prefer="voxel" never tries ccx. ccx adds nodes, elements, excluded_elements.

# server/gen/tetcheck.py
def ccx_check(rundir, job, V, T, F, ctl=None, log=print) -> the same summary and files; raises GenError (use voxels) or runner.Cancelled

# run summary, besides the check's keys
"kind", "safety_target", "meets_target", "design_mass_g", "saving_pct", "volume_fraction", "material", "strength_mpa", "timings",
"print_notes", "warnings"; design runs: "laps": [{"lap","volume_fraction","safety_factor","method","mass_g","iterations","converged"}],
"best_lap", "full_design_safety_factor", "full_design_method", "full_design_note"; verify runs: see 7b

# server/gen/worker.py  (python -m server.gen.worker <stage> <rundir>; stages: optimize, voxelcheck, body, match, sections)
#   optimize = prepare + optimise + smooth: writes density.npz, result.npz, result.stl, preview.bin, prep.json (cells, h, warnings, volfrac)
#   stdout: "P {json}" progress with "stage": preparing|optimizing|smoothing|checking; "ERROR: text"; everything else is log
```
