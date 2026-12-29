# Contract 38: faster builds and project pages (from RESEARCH-runtime-report.md, user approved 2026-12-29)

Branch `faster-builds`, worktree `~/clad-speed` (create from main `8c0ee04` or newer: `git -C ~/clad worktree add ~/clad-speed -b faster-builds main`).
Do NOT merge into main and do NOT push; the manager reviews and merges. Read `~/clad/CLAUDE.md`, `~/clad/README.md`,
`~/brain/Knowledge/Optimization rules.md` and `docs/RESEARCH-runtime-report.md` (section 1) first.

## 1. Spare pre-imported build worker
Today every sandboxed build (`server/sandbox.py` `run()`, launcher `server/sandbox_exec.py`) starts Python and imports build123d
(~0.9 s, ~300 MB) before running part.py. Add a warm worker:
- One spare worker process that has already imported build123d (and the modules part.py always needs), waiting for ONE job.
  When a build comes, it gets the job dir + args, applies the full sandbox for that job (rlimits, no_new_privs, Landlock rw only the
  job dir, seccomp, cgroup via the same `systemd-run --user --scope` mechanism or by moving the pid into a scope created at spawn) **before**
  executing any user code, runs the build exactly like today (same outputs, same streamed lines, same errors), then exits.
  A new spare is started right after one is taken. Never reuse a worker for a second job.
- If the sandbox cannot be applied to a pre-started process for a job dir known only later, find the safe way (e.g. spawn the spare
  already inside a fresh empty job dir that the build then uses; or Landlock rules added at job time - Landlock allows adding
  restrictions after start). Security must be identical to today: `tests/test_sandbox.py` must pass unchanged, add tests proving the
  warm path has the same restrictions (no network, no write outside job dir, no subprocess, memory limit, timeout).
- Idle limit: stop the spare after `CLAD_WARM_IDLE` (default 600 s) without builds; `CLAD_WARM=0` disables it entirely (then today's path).
  Memory: only one spare at a time. Fall back to the cold path silently on any warm-path error (log it).
- Measure before/after with the same script on real parts from `data/` (read-only copies under `~/clad/.pytest-tmp`): small (~36 faces),
  medium (~340) and large (~720) parts, 3 runs each, report median. Target: small builds ~1.4 s -> ~0.7 s.

## 2. Fewer SQL queries on project pages
`project_json` (`server/app.py:441`) runs ~635 statements per project request on desktop-cnc; `message_json` (`server/app.py:1767`) one
query per message. Batch them (one query per kind, joined in Python). Output JSON must be byte-identical for the same data: add a test
that compares old vs new output on a fixture project with parts, versions, instances, mates, comments and messages.
Measure the routes `/api/projects`, `/api/projects/<p>`, assembly, parts, messages before/after (median of 10, read-only, against a test
server on another port with a COPY of data, never the live :8801 for writes).

## Rules
- Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>` - run single files, never
  more than one file at a time on all cores; set `CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer` in the worktree.
  **Each test may be run at most 20 times while working on this task (a full-suite run counts as one run of every test in it;
  strict, counted). If something still fails after 20 runs, stop and report.** Run the whole suite once at the end (4 cores).
- The VM disk has only ~4 GB free: no big copies; clean your temp files.
- Don't restart the live `clad` service. Commit on the branch with author `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
- Report: what changed (files), the before/after table, test results, anything not done.
