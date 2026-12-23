# Contract 17: MCP server, so users work in Clad with their own Claude subscription

Goal (user): anyone opens Clad, connects their own Claude the normal way (browser sign-in, no pasted token) and uses it on their
own subscription, never API credits. Clad never sees, asks for or stores a Claude login; do not call the Anthropic API here.

Work ONLY in the worktree `~/clad-phase2` (it equals live, including the uncommitted phase 2 work: do not revert that). `~/clad` is
LIVE: only append log lines to `~/clad/docs/COORDINATION.md`. No commits, pushes, live restarts, or changes to live data or
`~/clad/.venv`. Make your own venv in the worktree with `~/.local/bin/uv` (Python 3.13, requirements.txt plus what you add).
The manager reviews and deploys.

## A. MCP endpoint `/mcp`
- Streamable HTTP in the same FastAPI process, using the official `mcp` Python SDK if it fits. Read its current docs first and pin
  the version. It must work with the installed Claude Code (2.1.354) and older protocol revisions the SDK supports.
- New module(s) `server/mcp_server.py`, `server/oauth.py`; small edits elsewhere. Reuse the designer's tool functions and the app's
  own functions instead of copying logic. Blocking work goes to threads: builds must not stall the web app.
- Tools (concise descriptions, readOnlyHint where true, a `project` argument where relevant): list projects; project overview (parts,
  groups, instances, open comments, versions); create project; get work = unread messages, comments and batches with geometry,
  answers to questions, and snapshot and user images as MCP IMAGE content (a remote Claude cannot open paths on this server),
  marking them read; wait for work; get part source; build part; measure (part and assembly); assembly list/add/move/remove/check;
  mates; groups; simulation setup/run/results; library search/get/measure/add; say; reply to comment; ask user; report activity.
  No tool deletes projects, edits the library, resolves comments, or touches accounts or keys.
- Results stay under about 20,000 tokens: truncate or page with a clear note. Return no server file paths. Scale images down.
- Claude Code drops an HTTP call after 5 minutes without data. `wait for work` returns after at most 240 s with "nothing yet, call
  again"; builds and sims send progress or return "still running" with a way to read the result.
- Server `instructions` (under 4,000 characters): the workflow in ~/clad/CLAUDE.md for a remote user: acknowledge, build each part
  once, short chat messages, questions through the ask tool, never resolve comments, part.py conventions (build123d, mm, Z up, on the
  bed, defines `part`, sandbox limits), and how to stay available with the wait tool when the user asks for that. Do not mention
  this VM, the resident, or the `clad` CLI.

## B. Sign-in (OAuth 2.1, Clad is the authorization server)
- Follow the MCP authorization spec 2025-11-25: 401 with `WWW-Authenticate: Bearer resource_metadata=..., scope=...`; RFC 9728
  metadata (path-suffixed and root); RFC 8414 metadata with S256, auth method `none`, `iss` handling; dynamic client registration;
  authorization code with PKCE S256 (required), exact `resource` matching, one-time codes (<= 60 s), short access tokens (about 1 h),
  rotating refresh tokens with reuse detection, revocation. Advertise CIMD only if you implement it with SSRF protection; else DCR only.
- Redirect URIs: loopback (`localhost`, `127.0.0.1`, `[::1]`, any port) and `https://claude.ai/api/mcp/auth_callback`. Refuse others.
- Consent page: logged out users see Clad's normal login/sign-up first and come back to it. It names the client and says plainly what
  it may do; client names are unverified text, so escape them and show where the user returns. Allow/Deny, CSRF protection,
  `frame-ancestors 'none'`, no-store. Never auto-approve. Clad's existing UI style.
- Metadata URLs must equal the address the user typed. Derive the origin from the request, but only for allowed origins:
  `CLAD_PUBLIC_URL`, `CLAD_MCP_ORIGINS`, and loopback; refuse other Hosts (DNS rebinding). Tokens are bound to that resource.
- Tokens are random, stored only as hashes, never logged, never in URLs. Rate-limit registration and token calls, and clean up
  expired codes, tokens and unused clients.
- **Isolation is the key requirement.** An MCP token acts as that user, never as the service. `/mcp` must not inherit loopback trust or
  accept the session cookie or the service token, and MCP tokens must not work on `/api/*`. Every id a tool takes (project, comment,
  version, study, mate, instance, message, part) is checked against that user's access AND belongs to the named project; otherwise
  answer "not found". Agent-only writes (mates, groups) are allowed there only within the user's own projects.

## C. "Your own Claude" in Clad
- New project assistant value `own`, available to all users including non-admins: neither the resident (`clad wait`, `clad inbox`,
  wake script) nor the built-in designer reacts to such a project; its work waits for the owner's MCP connection. No API key needed.
  Selectable in Settings as default, in the project menu, and at New project > Describe. Existing projects and defaults don't change.
  Switching between assistants must not lose or answer work twice.
- Chat presence for these projects reflects the owner's MCP connection (listening / working / not connected) through the existing
  presence and activity code. Presence of other projects must not change.
- Settings > Claude connection: a first card "Your own Claude (subscription)" with the copyable command
  `claude mcp add --transport http clad <origin>/mcp`, then `/mcp` and sign in; the claude.ai connector address when the origin is
  HTTPS; a list of connected apps with last use and Disconnect. When the page's origin is neither HTTPS nor loopback, say that
  browser sign-in needs HTTPS there instead of showing a command that will fail. Correct the existing text that says a
  subscription can't be used. The API key section stays as the alternative.

## Tests
- **Limit: each test may be run at most 20 times** in this task (a full-suite run counts as one run of every test). Iterate on
  single tests; if something still fails after 20 runs, stop and report it. Full suite once at the end, with the env from contract
  14's Rules section. Known failure that predates this work: `test_designer.py::test_sim_tools_in_the_designer_loop`.
  Run independent files at the same time where memory allows; sandbox tests alone. The VM has 5 GB RAM.
- pytest: the OAuth flow including every refusal (wrong verifier, resource, redirect, reused code, reused refresh token, expired,
  revoked, foreign Host, missing CSRF); two users who cannot reach each other's projects, comments, versions, studies, instances or
  images through ANY tool (iterate over the full tool list so new tools are covered); non-admin versus resident projects; `own` not
  reaching the resident or designer queues and back; image content; output limits; wait timeout; the web app answering during a build.
- **Real end-to-end, the way a user signs in**: server on port **8832** with its own CLAD_DATA and an ordinary NON-ADMIN account
  created through the sign-up page. Reach it as `http://localhost:8832`. In a new empty directory run the real
  `claude mcp add --transport http clad http://localhost:8832/mcp` (local scope) and the real sign-in (`claude mcp login clad`, or `/mcp`
  in a tmux session), with a Playwright browser doing what the user does: log in to Clad, press Allow, land on Claude Code's own
  callback. Do not inject tokens or skip the consent page. Then, in that Claude Code: list the projects; handle a comment the user
  made in the web page (read it with its snapshot, build, reply) and see the new version in the browser; wait for work and answer a
  chat message typed in Clad. Also sign-in while logged out, Deny, Disconnect in Settings followed by refusal and a new sign-in, and
  automatic token refresh (shorten the lifetime by env var for the test).
  - It must run on the subscription login already on this machine: confirm no ANTHROPIC_API_KEY, apiKeyHelper or other API
    credential is in use, and report what `/status` shows without account details. Use a Haiku model and few turns to save the
    user's limits. Pre-allow only `mcp__clad` tools; never use --dangerously-skip-permissions.
  - Do not read, copy or print Claude's credential files, and do not log out of or change the machine's Claude login. Do not touch the
    tmux session `claude-agent`. Remove your test MCP entry afterwards (`claude mcp logout clad`, `claude mcp remove clad` in that directory).
- Browser: Settings card, project menu, New project, consent page. Screenshots in `docs/screens/mcp-*.png`; look at them.

## Also
- README (user-facing setup, HTTPS requirement, reverse-proxy note: the proxy must pass Host and must not buffer), Dockerfile,
  docker-compose env vars, a short CLAUDE.md section. Additive, idempotent schema only.
- Not in this contract: Clad Connect, channels, public hosting.
- Stop only processes you started, by process id. Shut the test server down cleanly. Put questions in your report, not in Clad projects.
- Report: files, decisions, real test output, what you saw at each step of the real sign-in, and exactly what you did not verify.
