# Contract 20: vibration of assemblies (forced response), and a design improvement loop for the Clad agents

The user's request: "Vibration would be nice to have for assemblies [...] build the vibration sims and make a clad agent use it to
improve designs."

Builds on contracts 11, 12 (static, bonded assemblies, modal), the mates in simulations (`server/sim/joints.py`) and contract 18 (springs).
Existing studies, runs and results keep working unchanged. Status: **decisions by the user in section 9 (2026-12-22).**

## 1. What it answers
"How strongly does this shake when the motor or spindle runs at N rpm, where does that come from, and what should change?"

A new study type **`vibration`** next to `static` and `modal`: the steady response to a periodic load over a frequency range, with damping.

## 2. Method (chosen from tests)
CalculiX computes mesh, stiffness, mass, natural modes and modal stresses; the response is **modal superposition in our own post-processing**
with a **static correction** for the modes that were left out.

Tested on a cantilever (steel 80x5x5 mm, 1508 nodes, 8 modes, 2% damping, 326 to 1307 Hz):

| | CalculiX `*STEADY STATE DYNAMICS` | own superposition | own + static correction |
|---|---|---|---|
| against each other | reference | equal to 6 digits | closer to beam theory below resonance |
| against beam theory at resonance | 0.16% | 0.16% | 0.16% |
| rotating load, frequency-squared load | separate runs | yes | yes |
| other speeds, load size or damping | solve again | instant from the stored modes | instant |

CalculiX's own procedure is also a modal superposition, so it adds no accuracy, writes a full field per frequency and has no static
correction. It stays in the tests as an independent check. Known limits of the method: linear, small motion, damping per mode.

Formulas. Modes phi_i are mass-normalised (ccx does this), w_i = 2 pi f_i, load vector F(w) (complex):
- q_i(w) = phi_i.F(w) / (w_i^2 - w^2 + 2 i z_i w_i w); u = sum phi_i q_i + [u_static(F) - sum phi_i (phi_i.F) / w_i^2]; the same for stress.
- u_static and its stresses come from one extra `*STATIC` step per unit load case in the same input file (before `*FREQUENCY`). Left out,
  with a note, when free motion remains (free-free, free joints), because the static problem is singular.
- Shaking base with acceleration a along r: relative motion with phi_i.F = -a * (participation factor from the .dat file along r);
  static case = `*DLOAD GRAV` of 1 mm/s2 along -r. Absolute motion = relative + a / (-w^2) r. Report absolute motion and transmissibility.
- Peak motion of a point over one cycle (it moves on an ellipse): sqrt((|u|^2 + |u.u|) / 2) (u.u without conjugate).
  Peak von Mises over one cycle: vm^2 = (s^H Q s + |s^T Q s|) / 2 with vm^2 = s^T Q s the static formula. Both are exact.
- Frequency list: 200 log-spaced points over the range + 21 points within +-5 half-bandwidths of each mode + the running speeds.
- Modes: 20 by default (max 40). If the highest mode is below 1.5 x fmax: a warning in the results, "raise modes".

## 3. What makes assembly results realistic: the first version
| Item | First version | How |
|---|---|---|
| Joints (rails, bearings, hinges) as stiffness | **yes** | mate treatment `spring`: blocked directions get stiffness, free directions optional drive stiffness |
| Screws, belts, rubber, couplings between two faces | **yes** | `links`: a spring between two sets of faces: axial and lateral N/mm, optional tilt N mm/rad |
| Contract 18 springs | **yes** | a link that takes seats and rate from a spring instance, so the coil needs no mesh |
| Motors, spindles, payload | **yes** | `mass` on faces, optionally with an offset centre of gravity; the heavy part need not be meshed |
| Flexible supports (feet, table) | **yes** | `stiffness` on a fixture |
| Damping | **yes** | per material, joint, link and support; combined per mode by strain energy share |
| Bolted joints that slip, gaps, backlash, friction, preload | no | nonlinear; said in the caveat |
| Damping that depends on frequency, gyroscopic effects, cutting chatter | no | said in the caveat |
| Random vibration, shocks | no | later, same modes can be reused |

**No built-in stiffness table for bearings, rails and belts**: values differ by a factor of 10 between products. The agent takes them from a
datasheet or estimates them, and gives the `basis` text ("datasheet MGN12H", "estimate"). Results list every estimated value.
Damping defaults (loss per material as damping ratio, all estimates): printed plastics 0.02, aluminium 0.003, steel 0.003; joints, links and
flexible supports 0.03; floor per mode 0.005. One explicit `damping` ratio overrides everything.
**Moving mates** in a vibration study are treated as `locked` unless told otherwise (decision 4) (a machine axis is held by its belt or screw), and the
result warns: "mate 7 slider counts as locked, which is stiffer than a real axis: real vibration may be worse than shown. Give it a stiffness." A `free` joint moves without resistance.

## 4. Data model (config JSON, additive; missing keys = defaults)
Study `type`: `static | modal | vibration`. New BC kinds and fields:
- `fixed` + optional `stiffness`: N/mm total over its faces, a number or [x, y, z] (world) -> grounded springs per face node by area share.
- `mass`: `{faces, magnitude: kg, cog: [x,y,z] world | null}`. Without cog: spread over the face nodes. With cog: a rigid arm.
- `force` (exists): in a vibration study `magnitude` is the **amplitude** in N, plus `phase` in degrees (default 0).
- `unbalance`: `{faces, magnitude: g mm, axis: [x,y,z] | null (cylinder axis of the face)}`: rotating force m e w^2 perpendicular to the axis.
- `torque`: `{faces, magnitude: N mm amplitude, axis}`.

`vib`: `{fmin, fmax (null = automatic), modes: 20, damping: null | ratio, base: null | {axis, value, unit: "g"|"mm/s2"|"um"},
speeds: [{name, min_rpm, max_rpm, orders: [1]}], outputs: [{id, name, body, faces}], relative: [{name, a: output id, b: output id}],
joints: {mate id: {trans, rot, drive, drive_rot, damping, basis}},
links: [{id, name, a: {body, faces}, b: {body, faces}, axis | null, axial, lateral, tilt, damping, basis, spring: instance id | null}],
goal: {...} (section 7)}`.
Automatic range: 0.3 x the lowest to 2 x the highest running frequency (including orders); without speeds 5 to 500 Hz.
Faces are anchored like all others (`anchors.py`); weak or lost blocks the run and names the item.
All loads act at the same frequency; `orders` states at which multiples of the speed the load occurs.

## 5. Solver input (`server/sim/vibdeck.py`, hooked into `solvers/ccx.py`)
- Springs of any direction: extra node L with `*EQUATION` L_k = row . (motion of B - motion of A) at the joint point, and `SPRING1` (to ground)
  on L_k. Tested on a skew axis: 635.02 Hz against 635.10 Hz (0.01%). Reference nodes T, R per side as in `_joints`.
- A side that is much larger than the other (over 1.5x, e.g. a rail seat under a short block) is held only in the area next to the smaller side,
  so several links can share one long face and the long part keeps its flexibility. Tested: 0.5% against beam theory.
- Flexible fixture: `SPRING1` per face node. Tested: 635.07 against 635.10 Hz. Mass on face nodes (`*MASS`): 212.06 against 212.15 Hz.
- **ccx rejects `1e+08`**: write constants as `1.0000000E+08`.
- `*EL PRINT, TOTALS=ONLY / ELSE` per body gives the strain energy per mode (the total equals w^2/2: used as a self-check, together with
  the springs' own 1/2 k L^2). `*EL FILE S` in the frequency step gives modal stresses. The .frd has one `100C` block **per field**.
- Read the .frd by fixed-width columns with numpy (20 modes x 2 fields); the line-by-line reader is too slow for that.
- **Screw holes** (concave cylinders up to 5 mm radius, small against the element size, with their bottoms and countersinks) are filled before
  meshing at mesh levels coarse and medium, only in vibration studies. Faces in use (loads, supports, points, links, contacts) stay; if one
  would be lost the part keeps its shape. Density is adjusted to the true mass and E to E / (1 + 3p) for a filled volume share p. Tested on a plate
  with 12 M5 holes against a fine mesh with the holes: frequencies within 0.9%, amplitude within 1.7%, 22 times fewer unknowns. Without it the
  Desktop CNC (11 bodies) had 454,000 unknowns and was refused.
- Links and `spring` joints count as connections for the floating-body check, `joints.analyze` and `groups` (their bodies are meshed apart).

## 6. Results
Files: `results.json`, `surface.bin` (response at the worst running speed), `modes.bin`, `vib.json` (curves), `vib.bin` (complex surface
displacement and peak stress at up to 6 selected frequencies: running speeds first, then the highest peaks).
Summary per run:
- **Per output and per relative pair**: peak amplitude (um) and its frequency; amplitude (um), velocity (mm/s RMS) and acceleration (g) at each
  running speed (worst value inside a speed range); for base shaking also transmissibility.
- **Peaks**: frequency, amplitude, mode, damping used.
- **Margin** per running speed and order: distance to the nearest mode that the load really excites (or that causes most of the response at that
  speed), in %. Below 20% = "close to resonance".
- **Stress** (peak von Mises) at the worst running speed and at the highest peak, safety factor against static strength, with the note that
  fatigue is not checked.
- **Weak spots**: for the mode that dominates the response at the worst speed, the top 3 shares of **strain energy** per body, joint, link or
  support ("stiffen this"), top 3 of **kinetic energy** per body ("lighten this"), and in the top bodies the face with the highest stress.
- Every estimate used (damping, stiffness), the caveat, mass per body and in total.

**Predicted effects** (`server/sim/vibeffect.py`): reduced mass and stiffness matrices per body and spring group on the solved modes; the
small system is solved again for +20% stiffness / +10% mass / +10% attached mass per body and +20% per joint, link and support (`effects` in the
summary, with `reach` for a goal), plus `regime` (stiffness | resonance | mass), x/y/z per output and, in each margin, a nearby `weak` mode.

**Compact text (max 1,600 characters, warnings never cut)** for agents, for example:
```
Study 7 'spindle' run 3 done (vibration, 5 bodies, medium 24k elements, 21 s) 20-600 Hz, damping 1.8% (estimate)
tool vs bed: 41 um at 12000 rpm (200 Hz), peak 96 um at 212 Hz (mode 2); 6% from resonance: TOO CLOSE
at the main resonance (212 Hz, 6% away): move it away from the running speed (stiffness or mass) or add damping
effect on tool vs bed: inst:4 Gantry stiffness +20%: -18.0%, mass +10%: +6.1% | inst:5 Spindle mass +10%: +8.0%, stiffness +20%: -0.2%
most strained: inst:4 Gantry face:12 (18 MPa)
tool vs bed moves mostly along x: 40 / 3.1 / 6 um (x/y/z); mode 2: inst:5 Spindle x, inst:4 Gantry x
```

UI in the existing sim window (style guide: dark, peach accent, Exo 2, outline icons), code in `web/simvib.js`:
third type button "Vibration"; setup sections Load, Running speeds, Damping, Points to watch, Joints and links; results: response chart (log
amplitude over frequency, one line per output, running-speed bands, peak markers, hover readout, click a frequency to show and animate its shape),
summary card with amplitude at speed, margin, weak spots (click highlights the body or face), and an "Estimated values" list.

## 7. The improvement loop (`server/sim/improve.py`)
**Goal**, in the study: `{metric: "at_speed" | "peak" | "margin" | "stress", output, target, static_study, parts: [part slugs that may
change], limits: {mass_pct: 10, sf_min: 2.0, static_disp_pct: 10, size_pct: 0}, max_rounds: 8, min_gain_pct: 5}`.
**Enforced by the server, not only by instructions (user decisions 2 and 3):**
- `parts` is required. Every other part is frozen: a changed version, or a moved, added or removed instance of it, rejects the round. Library and
  imported parts are bought components: frozen unless named in `parts` **and** confirmed (below).
- The outer size of the assembly may not change (tolerance 0.05 mm), mass and static bending at most +10%, safety factor at least 2, no new
  interference. A round that breaks a limit is `rejected` and can never be best.
- After `max_rounds` design rounds the server refuses another one. The baseline does not count, and lost faces after a rebuild cost no round.
- **Loosening needs the user**: an easier target, another metric or judged point, a lower min gain, raising a limit, adding a part or a bought component, or more rounds is refused unless the call carries
  `user_ok` with the user's own words (`--user-ok "..."`); the text is stored and shown with the rounds. Tightening needs nothing.
- **Loads stay in place**: the world position of every picked face is stored with the round. If a part is turned over or moved and a load, support or
  watched point goes along with it, no round is made and the answer names the faces to pick again. Picking the same physical place needs no `user_ok`.
- **Bending is always checked (the push check)**: every vibration run with a goal also pushes the judged point with 1 N along x, y and z in the same
  solve (a pair such as tool-bed is pushed apart). How far it gives way is compared with the start; `static_disp_pct` applies to the worst of the
  three (`metrics.push_pct`). The linked static study is still compared as before, on top of it.
- **`unverified`**: a changed part counts as checked when it takes at least 0.1% of the deforming energy of a push (now or at the start), or is in the
  static study. Without a push check (something moves freely) the changed and the judged parts must all be in the static study. Otherwise the verdict
  is `unverified`, with what is missing; such a round is never `improved`, `target met` or the best one. It does use a design round.
- Supports, joints and links are no design change. After such a change the reference is carried over through a geometry that was measured both ways;
  both changed at once = `unverified`. So a stiffer (guessed) joint cannot hide a weaker part. A static study linked only after a part changed is no reference.
- **Guessed stiffness (user decision 2026-12-23: reject improvements that only help if the guesses are right)**. A round counts (`improved`, `target met`, best) only
  if it is better than the start with every guessed value at 60% and at 160%, one by one and all together. Otherwise the verdict is `guess-dependent`,
  with the guessed value that matters most. `target met` needs the target in all those cases too; if not, the round is at most `improved`.
  - The quick prediction (reduced model) decides clear cases: more than 25% worse needs no solve, more than 25% better in every case neither. Otherwise all
    guesses together (both ways) and the weakest single value are really solved, for this design and the start (kept for later rounds), then every
    case predicted below 3% or twice the error seen. A check that cannot be solved = not accepted. The target is checked the same way.
  - The value that matters most: the one that alone turns the result; if only all together do, the one that helps most when it is known and the others
    are still off (predicted, `without`), and whether that is enough.
  - A check solve repeats a stored run on its own mesh (`check_of`, `known.scaled`) and is removed from the list afterwards. Loop runs keep their mesh files.
  - **Known or guess** (`server/sim/known.py`, table `sim_known`): known = the user's words in `user_ok` contain the number, or they set the source in the
    window. What an agent calls datasheet or measured counts as a guess until then; calling an existing guess known is refused. Another number is a guess
    again. Giving a value does not reset the rounds. A direction under 1% of its connection's stiffest one is meant to slide and is no guess.
  - Changed stiffness = a new baseline. A new baseline is only accepted on a design that counted before (the start or an accepted round).
- **A crashed round never counts**, whatever was measured before it failed.
- **Switch**: `CLAD_SIM_IMPROVE=0` (read at start): no `sim_improve` tool, no rounds panel, routes answer 403, goals are refused; vibration studies work.
- Limits of the push check: the push is at the judged point, not where the real load acts; a very soft joint in the path makes a weaker part show less.
- What the server cannot check: whether a `user_ok` text is true (it is shown in the window), and whether changed loads, damping or
  stiffnesses are honest (each is listed as a setup change since the first baseline in every answer).
- A new baseline (changed loads, speeds, outputs or goal) does **not** reset the round count or the reference for mass, size, static bending
  and frozen parts: those stay tied to the first baseline until `user_ok`.
**One call per round**, `clad sim improve PROJECT STUDY --note "gantry ribs 4 -> 8 mm"` / tool `sim_improve`:
1. runs the vibration study and the linked static study (queue, mesh cache and memory rules unchanged);
2. runs the assembly check (interference, broken mates, failed builds) and compares with the baseline: mass, outer size, lost contacts,
   changes in frozen parts, weak or lost anchors;
3. stores the round (table `sim_rounds`, limits in `sim_guard`: metrics, part version per body, note, verdict) and answers in <= 1,500 characters: this round against
   the best and the baseline, violated limits, weak spots, and one verdict:
   `baseline`, `target met`, `improved`, `no gain`, `rejected: <limits>`, `unverified: <what>`, `levelled off` (two rounds in a row below min_gain_pct), `max rounds`.
- Only rounds without violated limits can become "best". New violations count; problems that already existed in the baseline are listed, not blamed.
- `--revert` prints the part versions of the best round and writes their `part.py` files to the work dir; the agent builds them again
  (sources stay stored after version pruning). The loop itself **never edits or builds a part**.
- `clad sim rounds PROJECT STUDY` = the table; the sim window shows it under Runs.

**Agent interface.** CLI: `clad sim new|set ... --type vibration --force "inst:5 face:3 20N +x" --unbalance "inst:5 face:3 30gmm z" --base "1g z"
--mass "inst:4 face:8 1.2kg" --soft "inst:1 face:2 500N/mm" --speed "spindle 8000-12000" --watch "tool=inst:5 face:9" --watch "bed=inst:1 face:4"
--relative "tool-bed" --joint "7 trans=30000 rot=2e8 drive=8000 damping=0.03 basis=estimate" --link "inst:2 face:4 to inst:3 face:1 axial=9000"
--damping 0.02 --range 20-600 --goal "at_speed tool-bed 15um" --limit "mass_pct=10 sf_min=2" --static-study hold`.
MCP and the built-in designer: the same through `sim_setup` (new optional properties) and one new tool `sim_improve`; **non-strict**, and the
existing strict-tool test must pass. No other new tools.

## 8. When agents use it
Decision 1 below. It changes "never unasked" in CLAUDE.md; the text goes to the user with the final report, CLAUDE.md is not edited here.

## 9. Decisions by the user (2026-12-22, "yes i agree to all proposals")
1. Agents run vibration checks when the user asks, or after a part changes if the user set a vibration goal for that project. Otherwise they may
   only suggest it, in one sentence.
2. Up to 8 improvement rounds without asking, only on the parts named in the request. They ask before changing other parts, bought components or
   the outer size.
3. Limits while improving: at most 10% more mass, at most 10% more static bending, safety factor at least 2, no new interference.
4. Moving axes without a known stiffness count as locked, with a warning that real vibration may be worse than shown. The warning is shown in the
   simulation window, in the compact result and in **every answer of the improvement loop**, also when the target is met.

## 10. Validation (`tests/test_vibration_validation.py`; error figures are reported)
Single mass on a spring: frequency, peak 1/(2z), response at 0.5, 1 and 2 x resonance, unbalance and base shaking (transmissibility). Cantilever: tip
response against Euler-Bernoulli, base excitation, root stress at resonance. Two masses with a link (two natural frequencies). A sliding joint
with drive stiffness. Own response against CalculiX steady state dynamics. Limits: 1% single mass, 3% cantilever displacement, 6% stress.

## 11. Work rules
Copy `~/clad-vibration`, port 8842, local git only. `heavy.py` and `runner.py` are taken from agent 2 (contract 19). Keep the names and
signatures in `post.py` and `solvers/ccx.py`: agent 2 imports them. Each test at most 20 runs per task. Heavy tests on the VM run under the shared flock with a
2560 MB cap. No new dependency is planned (numpy only), so the Docker/Portainer bundle needs no change apart from the README.
