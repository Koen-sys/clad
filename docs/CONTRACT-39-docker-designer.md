# Contract 39: production Docker image + Claude in its own locked-down container (user 2026-12-29)

User: "get an agent working on the docker image. I want claude to run on a docker image as well and it shouldn't have ANY access
whatsoever to anything other than the clad instance."
Branch `docker-designer`, worktree `~/clad-docker` (`git -C ~/clad worktree add ~/clad-docker -b docker-designer main`).
Do NOT merge into main, do NOT push. Read `~/clad/CLAUDE.md`, `~/clad/README.md`, `Dockerfile`, `docker-compose.yml`,
`docs/RESEARCH-runtime-report.md`, `~/agent/wake.py` + `~/agent/PROJECT-AGENT.md` (today's per-project dispatcher on the VM, read only)
and `~/brain/Knowledge/Optimization rules.md` + `~/brain/Knowledge/Deployment rule.md`.

**Environment limits:** this VM has NO docker/podman and only ~4 GB free disk. You cannot build images here. Do not install
docker/podman. Validate statically (see Checks) and make the design simple enough to be right without a build. Note in the report
exactly what is untested.

## 1. Clad server image (`Dockerfile`)
Review and tidy the existing image: multi-stage, non-root (uid 1000), healthcheck on `/healthz`, `/data` volume, no build tools in the
final stage, pinned base images by tag, `.dockerignore` (data/, work/, .venv, slicer/, *.db, tokens, docs/screens, worktrees).
Keep all features (build123d, gmsh+ccx, LuxCore renders, Bambu slicer, ffmpeg). Estimate the final size from wheel/package sizes on
disk and report it. Sandbox inside Docker: document what works (seccomp/Landlock need the right `security_opt`; `systemd-run` scopes don't
exist in a container -> the server must fall back to rlimits + the container's own limits); make sure the code path that runs in Docker
does not fail closed by accident (check `server/sandbox.py` and existing Docker handling) and say what the compose file must set.

## 2. Designer container (Claude Code, isolated)
New image `designer/Dockerfile` + compose service `designer`:
- Contains: Claude Code (official install method; pin a version; disable auto-update), the `clad` CLI (`bin/clad`, Python stdlib only?
  check its imports) and a **dispatcher** that gives each Clad project its own Claude Code session on the first prompt, like
  `~/agent/wake.py` (port the logic that matters: wait for events via `clad wait --watcher`, start/resume one session per project in tmux,
  max N sessions, idle close, presence `POST /api/presence {"ready", "project"}`), plus the per-project instructions (adapt
  `PROJECT-AGENT.md`: no ~/brain, no vmm, no Remote Control, no curl to 127.0.0.1 -> use CLAD_URL). Put it under `designer/` in the repo.
- **Access to Clad only through a new scoped token**, never the admin service token:
  - Server: a designer token (`CLAD_DESIGNER_TOKEN_FILE`, generated on first start like `service.token`, `data/designer.token`) accepted in
    `server/auth.py`. It acts like service access **only** for host projects (`auth.is_host`) and **only** on an explicit allowlist of
    routes the design workflow needs (inbox/wait/presence/activity/say/ask/reply/comments/parts/source/build/measure/asm/mates/springs/
    sims/renders/print review/library read). Everything else is 403: users/accounts/sessions/OAuth admin, settings, printer (contract 29),
    library writes, project delete, backups, service token, any non-host project, any future route not on the list (default deny).
  - Tests: a test that walks the app's route table and asserts every route is either on the allowlist or answers 403/404 for the designer
    token; tests that the allowlisted routes work for host projects and 404 for a non-admin user's project.
- **Network:** the designer is on an `internal: true` network with the clad server and an **egress proxy** container; it has no other
  network. The proxy (small, e.g. tinyproxy/squid or a ~100-line Python CONNECT proxy you write and test) allows only the hosts Claude
  Code needs (look them up in the official Claude Code docs: API, login/OAuth; turn off telemetry/error reporting/auto-update via its
  documented env vars so their hosts are not needed) and denies everything else (log denials). `HTTPS_PROXY`/`NO_PROXY=clad`.
  The clad server itself keeps its normal network (it is not reachable from the designer except on port 8801).
- **Container hardening:** non-root, `read_only: true` root fs, tmpfs `/tmp`, `cap_drop: [ALL]`, `no-new-privileges`, pids/memory/cpu limits,
  no docker socket, **no host bind mounts**; one named volume for the designer's home (Claude login + its working files) only.
  Claude Code permissions inside: a settings file that allows only Bash for `clad ...` (and harmless read/write in its own home work dir),
  denies WebFetch/WebSearch and other network tools.
- **Login:** document the one-time login (`docker compose run --rm designer claude` then `/login`, or `ANTHROPIC_API_KEY` in an env file).
- Compose (`docker-compose.yml`, Portainer-ready per the deployment rule) gets: clad, designer (optional profile `designer`), egress proxy,
  networks, volumes. README section "Claude in Docker" with Portainer steps, kept short.

## Checks (no docker here)
- Python unit tests for the token/allowlist and the proxy (allow/deny, CONNECT only, no open relay) and the dispatcher logic (fake clad
  server, fake claude command).
- Lint: `hadolint` if you can fetch the single static binary into the scratch dir (~/clad/.pytest-tmp, delete after), else a careful review;
  parse the compose file with Python yaml and check networks/volumes/security keys by a small script.
- Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`; set
  `CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer` in the worktree. **Each test may be run at most 20 times while working
  on this task (a full-suite run counts as one run of every test in it; strict, counted). If something still fails after 20 runs, stop and
  report.** Run test_auth/test_mcp/test_one_designer + your new files at the end, one at a time.
- Don't touch the live :8801 service or ~/agent. Commit on the branch as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
- Report: files, route allowlist (count allowed/denied), proxy allowlist with doc sources, estimated image sizes, what is untested
  without docker, open questions.
