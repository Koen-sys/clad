# Contract 50: assembly guides on request (user 2026-12-31)

User: "I want the designer to be able to show assembly methods. Not build them on every assembly but when something is asked it should
be able to show the user how you assemble the parts that are selected or talked about."

Branch `assembly-guides`, worktree `~/clad-guides` (`git -C ~/clad worktree add ~/clad-guides -b assembly-guides main`). Don't merge,
push, tag or release; never touch `~/clad/data` (use a copy or test projects). Read `~/clad/CLAUDE.md` (assemblies, mates, springs,
library, Designer/MCP rules, `server/designeraccess.py`, `transfer.SPEC`), `docs/CONTRACT-32-assembly-menu.md`, the renders contract
(`docs/CONTRACT-21-renders.md`, `web/rendervideo.js` explode maths), the UI rule (simple, short labels, no hint/filler texts) and
`~/brain/Knowledge/Optimization rules.md`.

## What the Designer can do (agent side; only when the user asks: "how do I assemble this?", a selection + question)
- `clad guide PROJECT new --title "..." --steps steps.json [--from-message ID | --instances 3,4,7]` and MCP tool `guide_create`
  (+ `guide_update`, `guide_list`, `guide_get`, `guide_delete`). A guide = ordered steps for a **subset** of the assembly (the selected
  or discussed instances, plus what they are mounted on as context). Each step:
  `{ "text": "Slide the carriage onto the rail", "add": [inst ids placed in this step], "move": {"inst": 4, "from": [dx,dy,dz] | "along": "inst:4 face:6" | "mate": ID, "distance": 40}, "rotate"?: {...}, "fasteners"?: [{"inst": 12, "tool": "2.5 mm hex key", "torque"?: "1.2 Nm"}], "tools"?: ["..."], "note"?: "...", "camera"?: "auto" | {"view": "iso|front|top|...", "target": [inst ids]} }`.
  Defaults that make it cheap for the agent: `move` may be omitted (then an **automatic insertion direction** is computed from mates:
  slider axis, concentric axis, face normal of a fastened/coincident mate; else away from the already-placed parts' bbox), camera `auto`
  frames the step's parts. Validation: every inst id belongs to the project and is in the guide's subset; steps only add each instance once;
  unknown ids / overlaps report like the other tools (short result, ~1,500 chars).
- `clad guide PROJECT check ID`: per step whether the insertion path collides with already placed parts (coarse: swept bbox / the
  existing interference check at a few points along the path) and whether a fastener is reachable by a straight tool axis (the user's
  earlier desktop-cnc complaint "I can't reach the holes with a tool"): report "step 3: screw #12 not reachable from +Z (blocked by
  inst 5)". Advisory only.
- Posting a guide puts a **guide card** in the project's chat (title, step count, **Show** button). Nothing is generated automatically
  for assemblies.

## What the user sees
- **Show** opens the guide in the assembly viewer as a step player: the guide's parts only (others hidden or faint as context), one
  step at a time: parts placed in earlier steps solid, this step's part(s) animate from their start offset into place along the path
  (short ease, ~0.8 s, replay on click), fasteners highlighted, the step text + tools in a small bottom bar with ‹ step N/M › and
  **Close**. Keyboard ←/→. Camera moves smoothly to the step's view. The normal viewer state returns on Close.
- Reduced motion: no animation, parts jump into place.
- Comments can be made during a guide as usual (they are normal comments on the part/instance).
- The guide follows rebuilt parts (instances show the latest version, as in the assembly); a guide whose instances were removed shows
  "Part missing" on that step instead of failing.
- Export/import (contract 44): guides are part of the project (`transfer.SPEC`, id remap of inst/mate ids in the steps JSON).

## Server and access
- Table `assembly_guides` (project, title, steps JSON, created, updated, message id). Routes under `/api/projects/{ref}/guides...`
  (owner/admin read; writes by the Designer: service token / MCP of the owner; the designer container token only if
  `server/designeraccess.py` lists it, add it and the test list). Users can delete a guide from its card menu.
- CLAUDE.md: a short section telling the Designer when to make a guide (only when asked), how (`clad guide`), and to run `check`.

## Tests
pytest: create/validate/update/delete, access rules (other user 404, designer token only on host projects, MCP isolation test ARGS),
auto direction from mates, the check (a blocked insertion and an unreachable screw on a small synthetic assembly), transfer round trip.
Headless Chromium: Show a 3-step guide, step forward/back, animation ends at the assembled pose, Close restores the view, reduced motion;
screenshots in /tmp/claude-1000/s/260324408677/scratchpad/shots/guide-*.png. Try it on a copy of desktop-cnc (a small subset, e.g.
the Y carriage on its rails) and include that screenshot.
**Each test may be run at most 20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.**
Max 4 cores (`taskset -c 0-3 nice -n 10`), `TMPDIR=~/clad/.pytest-tmp`, in the worktree `CLAD_CCX=~/clad/tools/ccx-env/bin/ccx
CLAD_SLICER=~/clad/slicer`. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: files, the steps format as built, screenshots, tests, before/after of viewer memory/frame time with a guide open on desktop-cnc.
