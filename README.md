# Clad

Review 3D-printable parts that Claude designs, by pointing at the model itself.
Claude writes the part as build123d Python code. You look at it in the browser, select faces, edges,
vertices, surface points or whole parts, and leave comments. Claude reads them, changes the code
and builds a new version. Comments stay attached to the right geometry across versions.

## Features (phase 1)
- **3D viewer** (three.js): orbit and pan, standard views, edge display, hover info.
- **Selections:** face, edge, vertex, surface point, whole part, or several at once (Shift+click). In the assembly view Shift+click
  mixes any of these, and whole parts, across instances.
- **Comments:** 3D pins, an automatic screenshot, the camera view, replies, and a status
  (open → addressed → resolved).
- **Anchoring that survives rebuilds:** each comment is matched to the new geometry and marked
  `moved`, `geometry changed` or `geometry gone`.
- **Print checks on every build:** build volume, watertight solid, overhangs, minimum wall thickness,
  features too small to print, hole clearance. The UI does not show them; Claude reads them.
- **Downloads:** STL, 3MF, STEP.
- **Safe builds:** each build runs in a sandboxed process (see "Build sandbox and deleting projects").

## Section profile and lasso selection

- **Section profile:** with Section on, the cut outline is drawn in the 3D view and the left sidebar shows the 2D profile (wheel zooms,
  drag pans, double-click fits) with width x height, cut area and the thinnest wall. Pointing at cut material, in either view, shows the
  wall thickness there. Values come from the display mesh: exact on flat walls, approximate on curves.
- **Lasso:** left-drag in SolidWorks navigation (in an assembly start on empty space), or press **L** and drag (also in trackpad mode).
  It selects the faces, edges or vertices (by the current mode) that are visible and lie entirely inside, or whole parts in Part mode;
  **Shift** adds, **Esc** cancels, at most 40 items.

## Phase 1b: start page, live Claude, chat, measuring
- **Presence:** the UI shows whether Claude is connected (any `clad` call, or a running `clad wait`) and what it is
  doing (`clad activity`).
  A script that waits on behalf of the session on the server (to wake it) uses `clad wait --watcher`, which does not
  count as connected, and reports whether that session can take a message with `POST /api/presence` `{"ready": true|false}`
  (service access only; a report lasts 45 s). With `"project": "<slug>"` the report is about that project's own session
  and counts instead of the server-wide one for that project.
- **Chat per project:** you write messages (optionally with selections and a screenshot); Claude answers with
  `clad say`. Build results appear as system messages.
- **Live mode:** `clad wait` blocks (long-poll, `/api/wait`) until you write a message or comment; `clad inbox` reads them.
- **Exact measuring:** distance (with closest points), angle, parallel check, area, length, radius/diameter via the
  CAD kernel (`part.brep` is saved with every build; older versions get it regenerated on first use).
  `clad measure <project> face:6 face:9`.
- **Start page data:** project thumbnails, `last_activity` ordering. See `docs/CONTRACT-1b.md` for the API.

## Start page
Projects on the left (most recently active first; "..." or right-click to delete), the selected project on the
right: assembly picture, rename, and every part with its picture, size and use in the assembly, in the groups of the parts
tree. Filter parts (not in assembly, open edits, failed build, library), search all projects and parts (`/`), and per part
("..." or right-click) open, show in assembly, rename, add to assembly, download STEP/STL, print or delete. Ctrl/Shift-click
selects several parts to download or delete. Code: `web/home.js`, `web/home.css`, `docs/CONTRACT-27-start-page.md`.
The server draws a picture of the newest version of a part when no viewer has made one (`server/projthumb.py`).

## Simulation (static stress, assemblies, natural frequencies, vibration)
Open **Simulate** in a part (or **Simulations** in the project panel): a separate window where you pick a material, fixtures and
loads on faces, run a linear static analysis (gmsh + CalculiX), and look at von Mises stress, displacement, safety factor and a
reaction check. Studies are saved per project and can be re-run after the part changes. **Assemblies:** tick the assembly's instances as bodies
(each with its own material); touching faces are found automatically (Contacts list, each switchable, hover highlights the pair) and
bonded in ONE conforming mesh (OCC fragment; small gaps fall back to CalculiX `*TIE`). Clad checks floating bodies, overlaps and the
memory estimate before solving. Results: colour map over the assembly, per-body table, weakest body, hide/isolate, explode.
**Modal:** natural frequencies and animated mode shapes (free-free studies skip the 6 rigid modes). The Claude agents set up, run and
read simulations with `sim_setup` / `sim_run` / `sim_results` (designer) or `clad sim new|set|run|results` (CLI), with compact
summaries that name the stress hotspots as `face:N` of a body. Needs `calculix-ccx` (`CLAD_CCX`) and the
gmsh wheel (needs libGLU, libXinerama, libXcursor, libXft, libXfixes, libXrender, libfontconfig, libOpenGL, libgomp:
`sudo apt install libglu1-mesa libxinerama1 libxcursor1 libxft2 libxfixes3 libxrender1 libfontconfig1 libopengl0 libgomp1`).

**Vibration:** how strongly a part or assembly shakes while something runs: a rotating unbalance (motor, spindle), an oscillating force
or torque, or a shaking base, over a frequency range and at named running speeds. Joints, rails, belts, screws and springs can get a
stiffness (N/mm), feet can be flexible, and bought parts count as attached masses. The result shows the vibration of chosen points and
between two points (tool against bed), the response curve with its peaks, the distance to the nearest resonance, the stress, and what 20%
more stiffness or 10% more mass per part would change. Damping, unbalance and most joint stiffnesses are estimates: use the numbers to
compare designs. Moving axes without a stiffness count as locked, and the result then warns that real vibration may be worse.

**Improving a design:** give a vibration study a goal and the parts that may change; a Claude agent then changes one thing at a time,
builds, and calls `sim_improve` (`clad sim improve`). The server compares each round with the start and rejects rounds over the limits. Bending is
checked with a small push at the judged point in x, y and z in every round (and with a linked static study): a round whose bending could not be
checked is "unverified" and never counts as better. A gain that is
only there when a guessed stiffness is right does not count either (checked with the guesses 40% lower and 60% higher); a value you give or type in
the window counts as known. Without
your approval: 8 rounds, 10% more mass, 10% more static bending, a safety factor of at least 2, no new interference, the same outer size.
The rounds are listed in the simulation window. Uses CalculiX like the other simulations; the Docker image needs nothing extra.

## Generative design
Open **Generative design** under Simulations in a part's view. You mark where the part is held (supports) and where it is
loaded (forces, pressure, torque, mass or its own weight, in one or more load cases). Clad finds where material is needed.
The result is one smooth, watertight body with a stress check per load case. You see it in the viewer and download it as STL.
Keep regions (parts or faces that must stay) and keep-outs (holes and tool access) limit where material may go. A check uses CalculiX
on tetrahedra when the shape can be meshed. Otherwise it uses a voxel check, labelled "approximate". The Claude agents set up
and read studies with `clad gen` and can re-model the result in build123d and verify it. Generative runs start only when asked,
and they share one heavy-job slot with simulations. Needs `manifold3d` (pip, in `requirements.txt`) for the exact booleans of
the surface, `scipy`, and CalculiX as above. The `CLAD_GEN_*` variables are in Configuration.

## Renders
Photorealistic still images and video clips of an assembly or one part, made on the server (LuxCore, no GPU needed). Both
are made in their own window in the web UI (**Tools > Render** in the toolbar of an open project: live preview, materials per part, expected time, progress,
cancel) or with the CLI and the API.

    clad render PROJECT [--part SLUG] [--view iso|front|...|AZ,EL] [--size 1600x1000|4k] [--look light|dark|transparent]
                        [--explode 0.6] [--cut x=20] [--quality draft|standard|high] [--wait] [-o FILE]
    clad render PROJECT --clip spin|explode|motion|cut [--mates 43,51] [--together] [--seconds 4] [--fps 16] [--gif] [--wait] [-o FILE]
    clad render list|cancel PROJECT [ID]
    clad render material PROJECT [PART [PRESET]] [--color "#RRGGBB"]

An assembly of 2.5 million triangles takes about 25 s at 1600x1000 and 100 s at 4K on 4 cores (1 to 1.9 GB of memory).
Materials come from your choice, a metal set in a simulation, the part or library folder name, else print plastic in the
viewer's colour. Without pyluxcore the rest of Clad works as before and a render says what to install.

Clips are MP4 (H.264) or GIF (up to 640 px wide), 1 to 15 s at 10 to 30 fps (at most 240 frames, 1920x1080), light or dark:
a turntable, the assembly opening and closing, chosen mates running through their limits (springs between parts follow with
their real shape), or a plane cutting through (closed faces). A clip takes minutes (about 4 to 8 s per different frame at
960x600 on 4 cores); it is rendered in turns of about a minute, so simulations and stills get in between, and it goes on after
a server restart. MP4 needs ffmpeg from the package `imageio-ffmpeg` (in `requirements-render.txt`; a separate GPL program
that Clad only calls); GIF and stills work without it. Settings:
`CLAD_RENDER_THREADS` (4), `CLAD_RENDER_MEM_MB` (2048), `CLAD_RENDER_TIMEOUT` (600 s), `CLAD_RENDER_SAMPLES` (24),
`CLAD_RENDER_KEPT` (20 finished renders per project), `CLAD_RENDER_CHUNK_S` (60 s of clip rendering per turn). LuxCore is
Apache 2.0 licensed.

## Printlist
In the assembly view the **Printlist** button colours everything grey: click an instance when it is printed (green),
right-click to say a part is not a printed part (black). Press the button again for the normal colours. The marks are
kept on the server (`docs/CONTRACT-33-printlist.md`, contract 33).

## Print (Bambu Lab)
The **Print** button (assembly and part view) asks what the parts are made of, then slices them with Bambu Studio on the
server: it chooses how each part lies, fills the plates, tries several layer heights and recommends the finest one that
takes at most 2.2x as long as a standard print. The download is a Bambu Studio project (`.3mf`, or a `.zip` with one per
material): open it, check the filament, slice and print.

Install the slicer once (about 400 MB, Linux x86_64, no sudo): `tools/install_slicer.sh` (into `./slicer`). Without it
Clad runs as usual and the print window says what is missing. **Portainer:** the `Dockerfile` installs it into the image
in a build stage, so deploying or updating the stack as below is all it takes (the build downloads about 190 MB from
GitHub); the limits are the `CLAD_SLICE_*` variables of `docker-compose.yml`.

    clad print PROJECT [--part SLUG] --printer P1S [--nozzle 0.4] --material all=PLA [--material PART=PETG] [-o FILE]
    clad print list PROJECT / show PROJECT JOB
    clad print set PROJECT JOB [--part S --orient N] [--material M] [--layer 0.12] [--set key=value] --why "..."
    clad print done PROJECT JOB "one or two sentences"

Settings: `CLAD_SLICER` (slicer directory, `./slicer`), `CLAD_SLICE_PARALLEL` (2 slicers at once),
`CLAD_SLICE_MEM_MB` (3072, but never more than the free memory allows; `CLAD_SLICE_MEM_RESERVE_MB`, 768, always stays free), `CLAD_SLICE_TIMEOUT` (900 s per plate and quality). A few parts take seconds; large
assemblies whose parts need supports take many minutes. Slicers run in the build sandbox (no network, writes only their
job directory). Setting changes are limited to a fixed list of keys: no G-code and no post-processing scripts.
Bambu Studio is AGPL-3.0; Clad only runs it as a separate program.

## Printer

Clad can show the status of one Bambu Lab printer and copy a file to it. **It never starts, pauses or stops a print**, and
it has no code that could: the only MQTT message it sends asks the printer for its status.

The printer stays in its normal cloud mode, without Developer Mode, so Bambu Handy keeps working. In that mode Bambu
blocks control commands from other software, so **you** start a file in Bambu Handy, Bambu Studio or on the printer.
Bambu does not document whether the status connection and the file upload work in this mode on every model and firmware:
**Test connection** and the test print show what yours does.

Setup (admins only): **Settings > Printer**.
1. Enter the model, IP address, serial number and access code (all on the printer's screen) and press Save. Give the
   printer a fixed address in your router, and put a USB drive or SD card in it.
2. **Test connection** reaches the printer, logs in, waits for a status report, lists its storage and copies, checks and
   deletes a small file. Each step says what failed.
3. **Send test file** slices a 20 x 20 x 2 mm tag and copies it as `Clad-test-HHMM.gcode.3mf`. No file is overwritten.
   Start it yourself; Clad says so when it sees the printer print it.

The status is on that card and in the print window. The server needs to reach TCP ports 8883 and 990 of the printer on
the local network.

The access code is stored encrypted (key derived from `data/secret.key`) and is never shown again. The printer's
certificate cannot be checked against public authorities: Clad remembers it at the first successful test, and when it
changes it stops before sending the code until you trust the new one. Agents (the CLI, MCP, the service token) cannot
use any of this.

| Variable | Default | Meaning |
|---|---|---|
| `CLAD_PRINTER_MQTT_PORT` | `8883` | For tests only |
| `CLAD_PRINTER_FTPS_PORT` | `990` | For tests only |
| `CLAD_PRINTER_ALLOW_LOOPBACK` | unset | `1` allows a printer on this computer (for tests only) |

## Component library
**Library** (home page, `#/library`; folder tree on the left: your own nested folders, drag components and folders to organise, bulk select and delete, admin-only "Deleted" view with restore) holds reusable read-only components: motors (NEMA 17/23), bearings (608, 625, LM8UU),
socket head screws, nuts, 2020 V-slot, MGN12 rail and carriage, a GT2 pulley, plus anything you upload as a STEP file (thumbnail, 3D view with
picking and exact measuring, specs, revisions, "used in"). **Add to project** creates a read-only part (badge "library") pinned to a revision,
with an assembly instance; **Update to latest revision** is up to you. Part code can use a component with `library("nema-17")` (for
cutouts and mounting holes). Claude searches, measures and uses components (`clad lib ...`, designer tools) but cannot change them; only the
creator or an admin edits or deletes. Components are generic approximations (marked "generic") unless you upload an exact model. Data lives in
`<CLAD_DATA>/library/` (covered by the Docker volume); the starter set is generated on first start (`CLAD_LIBRARY_SEED=0` to skip).

## Using it
Open `http://<host>:8801`. Keyboard shortcuts: **F** face, **E** edge, **V** vertex, **P** point,
**S** section, **Esc** clear selection, **Enter** add the comment to the edits (**Shift+Enter** newline).

Claude works through the `clad` CLI:
```bash
clad new "Phone stand"
clad build phone-stand part.py -m "First version"
clad comments phone-stand                   # open comments, with geometry and snapshot paths
clad build phone-stand part.py -m "Thicker base" -a 3,4   # marks comments 3 and 4 as addressed
clad reply 5 "Did you mean the inner or the outer edge?"
clad inbox phone-stand | clad say phone-stand "Done" | clad wait -p phone-stand -t 120
clad activity phone-stand "Thinking about ribs"   # shown in the UI
clad measure phone-stand face:6 face:9              # exact distance, angle, parallel
clad report phone-stand   |   clad source phone-stand   |   clad failed phone-stand
```
A part file must define `part` (a build123d Part, Solid or BuildPart). Units are mm and Z is up;
the print bed is the lowest Z.

## The Designer
Every project is answered by one assistant, **the Designer**: the project owner's own Claude, on their own Claude plan.
There is no API key and no pasted token: Clad is an MCP server (`/mcp`) with a normal browser sign-in, and it never sees
your Claude login. For projects owned by an admin (or without an owner), the Claude Code session on the server itself can
also answer, through the `clad` CLI (`clad wait`, `clad inbox`). It never gets messages, comments or print reviews from
other users' projects. Whichever of the two reads something first has it.

1. In Clad, open **Settings > Connect the Designer** and copy the command shown there, for example
   `claude mcp add --transport http clad https://clad.example.com/mcp`. Run it in a terminal.
2. In Claude Code type `/mcp`, pick **clad** and sign in. Your browser opens: log in to Clad and press **Allow**.
3. Ask Claude: "Watch my Clad projects".

In claude.ai, add a custom connector with the same `/mcp` address (the server must be reachable from the internet).
Settings lists the connected apps; **Disconnect** cuts one off at once. Changing your password disconnects all of them.

The Designer connected this way only reaches projects you own. It can't delete projects, resolve comments, change the library or see your
password or keys. It can also list, add, move, remove, check and mate assembly instances. Messages wait while it isn't
connected, and it only answers while you have it working.

**HTTPS is required.** Sign-in works on `http://localhost` (same computer) or on an `https://` address. It does not work
on a plain `http://` LAN address such as `http://192.168.1.20:8801`; Settings says so there.

### Behind a reverse proxy
- Set `CLAD_PUBLIC_URL=https://clad.example.com` (more origins: `CLAD_MCP_ORIGINS`). Requests to `/mcp` and `/oauth/*`
  with any other `Host` are refused (421), except `localhost`.
- The proxy must pass the `Host` header unchanged and must **not buffer** responses (nginx: `proxy_set_header Host $host;
  proxy_buffering off; proxy_read_timeout 300s;`).
- Set `CLAD_SECURE_COOKIES=1`, and set `CLAD_TRUST_LOOPBACK=0` when the proxy runs on the same host (otherwise every
  proxied request without a session counts as local and gets admin access to `/api`).

## Option 1: regular app (default)
```bash
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt
uv pip install --python .venv/bin/python --no-deps -r requirements-render.txt      # renders (LuxCore)
sudo apt install libgl1          # needed by the OpenCascade CAD kernel
.venv/bin/python -m server.serve     # env: CLAD_HOST, CLAD_PORT, CLAD_SHUTDOWN_TIMEOUT (default build timeout + 30)
```
On this VM it runs as the systemd user service `clad.service`:
`systemctl --user status|restart clad`, logs: `journalctl --user -u clad -f`.

## Option 2: Docker / Portainer
**A. Portainer → Stacks → Add stack → Repository:** point it at a Git repo holding this folder.
Portainer builds the image from the `Dockerfile`.
**Updating:** open the stack, press **Pull and redeploy** and leave **Re-pull image** off: the images are built from the
repository, not pulled from a registry (`pull_policy: build` rebuilds them on every deploy).

**B. Build on the Docker host, then use the Portainer web editor:**
```bash
docker build -t clad:latest .
```
Paste `docker-compose.yml` into Portainer and remove the `build:` and `pull_policy: build` lines.

**CLI:** `docker compose up -d --build`

Needs Docker Engine 28 or newer. Builds need Landlock on the host (kernel 5.13+) and Docker's default seccomp profile;
there is no systemd in the container, so a build is limited by rlimits and the container's own limits.

Stack variables: `HOST_PORT` (8801), `CLAD_BUILD_TIMEOUT` (120 s), `CLAD_BUILD_MEM_MB` (4096), `CLAD_WARM` (1), `CLAD_WARM_IDLE` (600), `CLAD_GEN_MEM_MB` (2560),
`CLAD_GEN_TIMEOUT` (1800 s), `CLAD_GEN_MAX_CELLS` (300000), `CLAD_GEN_THREADS` (4).
Data (database, versions, snapshots, `service.token`) is stored in the `clad-data` volume.
Stop the regular app first if both would use port 8801.

**Portainer steps for accounts:** (1) deploy the stack, (2) open `http://<host>:8801`, (3) **create the first account:
it becomes the admin**, (4) put Clad behind HTTPS (reverse proxy) before exposing it beyond a trusted network and set
`CLAD_SECURE_COOKIES=1`, (5) set `CLAD_SIGNUP=closed` once everyone has an account, (6) set `CLAD_PUBLIC_URL` to the
https address, and each user connects the Designer from Settings. The stack sets `CLAD_TRUST_LOOPBACK=0`, so the `clad`
CLI inside the container needs the service token (it reads `/data/service.token` automatically).

**Upgrading from a version with the built-in API designer:** on first start the database drops the assistant choice and
the stored API keys (`api_key` columns; the file is vacuumed). `data/secret.key`, which encrypted those keys, is not
deleted (the printer's access code is now encrypted with a key derived from it, so keep it if you set up a printer). Database backups made before the upgrade still contain the encrypted keys.
`CLAD_SECRET_KEY` and `ANTHROPIC_API_KEY` are no longer used.

## Claude in Docker
An optional second container runs Claude Code as the Designer for host projects (yours and unowned ones). It can reach
the Clad server with a scoped token (design work only) and, through a small proxy, `api.anthropic.com`, `claude.ai` and
`platform.claude.com`. Nothing else: no host folders, no Docker socket, a read-only system and no capabilities. Don't run
the regular app's dispatcher on the same data.

**Portainer**
1. Deploy the stack with the variable `COMPOSE_PROFILES=designer` (choose the repository method: it has to build).
2. Open the console of the `clad` container, run `cat /data/designer.token`.
3. Add the stack variable `CLAD_DESIGNER_TOKEN` with that content (and `ANTHROPIC_API_KEY` if you use one) and update
   the stack.
4. Without an API key: log in once on the Docker host, `docker compose run --rm designer claude`, type `/login`, open
   the printed link, paste the code, then `/exit`. (In Portainer: console of the `designer` container, `claude`.)

**CLI**
```bash
docker compose --profile designer up -d --build
echo "CLAD_DESIGNER_TOKEN=$(docker compose exec -T clad cat /data/designer.token)" >> .env
docker compose --profile designer run --rm designer claude      # once: /login, then /exit
docker compose --profile designer up -d
```
An API key instead of the login: put `ANTHROPIC_API_KEY=...` in `designer.env` next to the compose file (Portainer: a
stack variable). `ANTHROPIC_MODEL` goes there too. The login stays in the `clad-designer-home` volume. A prompt in a host project starts that project's session.
**Docker Engine 28 or newer only.** At every start the designer tests that it is shut in: no default route, no public
address answers, the Docker host does not answer on the network's gateway address, and only `clad:8801` and the proxy
do. Otherwise it logs `isolation check FAILED` and exits; no session and no login runs. An older engine that ignores
`gateway_mode_ipv4: isolated` leaves the host on the network and fails this test (one that rejects the option cannot
create the network at all).

Stack variables: `DESIGNER_MAX_SESSIONS` (3), `CLAD_DESIGNER_SUBNET` (172.30.99.0/24; change it if
taken). Keep `CLAD_FORWARDED_ALLOW_IPS` away from `*`. Logs: `docker compose logs designer egress-proxy` (the proxy logs
what it refuses). The designer reports its live status, subagents, tokens per version and (claude.ai subscriptions)
the plan's 5-hour and weekly use to Clad, so the viewer looks as with a session on the server.

## Local mode (the desktop app's own server, Linux x86_64)

`tools/build_local_bundle.sh` builds `clad-local-<version>-linux-x86_64.tar.zst` (Python, the server, its packages) and the
optional `clad-pack-{sim,render,print}-<version>-...` archives into `dist/`. Publish them in the release of that version and
list each in `clad-desktop.manifest` (`file <name> <size> <sha256>`) before it is signed.

    clad-local/bin/clad-local serve --data DIR --port 0 --ready-file FILE
    clad-local/bin/clad-local version

- Listens on 127.0.0.1 only. One owner account; `FILE` gets `{"version","port","login_url","pid"}`, and `login_url` signs in
  once, within 60 s. Sign-up is off. `SIGTERM` stops it and its jobs; it also stops when the program that started it ends.
- Exit codes: 0 stopped, 1 unexpected error, 2 wrong arguments, 3 already running on this data folder, 4 data folder
  unusable, 5 port unusable, 6 cannot start.
- Packs are installed from the app's windows (one "Install" button) into `clad-local/packs/`, from `CLAD_PACK_URL` (the folder
  with the signed manifest) checked with `CLAD_PACK_PUBKEY` (ed25519, 64 hex digits).
- Needs glibc 2.34 (the simulation and print packs: 2.38 / 2.39), libGL, and for builds Linux 5.13+ with Landlock.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `CLAD_DATA` | `./data` (`/data` in Docker) | Database, builds, snapshots |
| `CLAD_BUILD_TIMEOUT` | `120` | Seconds before a build is stopped |
| `CLAD_BUILD_MEM_MB` | `4096` | Memory limit per build |
| `CLAD_SANDBOX` | `strict` | `strict`: a build fails ("sandbox unavailable: ...") if Landlock/seccomp cannot be applied. `off`: development only, logged loudly |
| `CLAD_BUILD_CPU_PCT` / `CLAD_BUILD_TASKS` | `400` / `256` | cgroup CPUQuota (percent of one core) and TasksMax per build |
| `CLAD_MAX_OUTPUT_MB` | `200` | Largest file a build may leave in its output directory |
| `CLAD_WARM` / `CLAD_WARM_IDLE` | `1` / `600` | Keep one spare build worker with the CAD kernel already loaded (about 300 MB while it waits), stopped after this many seconds without builds. `CLAD_WARM=0` turns it off |
| `CLAD_URL` | `http://127.0.0.1:8801` | Server the CLI talks to |
| `CLAD_PUBLIC_URL` | unset | Public base URL of this server (e.g. `https://clad.example.com`). The server reports it in `/healthz`; the CLI uses it for printed links (its own `CLAD_PUBLIC_URL` wins, else the server's, else `CLAD_URL`). Also the https origin users need to connect their own Claude from other computers |
| `CLAD_CLAUDE_TRANSCRIPTS` | unset | Directory of Claude Code session transcripts. Together with `CLAD_RESIDENT_SESSION` (session id) or `CLAD_RESIDENT_SESSION_FILE` (file holding the id) it turns on token accounting for the Claude Code session on this server; otherwise tokens are null |
| `CLAD_PROJECT_SESSIONS_FILE` | unset | JSON file naming one Claude Code session per project, written by a dispatcher: `{"version": 1, "projects": {"<slug>": {"project_id": 8, "session_id": "<uuid>"}}}`. When set, a project's live status, subagents and token counts come only from its listed session (transcripts under `CLAD_CLAUDE_TRANSCRIPTS`) and the resident session never counts for it. A project not listed, an entry with another project id or an unreadable file means no session: the status follows the `clad` calls alone and tokens are null |
| `CLAD_USAGE_FILE` | unset | JSON file with the host owner's Claude plan usage (5-hour and weekly window), written by the host's Claude Code status line. Turns on the usage robot over the chat (admins only, on host projects: their own and unowned ones). While the Designer works or a part builds, the robot puts on a hard hat and works too: it shovels, hammers, saws or reads the plan, and welds, stacks, measures and tightens a bolt through the build stages. While the Designer is not connected the robot plays dead. In Docker, mount the file's directory read-only: the file is replaced atomically |
| `CLAD_CCX` | `ccx` on PATH | CalculiX solver binary for simulations (Docker image: `/opt/ccx/bin/ccx`, from `tools/local/ccx-lock.txt`; Ubuntu: `apt-get install calculix-ccx`) |
| `CLAD_SIM_WAIT` | `240` | Seconds the Designer's `sim_run` tool waits for a run (queue included) before answering "still running" |
| `CLAD_SIM_IMPROVE` | `1` | `0` switches the improvement loop off (no `sim_improve` tool, no rounds in the window); vibration studies keep working. Read at start |
| `CLAD_SIM_MEM_MB` / `CLAD_SIM_TIMEOUT` / `CLAD_SIM_MAX_DOF` | `3072` / `600` / `400000` | Memory limit (MB), time limit (s) and largest mesh (degrees of freedom) of a simulation run |
| `CLAD_GEN_MEM_MB` / `CLAD_GEN_TIMEOUT` | `2560` / `1800` | Memory limit (MB) and time limit (s per stage) of a generative design run |
| `CLAD_GEN_MAX_CELLS` / `CLAD_GEN_THREADS` | `300000` / `4` | Largest grid (active cells) of a generative run and CPU threads of its solver |
| `CLAD_CHECK_MEM_MB` / `CLAD_CHECK_TIMEOUT` | `2048` / `300` | Memory limit (MB) and time limit (s) of an assembly interference check |
| `CLAD_SIGNUP` | `open` | `closed` stops new sign-ups (the very first account can always be created) |
| `CLAD_TRUST_LOOPBACK` | `1` (`0` in Docker) | Requests from 127.0.0.1/::1 without a session act as the admin service |
| `CLAD_TOKEN` | `<data>/service.token` | Bearer token the `clad` CLI sends |
| `CLAD_DESIGNER_TOKEN_FILE` | `<data>/designer.token` | Token of the designer container: design work in host projects only, everything else refused. Created on first start |
| `CLAD_DESIGNER_NET` | unset | Networks (CIDR, comma separated) from which only the designer token is accepted, on every path |
| `CLAD_MCP_ORIGINS` | none | Further allowed origins for that sign-in, comma separated |
| `CLAD_MCP_ACCESS_TTL` | `3600` | Lifetime of MCP access tokens in seconds (refreshed automatically) |
| `CLAD_IMPORT_MAX_MB` | `4096` | Largest `.cladproj` or `.cladlib` accepted by an import, packed and unpacked |
| `CLAD_SECURE_COOKIES` | unset | `1` adds `Secure` to the session cookie (use behind HTTPS) |

## Accounts and login
- **Accounts:** sign up and log in on the web page (`#/signup`, `#/login`) with a name and a password; no email. A name is
  3 to 40 letters, digits, spaces or `-_.` and unique regardless of case. Accounts from older versions log in with their name
  or their email address; if two had the same name, the newer one got `-2` (printed in the log). The first account is the admin and takes over
  the projects that existed before accounts. Users see only their own projects
  (other people's projects answer 404 everywhere); admins see all. Passwords use scrypt; sessions are random tokens in an
  HttpOnly cookie, stored only as SHA-256 hashes, valid 30 days (sliding). Login is limited to 10 failures per name and per
  IP per 15 minutes.
- **New project:** import a STEP file, or describe the part (a prompt plus up to 6 PNG/JPEG/WebP/GIF pictures of 5 MB
  each, by drop, paste or picker). The prompt and pictures become the first chat message, which the Designer picks up
  when it is connected.
- **CLI:** the `clad` CLI and other tools on the same host work via loopback requests, or the bearer token in
  `data/service.token` (CLI: `CLAD_TOKEN` or the file), and act as admin. `clad wait` and `clad inbox` only see projects
  owned by an admin or without an owner. `clad inbox` prints `    image: <path>` lines for attached images.
- **Tests:** `uv pip install -r requirements-dev.txt` then `.venv/bin/python -m pytest tests` (no real API calls).

## Build sandbox and deleting projects
Every build, STEP import and measurement runs user code or parses user files in a sandboxed subprocess
(`server/sandbox.py`, `server/sandbox_exec.py`). Layers: a clean environment (no `CLAD_*`/`ANTHROPIC_*`/D-Bus), rlimits,
`no_new_privs`, **Landlock** (read-only allow-list of Python, the venv, system libraries and `server/`; read-write only the
build's own directory; no TCP bind/connect; no signals or abstract unix sockets outside the sandbox), **seccomp** (no
sockets, ptrace, exec, mount, namespaces, bpf, io_uring, ...) and, where `systemd-run --user --scope` works, **cgroup**
limits (MemoryMax, TasksMax, CPUQuota, RuntimeMaxSec; the whole scope is killed on timeout). The AST check in `server/designer.py`
is only a friendlier early error. Output directories are scrubbed of symlinks and oversized files after each build.
Docker: Landlock and seccomp need no privileges, so the compose file is not `privileged`; there is no systemd in the
container, so cgroup limits fall back to rlimits plus the compose `pids_limit`/memory limit. Docker's default seccomp
profile must allow the `landlock_*` syscalls (newer engines do); otherwise builds fail closed with "sandbox unavailable".

Projects can be deleted from the "..." menu of a project on the start page or in the project header (type the project name to
confirm), via `DELETE /api/projects/{ref}` (owner or admin) or `clad delete PROJECT --yes`.

## Moving a project to another server
**Export project** (the "..." menu of a project, or the menu top right) downloads `<slug>-<date>.cladproj`. On the other
server drop that file on the start page or press **Import**. It always becomes a new project, owned by whoever imports it
(a taken name gets `-2`). CLI: `clad export PROJECT out.cladproj`, `clad import-project file.cladproj` (the CLI's service
token imports as an unowned project). API: `GET /api/projects/{ref}/export` (owner or admin),
`POST /api/projects/import` with the file as the body. The designer token can do neither.

- **In the file:** project settings, groups, parts with their code (and `source.step`), every kept version with its meshes
  and exports, assembly, mates, springs, printlist marks, comments, chat and images, questions, batches, simulation and
  generative studies with results, renders, print jobs, and the library components it uses. A component that is already
  there (same geometry) is reused, else it is added to the library folder "Imported".
- **Not in the file:** accounts, sessions, tokens, other projects, server and printer settings, Claude transcripts, the
  activity log, failed builds, mesh and slice caches. A running simulation, render or print job is left out.
- **Importing** runs no code from the file. Names, sizes, types and every stored id are checked; a file from a newer format
  is refused. `CLAD_IMPORT_MAX_MB` (4096) limits the file and what it unpacks to. Behind a reverse proxy, allow request
  bodies of that size.

## Moving the component library to another server
**Export** on the library page (or **Export folder** in a folder's menu, or **Export N** in select mode) downloads
`<server>-library-<date>.cladlib`; **Import** on the other server's library page (or drop the file on it) adds it. Nothing is
deleted or overwritten: components that are already there are skipped, newer revisions of one are appended (only for its
creator or an admin), and one with another history is added under a new name (`-2`). CLI: `clad library export OUT.cladlib
[--folder PATH] [--items a,b]`, `clad library import FILE.cladlib --user NAME` (importing needs a user account; the password is
asked for, or read from `CLAD_PASSWORD`).

## Security
Clad now has accounts (see above). Put it behind HTTPS before exposing it beyond a trusted network (private network or Tailscale).
Part files are executed as Python. They run in the build sandbox (see "Build sandbox and deleting projects"): no network,
no files outside the build directory, and limits on time and memory. It fails closed. Code written through the design tools
also goes through a best-effort filter (no os/sys/subprocess/file access) first. Docker adds a further layer on shared servers.

## Roadmap
Phase 2 (done): 2D section profiles with wall-thickness readout, lasso region selection, version diff (changed `part.py`
lines and parameters).
Phase 3 (done): generative design (loads and supports, then topology optimization).
Phase 4 (done): bring your own Claude (MCP server).
See `PLAN.md`.


## Phase 2/3: STEP import, parts and assemblies
- **Data model:** Project > Parts > Versions (comments, anchors and checks stay per version) and Project > Assembly >
  Instances (part, tx/ty/tz in mm, rx/ry/rz in degrees applied X, then Y, then Z, then translate; visible). The chat is
  per project. Startup migrates old data automatically (idempotent; `data/` and `work/` are copied to
  `backup-pre-assembly-<timestamp>/` first): the former build plates and placements are dropped; multi-part projects get
  one instance per formerly placed part at the origin.
- **STEP import:** drag `.step`/`.stp` files onto the home page (creates a project) or onto a project, or use the Import
  STEP buttons, `clad import`, or `POST /api/projects/import` and `POST /api/projects/{ref}/import` (multipart `file`,
  `name`, `split`; max 100 MB, built in the sandboxed worker). Files with several solids become one part per solid
  (unless `split=false` / `--no-split`) **and an assembly**: each part's `part.py` moves its solid onto the bed
  (min Z = 0, centred in XY) and its instance puts it back at the original STEP position. An imported part is a normal
  part whose `part.py` loads `source.step`, so it can be edited with booleans and fillets later.
- **Assembly view** (default when a project has instances): instance tree with visibility (eye), Isolate / Show all,
  face / edge / vertex picking, section plane, measure across instances, comments on a face of an instance (stored on
  that part's version, with the instance and world point), moving by dragging or with a triad (**T** or right-click >
  Move with triad, **Ctrl+Z** undoes), Remove from assembly in the right-click menu, interference check (exact OpenCascade
  overlap in a sandboxed worker; failed builds; floating instances as warnings), export of the assembly as STEP / 3MF /
  STL, parts list with Add to assembly / Open. **Part view** is the review viewer for one
  part (breadcrumb Project > Assembly > part). Hashes: `#/<project>`, `#/<project>/assembly`,
  `#/<project>/part/<slug>[/v<n>]`. A project with a single part and no instances opens in Part view.
- **Mates:** agents set mates between instances (fastened, revolute, slider, cylindrical, planar, ball) with joint values
  and limits, and can ground an instance. The UI does not show mates, but you can drag mated parts along their free
  directions. CLI: `clad mate`, `clad mates`, `clad ground`.
- **Springs and other flexible parts:** a part made with `compression_spring()` or `flex()` in its `part.py` has a real shape
  for every length in its range. Agents set the installed length, the force, or two seats that the spring sits between; it then
  follows those parts when they move or are rebuilt. The check reports a spring that does not fit, sits skewed or lost a seat,
  and the check, exports, measuring and simulations use the compressed shape. The preload force of a spring is not part of a
  simulation. CLI: `clad spring`.
- **API:** part-scoped routes live under `/api/projects/{ref}/parts/{part}/...` (versions, comments, mesh, files, measure,
  thumbnail, last_failed); the old project-level routes resolve to the first part. Assembly: `GET/PUT
  /api/projects/{ref}/assembly`, `POST /assembly/instances`, `PATCH/DELETE /assembly/instances/{id}`, `GET
  /assembly/check`, `GET /assembly/export.step|3mf|stl`, `POST /assembly/measure` (picks carry an `instance`).
  CLI: `clad asm ...` (see `bin/clad`).
- **Config:** `CLAD_WORK` (part work dirs, default `./work`, `/data/work` in Docker), `CLAD_MAX_IMPORT_MB` (100),
  `CLAD_BACKUP_DIR` (migration backup location).

## Live activity (contract 6)
You can see, live, that Claude is working on a part.
- **Server** (`server/activity.py`): per-project step stream (table `activity`), a work state (idle, listening, working,
  building), read receipts (`seen_by_claude_at` on messages and comments), `GET /api/projects/{ref}/events` (Server-Sent
  Events: activity, message, receipt, version, comments, assembly, project, presence, ping every 15 s),
  `GET|POST /api/projects/{ref}/activity`, and `GET /api/projects/{ref}/parts/{part}/versions/{n}/diff?against=N-1`
  (unified diff of part.py plus changed top-level constants).
- **Automatic steps:** the `clad` CLI sends `X-Clad-Agent: claude`; the server turns inbox/wait, comments, source, measure,
  asm and say calls into steps. Builds report stages (queued, running part.py, exporting, meshing, print checks,
  re-anchoring) from the worker's `@@stage` stdout lines (through `sandbox.run(on_line=...)`), with elapsed seconds.
  `clad activity PROJECT [--part SLUG] [--comments 3,4] "text"` adds a step, `--done` ends the work.
  Env for tests: `CLAD_WORK_TTL` (600 s), `CLAD_ACK_GRACE` (90 s), `CLAD_SSE_KEEPALIVE` (15 s).
- **UI** (`web/live.js`, `web/live.css`): work banner in the viewer (click for the last 8 steps, stage bar while building,
  red with the error on failure), 4-state presence pill, "Sent / Seen by Claude" receipts and a working indicator in the
  chat, "Claude is working on this" on comments, spinners on the part in the parts list and instance tree, a pulsing accent outline
  drawn on the part's 3D geometry (inverted hull + feature edges; in an assembly only the instances of that part, following
  instance transforms; steady under `prefers-reduced-motion`), and new versions load automatically with a toast and a "What changed" diff panel. Polling remains as a fallback
  (slow while the event stream is up). `prefers-reduced-motion` turns the animations off.
- **Robust build state:** `create_version` ends the building state at once on any exception or early return
  (`Build.abort`), not after the timeout.
- **STEP import progress:** imports are user actions, so they get their own `import` entry in the activity state (never the
  Claude working/building state or the presence pill). Stages go to the step stream and SSE: Reading, Found N solids,
  Building part i of N (with the build's own stage lines), Placing in assembly, done or failed with the error. The banner
  shows "Importing FILE · part 2 of 3" in a neutral colour. The browser uploads with XMLHttpRequest and shows the upload
  percentage (home page, project, New project dialog). Limitation: a new project does not exist until its first file is
  read, so the home page shows "processing on the server" after the upload instead of stages.

## Large assemblies: viewer meshes and caches
- **View mesh:** the viewer loads `GET /api/versions/{id}/mesh.bin`, a compressed binary form of the version's `mesh.json`, and falls back to
  `/api/versions/{id}/mesh` (JSON). It is stored as `view.bin.gz` next to `mesh.json`, written after a build or on the first request, and can
  be deleted at any time: it is made again from `mesh.json`. Instances carry a `mesh_key` (content hash), so identical parts are loaded once.
- **Very heavy parts** (more than 100,000 triangles, e.g. detailed motors and springs) get a lighter mesh in `view.bin.gz` only. Zoomed in
  very far, their round surfaces look slightly rippled, and thin ribs seen edge-on can show extra lines. `mesh.json` always keeps the full mesh, and exact measuring,
  simulations and the STL, 3MF and STEP files don't use the lighter one. Such a build takes a few seconds longer. All other parts keep their full mesh.
- **Heavy parts built earlier** keep the full mesh in the viewer until you run this once (add `--dry-run` to see the effect first). It writes only `view.bin.gz`,
  and leaves a part alone when any face, edge or vertex does not match. After deleting a `view.bin.gz`, run it again for that part's project:
  ```bash
  cd ~/clad && CLAD_DATA=~/clad/data LD_LIBRARY_PATH=~/clad/syslibs/root/usr/lib/x86_64-linux-gnu \
    .venv/bin/python -m server.viewmesh --remesh --all        # or: --remesh PROJECT
  ```
- **Going back to a version of Clad without this:** delete the `view.bin.gz` files first (`find ~/clad/data -name view.bin.gz -delete`); older code takes
  them for extra files of the part and copies them into new versions.
- **Interference check:** results are remembered per pair of instances, so after moving one instance only its own pairs are checked again.
- **Drawing:** the viewer redraws only when something changed, plus once a second as a safety net.
- **Upgrading three.js:** `web/bvh.js` (fast picking) replaces an internal three.js function. Run `node --test tests/bvh.test.mjs` after every
  upgrade of `web/vendor`.

## Version retention and token accounting
- Per part Clad keeps v1 (the original) and the `CLAD_KEEP_VERSIONS` (default 3) newest versions. Older ones are pruned
  after each build and at startup: their build files are deleted, the row (number, message, source, tokens) stays so
  comments, diffs and token totals keep working. Pruned versions are hidden from lists and answer 410 for mesh/files.
  An open comment or draft that has no anchor on a kept version protects its version.
- Tokens per version (`tokens` in the version JSON, `tokens_total` per part, `clad status PROJECT`, `clad parts`):
  only work by the Claude Code session on this server is counted: its transcript (`CLAD_CLAUDE_TRANSCRIPTS`, `CLAD_RESIDENT_SESSION` or
  `CLAD_RESIDENT_SESSION_FILE`; all three must be set, there are no defaults) is summed over the window from work pickup to the build. It is an approximation when the
  session works on several projects at once. With `CLAD_PROJECT_SESSIONS_FILE` set, only the project's own session counts,
  since the project's previous version. Without a readable transcript (Docker) the tokens are null.

## License
Clad is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License
as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version
(`AGPL-3.0-or-later`, see [LICENSE](LICENSE)). If you run a modified Clad for other people over a network, you must
offer them its source. Bundled third-party programs keep their own licences (listed in each download's `LICENSES/`).
