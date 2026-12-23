# Contract 21: renders and animations

Status: approved by the user on 23 Dec 2026 (section 1), being built. Work copy `~/clad-render` (branch `renders`, from `~/clad-next` ebf500d;
agent 3's final commit is merged in before anything is handed over). Nothing here is live.

## 1. Decisions (the user agreed to all five; "Standard should be light")
| # | Question | Decision |
|---|---|---|
| 1 | Where are images made? | Live preview in the browser, final image on the server. Same result on every computer, and Claude can make them without a browser |
| 2 | Which render engine? | LuxCore. Same picture quality as Blender in our test, a quarter of the disk space, half the memory, and a permissive licence (Apache: keep the notice), which is simpler for sharing Clad |
| 3 | Standard look | Light grey studio; dark studio and transparent as options |
| 4 | Where does it start in the UI? | One item "Render" in the project's "..." menu, opening its own window. No new buttons in the main view |
| 5 | When may Claude render? | Only when the user asks |

## 2. Measurements (23 Dec, this VM, 4 cores, no GPU)
Scene: `desktop-cnc`, 83 instances, 2.5 M triangles. Same camera, materials and softboxes for both server engines.

| | LuxCore 2.11.2 | Blender 5.3.1 (bpy) |
|---|---|---|
| Still 1600x1000, total time | 49 s | 45 s |
| Peak memory, still | 1.08 GB (denoiser capped; 2.5 GB without the cap) | 2.05 GB |
| Clip 960x600, per frame | 5.0 s, 0.86 GB | 4.9 s, 1.5 GB |
| Flicker in still areas over 48 frames (mean std, grey levels of 255) | 0.0 to 0.19 | 0.01 to 0.27 |
| Installed size incl. numpy | 248 MB | 1,000 MB |
| Licence | Apache 2.0 | GPL 3 |
| Extra system libraries | none | X11 libraries (libXi, libSM, libICE, ...) |
| Runs in Clad's strict sandbox | yes, unchanged | not tested |
| Known problems | segfaults at interpreter exit or after an exception: the worker ends with `os._exit` after writing its files | none seen |

LuxCore flickered at first (std 1.3, steps up to 20): it needs `renderengine.seed` fixed, a fixed sample count (`batch.haltspp`) and a new session per frame.
Browser (three.js r187, headless Chromium without a GPU, so its times say nothing about a user's PC): the standard mode gives a clean preview, not
studio quality (0.33 GB to load, 0.63 GB at 1600x1000). Path tracing (three-gpu-pathtracer, MIT) runs but stayed noisy here and needs 1.5 to 2.3 GB; left out.
Decisive: over plain `http://` on the network the browser offers neither `VideoEncoder` nor WebGPU (tested with a mapped host name; `127.0.0.1` has both).
Clad is opened that way today, so clips made in the browser would need HTTPS first.

## 3. What gets built
**Stills**: assembly or part; PNG; size presets and custom up to 3840x2160; light, dark or transparent; view = current viewer camera, named view or
azimuth/elevation; automatic framing; hidden instances stay hidden; optional explode factor and cut plane.

**Clips** (MP4 H.264, GIF up to 640 px wide):
- `spin`: turntable, seamless loop.
- `explode`: opens and closes along the same directions as the viewer's explode.
- `motion`: chosen mates run through their limits (`server/mates.py` solver, never outside the limits); springs follow with their real length.
- `cut`: a plane passes through; capped solids via manifold3d (already a dependency).
Mode shapes from the vibration window are a later step, with agent 4.

**Materials**: presets print (any colour), aluminium, steel, brass, rubber, glass, wood, black plastic. Chosen in this order: set by the user or agent for
the part, simulation material of the part, guess from name and library folder, else print plastic in the viewer's part colour.

**Quality**: draft, standard (default), high. Each shows a time estimate from measured sample speed, image size and frame count. High leaves no visible
grain on flat coloured parts at 100 %.

**Materials are remembered**: material and colour per part are stored for the project; the guess from the name is only the starting point.

**Crash safety**: LuxCore can segfault at exit. The image counts as finished when it is written completely, renamed into place and checked, whatever the exit
code; without such an image the render fails with a message. Neither case may leave a job stuck or keep the heavy slot.

## 4. Architecture
- `server/render/`: `store.py` (tables, limits), `scene.py` (instances, poses, materials to a self-contained job dir), `worker.py` (LuxCore, sandboxed),
  `tone.py` (AgX curve), `encode.py` (ffmpeg through `sandbox.run(exec_cmd=...)`; Pillow for GIF), `runner.py` (queue), `routes.py`, `agent.py`.
- Geometry: the full `mesh.json` via `springs.instance_dir(con, row)`, never `view.bin.gz` (lighter, ripples close up). Cache by geometry dir. A
  `geom_key` ending in `~` is a stand-in: wait for the exact shape.
- Spring lengths in a motion clip: at most 12 different lengths per spring are built in the sandbox; frames use the nearest. Same limit for `cut` geometry reuse.
- Queue: `heavy.slot()`. A clip takes minutes, so it gives the slot back after each chunk of about 60 s; simulations and generative runs get their turn.
- Limits: `CLAD_RENDER_THREADS` 4, `CLAD_RENDER_MEM_MB` 2048, `CLAD_RENDER_TIMEOUT` 600 s per chunk, at most 240 frames, 20 finished renders kept per project.
- Schema (additive): `renders` (id, project_id, kind, config, status, progress, error, files, created, started, finished), `render_materials` (part_id, preset, color).
- Routes under `/api/projects/{ref}/renders` (covered by the owner check in `auth.py`): list, create, get, cancel, delete, file; `/api/projects/{ref}/render-materials`.
- Web: `render.html`, `render.js`, `render.css` (own window, three.js preview with the same camera, framing and materials), `renderentry.js` (menu item).
- Shared files with small edits: `server/app.py` (register, delete hooks), `server/projectdelete.py`, `bin/clad`, `web/index.html` (one script tag), `requirements.txt`,
  `Dockerfile`, `README.md`. `web/app.js` is not changed.
- New requirements: `pyluxcore` (installed without its unused CUDA helper package), `imageio-ffmpeg` (68 MB; a separate program, GPL build of ffmpeg, called as a command).
  If they are missing, Clad works as before and the render window says what to install.

## 5. CLI
    clad render PROJECT [--part SLUG] [--view iso|front|...|AZ,EL] [--size 1600x1000] [--look light|dark|transparent] [--explode 0.6] [--cut x=20] [--wait] [-o FILE]
    clad render PROJECT --clip spin|explode|motion|cut [--mates 43,51] [--seconds 4] [--fps 16] [--gif] [--wait] [-o FILE]
    clad render list|cancel PROJECT [ID]          clad render material PROJECT PART PRESET [--color HEX]
It prints the file path, time and size. Proposal for later: designer and MCP tools `render_create`, `render_get` with the same arguments.

## 6. Expected times (4 cores, assembly of this size)
Still 1600x1000: about 50 s. Clip 960x600, 4 s at 16 fps (64 frames): about 5.5 minutes. The window shows the estimate before starting.

## 7. Tests (each test at most 20 runs per task; then stop and report)
Framing and tone curve; materials order; mate motion stays within limits and closes loops; spring lengths per frame; queue gives way to a waiting simulation;
cancel, project delete and server restart during a render; other users get 404; missing packages; still and clip end to end on a small assembly (size, not blank, no flicker above 0.3).

## 8. Steps
1. Server: stills through CLI and API. 2. Clips. 3. Window with preview. 4. Docker bundle, README, proposed CLAUDE.md text, browser test, full suite once.

## 9. Clips as built (step 2)
**API.** `POST /api/projects/{ref}/renders` with `clip: {type: spin|explode|motion|cut, seconds 1-15 (4), fps 10-30 (16), format mp4|gif,
mates [ids], together}`; `cut: "x=20"` (also `"-z"`, `{axis, at, flip}`, `{normal, origin}` as the viewer's section: the normal's side is cut away)
for clips and stills. At most 240 frames, 1920x1080, light or dark; GIF at most 640 px wide. `GET .../file` (video/mp4, image/gif, Range),
`GET .../poster`. Progress `{stage: preparing|springs|cutting|rendering|encoding, frame, frames (different pictures), clip_frames, eta_s}`.
**Pictures.** Camera, lights and floor never move in a clip. A turntable turns the model (highlights and shadow behave like on a real
turntable, the background stays still). Explode: the lowest part stays on the floor, the others rise. Equal frames (both halves of an explode,
cut or symmetric motion; pauses) are rendered once. Cut: the plane goes from nothing cut to 4 % left, or to `at` when given.
Springs between parts: at most 12 built lengths per spring, each frame uses the nearest one, stretched by the small rest so it touches its seats.
**Samples** (960x600, desktop-cnc, 4 cores): 8 (draft) about 3 s per frame, visible speckle; 16 (standard) about 5 s, close to 32;
32 (high) about 9 s. Flicker hardly depends on the count (denoiser, fixed seed): still background 0.004 to 0.03 grey levels of 255 in the upper
corners, 0.05 to 0.5 near the floor where the moving model's light and shadow really change.
**Queue.** A clip holds the heavy slot for one turn (preparing; about 60 s of frames; encoding) and gives it back; waiting stills of the render
queue and simulation or generative runs go in between. A second clip waits for the first. Frames stay as PNG: a crashed turn is tried once
more. **After a server restart a clip goes on** from its frames (the plan is in the database; after the second restart it fails); stills fail as before.
**Modules.** `clip.py` (plan), `motion.py` (poses, read-only), `cutter.py` (manifold3d; its own process, because manifold3d and pyluxcore in one
process abort), `encode.py` (ffmpeg through the sandbox, GIF with Pillow). `CLAD_RENDER_TEST_LOCK` (file) makes a test server share a machine.
