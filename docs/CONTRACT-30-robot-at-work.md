# Contract 30: the robot at work

User request, 2026-12-25: "When claude is building, I want to see the robot do some animations. Like building something or shoveling, welding etc."
Extends contract 25 (`web/robot.js`, `web/robot.css`). Client only: no server change. Read contract 25 first; its rules stay unless changed here.

## When
Source: the state that `web/live.js` already has (SSE, contract 24): `working`, `building` (with `stage`), else not working. No new polling or requests. Let live.js
hand it over in the smallest clean way (e.g. a getter on `window.CladLive` plus one event or call when it changes); the robot must agree with the `#cstatus` line at all times
(the line says nothing while the Designer only listens, is connected or is away; away, the robot plays dead: CONTRACT-31).
Only this project's work counts. The robot stays limited to who sees it today (`eligible()`, data available).

## The work scene
At rest the robot only peeks (or plays dead while the Designer is not connected, CONTRACT-31). When work starts it climbs up onto the ledge with a yellow-orange hard hat on (the antenna sticks out through it) and works at a little job site beside it, at its left.
When work ends it finishes the move, does a short cheer (about 1.5 s; a failed build: a puff of smoke and a head shake, about 2 s), takes the hat off and sinks back to peeking.

| Situation | Scene |
|---|---|
| `working` | rotates through **shovel** (digs from a small heap, dirt flies over its shoulder), **hammer** (nails a plank, small impact lines), **saw** (saws a beam, sawdust), **blueprint** (holds a plan, eyes scan it, scratches its head). A new one every 20 to 30 s, never the same twice in a row |
| `building`: `queued` | taps its foot, holding a wrench |
| `building`: `running` | **weld**: welding mask down over the visor, flickering blue-white arc, sparks, a glow on its body |
| `building`: `exporting`, `meshing` | **stack**: a small crane hook or its hands stack blocks into a little part |
| `building`: `checks` | **measure**: calipers or a magnifier over the part, a green tick now and then |
| `building`: `anchoring` | **wrench**: tightens a bolt |

- Builds can be short: show each scene at least 2.5 s before going to the next stage's scene, skip stages that are over by then; the end cheer may be delayed by this at most 2.5 s.
- State flapping under 1.5 s must not make it jump up and down.
- The movements must read clearly at real size (robot about 64 px wide): big, simple silhouettes, a strong anticipation / hit / settle rhythm, tools held in the hands (mitts on the handle all through the movement), impact and particles
  timed to the hit. Charming, not generic. Body and head move along with the work, the eyes follow the tool. Same drawing style and palette variables as the robot; safety orange may use `--accent`/`--warn`, the arc `--info` and white.
- The face keeps the usage mood (eye colour, antenna light), also when working. In `exhausted` it works slower.

## Space
- It must not cover messages, the status text, the "New messages" pill, attached images or the Send button. So while it works, the `#cstatus` row grows to give it room (as low as possible, at most 84 px): the text stays at the left and may use two lines with an ellipsis; robot and job site at the right, about 130 px wide.
- The growing and shrinking is one short transition and keeps the chat scrolled to the bottom when it was there (and doesn't move the reading position when it was not). No layout jumps between scenes.
- When `#right` is narrow or the window low (900x600), use a smaller scene rather than squeezing the text away.

## Hover, focus, tap
As now: the bubble with the limits opens, with the same funny line and numbers. While at work it pauses, looks at you and holds its tool; after closing it goes on. Bubble head line unchanged; one extra small line at the bottom: what it is doing in a joking way
(per scene 2 or 3 short lines, e.g. weld: "Do not look at the arc."). The bubble must clear the raised robot. aria-label adds "Working." or "Building." No live region: it must not talk on its own.

## Performance and accessibility
- Animate only `transform` and `opacity` (the row's height change is the one exception), CSS keyframes only, no JS frame loop, nothing that triggers renders of the 3D view. Only the active scene is in the DOM or displayed. At most about 12 particles.
- Everything pauses when the page is hidden, the Comments tab is open, or the robot isn't shown.
- Measure: with the weld scene running, the page's main-thread time over 5 s stays close to the resting robot; report both numbers.
- No fast full flashes: the welding arc flickers in a small area only, at most 3 opacity changes per second with large contrast, the rest is subtle.
- `prefers-reduced-motion`: no movement; the robot stands raised with its hard hat and the tool of the scene, still picture.

## Code
Scenes in their own file `web/robotwork.js` + `web/robotwork.css` when that keeps robot.js readable; a scene is data (svg + css class), adding one must be easy. Reuse the existing bot drawing and arms.
Rerun-safe with what is there: don't edit the `*entry.js` files, `sim/gen/render/print` pages, `appwindow.js` or `desktop/` (another session is working on them); in `style.css` change nothing.

## Tests (each test at most 20 runs)
- `tests/browser_robot_work.py` (pattern `browser_usage_robot.py`, port 8864): drive the real states through the server's activity API as the agent (as `browser_live_status.py` does), and through a test hook for single scenes. Check: each stage shows its scene, minimum times,
  rotation without repeats, flapping, end cheer and failed end, back to rest, no overlap with text, messages, pill, thumbnails, Send at 1300x800 and 900x600, scroll position kept, hover and Esc during work, reduced motion, hidden tab pauses, no console errors.
- Then once: `browser_usage_robot.py`, `browser_live_status.py`.
- Contact sheets for reviewing: per scene 8 frames over one loop, at 3x scale, in `.shots/work-<scene>.png`, plus the whole chat panel at real size, plus one animated GIF or MP4 of all scenes (Pillow or the installed imageio-ffmpeg; no new packages).

## Docs
README: extend the robot paragraph with one or two sentences.
