# Contract 41: local mode on Linux (desktop app runs its own Clad server) (user 2026-12-29: "start local mode")

Decided: keep the Python server and bundle it (docs/RESEARCH-runtime-report.md, option a). The desktop app asks at start
**Local** (a Clad server bundled with the app, on this PC) or **Web** (today's flow: a Clad server by address, log in).
Linux x86_64 first; Windows is a later contract (keep paths/abstractions portable, but don't build Windows now).
Two parts, two branches, built in parallel. The interface between them (section 3) is fixed: change it only together.

Common rules for both parts:
- Read `~/clad/CLAUDE.md`, `~/clad/README.md`, `desktop/README.md`, the memory-relevant docs `docs/CONTRACT-28*` (desktop app) if present,
  `docs/RESEARCH-runtime-report.md`, `~/brain/Knowledge/Optimization rules.md` (measure before/after where it applies: start-up time,
  download and install size) and `~/brain/Knowledge/Deployment rule.md`. UI rule from the user: simple, short labels, no hint/filler texts.
- Never merge into main, never push, never create GitHub releases, never restart the live `clad` service (:8801), never touch `~/agent`.
- The signing key: `~/.config/clad-desktop-signing/clad-desktop.pem`. **Never print, copy, commit or replace it.** For tests use throwaway
  keys like `desktop/tests` already does. Signing real artifacts is the manager's job later.
- Disk: ~12 GB free. Put big build output under `~/clad/.pytest-tmp/local-mode/` and delete what you don't need at the end; report sizes.
- Tests: Python `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`; Rust
  `taskset -c 0-3 nice -n 10 cargo test --features test-server` in `desktop/`. **Each test may be run at most 20 times while working on this
  task (a full-suite run counts as one run of every test in it; strict, counted). If something still fails after 20 runs, stop and report.**
  Another agent runs tests at the same time: never more than 4 cores.
- Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Report: files, sizes/times table, tests, what is untested.

## 1. Part A: the local runtime bundle + server local mode (branch `local-runtime`, worktree `~/clad-localrt`)
`git -C ~/clad worktree add ~/clad-localrt -b local-runtime main`
- **Build script** `tools/build_local_bundle.sh` (+ helpers in `tools/local/`): produces `clad-local-<version>-linux-x86_64.tar.zst`
  (zstd -19; fall back to xz if zstd is missing) with:
  `python/` = python-build-standalone CPython 3.13 (install_only, pinned release + sha256), `app/` = server, web, bin, examples
  (same file set as the Docker image, see `Dockerfile`/`.dockerignore`), site-packages installed with `uv pip install --target` or into
  the bundled interpreter from `requirements.txt` **minus** the optional packs, `bin/clad-local` (POSIX sh entry), `VERSION`,
  `LICENSES/` (licence texts of everything bundled; list them in the report; flag GPL/AGPL items, gmsh is AGPL per the research).
- **Optional packs**, each its own `clad-pack-<name>-<version>-linux-x86_64.tar.zst`, installed on first use:
  `sim` (gmsh wheel + a CalculiX `ccx` binary that runs without conda: find a static/portable build or package ccx with its libs from
  `tools/ccx-env`), `render` (pyluxcore + imageio-ffmpeg), `print` (Bambu Studio slicer from `tools/install_slicer.sh`).
  Server side: in local mode, a feature whose pack is missing answers with a clear state (`{"pack": "sim", "installed": false, "size": N}`)
  and the UI shows one button "Install" (short label) in the place of that feature; `POST /api/local/packs/<name>` downloads it from
  `CLAD_PACK_URL` (a base URL with a signed manifest, same scheme as the desktop app's `clad-desktop.manifest` + `.sig`: ed25519, public key
  from `CLAD_PACK_PUBKEY`), verifies size + sha256 against the signed manifest, unpacks into `<runtime>/packs/<name>/`, and makes it active
  without a restart if possible (else the server restarts itself cleanly). Progress via the existing status/poll mechanism. Admin only.
- **Server local mode** `CLAD_LOCAL=1`: bind 127.0.0.1 only, `CLAD_TRUST_LOOPBACK=0` (no anonymous loopback admin), data in the dir the
  launcher gives. First start creates one owner account (admin) with a random password nobody needs; every start makes a **one-time login
  link** `/login/once?t=<32 random bytes>` (valid 60 s, single use, sets the normal session cookie, then redirects to `/`). Sign-up off.
  The service token stays (for the future Claude bridge), file mode 0600.
- `bin/clad-local serve --data DIR --port 0 --ready-file FILE` starts the server (port 0 = pick a free port), and when `/healthz` answers
  writes `FILE` atomically: `{"version": "...", "port": N, "login_url": "http://127.0.0.1:N/login/once?t=...", "pid": N}`.
  SIGTERM stops it cleanly (also its warm worker and running jobs). `clad-local version`. Exit codes documented.
- Sandbox: same `server/sandbox.py`; on a desktop Linux `systemd-run --user` usually exists, else the rlimit fallback; Landlock needs
  kernel 5.13+: if missing, builds fail closed with the existing message; the UI shows it once on the home page (short).
- Tests: login-once (expiry, single use, wrong token), local mode refuses non-loopback, sign-up off, pack state + install with a local
  fake pack server and throwaway key (good, bad signature, bad sha, partial download), clad-local serve ready-file contract.
- Build the real core bundle once here (and the three packs if disk allows, one at a time), unpack it into a temp dir, start it with
  `clad-local serve` on a free port, check `/healthz`, a part build of `examples/` through the API, then stop it. Measure: download size of
  each archive, unpacked size, cold start time to ready-file. Delete the unpacked test dirs afterwards (keep the archives in
  `~/clad/.pytest-tmp/local-mode/dist/` for the manager).

## 2. Part B: desktop app chooser + local runtime manager (branch `desktop-local`, worktree `~/clad-desklocal`)
`git -C ~/clad worktree add ~/clad-desklocal -b desktop-local main`
- First start (and from a small menu entry "Switch server"): a chooser page in the app's own UI style (like `desktop/connect.html`):
  two choices **Local** / **Web**. Web = today's connect flow unchanged. The choice is remembered (prefs).
- Local: the app downloads the core bundle for its own version from the release (`https://github.com/Koen-sys/clad/releases/download/v<ver>/`)
  with the same signed-manifest check it uses for its own updates (extend the manifest format with the bundle file, keep old apps working),
  shows progress, unpacks to `<data dir>/clad-desktop/runtime/<version>/` (keep the previous version until the new one started once, then
  delete it), data in `<data dir>/clad/` (Linux: `~/.local/share/clad/`), runs `clad-local serve --data ... --port 0 --ready-file ...`, waits
  for the ready file, opens the app window on `login_url`. Closing the last window stops the server (SIGTERM, wait, then kill). A crashed server
  shows a short error with "Restart". Only one local server per user (lock file).
- App updates already exist: a new app version also fetches the matching runtime on next start.
- `--uninstall` also offers to remove the runtime (not the data unless asked; keep the wording short).
- Tests with the existing `test-server` feature: fake release server serving a fake bundle (tiny `clad-local` sh script that writes a
  ready file and serves a page), good/bad signature, interrupted download, lock file, stop on window close, crash -> restart.
- Measure: app binary size before/after.

## 3. Interface between A and B (fixed)
- Archive name `clad-local-<version>-linux-x86_64.tar.zst`, top dir `clad-local/`, entry `clad-local/bin/clad-local`.
- `clad-local serve --data DIR --port 0 --ready-file FILE` -> JSON `{"version","port","login_url","pid"}` written atomically when ready;
  exit code != 0 with a one-line reason on stderr if it cannot start. SIGTERM = clean stop within 10 s.
- Manifest: the existing `clad-desktop manifest 1` gets extra `file <name> <size> <sha256>` lines for the bundle and packs (old apps ignore
  unknown files - B must check that the current parser does, and keep it so). Packs: `CLAD_PACK_URL` = the same release download base,
  `CLAD_PACK_PUBKEY` = the app's public key (B passes both as env when starting `clad-local`).
