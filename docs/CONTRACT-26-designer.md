# Contract 26: one assistant, the Designer

User request: "Remove the ability to use the claude API in clad. And the resident claude will be renamed to designer. It will
function exactly the same as the 'your own claude' so remove that option as well."

Result: there is no choice of assistant any more. Every project is answered by **the Designer** = the project owner's own Claude,
on their own subscription. Clad never calls the Anthropic API and stores no API key.

Work ONLY in the worktree `~/clad-designer` (branch `single-designer`, on main bf0e9e9). `~/clad` is LIVE: only append log lines to
`~/clad/docs/COORDINATION.md`. No commits, pushes, live restarts, changes to `~/clad/data`, `~/clad/.venv`, `~/agent` or systemd units.
Other unfinished worktrees (usage-robot, render-in-tools) will be merged later: avoid needless churn, do not rename modules.

## 1. How the Designer connects (two ways, one queue)
- **MCP** (`/mcp`, contract 17): works for every user on ALL projects they own (no `assistant='own'` condition any more).
- **The Claude Code session on the server's host** (`clad wait` / `clad inbox` / service token; was "resident"): handles only **host projects** =
  `owner_id IS NULL` or the owner is an admin. It must NEVER get events, inbox items or print reviews of non-admin users' projects:
  it runs on the host owner's personal subscription. One helper in `server/auth.py` (row check + SQL fragment) used everywhere
  (`app.pending_events`, `batches`, `print/agent`, `print/runner`, `activity`, `tokens`); expose it in project JSON as `host: bool`, and
  use that in `bin/clad` (`clad inbox` without a project lists host projects; with a non-host project it says that its owner's Claude handles it).
- **No double answers**: both ways share the read/seen flags, so whoever reads an item first has it. In addition, while the owner's MCP
  connection is waiting on a host project (`mcp_server.waiting`), its events are withheld from `/api/wait`; they appear there again as soon as
  that wait ends without having read them. Check that a stopped or dropped MCP wait cannot withhold them forever.
- **Presence** of a project: host project = host session OR the owner's MCP connection (listening / working / connected if either is);
  other projects = the MCP connection only. Never show the host session's presence on a non-host project. Contract 24 (transcript
  based live status) must keep working on host projects, but work done over MCP must not open or hold a transcript job or be
  credited transcript tokens (`tokens.for_build` already checks `auth.current().mcp`; do the same for jobs).
  The home page presence card stays admin-only and stays about the host session.

## 2. Remove
- Server: the built-in run queue, tool loop, system prompt, Anthropic client and error mapping in `server/designer.py`; `server/keys.py`; endpoints
  `/api/projects/{ref}/designer`, `DELETE /api/me/api_key`; the settings fields `api_key`, `model`, `default_assistant`; `assistant` on
  project create / PATCH / generate / import; `switch_assistant`, `effective_assistant`, `check_assistant`, `request_assistant`; designer run usage
  (UI and endpoint); startup `resume` and `notify` hooks. Generate (Describe) needs no key: prompt and images become the first chat message.
- KEEP in `server/designer.py` everything MCP and other modules share (TOOLS and their functions, `run_tool`, image helpers, message and generate routes).
  Remove only what nothing uses afterwards. Do not lose instructions: if SYSTEM_PROMPT has design guidance that neither the MCP server
  instructions nor CLAUDE.md contains, list it in your report instead of silently dropping it.
- `anthropic` from requirements; `cryptography` too only if nothing else imports it (check transitive needs of `mcp`). `CLAD_SECRET_KEY` from compose and README.
- Schema (additive style, idempotent, on start): drop columns `projects.assistant`, `users.default_assistant`, `users.model`, `users.api_key_enc`,
  `users.api_key_hint` when present (this also erases stored keys). Leave an existing `designer_runs` table alone but no longer create or
  write it; project delete must work with and without it. Never delete `data/secret.key`: mention it in the README upgrade note.
- Web: all three-way choices (Settings radio, API key card, model, usage; New project selector and hints; both project menus), the
  built-in pill/status code. The banner in login.js must not mention API keys and shows only while nothing is connected.

## 3. Wording
- In the UI the assistant is called **Designer**: pill ("Designer: working", "Designer connected", "Designer: not connected"), chat ("Message the Designer…",
  "Designer asks", "Seen by the Designer ✓"), edits ("Send 3 edits to the Designer"), banner, print review, toasts, empty states, aria labels and titles.
  Use natural grammar. "Claude" stays only where the product itself is meant: Settings > "Connect the Designer" (your own Claude, your
  subscription, the existing `claude mcp add` steps), the OAuth consent page, the plan. No "resident", "built-in" or "your own Claude" as a mode anywhere.
- Not-connected text: point to Settings for everyone; admins may also see the hint about the session on this server (`clad wait`).
- MCP server instructions/tool texts, `clad` CLI output, README, CLAUDE.md (the accounts, contract 7 and "Your own Claude" sections become one short
  section "The Designer"), PLAN.md where it describes the API option. Old contract files in docs/ are history: leave them.
- Internal names stay: `server/resident.py`, `CLAD_RESIDENT_*` env vars, `read_by_claude`, `seen_by_claude`, message author value `claude`.

## 4. Tests
- **Limit: each test may be run at most 20 times** in this task (a full-suite run counts as one run of every test). Iterate on single tests/files;
  if something still fails after 20 runs, stop and report. Full suite once at the end. `/tmp` is a small RAM disk: set TMPDIR to a directory on the
  main disk (e.g. `~/clad-designer/.tmp`), clean it afterwards. The VM is short on RAM: no parallel heavy runs.
- Own venv in the worktree (`~/.local/bin/uv venv --python 3.13`, requirements from the worktree WITHOUT anthropic, to prove nothing needs it);
  symlink `syslibs` and `tools` like the other worktrees do; see contract 14's Rules section for the env.
- Delete tests of the removed loop, but port what tests shared tool behaviour (assembly, sim, springs, library, vibration) to call the tools directly.
- New `tests/test_one_designer.py`: migration from an old database with all three assistant values and a stored key (columns gone, key bytes not in the file after
  VACUUM or secure_delete, second start is a no-op, rows otherwise identical); a non-admin's project never reaches `/api/wait`, print review or host presence;
  an admin project reaches both ways and is delivered once; withheld while MCP waits and released after a dropped wait; old clients that still
  send `assistant` or `api_key` get no error 500 and change nothing; describe without a key; no Anthropic host or import left in `server/`.
- Migration rehearsal on a COPY of the live database (sqlite backup API, read-only source), copy deleted afterwards: 6 projects, 1 admin; compare row counts of all tables.
- Browser (Playwright, server on port **8859**, own CLAD_DATA): Settings, New project, project menu, chat, edits tray, banner as admin and as non-admin; no console
  errors; screenshots in `.shots/`, look at them. Then grep the rendered text for "API key", "Resident", "Built-in".

Stop only processes you started, by process id. Don't use AskUserQuestion or Clad chats: questions go in the report.
Report: files changed, decisions, real test output, what you did not verify.
