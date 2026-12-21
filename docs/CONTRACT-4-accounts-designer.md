# Contract 4: accounts, login, and the built-in Claude designer

What the user asked for: "Connect Clad to the Anthropic API and handle the login page. People should be able to
create an account, then log in, connect Claude and get to work. Creating a new project means either importing an
existing part or creating one from a prompt. The prompt should be able to handle pictures."

Decisions already made (do not change):
- Each user connects Claude with **their own Anthropic Console API key**. A claude.ai subscription can't be used:
  the API never bills a claude.ai plan. Don't build any "log in with claude.ai" OAuth, and don't touch Claude Code's
  credentials. In the UI, explain that Max/Team subscribers can claim their plan's monthly API credits into a Console
  organization (link: https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers), and link to
  https://platform.claude.com/keys/api-keys to create a key.
- The model is a per-user setting: `claude-opus-5-5` (default), `claude-sonnet-5-5`, `claude-haiku-5-5`. Use these exact IDs.

Read `~/clad/CLAUDE.md`, `~/clad/README.md`, `docs/CONTRACT-2-plates.md` and the current code (server/app.py,
worker.py, web/*, bin/clad) before you start. The Anthropic Python SDK docs for this are in `docs/sdk/`
(python-README.md, python-tool-use.md, python-streaming.md, error-codes.md). Follow them: **do not guess SDK APIs**.

## 0. Working alongside another session (mandatory)

Another Claude session is replacing build plates with **assemblies** in the same code right now
(deleting server/plates.py, adding server/assembly.py, replacing plate routes/tables in server/app.py, the Plate
view in web/*, and `clad plate` → `clad asm` in bin/clad). Rules:
1. Put your code in **new files**: `server/auth.py` (users, sessions, passwords, service access, dependency for
   route authorization), `server/keys.py` (Fernet storage, validation), `server/designer.py` (the run queue and tool
   loop), `web/login.js`, `web/settings.js`, `web/newproject.js` (+ CSS in a new `web/account.css`), `tests/*`.
2. In shared files (`server/app.py`, `web/app.js`, `web/index.html`, `web/style.css`, `bin/clad`) make only small,
   targeted Edits. **Never** rewrite a shared file with Write. Re-read the region right before each edit (the other
   agent changes these files while you work). Prefer one hook per place, e.g. in app.py:
   `from . import auth` + `app.include_router(auth.router)` + an auth check applied via a FastAPI dependency or
   middleware rather than editing every route body. Project authorization: one helper `auth.check_project(request, p)`
   called from `project_row` callers, or a middleware that resolves `{ref}`/`{vid}`/`{cid}`/`{mid}` paths; choose the
   approach with the fewest shared-file edits that still covers every route, including assembly routes added later.
3. Don't touch anything plate- or assembly-related. Don't edit server/plates.py or server/assembly.py.
4. Before you restart the `clad` service (port 8801) or change the live DB schema, add a dated line to
   `~/clad/docs/COORDINATION.md` saying what and when, and read it first for the other session's lines.
5. Develop and test on **port 8821** with a copy of the data (`CLAD_DATA`/`CLAD_WORK` pointing at a copy under
   `/tmp/claude-1000/s/260324408677/scratchpad/clad-test/`, LD_LIBRARY_PATH as in the systemd unit). Don't use 8801, 8811 or 8812.
   Only at the very end, after writing the COORDINATION line, restart the live service once.

## 1. Accounts and sessions

- New tables: `users(id, email UNIQUE COLLATE NOCASE, name, pw_hash, is_admin, created, model, api_key_enc, api_key_hint)`,
  `sessions(token_hash PRIMARY KEY, user_id, created, expires, user_agent)`.
- `projects` gets `owner_id` (nullable for old rows during migration) and `assistant TEXT NOT NULL DEFAULT 'builtin'`
  (`builtin` | `resident`).
- Passwords: `hashlib.scrypt` (stdlib; n=2**14, r=8, p=1, 16-byte salt), stored as `scrypt$n$r$p$salt_b64$hash_b64`.
  Minimum 8 characters. Compare with `hmac.compare_digest`.
- Session: a random 32-byte token in an `HttpOnly; SameSite=Lax` cookie `clad_session` (add `Secure` when
  `CLAD_SECURE_COOKIES=1`). Store only its sha256 in the DB. Lifetime 30 days, sliding.
- Endpoints: `POST /api/auth/signup {email, name, password}`, `POST /api/auth/login {email, password}`,
  `POST /api/auth/logout`, `GET /api/auth/me` (user without secrets: id, email, name, is_admin, model,
  `has_api_key`, `api_key_hint` like `sk-ant-…a1b2`).
- Signup: `CLAD_SIGNUP=open|closed` (default `open`). The **first** account created becomes admin.
- Login brute-force limit: max 10 failed attempts per email per 15 min and per IP per 15 min, then 429.
  Identical error text for unknown email and wrong password.
- **Authorization on every existing endpoint.** A user sees and changes only projects where `owner_id` = them;
  admins see all. Comments, versions, messages, snapshots, files, mesh and assemblies (see §0) resolve to their
  project and are checked the same way. Return 404 (not 403) for other users' projects. `/healthz` stays public.
  Static files and the login page are public; all `/api/*` except `/api/auth/*` and `/healthz` require a session
  or service access.
- **Service access** (the resident Claude's `clad` CLI and VM Manager, both on this host):
  - On startup create `data/service.token` (random, mode 600) if it doesn't exist. A request with
    `Authorization: Bearer <that token>` acts as admin.
  - Requests from loopback (127.0.0.1 / ::1) without a session cookie also act as admin, unless
    `CLAD_TRUST_LOOPBACK=0`. The Docker bundle sets it to 0.
  - `bin/clad` reads the token (from `CLAD_TOKEN`, or the file at `CLAD_DATA/service.token`, default
    `~/clad/data/service.token`) and sends it. VM Manager keeps working unchanged through loopback.
- **Migration** (automatic, idempotent, backup first to `~/clad/backup-pre-accounts-<timestamp>/` like before):
  add the columns and tables. Existing projects get `owner_id = NULL` and `assistant = 'resident'`. When the
  first account signs up, it becomes admin and NULL-owner projects are assigned to it. `l-bracket-demo` and
  `auto-onderdeel` must survive intact.
- Presence: what's shown per project now depends on `assistant`: the "Claude connected" indicator for `resident`
  projects stays as is. For `builtin` projects show "Claude (built-in)" with state idle / working / no API key.
- `clad wait` / `clad inbox` / `/api/wait` / pending events: include **only** `assistant = 'resident'` projects, so
  the resident Claude and the built-in designer never both answer.

## 2. API key storage

- Encrypt keys at rest with Fernet (`cryptography` package, add it and `anthropic` to requirements.txt; install
  with `~/.local/bin/uv pip install --python ~/clad/.venv/bin/python ...`). The Fernet key lives in
  `data/secret.key` (created at startup, mode 600) or `CLAD_SECRET_KEY`.
- `PUT /api/me/settings {api_key?, model?, name?}`, `DELETE /api/me/api_key`, `POST /api/me/password {old, new}`.
- When a key is saved, validate it with one free call: `client.models.list()` (limit 1). On 401 reject with
  "That API key was not accepted". Never return the key to the browser; never log it; never put it in build
  subprocess env or files. Construct the client per request: `anthropic.Anthropic(api_key=..., max_retries=2)`.

## 3. New project: import or describe

The home page "New project" button (the other session removes plate references from the import flow; build
the dialog around whatever import call exists then) opens a dialog with two tabs:
1. **Import a part:** the existing STEP import (drag and drop, `.step/.stp`), unchanged.
2. **Describe it:** name (optional; Claude proposes one if empty), a prompt textarea, and an image area: drag and
   drop, paste (Ctrl+V) and a file picker. Up to 6 images, PNG/JPEG/WebP/GIF, max 5 MB each (reject larger
   client-side and server-side), thumbnails with remove buttons. 
   - Without an API key the tab shows a short explanation and a link to Settings instead of the form.
- `POST /api/projects/generate` (multipart: `prompt`, optional `name`, `image` × n). It creates the project
  (`assistant = 'builtin'`, owner = user, through the same `new_project` helper as `POST /api/projects`), stores the prompt as the first user chat message with the images
  attached (store images under `data/projects/<pid>/uploads/<uuid>.<ext>`, check the type by magic bytes, not by
  the filename), returns 201 with the project at once, and starts a designer run in the background.
  The UI navigates to the project, where the user watches the chat and the activity line fill in.
- Chat messages in a `builtin` project can also carry images (same limits): add an attach button and paste
  support to the chat box. Extend `POST /api/projects/{ref}/messages` to accept multipart with images, keeping
  the JSON form working. Show image thumbnails in chat messages (click opens full size).
- Imported projects created by a logged-in user get `assistant = 'builtin'` as well.

## 4. The designer (server/designer.py)

A designer run happens when: a project is generated (§3); the user posts a chat message in a `builtin` project; the
user posts a comment in a `builtin` project. While one run is active for a project, new messages/comments queue
up and are handled together in the next run (one run per project at a time, across all users; at most 4 runs in
parallel on the server, the rest wait).

**Per run, one fresh conversation** (no stored model history, so there is nothing to keep append-only across runs).
Build the first user message from:
- the project and part list, the current `part.py` of each part (or "no code yet"), the latest version's report
  summary (bbox, volume, print checks, errors) and the last build error if any;
- the open comments with their selections (use `anchors.describe`) and their snapshot PNGs as image blocks;
- the last 20 chat messages as text, with the images of the new messages as image blocks (base64,
  `{"type":"image","source":{"type":"base64","media_type":...,"data":...}}`), image blocks before the text;
- the new message(s) or comment(s) this run answers, marked clearly.

Request settings:
- `client.beta.messages.stream(...)` + `get_final_message()`, model = the owner's setting, `max_tokens=32000`,
  `output_config={"effort": "high"}`, no `thinking` param (adaptive by default on these models), no `temperature`.
- Refusal fallbacks: for `claude-opus-5-5` and `claude-sonnet-5-5`, `betas=["server-side-fallback-2026-07-01"]`
  and `fallbacks="default"`. Not for Haiku. Check `stop_reason` before reading content; on `"refusal"` post
  "Claude declined this request." in the chat and end the run.
- `tool_choice` stays auto (forced tool choice returns 400 on these models). Tools are `strict: true` with
  `additionalProperties: false`.
- System prompt: a cacheable, unchanging text (`cache_control: {"type": "ephemeral"}` on it) explaining the Clad
  conventions from `~/clad/CLAUDE.md`: build123d 0.15, units mm, Z up, part sits on z=0, module defines `part`,
  named parameters at the top, FDM rules (walls ≥ 0.8 mm, overhangs ≤ 45° or chamfered, +0.2–0.4 mm hole
  clearance), imported parts load `source.step` and can be modified with booleans/fillets, comments refer to
  faces by the given geometry. Tell it: when the user gives pictures, infer the shape and approximate dimensions,
  state assumptions in its reply, and prefer a working simple version first. When the user just chats or asks a
  question, answer without building. Keep chat replies short.
- Manual tool loop (it needs per-call control and logging), max 15 iterations per run; on hitting the cap post a
  chat message saying where it stopped.
- Tools (exact names):
  - `build_part {part, code, message, addresses?: [comment ids]}`: write the code to the part's work dir
    `part.py` and build through the **existing** sandboxed pipeline (the same code path as
    `POST .../parts/{part}/versions`, author `claude`). `part` is a slug; a new slug creates a script part (through the same helper the
    existing part-create endpoint uses, so whatever the assembly side does for new parts happens here too). Return to Claude: success or the full error/traceback (trimmed to ~8 KB), version number, bbox,
    volume, face count, print checks.
  - `measure {part, refs: [str]}`: wraps the existing measure code (`face:6`, `edge:7`, `point:x,y,z@face:3`, ...).
  - `rename_project {name}`: only allowed while the project still has its auto name (from §3 when the user left
    the name empty).
  - `reply_comment {comment_id, text}`: a reply on a comment (never resolve comments: the user does that).
  - Plain text in Claude's final answer is posted as a chat message from `claude`.
- Text between tool calls: post Claude's intermediate text blocks to the chat as they come (author `claude`), and
  keep the project activity line updated ("Thinking…", "Building v3…", "Measuring…"). Clear it when the run ends.
- Errors, each posted as a system chat message with a clear next step:
  `AuthenticationError` → "Your API key was rejected. Update it in Settings."; `PermissionDeniedError`;
  "credit balance is too low" (BadRequestError) → "Your Anthropic account has no credits left (Console → Billing).";
  `RateLimitError` → "Rate limited by Anthropic, try again in a minute."; `APIConnectionError`; `APIStatusError`
  (other). Catch most specific first (see docs/sdk/error-codes.md). A crash in a run never takes the server down
  and always clears the activity line.
- Log per run: user id, project, model, iterations, `usage` (input, output, cache read/write tokens). Store it in a
  `designer_runs` table and show the user's token totals for the last 30 days on the Settings page. Never log
  prompt text or keys at info level.

## 5. Web UI

- **Login page** (`#/login`) and **Signup page** (`#/signup`): clean, centred card with the Clad name, email and
  password, error messages inline, link between the two. Hide signup when signups are closed
  (`GET /api/auth/config` → `{signup: true|false}`). Unauthenticated users are sent to `#/login` and come back to
  where they were going after logging in.
- **Header:** the user's name with a menu: Settings, Log out.
- **Settings page** (`#/settings`): name; Claude connection: API key field (password type, shows the hint when set,
  Save/Remove, a status line "Connected" or the validation error), the help text and links from the decisions at
  the top; model picker with one line each (Opus 5.5: best results, $4/$20 per million tokens; Sonnet 5.5: faster,
  $2/$10; Haiku 5.5: cheapest, $0.10/$0.50); usage over the last 30 days; change password.
- After signup, if there's no key, show a one-time banner on the home page linking to Settings.
- Match the existing look (web/style.css). No frameworks; keep the current vanilla JS structure.

## 6. Deployment

- Regular app: the systemd unit stays the same (dependencies are added to the venv). Restart with
  `systemctl --user restart clad` and check `curl -s localhost:8801/healthz`.
- Portainer bundle: update `Dockerfile` (requirements), `docker-compose.yml` (volume for `data/`, env
  `CLAD_TRUST_LOOPBACK=0`, `CLAD_SIGNUP`, optional `CLAD_SECRET_KEY`, `CLAD_SECURE_COOKIES`) and the README Portainer
  steps (first account becomes admin; put it behind HTTPS before exposing it; each user brings an API key).
- Update `~/clad/CLAUDE.md` (service token, `assistant` column, `clad wait` only sees resident projects) and
  `README.md`.

## 7. Tests you must run before handing back

Write `tests/test_accounts.py` and `tests/test_designer.py` (pytest, run with the venv). The designer tests mock the
Anthropic client (no real API calls, no real key). Cover at least:
1. signup → first user is admin and owns the old projects; second user sees none of them (list, get, mesh,
   comments, messages, snapshot all 404; also the assembly routes, whatever they are when you get there).
2. login rate limit; logout invalidates the session; password change.
3. API key: stored encrypted (raw DB doesn't contain it), `/api/auth/me` never contains it, validation failure path.
4. Loopback/service token: `bin/clad projects` and `clad parts auto-onderdeel` still work; with
   `CLAD_TRUST_LOOPBACK=0` and no token → 401.
5. generate endpoint: image type checking by magic bytes, size/count limits, project created with `builtin`.
6. designer loop with a fake client: a tool_use `build_part` → a real build runs → version 1 exists → the final
   text is posted to chat; refusal path; AuthenticationError path posts the message and clears activity.
7. `clad wait` doesn't wake for a `builtin` project's chat message.
Then restart the service and smoke test it by hand with curl (signup, login cookie, list projects).

Don't do a real Claude API call (there's no key on this machine). Report what you built, the test output, and
anything you couldn't do.
