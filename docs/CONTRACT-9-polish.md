# Contract 9: polish, SolidWorks navigation, versions, tokens

The user's requests, in their words:
1. Remove the "Build from part.py…" text.
2. Keep the last 3 versions and remove everything else, except the original part (v1).
3. Remove the option to download part.py and the logs.
4. Remove the print checks and the print profile (they will be addressed later).
5. The section view should be adjustable from the 3D view, not with the slider at the top. It should also be possible to rotate it.
6. The Clad chat should autoscroll.
7. A part should show how many tokens it took to build.
8. Selecting things like edges looks ugly; make it look better. The same goes for the glow while Claude is busy.
9. Copy part movement and rotation from SolidWorks.
10. Chat responses should be kept small.

Two Sonnet agents work in parallel, each on **disjoint files**:
- **Agent W (web):** `web/*`, plus vendored three.js addons in `web/vendor/`
- **Agent S (server):** `server/*` (except `designer.py`, see below), `bin/clad`, `tests/*`, `CLAUDE.md`, `README.md`, the systemd unit

The interface between them is fixed in section 3. Don't edit the other agent's files. The resident "VM Manager" Claude also edits Clad sometimes: read `docs/COORDINATION.md` and follow it (small targeted Edits only, re-read each file before editing, log before a restart, check `pgrep -f server.worker` and `systemctl --user list-units 'clad-build-*' --no-legend` before restarting).

## 1. Agent W (web)

### Removals
- (1) Remove the "Build from part.py…" disclosure in the versions panel, including its code.
- (3) Remove the `part.py` and `log` download links. Keep STEP, STL and 3MF.
- (4) Remove the Print checks panel, the Printer profile panel, and the overhang overlay button. Leave the code paths that are needed later behind a disabled flag, or remove them cleanly. Either is fine, but there must be no dead UI.

### (5) Section in the 3D view
- Remove the section slider and axis select from the toolbar. The "Section" toggle stays.
- When Section is on, show an **in-viewport section-plane gizmo**: a translucent plane outline at the cut, an arrow handle along its normal (drag it to move the cut), and rotation rings or arcs (drag them to tilt the plane around its two in-plane axes).
- Use the vendored `TransformControls`, or write a custom gizmo. Copy `examples/jsm/controls/TransformControls.js` and its dependencies from the three 0.187 package at `/tmp/claude-1000/-home-adminusr/9cec211a-7fd1-4c32-b0f2-e96606d8de3e/scratchpad/three/package/examples/jsm/` into `web/vendor/`, keeping the importmap `three/addons/`.
- Snapping: Shift drag snaps 1 mm and 15°. A small floating chip near the gizmo shows offset (mm) and angles. Clicking the chip lets you type exact values.
- Quick buttons in the chip: X, Y, Z (reset to that axis), flip, and "Align to selected face" (the plane through the selected planar face).
- The cap rendering (the red back-face cap) must keep working for an arbitrarily oriented plane, and so must pins hidden by the clip. Section works in part view and in assembly view.

### (6) Chat autoscroll
- When new messages arrive and the user is at or near the bottom (within 80 px), scroll smoothly to the bottom. This applies to all message types: the batch card, the typing indicator, and the images.
- When the user has scrolled up, don't jump. Show a small "↓ New messages" pill that scrolls down when clicked.
- When a project opens, start at the bottom.

### (7) Tokens
- Part view, in the Part panel: a "Tokens" row showing the latest version's total and the part total, for example "12.4k this version · 48.1k total". A tooltip breaks it down into input, output, cache read and cache write.
- Each version row also shows a small token count.
- Hide the row when the data is null (unknown).
- Assembly view: the parts list shows the total per part.

### (8) Nicer selection and working glow
- **Hover pre-highlight:** a subtle lighter tint on the face or edge under the cursor, in each selection mode.
- **Selected face:** a soft accent fill (around 25% opacity, polygonOffset so there's no z-fighting) plus a crisp outline of the face's boundary edges.
- **Edges:** use `Line2`/`LineMaterial` (vendored from `examples/jsm/lines/`) for screen-space-width lines: about 1 px for normal edges, about 3 px in the accent colour when selected, and about 2 px lighter on hover. They render on top of the face, with depth testing so hidden edges don't show through.
- **Vertices:** small round screen-space dots (points with a circle sprite), not cubes or spheres.
- **Colours:** one accent colour, the same blue as the UI, with distinct shades for hover and selected. Multi-selection keeps each pick visible.
- **Claude-busy glow:** replace the inverted hull and edges pulse with something softer: a fresnel rim-light shader overlay on the working part or instances (an accent rim fading in and out, about 1.6 s period). Under reduced motion it is steady and has no pulse. It must stay cheap, with no postprocessing passes. Keep it working with explode, transforms, section clipping and version reloads.

### (9) SolidWorks navigation
Make this the default scheme for both part view and assembly view.
- **Mouse:**
  - Middle-drag rotates (orbit).
  - Ctrl+middle-drag pans.
  - Shift+middle-drag zooms.
  - Alt+middle-drag rolls about the view direction.
  - The wheel zooms **to the cursor** (in SolidWorks the default direction is roll toward you = zoom in; add a "Reverse wheel zoom" setting).
  - Middle-click on a face, edge or vertex sets the rotation centre to that point; middle-click on empty space resets it to the bounding-box centre. Show a small rotation-centre marker while rotating.
  - Left click selects, and **left drag on empty space does not rotate**.
- **Keys:**
  - Arrows rotate 15°, and Shift+arrows rotate 90°.
  - Alt+Left/Right rolls 15°.
  - Ctrl+arrows pan.
  - `F` zooms to fit.
  - Ctrl+1 front, Ctrl+2 back, Ctrl+3 left, Ctrl+4 right, Ctrl+5 top, Ctrl+6 bottom, Ctrl+7 isometric, Ctrl+8 normal to the selected face.
  - Space opens a small view-orientation popup with those same views.
  - View changes animate smoothly over about 250 ms.
- **Trackpad / no middle button:** a navigation setting with the choices "SolidWorks (default)" and "Trackpad". Trackpad mode uses left-drag on empty space to rotate, Shift+left-drag to pan, and a two-finger scroll to zoom. Store it in localStorage. Show a small "?" help popover listing the controls.
- **Moving components in assembly view, as in SolidWorks:**
  - Left-drag on an instance moves it in the screen plane. Snap to 1 mm with Shift.
  - Select an instance and press `T` (or right-click → "Move with triad") to show a **triad**: TransformControls with arrows for axis moves and rings for axis rotations, 15° snap with Shift. Esc closes it.
  - Changes save with the existing `PATCH .../assembly/instances/{id}`, once on drag end and not on every frame. Keep the numeric transform fields in sync.
  - Ctrl+Z undoes the last move or rotation, on the client, by sending the previous values back with PATCH.
- Remove the old OrbitControls wiring cleanly. You may keep OrbitControls internally if you adapt its button mapping, but the behaviour above is what counts.

### (10) Compact chat
- Make the message bubbles more compact: a smaller line-height and smaller padding.
- Long messages are shown in full (the "Show more" clamp is gone: see CONTRACT-31).

### Layout and testing
- Keep the fit-to-screen layout (no page scroll) and the existing style.
- Test with headless Playwright against Agent S's test server, or your own copy on port **8817** with copies of data and work under `$S/p10w/`. Use the test-user pattern from `$S/p6` to `$S/p8`.
- Test cases:
  - a middle-drag orbit changes the camera, and a left-drag on empty space doesn't
  - Ctrl+1 to Ctrl+8 views
  - middle-click sets the rotation centre
  - the section gizmo can be dragged and rotated (the cut plane changes), and typed values work
  - autoscroll at the bottom versus the "new messages" pill when scrolled up
  - hover and selected visuals in each mode
  - the glow with reduced motion
  - triad move and rotate in assembly view save via PATCH, and undo works
  - the token row renders when the data is present
- No console errors, no page scroll at 1280×720 and 1920×1080.
- Screenshots go to `$S/p10w/*.png`. **Look at them yourself**, especially selection and glow: they must look clean.
- Run `node --check` on the changed JS, using node at `$S/nodeenv/lib/python3.13/site-packages/nodejs_wheel/bin/node`.
- Web files are static, so no restart is needed. Don't restart clad; Agent S does that.

## 2. Agent S (server)

### (2) Version retention
- Per part, keep **v1 (the original) and the 3 newest successful versions**. Failed builds are not versions.
- **Prune** the others:
  - Delete their build artifact dirs (mesh, exports, snapshots of that version) under data/projects.
  - Mark the rows `pruned=1` (a new column) and hide them from every version list in the API and the CLI.
  - Keep the minimal row (number, message, source text, tokens), so comment foreign keys, diffs and token totals stay valid.
  - Comments that belong to a pruned version stay listed in the comment history ("on v5 (removed)"), but have no 3D pin.
  - A `GET` on a pruned version's mesh or files returns 410.
- Run pruning after every successful build and once at startup (idempotent).
- Never prune a version that an open (not addressed or resolved) comment or a draft is anchored to, unless re-anchoring has moved it. Normally re-anchoring moves open comments to the newest version already, so check how it works.
- Make retention configurable with `CLAD_KEEP_VERSIONS=3`.
- The diff endpoint must still work between any two versions that still have source text.

### Removals on the server
- The `part.py` and `log` download routes may stay for the CLI (`clad source` needs the source). Make sure the CLI still works.
- Keep running the print checks in the worker for later. Just remove them from what the UI needs. They can stay in the API.

### (7) Token accounting
- **Columns:** add `versions.tokens_in`, `tokens_out`, `tokens_cache_read` and `tokens_cache_write` (nullable).
- **Built-in designer projects:** `server/designer.py` already sums usage per run (`_usage_add`). Attribute each run's usage to the version(s) it built. If a run built several parts, split by part in proportion, or attribute everything to the last build of each part with a note. Choose and document. You may make **one small, targeted edit** in designer.py for this; tell the resident agent first via COORDINATION.md.
- **Resident projects:** the resident Claude's Claude Code transcript is JSONL under `~/.claude/projects/-home-adminusr/<session-id>.jsonl`, where session-id is in `~/agent/session-id`. Its subagent transcripts are under `~/.claude/projects/-home-adminusr/<session-id>/` (check the layout). Assistant lines carry `message.usage` (input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens) and a `timestamp`.
  - On each successful build of a resident project, the server sums the usage of all assistant lines (main + subagents) with timestamps in the window (`work_started`, `build_finished`].
  - `work_started` is when the resident picked up the work for that project: the time of the first `clad inbox` read, batch pickup or activity for that project after its previous build. The activity module already tracks this.
  - Store the sums on the version.
  - Make the transcript location configurable with `CLAD_CLAUDE_TRANSCRIPTS` (a dir) and `CLAD_RESIDENT_SESSION` (an id, defaulting to the contents of `~/agent/session-id`). If they're missing or unreadable (Docker), the tokens are null.
  - Parse incrementally (remember the file offset) so it stays cheap.
  - It is an approximation when the resident works on several projects at once; document that.
- **API:** version JSON gains `tokens: {in, out, cache_read, cache_write, total} | null`, where total = in + out + cache_read + cache_write. Part JSON gains `tokens_total: {...same...} | null`, summed over all its versions including pruned ones.
- **CLI:** `clad status` and `clad parts` show the tokens.

### (10) Short chat responses
- `CLAUDE.md` live mode: chat messages (`clad say`) must be short: at most 2 sentences or about 300 characters, with no lists unless asked. Details go in comment replies or are left out.
- Tell the resident agent through COORDINATION.md that the built-in designer's system prompt in designer.py needs the same rule. That's their file. Don't edit the prompt yourself; leave it to them.

### Tests
- New pytest tests:
  - retention: v1 plus the 3 newest kept; idempotence; a version with an open comment is protected; pruned versions give 410 and are hidden in lists; diffs still work
  - token parsing from a fixture transcript (main + subagent lines, window boundaries)
  - designer attribution with the fake client
- The full suite must stay green: currently 145 passed, 1 skipped. Run `cd ~/clad && .venv/bin/python -m pytest tests`.
- Test server on port **8818** with copies under `$S/p10s/`. Make it available to Agent W early (as soon as the API fields exist), and log in COORDINATION.md that it's running for W.
- **Going live:**
  - Log, back up `data/` to `~/clad/backup-pre-polish-<ts>`, run the pre-restart checks, then `systemctl --user restart clad`.
  - Check that the live projects kept v1 plus their 3 newest versions (l-bracket-demo, isofix-guide-7, isofix-guide-7-2), and that their comments and diffs are intact.

## 3. Interface (fixed)

- Version JSON: `tokens` as above. Pruned versions are absent from lists.
- Part JSON: `tokens_total`.
- Comment JSON: `version_pruned: bool`.
- Unchanged: instance PATCH, the activity/SSE events and the other endpoints.

## 4. Report back (each agent, under 300 words)

Files changed, test numbers, screenshots (W), deviations, limitations.
