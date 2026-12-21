# Contract 11: mechanical simulation, step 1 (static FEA on one part)

The user's request: be able to run mechanical simulations, with steps 1 to 3 wanted for now and **step 1 built first**:
1. **This contract:** static linear stress and deflection on one part.
2. Later: assemblies with bonded contact.
3. Later: modal (vibration) analysis.

On top of that: **the simulation is a separate window** ("so it doesn't get confusing"), and **a sim can be saved for later use**.

Build step 1 so that steps 2 and 3 slot in without redesign. The data model and solver interface must allow several bodies and other
analysis types from the start; only the UI and solver paths for step 1 are implemented now.

## Concepts
- **Study** (a saved sim), per project:
  - name; type (`static`; later `modal`); bodies; materials; boundary conditions; mesh settings;
  - created and updated times; a list of **runs**.
  - Saved in the DB, editable, renamable, duplicable, deletable.
- **Bodies:** a list of `{part slug, version (or "latest"), instance id (null for step 1)}`. Step 1 allows exactly one body.
- **Material** per body, from a built-in table. Each entry has E (MPa), ν, density, yield or tensile strength (MPa), and whether it's
  printed.
  - Entries: PLA, PETG, ABS, ASA, PA/Nylon, PA-CF, Aluminium 6061-T6, Steel S235, Stainless 304.
  - Printed materials get a **print knock-down factor** (default 0.5 on strength, editable). Their safety factor is labelled
    "approximate, FDM parts are anisotropic".
  - Custom material values are allowed.
- **Boundary conditions**, each anchored to faces with the **same geometric anchors as comments** (`server/anchors.py`), so a study
  survives part rebuilds. A BC whose anchor is weak or lost is flagged and blocks the run until the user re-picks it.
  - **Fixed:** all DOF of the faces.
  - **Force:** total N over the faces. Direction is the face normal (in or out) or a vector.
  - **Pressure:** MPa, normal to the faces.
  - Optional **gravity** (with a direction).
  - Units: mm, N, MPa, tonne/mm³ internally (state the unit system in code).
- **Mesh settings:** coarse, medium or fine (auto element size from the bounding box and the smallest features), plus an optional
  size override. Quadratic tetrahedra.
- **Run:** the immutable snapshot of the study at run time (the exact part version id, the resolved face ids, the settings), its status
  (queued, meshing, solving, post, done, failed, cancelled), the log, timings, and the results.

## Solver stack
- Meshing with **gmsh** (pip). Load the version's `part.brep`, or STEP exported from it.
- **Map Clad face indices to gmsh surfaces by geometric matching** (centre, area, normal, type). Never assume the order is the same.
  Test the mapping on imported STEP parts and on script parts.
- Solver behind a small interface (`server/sim/solvers/`) with `static(mesh, bodies, bcs) -> fields`, and later `modal(...)`:
  - **Preferred: CalculiX `ccx`** (C3D10, *STATIC; later *FREQUENCY and *TIE/*CONTACT for steps 2 and 4). It isn't in this VM's
    apt sources and there's no sudo. Try conda-forge `calculix` through a static `micromamba` into `~/clad/tools/` (not system-wide).
    Docker: `apt-get install calculix-ccx` on the Debian base. Configure the binary path with `CLAD_CCX` (no VM defaults: see the
    README rules from the decoupling work).
  - **Fallback**, if ccx can't be installed reasonably: **scikit-fem** + scipy/pyamg (pure pip). It is enough for steps 1 to 3
    (bonded assemblies via a gmsh fragment giving a conforming mesh; modal via scipy eigsh). Document which one you chose and why.
- **Validation (required):** a cantilever beam against the analytical tip deflection PL³/3EI and the root bending stress (within
  ~5% at medium mesh), and a plate in tension. Put these in `tests/test_sim_validation.py`.
- **Runs go through `sandbox.run()`**: no network, rw only in the run dir, and the solver binary or tools dir added read-only.
  - Memory limit: `CLAD_SIM_MEM_MB` (default 3072).
  - Timeout: `CLAD_SIM_TIMEOUT` (default 600 s).
  - Queue: one sim at a time server-wide, the others queued. Cancel works (stop the scope).
  - Check for DOF and memory before solving: refuse meshes that are clearly too big, with a clear message to use a coarser mesh.
- **Results per run:**
  - the surface mesh with per-vertex von Mises stress, displacement magnitude and displacement vector;
  - max and min values and their locations;
  - safety factor = (strength × knock-down) / max von Mises;
  - reaction forces on fixed faces (sum, as a sanity check against the applied load).
  - Store them in a compact binary or JSON file under `data/projects/<pid>/sims/<study>/runs/<n>/`. Deleting a project, part or study
    cleans them up.

## Separate window
- A new page `web/sim.html` (+ `sim.js`, `sim.css`, reusing the viewer, picking and theme code where possible, without duplicating big
  chunks of app.js: factor out what's needed carefully, in small steps). It opens in its **own browser window or tab** (`window.open`),
  at URL `sim.html#/<project>/<study-id>`. It works when opened directly, and needs a login like the main app.
- **Entry points in the main app:**
  - a "Simulate" button in Part view (new study on this part, or open an existing one);
  - a "Simulations" list in the project (in the "..." menu or the left panel), listing the studies with their last-run status and
    safety factor, and opening one in the sim window.
- **The sim window layout:**
  - **Left, the study tree:** Body (part + version, "latest" or pinned, material), Fixtures, Loads, Mesh, and Runs (history).
  - **Centre, the viewer:**
    - Setup mode: pick faces to add a fixture or load. BC faces are coloured and get glyphs (arrows for forces).
    - Results mode: a colour map (von Mises or displacement, with a legend and units), a deformed shape with a scale slider, an
      undeformed ghost toggle, and a probe that shows the values on click. Max and min markers.
  - **Right or bottom, results:** a summary card (max stress, max deflection, safety factor with its caveat, reaction check, mesh size,
    solve time).
  - Buttons: Run, Cancel, Save (autosave is fine), Rename, Duplicate, Delete.
- **A study pinned to "latest"** shows a "part changed since last run" badge when there's a newer version, with a re-run button.
- Styling follows the app theme (light and dark, themed scrollbars) and is not confusing: setup and results are clearly separate modes.

## API, CLI, Claude
- REST under `/api/projects/{ref}/sims...` and `/api/sims/{id}...`. **Make sure the auth middleware covers every id-only route**
  (add `/api/sims/` to `auth.authorize` and test that another user gets 404).
- CLI:
  - `clad sim list PROJECT`;
  - `clad sim show PROJECT STUDY` (setup + last results summary);
  - `clad sim run PROJECT STUDY [--wait]`;
  - `clad sim results PROJECT STUDY [--run N] [--json]`.
  This lets the resident Claude read results and redesign. Update `CLAUDE.md` with a short section.
- Built-in designer: a read-only tool `sim_results(study)` so it can use results when the user asks. No creating or running from the
  designer in step 1.

## Deployment
- Regular app first. Update the requirements and the Dockerfile (ccx via apt, or the fallback libs) and the README env vars
  (`CLAD_CCX`, `CLAD_SIM_MEM_MB`, `CLAD_SIM_TIMEOUT`).
- No VM-specific code defaults. The VM's systemd unit gets any VM paths (e.g. `CLAD_CCX=%h/clad/tools/...`).

## Rules
- Read and follow `docs/COORDINATION.md`: small targeted Edits in shared files, re-read before editing, log before any live restart,
  check for running builds before a restart, and test on your own port **8824** with a copy of the live data.
- Schema changes are additive and idempotent. Back up the live DB before the first live restart.
- pytest must stay green (165 passed, 1 skipped, before this work), plus new tests for:
  - the API, auth isolation, anchors and re-mapping after a rebuild;
  - queue and cancel;
  - cleanup;
  - the CLI;
  - validation.
- Headless browser check of the sim window: create a study, pick faces for fixed and force, run, view the results colour map and
  deformation, save, close, reopen it from the Simulations list, re-run after a part rebuild, in light and dark. Save screenshots to
  `docs/screens/sim-*.png`.
- New files go in `server/sim/` (package) and `web/sim.*`.
