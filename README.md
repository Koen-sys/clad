# Clad

Review 3D-printable parts that Claude designs, by pointing at the model itself.
Claude writes the part as build123d Python code. You look at it in the browser, select faces, edges,
vertices, surface points or a section plane, and leave comments. Claude reads them, changes the code
and builds a new version. Comments stay attached to the right geometry across versions.

## Features (phase 1)
- **3D viewer** (three.js): orbit and pan, standard views, edge display, hover info.
- **Selections:** face, edge, vertex, surface point, a section plane, or several at once (Shift+click).
- **Comments:** 3D pins, an automatic screenshot, the camera view, replies, and a status
  (open → addressed → resolved).
- **Anchoring that survives rebuilds:** each comment is matched to the new geometry and marked
  `moved`, `geometry changed` or `geometry gone`.
- **Print checks on every build:** build volume, watertight solid, overhangs (with a heat overlay),
  minimum wall thickness, features too small to print, hole clearance.
- **Downloads:** STL, 3MF, STEP, part.py, build log.
- **Printer profile per project:** build volume, nozzle, layer height, material, max overhang.
- **Safe builds:** each build runs in a separate process with time and memory limits.

## Phase 1b: start page, live Claude, chat, measuring
- **Presence:** the UI shows whether Claude is connected (any `clad` call, or a running `clad wait`) and what it is
  doing (`clad activity`).
- **Chat per project:** you write messages (optionally with selections and a screenshot); Claude answers with
  `clad say`. Build results appear as system messages.
- **Live mode:** `clad wait` blocks (long-poll, `/api/wait`) until you write a message or comment; `clad inbox` reads them.
- **Exact measuring:** distance (with closest points), angle, parallel check, area, length, radius/diameter via the
  CAD kernel (`part.brep` is saved with every build; older versions get it regenerated on first use).
  `clad measure <project> face:6 face:9`.
- **Start page data:** project thumbnails, `last_activity` ordering. See `docs/CONTRACT-1b.md` for the API.

## Simulation (static stress, bonded assemblies, modal analysis)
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
**S** section, **Esc** clear selection, **Ctrl+Enter** post a comment.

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

## Option 1: regular app (default)
```bash
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt
sudo apt install libgl1          # needed by the OpenCascade CAD kernel
.venv/bin/python -m server.serve     # env: CLAD_HOST, CLAD_PORT, CLAD_SHUTDOWN_TIMEOUT (default build timeout + 30)
```
On this VM it runs as the systemd user service `clad.service`:
`systemctl --user status|restart clad`, logs: `journalctl --user -u clad -f`.

## Option 2: Docker / Portainer
**A. Portainer → Stacks → Add stack → Repository:** point it at a Git repo holding this folder.
Portainer builds the image from the `Dockerfile`.

**B. Build on the Docker host, then use the Portainer web editor:**
```bash
docker build -t clad:latest .
```
Paste `docker-compose.yml` into Portainer and remove the `build: .` line.

**CLI:** `docker compose up -d --build`

Stack variables: `HOST_PORT` (8801), `CLAD_BUILD_TIMEOUT` (120 s), `CLAD_BUILD_MEM_MB` (4096).
Data (database, versions, snapshots, `service.token`, `secret.key`) is stored in the `clad-data` volume.
Stop the regular app first if both would use port 8801.

**Portainer steps for accounts:** (1) deploy the stack, (2) open `http://<host>:8801`, (3) **create the first account:
it becomes the admin**, (4) put Clad behind HTTPS (reverse proxy) before exposing it beyond a trusted network and set
`CLAD_SECURE_COOKIES=1`, (5) set `CLAD_SIGNUP=closed` once everyone has an account, (6) each user opens Settings and adds
their own Anthropic Console API key. The stack sets `CLAD_TRUST_LOOPBACK=0`, so the `clad` CLI inside the container needs
the service token (it reads `/data/service.token` automatically). Set `CLAD_SECRET_KEY` (a Fernet key) to keep the API-key
encryption key out of the volume; back it up, because without it stored API keys can't be decrypted.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `CLAD_DATA` | `./data` (`/data` in Docker) | Database, builds, snapshots |
| `CLAD_BUILD_TIMEOUT` | `120` | Seconds before a build is stopped |
| `CLAD_BUILD_MEM_MB` | `4096` | Memory limit per build |
| `CLAD_SANDBOX` | `strict` | `strict`: a build fails ("sandbox unavailable: ...") if Landlock/seccomp cannot be applied. `off`: development only, logged loudly |
| `CLAD_BUILD_CPU_PCT` / `CLAD_BUILD_TASKS` | `400` / `256` | cgroup CPUQuota (percent of one core) and TasksMax per build |
| `CLAD_MAX_OUTPUT_MB` | `200` | Largest file a build may leave in its output directory |
| `CLAD_URL` | `http://127.0.0.1:8801` | Server the CLI talks to |
| `CLAD_PUBLIC_URL` | unset | Public base URL of this server (e.g. `https://clad.example.com`). The server reports it in `/healthz`; the CLI uses it for printed links (its own `CLAD_PUBLIC_URL` wins, else the server's, else `CLAD_URL`) |
| `CLAD_CLAUDE_TRANSCRIPTS` | unset | Directory of Claude Code session transcripts. Together with `CLAD_RESIDENT_SESSION` (session id) or `CLAD_RESIDENT_SESSION_FILE` (file holding the id) it turns on token accounting for the resident Claude; otherwise tokens are null |
| `CLAD_CCX` | `ccx` on PATH | CalculiX solver binary for simulations (Docker image: `/usr/bin/ccx`; Debian/Ubuntu: `apt-get install calculix-ccx`) |
| `CLAD_SIM_WAIT` | `240` | Seconds the designer's `sim_run` tool waits for a run (queue included) before answering "still running" |
| `CLAD_SIM_MEM_MB` / `CLAD_SIM_TIMEOUT` / `CLAD_SIM_MAX_DOF` | `3072` / `600` / `400000` | Memory limit (MB), time limit (s) and largest mesh (degrees of freedom) of a simulation run |
| `CLAD_SIGNUP` | `open` | `closed` stops new sign-ups (the very first account can always be created) |
| `CLAD_TRUST_LOOPBACK` | `1` (`0` in Docker) | Requests from 127.0.0.1/::1 without a session act as the admin service |
| `CLAD_TOKEN` | `<data>/service.token` | Bearer token the `clad` CLI sends |
| `CLAD_SECRET_KEY` | `<data>/secret.key` | Fernet key that encrypts users' API keys |
| `CLAD_SECURE_COOKIES` | unset | `1` adds `Secure` to the session cookie (use behind HTTPS) |

## Accounts, login and the built-in Claude designer
- **Accounts:** sign up and log in on the web page (`#/signup`, `#/login`). The first account is the admin and takes over
  the projects that existed before accounts (they keep `assistant = resident`). Users see only their own projects
  (other people's projects answer 404 everywhere); admins see all. Passwords use scrypt; sessions are random tokens in an
  HttpOnly cookie, stored only as SHA-256 hashes, valid 30 days (sliding). Login is limited to 10 failures per email and per
  IP per 15 minutes.
- **Connect Claude:** each user adds their own **Anthropic Console API key** in Settings (a claude.ai subscription can't be
  used for API calls; Max/Team subscribers can claim their plan's monthly API credits into a Console organization, see
  https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers). Keys are encrypted at rest (Fernet), checked
  once with a free `models.list` call, never sent to the browser or logged, and not in the environment of build processes.
  The model is a per-user setting: Opus 5.5 (default), Sonnet 5.5 or Haiku 5.5.
- **New project:** import a STEP file, or describe the part (a prompt plus up to 6 PNG/JPEG/WebP/GIF pictures of 5 MB
  each, by drop, paste or picker). The built-in designer (`server/designer.py`) then builds it with build123d through the
  normal sandboxed build pipeline, replies in the chat, answers comments and can look at pictures. Per project one run at a
  time, at most 4 at once; token usage of the last 30 days is shown in Settings.
- **Resident Claude / CLI:** the `clad` CLI and other tools on the same host keep working via loopback requests, or the bearer token in
  `data/service.token` (CLI: `CLAD_TOKEN` or the file), act as admin. `clad wait` and `clad inbox` only see projects with
  `assistant = resident`. The resident Claude runs on the host owner's own subscription, so it is **admin-only**: admins choose
  it (default) or the built-in designer in Settings, in the New project dialog and per project (project "..." menu); other users
  always use the built-in designer on their own key. Resident projects created from a prompt need no API key, and `clad inbox`
  prints `    image: <path>` lines for attached images.
- **Tests:** `uv pip install -r requirements-dev.txt` then `.venv/bin/python -m pytest tests` (no real API calls).

## Build sandbox and deleting projects
Every build, STEP import and measurement runs user code or parses user files in a sandboxed subprocess
(`server/sandbox.py`, `server/sandbox_exec.py`). Layers: a clean environment (no `CLAD_*`/`ANTHROPIC_*`/D-Bus), rlimits,
`no_new_privs`, **Landlock** (read-only allow-list of Python, the venv, system libraries and `server/`; read-write only the
build's own directory; no TCP bind/connect; no signals or abstract unix sockets outside the sandbox), **seccomp** (no
sockets, ptrace, exec, mount, namespaces, bpf, io_uring, ...) and, where `systemd-run --user --scope` works, **cgroup**
limits (MemoryMax, TasksMax, CPUQuota, RuntimeMaxSec; the whole scope is killed on timeout). The AST check in the designer
is only a friendlier early error. Output directories are scrubbed of symlinks and oversized files after each build.
Docker: Landlock and seccomp need no privileges, so the compose file is not `privileged`; there is no systemd in the
container, so cgroup limits fall back to rlimits plus the compose `pids_limit`/memory limit. Docker's default seccomp
profile must allow the `landlock_*` syscalls (newer engines do); otherwise builds fail closed with "sandbox unavailable".

Projects can be deleted from the "..." menu on a project card or in the project header (type the project name to
confirm), via `DELETE /api/projects/{ref}` (owner or admin; resident projects admin only) or `clad delete PROJECT --yes`.

## Security
Clad now has accounts (see above). Put it behind HTTPS before exposing it beyond a trusted network (private network or Tailscale).
Code that the built-in designer writes goes through a best-effort filter (no os/sys/subprocess/file access) before it runs, but the
build sandbox is only a time and memory limit, not an isolation boundary; use Docker for stronger isolation on shared servers.
Part files are executed as Python. The build sandbox limits time and memory, but not file access.
Docker gives stronger isolation.

## Roadmap
Phase 2: 2D section profiles with wall-thickness readout, lasso region selection, version diff.
Phase 3: generative design (loads and supports, then topology optimization).
Phase 4: bring your own Claude (MCP server, and in-app chat on your own API key).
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
  explode slider (display only), face / edge / vertex picking, section plane, measure across instances, comments on a
  face of an instance (stored on that part's version, with the instance and world point), numeric transform fields,
  interference check (approximate overlap volume via trimesh point sampling; floating instances as warnings), export of
  the assembly as STEP / 3MF / STL, parts list with Add to assembly / Open. **Part view** is the review viewer for one
  part (breadcrumb Project > Assembly > part). Hashes: `#/<project>`, `#/<project>/assembly`,
  `#/<project>/part/<slug>[/v<n>]`. A project with a single part and no instances opens in Part view.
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
  instance transforms and explode; steady under `prefers-reduced-motion`), and new versions load automatically with a toast and a "What changed" diff panel. Polling remains as a fallback
  (slow while the event stream is up). `prefers-reduced-motion` turns the animations off.
- **Robust build state:** `create_version` ends the building state at once on any exception or early return
  (`Build.abort`), not after the timeout.
- **STEP import progress:** imports are user actions, so they get their own `import` entry in the activity state (never the
  Claude working/building state or the presence pill). Stages go to the step stream and SSE: Reading, Found N solids,
  Building part i of N (with the build's own stage lines), Placing in assembly, done or failed with the error. The banner
  shows "Importing FILE · part 2 of 3" in a neutral colour. The browser uploads with XMLHttpRequest and shows the upload
  percentage (home page, project, New project dialog). Limitation: a new project does not exist until its first file is
  read, so the home page shows "processing on the server" after the upload instead of stages.

## Version retention and token accounting
- Per part Clad keeps v1 (the original) and the `CLAD_KEEP_VERSIONS` (default 3) newest versions. Older ones are pruned
  after each build and at startup: their build files are deleted, the row (number, message, source, tokens) stays so
  comments, diffs and token totals keep working. Pruned versions are hidden from lists and answer 410 for mesh/files.
  An open comment or draft that has no anchor on a kept version protects its version.
- Tokens per version (`tokens` in the version JSON, `tokens_total` per part, `clad status PROJECT`, `clad parts`):
  built-in designer runs attribute the usage since the previous build of the run to each build (trailing usage goes to
  the last build); for the resident Claude the Claude Code transcript (`CLAD_CLAUDE_TRANSCRIPTS`, `CLAD_RESIDENT_SESSION` or
  `CLAD_RESIDENT_SESSION_FILE`; all three must be set, there are no defaults) is summed over the window from work pickup to the build. It is an approximation when the
  resident works on several projects at once; without a readable transcript (Docker) the tokens are null.
