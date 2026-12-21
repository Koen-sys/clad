# Contract 7: choose the resident Claude or the built-in designer

What the user asked for: "How do I make it so I can use the resident Claude instead of the API?"

The **resident Claude** is the Claude Code session that runs on this VM (it answers `resident` projects through
`clad wait`/`clad inbox`). It runs on the VM owner's own Claude subscription. A personal subscription must not serve
other people's accounts, so **only admins can use resident mode**. Other users always get the built-in designer on
their own API key.

Read `~/clad/CLAUDE.md`, `docs/CONTRACT-4-accounts-designer.md`, `docs/COORDINATION.md`, `server/auth.py`,
`server/designer.py`, `server/app.py` (ProjectPatch, patch_project, new_project, pending_events, messages), `web/newproject.js`,
`web/settings.js`, `web/live.js` (contract 6, the other session's live-activity UI) and `bin/clad` (inbox) first.

## 1. Data
- `users.default_assistant TEXT` (nullable). Effective default: admin → `resident` unless they set `builtin`;
  non-admin → always `builtin` (ignore the column). Idempotent migration, and log it in COORDINATION.md before the live
  restart. No backup dir is needed for a single ADD COLUMN, but keep the existing backup-before-migration pattern if
  that's simple.
- `auth.on_project_created` uses the effective default for projects created by a logged-in user. CLI/service
  creations stay `resident`.

## 2. API
- `GET /api/auth/me` adds `default_assistant` (effective) and `can_use_resident` (= is_admin).
- `PUT /api/me/settings` accepts `default_assistant` ∈ {resident, builtin}. A non-admin sending `resident` gets 403.
- `PATCH /api/projects/{ref}` accepts `assistant` ∈ {resident, builtin}. Owner or admin only (the middleware already
  404s others). Setting `resident` requires is_admin (403 otherwise). Switching from builtin while a designer run is
  active or queued: cancel it with `designer.cancel(pid)` (it already exists) and post a system chat message
  "Switched to the resident Claude; the built-in run was stopped." Switching to builtin needs no cancel, but post a
  system message too. Unread messages/comments are then handled by whichever assistant is now set: switching to
  resident makes them show up in `clad inbox`, and switching to builtin with unread items triggers a designer run
  (reuse the existing trigger).
- `POST /api/projects/generate` in resident mode (the project's effective assistant is resident): create the project,
  store the prompt + images as the first user chat message exactly as now, **don't** start a designer run, and don't
  require an API key. It shows up for the resident Claude via `clad wait`. The response is the same.

## 3. CLI: `clad inbox` and images
- `clad inbox` must print, for each message with images, one line per image: `    image: <absolute path>` (the
  stored upload under `data/projects/<pid>/uploads/`), so the resident Claude can Read them. Check that the existing
  `snapshot:` line still prints. Keep the output format otherwise unchanged.
- If `/api/wait` or pending events need the images, add them there as paths too (service access only).

## 4. Web UI
- **Settings:** for admins, a "Claude for new projects" choice: "Resident Claude on this VM (your Claude subscription)"
  / "Built-in (your API key, billed to your Console account)". Non-admins don't see it. The API key section stays.
- **New project → Describe:** works without an API key when the user's default is resident. The no-key notice only
  shows when the default is builtin. Admins get a small "Claude: Resident ▾ / Built-in" selector in the dialog, using
  the default; it's sent as an optional `assistant` form field to `/api/projects/generate` (validated like PATCH).
  Also accept `assistant` on `POST /api/projects/import` and on plain project creation in the same way.
- **Project page:** in the project's ⋯ menu (the one from contract 5, `web/deleteproject.js`), an item
  "Claude: Resident / Built-in" (admins only, radio-style). It PATCHes and then reloads the project state.
- Presence: resident projects show the resident pill and status plus the live-activity banner from contract 6.
  Builtin projects show the built-in pill only (`newproject.js` `A.builtin()` already checks
  `S.project.assistant`). After a switch, both UIs must update without a page reload. Check that `live.js` doesn't show
  the resident banner on builtin projects or the reverse; if it does, make the smallest possible edit there and tell
  me.

## 5. Tests (`tests/test_resident_switch.py`)
1. The admin's default is resident: generate without an API key → 201, project resident, no designer run, message
   has images; `clad inbox` (via service token) prints the `image:` paths and they exist.
2. A non-admin can't set resident (settings, PATCH, generate field) → 403; their generate without a key still → 400.
3. PATCH builtin→resident while a fake designer run is active cancels it and posts the system message; the
   project's unread items then appear in `/api/wait` for resident.
4. PATCH resident→builtin with an unread message triggers a designer run (fake client).
5. The full suite stays green (`cd ~/clad && .venv/bin/python -m pytest tests`).

## 6. Rules
- Another session works on Clad in parallel. Follow `docs/COORDINATION.md`: small targeted Edits in shared files
  (server/app.py, web/app.js, web/index.html, web/style.css, web/live.js, bin/clad), re-read before each edit, never
  Write a whole shared file. The files from contracts 4 and 5 (auth.py, keys.py, designer.py, projectdelete.py,
  newproject.js, settings.js, login.js, deleteproject.js) are ours.
- Test on port **8831** with a fresh copy of live data/work under `/tmp/claude-1000/s/260324408677/scratchpad/clad-test7/`.
  Never make a real Anthropic API call.
- At the end: a dated line in COORDINATION.md, one live restart, `curl -s localhost:8801/healthz`, `clad projects`,
  check that `isofix-guide-7` and `isofix-guide-7-2` are still `resident`.
- Update `~/clad/CLAUDE.md` (resident vs builtin, admin only, `image:` lines in inbox) and README.md.
- Report: files changed, tests summary, anything not done.
