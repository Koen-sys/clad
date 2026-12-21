# Contract 12: simulation steps 2 and 3, and simulation for the Claude agents

The user's request: "lets build the second and third step aswell. Make sure it's also usable and efficient to be used by the clad agent
running inside."

Builds on contract 11 (`docs/CONTRACT-11-simulation.md`; code in `server/sim/`, `web/sim.*`, the `clad sim` CLI, and the read-only
designer tool `sim_results`). Keep everything from step 1 working; existing studies must load unchanged (migrate with defaults).

## A. Step 2: assemblies with bonded contact
- **Bodies.** A study can have several bodies: instances from the project assembly, each with its world transform from the assembly.
  - Pick them in the sim window: "whole assembly", or tick instances in a body list. Default: all instances.
  - Each body has its own material, with a "same material for all" shortcut.
  - The body list shows per-body element estimates, so the user can drop small parts (bolts, screws) to save memory.
- **Contact detection, before meshing.**
  - Find touching face pairs between bodies (coincident or overlapping within a tolerance, default 0.05 mm, configurable).
    Clad's interference check and world measuring code can help.
  - Show them in a **Contacts** section of the study tree as "body A face ↔ body B face", each with an on/off toggle. All are bonded
    in this step.
  - Highlight a contact pair in the viewer when the user hovers it.
- **Meshing.**
  - Preferred: a gmsh `fragment` (OCC) of the placed bodies, which gives a conforming mesh at bonded interfaces. Keep the physical group
    per body for materials and per-body results.
  - Where conforming fails or the user disabled the fragment: use CalculiX `*TIE` between surfaces.
  - Choose one robust default and document it.
- **Checks before solving, with clear messages.**
  - Every body must connect to a fixture through enabled contacts. Otherwise there is a rigid-body mode: name the floating bodies.
  - Interference (overlapping volumes) between bodies: report it and refuse, or let the user confirm treating it as bonded. Pick the
    safer behaviour and explain it.
  - Memory and DOF estimate against `CLAD_SIM_MEM_MB`, with a suggestion: coarser mesh, or drop bodies X and Y.
- **Fixtures and loads** can be on faces of any body. Anchors are per body: part, instance and face, like comments in assembly view.
  Whole-part selections (kind `part`, contract "whole-part selection") are allowed as a load target (gravity or body force on that
  part only) where it makes sense. Otherwise reject them clearly.
- **Results.**
  - A colour map over the whole assembly, with an isolate/hide per body.
  - A per-body table: max von Mises, max displacement, safety factor with that body's material, and the location.
  - The overall summary names the weakest body.
  - Explode works on the deformed result.
- **Validation tests:**
  - Two bonded blocks in tension equal one block of the combined length (displacement within 2%).
  - A bonded cantilever made of two parts equals the one-part cantilever.
  - A floating body is detected.

## B. Step 3: modal (vibration) analysis
- **Study type `modal`** (and keep `static`). Settings: number of modes (default 6, max 20) and an optional frequency range. It works
  for a single part and for assemblies (same bodies, contacts and fixtures). Loads are ignored for modal; say so in the UI.
- **Solver.** CalculiX `*FREQUENCY` (densities are already in the materials). The results are frequencies in Hz, mode shapes, and
  (if cheap) effective mass participation per direction.
- **Free-free** (no fixtures): skip the ~6 rigid-body modes near 0 Hz and label that.
- **UI.**
  - A mode list with frequencies.
  - Selecting a mode animates the mode shape (a sine of the scale over time), with a play/pause control and an amplitude slider.
  - The colour map shows the relative displacement magnitude.
- **Validation tests:**
  - The first bending frequency of a cantilever against the Euler-Bernoulli value (1.875²/(2πL²))·√(EI/ρA), within ~3% at medium mesh.
  - A free-free beam gives 6 near-zero modes.

## C. Usable and efficient for the Claude agents
Two Claude agents use Clad:
- The **built-in designer** (`server/designer.py`, on the user's API key, MAX_ITERATIONS 15, short chat replies).
- The **resident Claude**, via the `clad` CLI.

Both must be able to **set up, run and read** simulations without the sim window, cheaply in calls and tokens.

### Designer tools
Replace `sim_results` with a small, well-described set. Strict schemas, short results:
- `sim_setup`: create or update a whole study in **one call**: name, type (static or modal), bodies (part slugs or instance ids, or
  `"assembly"`), materials per body, fixtures and loads.
  - Faces are given as refs like `face:6` on a part (with `instance` for assemblies), or as **"the selection of comment #N /
    message #N"**, so the agent can reuse what the user pointed at.
  - Also: mesh detail, modes.
  - It returns the study id, the resolved faces (with type and area, so the model can verify) and validation problems (floating
    bodies, lost anchors, size estimate) **before** running.
- `sim_run`: starts the run and **waits** inside the tool call up to a limit (e.g. 240 s; configurable). Wait for any queue ahead of it
  without burning loop iterations. It returns the compact summary, or "still running, call sim_results later".
- `sim_results`: the compact summary of the latest run, or of run N.

### Compact summaries (designed for an LLM)
- At most ~1,200 characters by default. Static: max stress, max displacement, safety factor, weakest body, reaction check.
  Modal: frequencies.
- The **top 3 stress hotspots**, each mapped to the **nearest Clad face index** of the body (`face:12` on part X, instance Y), with a
  value, so the agent can edit exactly that geometry and use `measure`.
- One line on result quality: mesh size, and whether the max sits at a singularity (a sharp re-entrant edge or a point load). Use the
  same singularity hint as the UI.
- A `detail=true` option for per-body tables.

### Designer behaviour
- The designer **must not run simulations unasked**. It runs them when the user asks (e.g. "will this hold 200 N?", "make it stiffer
  and check it"), and it may then iterate: redesign, rebuild, re-run.
- One sentence in SYSTEM_PROMPT. Keep its short-chat rule.
- Raise the iteration limit only for runs that use sim tools if needed (e.g. 15 → 25), and explain the choice. Sim runs count toward
  the per-user queue: at most one queued run per user.

### Resident CLI
Mirror the same functions:
- `clad sim new|set PROJECT --type static|modal --bodies ... --material body=PLA --fix "inst:3 face:6" --force "face:9 200N push"
  --pressure ... --from-comment N --mesh medium --modes 6`. The exact syntax is your choice, but it must be compact and documented.
- `clad sim run --wait` and `clad sim results` print the same compact summary (with `--json` for everything).
- Update `CLAUDE.md` with a short "Simulations" section: when to use it, and the hotspot → face → edit loop.

### Efficiency
- Cache the mesh per study + geometry hash + mesh settings, so re-runs that change only loads or materials skip meshing.
- Re-use contact detection when the geometry is unchanged.

## D. Also fix and check
- **Static results screenshot:** in contract 11's static results screenshot (`docs/screens/sim-dark-results-vm.png`), much of the
  part shows a brown/orange tint that isn't on the legend scale. Probably the undeformed "ghost" overlay or BC colouring drawn over
  the colour map. Make sure the results view shows only legend colours on the part (ghost as a faint outline or wireframe, BC glyphs
  only), in light and dark.
- **Old runs:** add the missing UI to delete individual runs.

## Rules
- Follow `docs/COORDINATION.md`: small targeted Edits in shared files, re-read before editing, log before restarts, check running
  builds and sims before restarting (also the sim queue: don't restart during a sim run), and test on your own port **8826** with a copy
  of the live data.
- Schema changes are additive and idempotent. Back up the live DB before the live restart.
- pytest must stay green (187 passed, 1 skipped, before this work), plus new tests for:
  - multi-body;
  - contacts;
  - floating detection;
  - modal;
  - the designer tools (mock the API like the existing designer tests, and also run the tool functions directly against real
    solves);
  - CLI;
  - the mesh cache.
- **Agent usability test:** run the designer tool functions in sequence, as a model would, on the demo assembly. Do setup from a
  comment selection, then run, results, a geometry change, then re-run. Report the number of tool calls and the summary sizes in
  characters.
- Headless browser check of the sim window for the assembly static and modal flows, light and dark. Screenshots to
  `docs/screens/sim2-*.png`.
- Update the README (env vars and features) and the Dockerfile if new system deps appear. No VM-specific code defaults.
