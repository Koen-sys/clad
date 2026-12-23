# Proposed text for CLAUDE.md (contract 20). Not active until the user decides on going live.

**Replace** the line "Use it when the user asks whether something holds, how stiff it is or how it vibrates; never unasked." by:

**Use it when the user asks whether something holds, how stiff it is or how it vibrates. Vibration checks also run after a part changes if the
user set a vibration goal for that project (`clad sim rounds` shows it). Otherwise never run one unasked: you may suggest it, in one sentence.**

**Add** after the Simulations section:

### Vibration and improving a design (contract 20)
Study type `vibration`: how strongly an assembly shakes under a motor, spindle or shaking base, with damping, at the running speeds.
- **Set up in one call**: `clad sim new PROJECT --name shake --type vibration --bodies assembly --material all=PETG --fix "inst:1 face:4"
  --unbalance "inst:3 face:2 30gmm z" --mass "inst:3 face:2 0.6kg" --speed "spindle 8000-12000" --watch "tool=inst:3 face:2" --watch "bed=inst:1 face:5"
  --relative "tool-bed"`. Also `--force "... 5N +x phase=90"`, `--torque`, `--base "0.5g z"`, `--soft "inst:1 face:2 500N/mm"` (flexible feet),
  `--joint "MATE trans=30000 drive=8000 basis=datasheet"`, `--link "inst:2 face:4 to inst:3 face:1 axial=9000 basis=estimate"` (rail, belt, screw,
  spring), `--damping`, `--range`. Heavy bought parts (motor, spindle): not as bodies, add `--mass` where mounted.
- Stiffness and unbalance: datasheet, else estimate (say so in `basis` and to the user). Unbalance from a balance grade:
  `U [g mm] = 9549 x G x rotor mass [kg] / rpm` (rotor only, e.g. G 6.3). Moving axes without a stiffness count as locked: **pass on the warning
  that real vibration may be worse than shown**. Touching parts count as glued. Numbers compare designs; they are not exact.
- Simulate what is really there: a printed shell that gets filled (concrete) is far stiffer than its hollow model. Leave it out and hold what is
  mounted on it with `--fix` or `--soft` (N/mm, or `x,y,z`). Screw holes up to M8 are filled in the mesh by itself.
- **Reading**: vibration at speed and x/y/z, distance to resonance (below 20% is too close; also a named weak mode), the regime (below a resonance
  stiffness counts; at it move it away or damp; above it the level is about unbalance / moving mass, and more stiffness can hurt), `effect on`
  (predicted for +20% stiffness or +10% mass per part and joint: pick from this), `most strained` (face or joint).
  `depends on guessed stiffness` = the result with the guesses 40% lower and 60% higher: pass it on when it changes the conclusion.
- **Improving**: link a static study with the real weights and working forces and **every part that may change** (`--static-study`), then `--goal "at_speed tool-bed 15um" --parts "arm,column"`. `clad sim improve PROJECT shake
  --note "start"` = the starting point. Then per round: change **one** thing, `clad build`, `clad sim improve ... --note "arm 10 -> 14 mm"`. Stop at
  `target met`, `levelled off` or no rounds left (after `levelled off` another kind of change is allowed). "Out of reach" is a hint: try what it would
  take in a **separate study** (e.g. more `--mass`), and ask the user with those numbers.
  Every round also pushes the judged point a little in x, y and z: more than 10% further than at the start is `rejected`. `unverified` = bending
  could not be checked, the round does not count: do what the answer says (usually put that part in the static study with its real load).
  `guess-dependent` = only better if a guessed stiffness is right (checked with the guesses 40% lower and 60% higher): the round does not count. Ask the
  user for the value the answer names, or find a change that helps either way. A value is known only when the user gave it: `--joint "7 drive=7000
  basis=datasheet" --user-ok "<their words with the number>"`. Your own `basis=datasheet` still counts as a guess; relabelling a guess is refused.
  Loads stay where they are in the machine: after turning a part over or moving it, the answer names the faces to pick again (no ok needed).
  Lost faces after a build: run the command in the answer (no round used). `--revert` writes the best round's part.py files and lists moved parts.
- **Without asking**: at most 8 rounds, only the parts the user named, at most +10% mass (parts only, not `--mass`) and +10% static bending, safety
  factor at least 2, no new interference, same outer size. The server enforces this. For more, `clad ask` first and pass the
  user's literal answer with `--user-ok "..."`. **Never write a `user_ok` the user did not give.**
- At the end tell the user: before and after, what changed, mass, the warnings, and that values are estimates.
