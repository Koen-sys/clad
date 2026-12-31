# Clad: notes for Claude

Clad is a running web app (port 8801, systemd user service `clad`) where the user reviews parts
I design. Workflow:

1. `clad comments <project>` lists the open comments. Each one shows the selected geometry
   (face type, dimensions, center, normal, clicked point) and a `snapshot:` PNG path. **Read the
   snapshot image** to see exactly what the user pointed at. Comments can also carry **user images** (snips, pasted
   screenshots): one `    image: <absolute path>` line each, right after `snapshot:` (also in `clad inbox` and `clad batch`).
   **Read each `image:` PNG like the snapshot**; they often show the detail the user means. `[anchor: weak|lost]` means the
   geometry changed since the comment was made.
   A selection `part: table (instance #12 table-1, world bbox [...], size [...])` means the **whole part / instance** (Part mode in the UI), not one face.
   A selection `on Plate (instance #12 plate-1): face #3 ...` is on another instance than the comment's: the index belongs to that part.
2. Get the current code with `clad source <project>`, edit it, and save it to a working file
   (e.g. `~/clad/work/<project>/<part-slug>/part.py`; `clad source` prints the path).
3. `clad build <project> part.py -m "<what changed>" -a <comment ids addressed>`.
   - On failure, fix the code and rebuild. `clad failed <project>` shows the last error.
   - Read the print checks in the output and fix errors (thin walls, too big) before handing back.
4. Questions about an edit: `clad ask <project> "..." --comment <id>` (see Questions in Live mode); `clad reply <id> "..."` only explains or answers on a comment. Never resolve comments
   myself: the user resolves them.
5. Give the user the viewer link that `clad build` prints.

## Projects, parts, assemblies, STEP import
A project holds **parts** (each with its own versions and comments) and one **assembly** (instances of parts with a
position and rotation). `clad parts <project>` lists the parts with their work dir; every part's code is in
`~/clad/work/<project>/<part-slug>/part.py`.
- Commands that act on one part (`build`, `comments`, `status`, `report`, `source`, `failed`, `measure`) take
  `--part <slug>`. Without it they use the only part; with several parts `build` picks the part whose `part.py` path you
  gave, the others stop and list the parts. `clad source` prints the work dir on stderr.
- The user can drop `.step`/`.stp` files on the home page (new project) or on a project (added to its assembly). On the home
  page (`web/home.js`) they also see every part (picture, size, use in the assembly) and can rename, download, delete and add
  parts to the assembly themselves, so re-read `clad parts` rather than assume the list is unchanged.
  Imported parts have `kind: imported`; their `part.py` loads `source.step` next to it
  (`part = import_step(Path(__file__).parent / "source.step")`, multi-solid files are split into `name-1`, `name-2`, ...
  using `.solids()[i]`). To modify an imported shape, edit that `part.py` (booleans, fillets, ...) and `clad build` it.
  A system chat message "Imported <file> as part <slug> (N faces)" is posted, but imports (and other system notices) never wake `clad wait`: a STEP import is just a deposit. You see the notices the next time you read `clad inbox`; look at the parts when a task needs them.
- `clad import <project|-> file.step... [--name N] [--no-split]`, `clad part new <project> <name>`.
- **Groups (parts tree)**: the user sees the parts as agent-defined groups (folders) in the left sidebar and cannot regroup them.
  Keep **every part in a sensible functional group** (Frame, Drive, Electronics, Fasteners ...): `clad group <project> <group> <part> [<part> ...]`
  (group `""` ungroups; parts not named keep their group; reuse existing group names). Regroup whenever the structure changes
  and put new parts in a group right after creating them. `clad parts <project>` shows each part's group.
- A new project from `clad new` has no parts; the first `clad build <project> part.py` creates the part
  (named like the project). A project with one part and no instances has no assembly: it opens in Part view.

## Assembling parts
- A **multi-solid STEP** becomes one part per solid plus an **assembly** with one instance per part, placed at the
  solid's original position. Each part is modelled/imported on its own on the bed (min Z = 0, centred in XY); the
  instance transform (tx, ty, tz in mm; rx, ry, rz in degrees, rotate X then Y then Z, then translate) puts it into the
  assembly. A part can have several instances (4 identical bolts). Instances always show the part's latest successful
  version, so after `clad build --part <slug>` they follow automatically. To change a part's shape, edit its `part.py`.
- `clad asm <project>` lists instances (transform + world bbox); `asm add <part> [--at x,y,z] [--rot rx,ry,rz] [--name N]`
  (use `--at=-10,0,5` for negative values), `asm move <inst> [--at ..] [--rot ..]`, `asm rm <inst>`,
  `asm get > assembly.json` then edit and `asm set assembly.json` (`[{"part": slug, "name"?, "at": [x,y,z], "rot": [..]}]`,
  ids are kept when part+name match), `asm export out.step|3mf|stl`.
- `clad asm <project> measure 2:face:5 3:face:1` gives the exact distance between picks on instances in world
  coordinates (indices as in `clad measure`): use it to align faces instead of guessing offsets.
- Run `clad asm <project> check` before handing back: it reports interference (exact volume in mm3 and the overlap
  box), parts whose build failed, and floating instances (warning). Exit code 1 when there are problems.
- The user's comments made in the assembly view are normal comments on that part, shown by `clad comments` / `clad inbox`
  as "(in assembly, instance #N name, world point [...])".

### Mates (agent only; the UI shows nothing about them)
Mates position assembly instances relative to each other, can fully constrain them (DOF 0) or leave restricted motion. **Only the Designer (CLI, or MCP with tools `mate_list`, `mate_add`, `mate_update`, `mate_remove`,
`instance_ground`) create/edit/delete mates**; logged-in users get 403 on
mate writes but can *drive* mated instances (drag/triad in the assembly view).
- `clad mate PROJECT TYPE A-REF B-REF [--offset N] [--angle DEG] [--limits min:max[,min:max]] [--value v[,v]] [--flip] [--rotate DEG] [--flip-a] [--rotate-a DEG] [--name N]`,
  `clad mates PROJECT` (list, values, limits, status, DOF per instance, remaining DOF, broken mates), `clad mate set PROJECT ID [--value ..] [--limits=-10:10] [--offset ..] [--type ..]`,
  `clad mate rm PROJECT ID`, `clad ground PROJECT INST [--off]`. Use `--limits=-5:5` (equals sign) for negative numbers.
- **Refs**: `INST:face:6`, `INST:edge:3`, `INST:vertex:2` (same indices as `clad measure`), `INST:face:6@x,y,z` (a point on the face, part coordinates), `INST:frame:x,y,z[:dx,dy,dz]` (explicit frame
  in part coordinates). Planar face: origin = centroid, Z = outward normal. Cylindrical/conical face: Z = axis, origin on the axis at mid-height. Circular edge: centre, Z = circle axis. Line edge: midpoint, Z along it.
- **Types**: `fastened` (0 DOF), `revolute` (rotate about Z), `slider` (translate along Z), `cylindrical` (both), `planar` (2 translations in XY + rotation), `ball` (3 rotations);
  aliases `coincident` (planar), `concentric` (cylindrical), `distance` (planar + `--offset` gap), `angle` (fastened with `--angle`). The connector Z axes are made **opposite** (face against
  face); the joint axes are those of connector A; `--flip` turns B's Z around. Instance B moves to A (A stays, unless A is mated to something that moves). Joint values: mm and degrees.
- **Limits**: `--limits 0:300` per free value (min:max, mm or degrees); the drag clamps there. Set them for every slider and hinge. Two mates between the same pair of instances (concentric + coincident) act as one combined joint (loops are solved with least squares and reported when inconsistent: the new mate is rejected and nothing changes).
- **Grounding**: each mated group has one fixed root = the instance flagged by `clad ground` (the first mate auto-grounds A), else the lowest id. Moving the grounded root (`clad asm move`) moves the group. The grounded root of a mated group is locked in the UI (toast "Grounded"; PATCH/drive 409); only the CLI (`?place=1`) and the Designer tools move it.
  `clad asm move` / PATCH on any other mated instance is refused (409) and names the mates: use `clad mate set <id> --value ...`, unmate, or ground it.
  Use `clad asm move` for unmated instances and for placing roots; use mates for everything that has a relation to another part. `clad asm set` re-solves afterwards (mates win).
- **Drag** (UI): a mated instance moves only along its free directions, its downstream chain follows; DOF 0 shows the toast "Fixed by mates". The client previews with `GET mates/free?instance=ID`
  (free axes, limits, chain) and commits with `POST mates/drive {instance, target}` (or `{values}` for undo). Server code: `server/mates.py` (data model in its docstring, tables `mates` + `instances.ground`).
- **Rebuilds**: after every part build the connectors of that part's mates are re-found by geometric signature (like comment anchors) and the assembly re-solves, so mated parts follow geometry changes.
  A reference that cannot be found marks the mate `broken` (parts stay put); it shows in `clad mates`, `clad asm check`, the design tools' results and as a system chat notice that does not wake `clad wait`. Fix it with `clad mate set ... --a/--b REF` or `clad mate rm`.
- Simulations read the mates (see Simulations below): fastened = bonded, moving mates stay free in their free directions.

### Threads (contract 22)
Show threads with `cosmetic_thread(size, at=(0,0,0), dir=(0,0,1), length=None, pitch=None, starts=1, left=False)` in part.py (built in, no import):
`size` "M5", "M5x0.8", "Tr8x2" (pitch) or a diameter with `pitch=`; `at`/`dir` = the axis in part coordinates, `length` None = the whole matching face.
It changes no geometry: the viewer draws the thread on the coaxial cylinder (rod or hole, tapping or nominal size). Model real thread geometry only
when the user wants to print or export the thread.

### Springs and other flexible parts (contract 18; agent only)
A part with `compression_spring(od, wire, free, coils, ends="closed"|"ground"|"open", G=79300, min=None, rate=None)` (returns the solid; coils = total)
or `length = flex(free=, min=, max=None, rate=None)` (build the geometry from the returned length: +Z, bottom seat z = 0; for rubber feet, foam,
bellows, plungers) has a real shape for every length in its range. Both are built into part.py (no import); call once per part.
- **Never model a spring as a rigid solid, and never size a housing or gap from its free length.** Decide the installed length (typically 20-70% of the
  travel, or from the force needed), check it at BOTH ends of the motion, leave radial clearance for the coils (they grow slightly when compressed;
  the model keeps the diameter). Bought springs: free length, wire and coils from the datasheet; say in chat when values are estimated.
- `clad spring PROJECT` (parts and instances: range, installed length, compression, force, status), `clad spring PROJECT INST --length 22 |
  --between A-REF B-REF | --force N | --free`, `--fit GAP` (only asks whether it fits). Prefer `--between` (seat refs like mates: `4:face:2`): the
  spring sits on A, runs to B and follows both when they move or are rebuilt. Such a spring cannot be mated or moved. Seats must be rigid parts.
- Status: `ok`, `tight` (within 10% of the travel above min), `loose` (rattles), `solid` (does NOT fit), `misaligned`, `broken` (seat gone).
  `clad asm check` lists all but `ok`; `solid`, `misaligned` and `broken` fail it. Check, exports, measure and sims use the exact compressed shape
  (spring preload is not simulated). Mate connectors on a spring use its free shape: mate the seats to each other, not to a spring's faces.
- For a simulation with other parts, use `ends="ground"`: closed ends have no contact face.

## Live mode (preferred while the user has the project open)
**Questions.** All questions to the user go into the project's Clad chat with `clad ask` (options when there are obvious choices, `--comment ID` when it's about an edit). Never ask in the terminal, with AskUserQuestion, or via Remote Control about Clad work. After asking, continue with the parts of the task that don't depend on the answer, then `clad wait`.
`clad ask <project> "question" [-o "option" ...] [--comment ID] [--part SLUG] [--wait SECONDS]` posts a question card (one concise question, max ~400 chars, no 2-sentence limit)
and prints its id; options are 2 to 6 short buttons. The answer (a clicked option, or any typed message without a selection while the question is open) wakes `clad wait` like any message and shows in `clad inbox` as
"answer to question #Q: ...". A message with a selection is an ordinary message (it may be an unrelated request) and the question stays open. `--wait` blocks for the answer (exit 2 on timeout). Over MCP the tool is `ask_user`. A question with `--comment` counts like a reply for batch completion.
The UI shows whether I'm connected (every `clad` call is a heartbeat; `clad wait` counts as listening). A script that waits on the session's behalf uses `clad wait --watcher`, which does not count, and reports `POST /api/presence {"ready": true|false}` instead (lasts 45 s).
**One session per project.** A dispatcher on the host may give every project a Claude session of its own, started by the
first prompt in that project. Such a session serves only its project (`clad inbox <project>`), never waits or polls for
others, and the dispatcher wakes it. The server then reads that session alone for the project's status, subagents and
token counts (the resident session is for coding only and never counts for a project), and takes `POST /api/presence {"ready": bool, "project": "<slug>"}` as that project's presence (45 s; it
overrides the server-wide `{"ready": bool}`). Without the dispatcher, the resident session works on every project.
1. Greet with `clad say <project> "..."`, then loop on `clad wait -p <project> -t 120`.
   Exit 0 = events (the user wrote a chat message or a comment), exit 2 = timeout: just wait again.
2. On events run `clad inbox <project>`: it prints the messages and comments with the selected geometry and
   `snapshot:` PNG paths (**read the PNG**) and marks them read (the user sees "Seen by the Designer").
   **Immediately afterwards** send a one-line acknowledgment: `clad say <project> "On it: making the shelf 6 mm thick"`.
3. Then report each meaningful step so the user sees live what I do:
   `clad activity <project> --part <slug> [--comments 3,4] "Widening the base…"` (short present-tense sentence; `--comments`
   marks the comments I'm working on). Reading (`inbox`, `comments`, `source`, `measure`, `asm ...`) and `clad build`
   (with its stages) are recorded automatically; steps only cover the rest. `clad activity` texts are still welcome.
   Working now ends by itself: the server reads my transcript and keeps "working" until my turn **and** my subagents are
   finished, so subagents don't need `--done` (and `clad say`, `--done` or a build do not end it). Only when the
   transcript can't be read do the old rules apply: end with `--done` if no build follows; 10 min timeout; a lone
   `clad say` keeps it going for 90 s, a second one ends it.
4. **Keep chat short**: every `clad say` is at most 2 sentences (about 300 characters), plain text, no lists unless the user asks. Details go in a comment reply (`clad reply`, explanations only) or are left out.
   Answer with `clad say <project> "..."`. After a build the server posts "vN built: ..." in the chat itself and the open viewers load the new version with a "What changed" diff.
5. For exact numbers use `clad measure <project> face:6 face:9` (distance, closest points, angle),
   `clad measure <project> face:5` (area, radius/diameter, ...), `point:x,y,z@face:3`, `edge:7`, `vertex:2`.
   Two holes (bore faces or rim circles) also give the center distance (axis to axis); `distance` stays the closest one.
   Indices are the same as in the selections of comments and messages. Measure before guessing dimensions.
   Don't ask the user what you can measure or look up.
   From pictures, infer the shape and rough dimensions, state your assumptions and build a simple working version first.
   When the user only chats or asks a question, answer without building anything. After work, say what changed and what to check.
6. Go back to `clad wait`.

### Edit batches (contract 8)
The user can collect several edits (draft comments, shown in the Edits tray) and send them together. Drafts are invisible to me
(`clad wait`, `clad inbox`, `clad comments`). A sent batch arrives as **one** `batch` event ("[proj] batch #3: 5 edits, note: ...")
and `clad inbox` prints it grouped: `Batch #3 (5 edits, note: ...)`, then each comment with part, instance, selection and snapshot.
1. Acknowledge once: `clad say <project> "On it: 5 edits on 2 parts"`.
2. Plan all the edits, change each affected part.py **once**, and build each part **once** with `-a` listing all the comment ids
   of that part. Report steps with `clad activity <project> --part <slug> --comments 3,4,5 "..."`.
3. If some edits conflict or are unclear, `clad ask <project> "..." --comment <id>` for those comments and still do the others.
4. Finish with **one** `clad say` summary per batch. `clad batches <project>` / `clad batch <project> <id>` show progress
   (a batch is done when all its comments are addressed, resolved or answered with a reply or a `clad ask --comment` question).
5. **Delegating to subagents (contract 14):** tell each subagent the project, the part slug and the comment ids it works on, and to
   report its steps with `clad activity <project> --part <slug> --comments 3,4 "..."`. Don't send the final `clad say` until
   the whole batch is done. The server keeps the "working" glow and the tags on the batch's edits alive on its own (until every
   edit is addressed, resolved or replied to; `CLAD_BATCH_TTL`, default 45 min without any `clad` call, then "The Designer seems
   stuck"), even if the subagents stay silent for minutes. Any `clad` call on the project, from any subagent, refreshes it.
   The user cannot send the next batch while one is in progress (they can press "Stop waiting"), so finish batches promptly.
   Edits can be changed by the user after sending (text, images and **selections**): such a comment shows "(edited)" and comes
   back as unread; read it again with `clad inbox`.

Part code conventions: build123d, units mm, Z up, the part sits on the bed (z = 0 is the lowest
point), the module defines `part`. Keep dimensions as named parameters at the top of the file.
Design for FDM printing: walls ≥ 2× nozzle (0.8 mm), avoid overhangs > 45° or add chamfers,
add +0.2–0.4 mm clearance on holes for bolts.

Deployment: regular app by default; the Docker/Portainer files are `Dockerfile` and
`docker-compose.yml`.
The kernel needs `libGL.so.1`. Until `sudo apt install libgl1` is done, it's loaded from
`~/clad/syslibs` through LD_LIBRARY_PATH (set in the systemd unit).

## Accounts (contract 4)
- Every `/api/*` route needs a session (cookie `clad_session`) or **service access**: `Authorization: Bearer <data/service.token>`
  or a loopback request without a cookie (unless `CLAD_TRUST_LOOPBACK=0`). Service access acts as admin. `bin/clad` sends the
  token itself (`CLAD_TOKEN`, or the file in `CLAD_DATA`, default `~/clad/data/service.token`); tools on this host work through loopback.
- Projects have `owner_id`. Projects made with `clad new` have no owner and are visible to admins only.
- Authorization is one ASGI middleware (`server/auth.py`): it resolves `/api/projects/{ref}/...`, `/api/versions/{id}/...`,
  `/api/comments/{id}/...`, `/api/messages/{id}/...` to the project owner and answers 404 for other users. New routes under
  those prefixes are covered automatically; an id-only route under a different prefix must be added to `auth.authorize`.
- Files: `server/auth.py` (users, sessions, middleware), `server/designer.py` (the design tools shared with MCP, images,
  generate and message routes), `web/login.js`, `web/settings.js`, `web/newproject.js`, `web/account.css`, `tests/`
  (`.venv/bin/python -m pytest tests`).
- `run_tool` checks every tool input against its schema. The assembly tools of `server/designer.py` and MCP share
  `server/asmtools.py`.

## Build sandbox and deleting projects (contract 5)
- Every build, STEP inspection and measurement goes through `sandbox.run()` (`server/sandbox.py`; launcher
  `server/sandbox_exec.py`): clean env, rlimits, no_new_privs, Landlock (rw only the build dir; read-only Python, venv,
  system libs, `syslibs`, `server/`), seccomp deny-list, and a `systemd-run --user --scope` cgroup (MemoryMax, TasksMax,
  CPUQuota, RuntimeMaxSec). `CLAD_SANDBOX=strict` (default) fails closed ("sandbox unavailable: ..."); `off` is for debugging.
  Consequences for part.py: no network, no files outside its own directory (`source.step` is copied next to it), no
  subprocesses, no `os.system`. `sandbox.run(..., on_line=cb)` streams worker stdout lines. Tests: `tests/test_sandbox.py`.
- Warm worker (contract 38, `server/warm_worker.py`): one spare process with build123d imported takes the next part build
  (`server.worker` only), in a `clad-warm-*` scope with the same limits, and applies the same `sandbox_exec.confine` before
  any user code. It must be single-threaded at that moment (Landlock/seccomp bind per thread): OpenBLAS is widened
  afterwards. Anything imported there runs unsandboxed, so it must never touch user files. `CLAD_WARM=0` off,
  `CLAD_WARM_IDLE` (600 s). Tests: `tests/test_warm.py`.
- `clad delete PROJECT --yes` (or the "..." menu in the UI) deletes a project with all parts, versions, comments, chat and
  files. It cannot be undone. Never delete a project the user didn't ask me to delete.

## Export and import of a project (contract 44: `docs/CONTRACT-44-project-export-import.md`)
`clad export PROJECT out.cladproj` / `clad import-project file.cladproj` (always a new project). Code: `server/transfer.py`,
tests `tests/test_project_transfer.py`. **A new table or column that belongs to a project must be added to `transfer.SPEC`**
(a test fails otherwise); an id inside a stored JSON needs its key in `transfer.ID_KEYS` / `remap`, and new files under
`data/projects/<pid>/` must be collected in `collect` and moved in `_write`. The designer token has no access.

## Export and import of the library (contract 51: `docs/CONTRACT-51-library-transfer.md`)
`clad library export out.cladlib [--folder PATH] [--items a,b]`. Import (`clad library import file.cladlib --user NAME`) is a
user action: the service token gets 403, so **leave importing to the user**. Code: `server/libtransfer.py` (also the library
matching of project import), zip writing/reading shared with contract 44 in `server/archive.py`, tests
`tests/test_library_transfer.py`, `tests/browser_library_transfer.py`. Matching is by geometry (BREP hash), never by name: a project import reuses
an identical component or adds it to "Imported"; a library import finds such copies (any slug) and only adds the revisions they lack. A new column of `library_items`/`library_revisions`
that should travel must be added to `libtransfer`. The designer token has no access.

## The Designer (contracts 17 and 26)
- Every project is answered by one assistant, "the Designer": the project owner's own Claude, connected over MCP
  (`/mcp`, all projects they own) or, for **host projects** (no owner, or owned by an admin), also me through `clad wait` /
  `clad inbox` / the service token. `auth.is_host` / `auth.host_sql` is the one definition; project JSON has `host`.
  **I never get events, inbox items or print reviews of a non-admin's project, and I don't work on those.**
- On the server, "the host session" is the project's own session when a dispatcher runs (see Live mode), else the
  resident session.
- No double answers: the read/seen flags are shared, whoever reads an item first has it. While the owner's MCP connection
  is waiting on a host project, `/api/wait` withholds its events, and for `mcp_server.HANDOFF_GRACE` (10 s) after a
  "New work" answer until `get_work` has read them. Only service requests (the CLI) call `/api/wait` or update the host
  presence; a logged-in browser never marks the host session as connected.
- Clad makes no Anthropic API calls and stores no keys. A project made from a prompt (New project > Describe) starts
  with the prompt and images as its first chat message. `clad inbox` prints one `    image: <absolute path>` line per
  attached image (read them with the Read tool).
- Code: `server/oauth.py` (OAuth 2.1: DCR, PKCE, rotating refresh tokens, consent page), `server/mcp_server.py` (tools,
  server instructions, presence). Tests: `tests/test_mcp.py`, `tests/test_one_designer.py`. The MCP isolation test
  iterates over every tool: a tool with a new argument fails it until the argument is added to `ARGS`.
- Rules: an MCP token acts only as its user (also for admins: owned projects only), `/mcp` has no loopback, cookie or
  service-token access, and MCP tokens don't work on `/api/*`. Keep that when adding tools; a new tool must check that
  every id belongs to the named project. Settings in `README.md`.

## Simulations (contracts 11 and 12: static, bonded assemblies, modal)
Studies live in the **sim window** (`/sim.html#/<project>/<study id>`), but I can set up, run and read them from the CLI in a few calls.
Units: mm, N, MPa, tonne/mm3. Runs are immutable snapshots (gmsh quadratic tetrahedra + CalculiX, sandboxed, one at a time server-wide).
**Use it when the user asks whether something holds, how stiff it is or how it vibrates; never unasked.**
- **Bodies** are assembly instances (`inst:3`) or a part (`part:slug`, single-body projects); touching faces are bonded
  automatically (one fused conforming mesh; faces closer than 0.05 mm; gaps fall back to `*TIE`). Overlapping bodies are refused
  (`--allow-interference` bonds them); every body must connect to a fixture (a floating body is named in the problems).
- **Set up in one call**: `clad sim new PROJECT --name N --type static|modal --bodies assembly|inst:3,inst:4 --material all=PLA
  --fix "inst:3 face:6" --force "inst:4 face:9 200N push" --pressure "face:4 0.5MPa" --gravity [inst:3] --mesh coarse|medium|fine
  --modes 6`. Targets: `inst:3 face:6`, `face:6,9` (single body), `comment:5` / `message:7` = the faces the user pointed at (`--from-comment 5`
  as the default target). Force directions: push, pull, +z, -x, `x,y,z`. Whole parts only take gravity. It prints the resolved faces
  (type, area), a size estimate and **problems before anything runs**. `clad sim set PROJECT STUDY ...` updates it (same name = same study).
- `clad sim run PROJECT STUDY --wait` prints the compact result (~1,200 chars); `clad sim results PROJECT STUDY [--run N] [--detail] [--json]`
  re-reads it; `clad sim contacts PROJECT STUDY [--off ID] [--on ID]`; `clad sim show|list`. The Designer has the same as MCP tools
  `sim_setup`, `sim_run` (waits up to 240 s), `sim_results`.
- **Loop**: read the hotspots (`face:12 on inst:3 Arm, 41 MPa`) -> `clad measure PROJECT face:12` -> change that geometry in part.py -> `clad build`
  -> `clad sim run ... --wait` to compare. The safety factor of printed materials uses strength x 0.5 ("approximate, FDM parts are anisotropic").
  Hotspots tagged fixture edge / load edge / sharp edge are singularities: do not redesign for them alone. Check the reaction vs applied load.
- **Mates in simulations** (`server/sim/joints.py`): touching faces between two *instances that have a mate* (direct mates only) follow the mate. `fastened`, or
  a moving mate set to `locked` / `at_limit` for the study, bonds them as usual. A moving mate (slider, revolute, cylindrical, planar, ball) left `free` (default) becomes a **joint**:
  the two bodies are meshed separately (the fused mesh is per group of bonded bodies, `groups` in the job; mesh cache key includes groups and joint contacts), the contact faces of each
  side are tied rigidly (linear `*EQUATION`s, RBE2 style: u = T + theta x r) to a translation node T and a rotation node R at the joint point, and between the two sides only the
  *constrained* relative motion is tied (rows rt.(TB-TA) + rr.(RB-RA) = 0 from the mate's free axes; several mates between the same pair are stacked and reduced). Free directions get no equation.
  Verified in ccx: modal studies show exactly 1 zero mode for slider/revolute, 2 cylindrical, 3 planar/ball. Limitations: the whole contact face is rigid (a bit stiffer there), fixed nodes are
  left out of the coupling, no travel stops/friction/gaps (limits only matter through `at_limit`), only direct mates, joint loops are not checked for redundancy, mates without touching faces have no effect (noted).
  `at_limit` needs limits on the mate (else treated as locked, noted). A joint whose bodies are bonded through another path is bonded (noted).
  **Mechanisms**: `joints.analyze` finds the free motion of the (small-displacement) kinematics; free motion the loads do work on is a problem before running ("inst:4 can slide along X ...: add a
  fixture or limit stop, or set the mate to locked"); unloaded free motion is pinned with extra equations (no reaction, results unchanged; the summary says "pinned in the solve"). Modal: free joint
  motions are zero-frequency modes and are skipped like the rigid modes ("N mechanism modes (free joints) skipped").
  Study config `mates: {mate id: free|locked|at_limit}`; `clad sim new/set ... --mate ID=locked` (repeatable), `clad sim contacts` shows each contact's mate and treatment, `sim show`/`sim_setup` list them;
  the sim window lists the treatment as a small select on the contact rows (the main app still shows nothing about mates). Summary: "joints: 2 sliders free, 1 hinge locked".
- Modal: frequencies in Hz (no fixture = free-free, the 6 rigid modes are skipped). Loads are ignored. Frequencies assume rigid fixtures and bonded joints.
- The mesh is cached per study (geometry + mesh settings), so re-runs that change only loads or materials skip meshing.
- Server config: `CLAD_CCX`, `CLAD_SIM_MEM_MB` (3072), `CLAD_SIM_TIMEOUT` (600 s), `CLAD_SIM_MAX_DOF` (400000), `CLAD_SIM_WAIT` (240).
  Code: `server/sim/` (store, multibody, contactworker, mesher, solvers/ccx, post, summary, agent, runner, routes), `web/sim.*`,
  tests `tests/test_sim*.py`. Contact analysis never runs in the server process (sandboxed worker, cached).

## Usage robot (contracts 25, 30, 31, 37: `docs/CONTRACT-37-robot-sleeps.md`)
The robot over the chat composer (`web/robot*.js`): limits (25), at work (30), plays dead while the Designer is away (31), asleep in
bed while a usage window is at 100% (37). Work comes before sleep, sleep before playing dead. Client only.

## Printlist (contract 33: `docs/CONTRACT-33-printlist.md`)
In the assembly view the user marks printed instances (button "Printlist"); project JSON has `printed` and `not_printed`.
The marks are the user's: don't change them unless asked.

## Print window (contract 23: `docs/CONTRACT-23-print.md`)
**Only when the user asks to print.** `clad print PROJECT [--part S] --printer "P1S" --material all=PLA [-o FILE]`.
A `print` event in `clad wait` = the user's print window waits for my review (5 min): `clad print show PROJECT JOB`
(orientations with scores, options, settings, warnings), change only what is clearly better with `clad print set PROJECT JOB
[--part S --orient N] [--material M] [--layer 0.12] [--set key=value] --why "..."` (re-slices; the old result stays if it
fails), then **always** `clad print done PROJECT JOB "one or two sentences"`. Never change the material the user chose
unless they ask. A brief that says "one plate" (components selected in the assembly, contract 32) stays on one bed with one material. Code: `server/print/` (profiles, recipe, orient, slicer, runner, store, routes, agent), `web/print.*`,
tests `tests/test_print_*.py`; slicer installed by `tools/install_slicer.sh` into `slicer/` (gitignored).

Agents can't use the printer (contract 29, `server/printer/`): `/api/printer` is for admins in a browser only, and Clad never controls a print.

## Assembly guides (contract 50: `docs/CONTRACT-50-assembly-guides.md`)
**Only when the user asks how to assemble something** (a question, maybe with a selection). Never make guides unasked.
- `clad guide PROJECT new --title "..." --steps steps.json [--instances 3,4,7 | --from-message ID]`, then `clad guide PROJECT check ID`
  (parts colliding on the way in, fasteners no straight tool reaches) and fix the order or say so in one sentence.
  Also `list`, `show ID`, `set ID --steps f.json`, `rm ID`. MCP: `guide_create|update|list|get|delete|check`.
- Cover only the parts selected or talked about; what they are mounted on is shown with them. steps.json:
  `[{"text": "Put the carriage on the rail", "add": [4]}, {"text": "Fit the two M3 screws", "fasteners": [{"inst": 12, "tool": "2.5 mm hex key"}]}]`
- A step: `text`, `add` (instances placed in it, each once; fasteners are added by themselves), `tools`, `note`,
  `rotate` ({deg, axis?}). Leave `move` and `camera` out: the direction comes from the mates. Override with
  `move: {inst, from: [dx,dy,dz] | along: "inst:4 face:6" | mate: ID, distance}` (no `inst`: all parts of the step), `camera: {view, target: [ids]}`.
- Posting it puts a card with **Show** in the chat; do not repeat the steps as chat text. Code: `server/guides.py`, `web/guide.js`.

## Component library (contract 13)
Reusable **read-only** solids (motors, bearings, screws, rails, pulleys; STEP uploads and a built-in starter set) live in the library
(`#/library`). **Before modelling a standard part, search the library**, then use it:
- `clad lib search nema [--folder F]` / `clad lib list [--folder F]` / `clad lib folders` (tree with counts) / `clad lib show SLUG` (specs, bbox, revision, main faces as `face:N`) /
  `clad lib measure SLUG face:3 face:7` / `clad lib download SLUG out.step`. Origins and orientation are in each description
  (e.g. NEMA 17: mounting face centre at the origin, shaft +Z, body -Z).
- `clad lib add PROJECT SLUG [--at x,y,z] [--rot rx,ry,rz] [--name N]` puts it into a project as a part of kind `library` (badge "library",
  pinned to a revision, instance in the assembly). `clad build` on it is refused (409): place, measure or reference it. Moving it is
  `clad asm move`. Updating to a newer revision is a user action in the UI.
- In `part.py`, `library("nema-17")` returns the component's build123d Shape (read-only copy, its own coordinates) for cutouts and
  mounting holes: `part = plate - Pos(0, 0, 8) * library("nema-17")`. Only a literal name (and optional literal `rev=`) works; unknown names fail the
  build and list close matches. The version records the revisions used (`stats.library`). The Designer has the tools `library_search`,
  `library_get`, `library_measure`, `library_add` (about 1,500 characters per result).
- **Folders (contract 15)** replace categories: users make their own nested folders (`library_folders`, `library_items.folder_id`, null = Unsorted;
  the old `category` column stays but is not shown; first migration made one folder per category). `--folder F` / `library_search`'s `folder`
  match a folder by id, name or path (`Motors / NEMA`), subfolders included; results show the folder path. Components can be deleted from the
  grid (soft delete: projects keep working; admins see/restore them in "Deleted" and may delete permanently when no project references them).
  Folder and move/delete routes are UI-only like all library writes (403 for service/agent).
- **Agents cannot create, edit, move or delete components or folders**: `/api/library` writes need a logged-in user (service token and loopback get 403 from
  `auth.authorize`, again in `server/library.py`); only the creator or an admin edits/deletes. The user adds components in the UI.
- Code: `server/library.py` (tables `library_items`, `library_revisions`, `parts.library_ref/library_rev`; routes; agent tools),
  `server/libruntime.py` (AST scan + `library()` for the sandbox), `server/library_seed/` (generator scripts, dimension sources in
  their docstrings), `server/library_thumb.py` (sandboxed thumbnails), `web/library.js|css`, `tests/test_library.py`, `tests/test_library_folders.py`.
  Files: `data/library/<id>/rev-<n>/`. Seed: first start with an empty library (`CLAD_LIBRARY_SEED=0` disables), admin "Re-seed" button.

## Designer container (contract 39)
`designer/` runs Claude Code in Docker with its own token. That token may use **only** the routes in
`server/designeraccess.py` (host projects only). A new route the design workflow needs must be added there and to the
list in `tests/test_designer_access.py`; a new `clad` command that prints a server path must fetch it (`attached`,
`localize` in `bin/clad`).
