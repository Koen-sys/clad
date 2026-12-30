# Contract 46: several saved Web servers in the desktop app (user 2026-12-31)

User: "On web they should be able to add multiple servers." Builds on contracts 41 (Local / Web chooser) and 45 (Switch button,
`clad-desktop://switch-server`), both on main; app version is 1.1.1 (not released yet; this goes into the same release).
Branch `saved-servers`, worktree `~/clad-servers` (`git -C ~/clad worktree add ~/clad-servers -b saved-servers main`). Don't merge,
push, tag or release; never touch the real signing key. Read `desktop/README.md`, `desktop/connect.html`, `desktop/src/{prefs,main,
browser,local}.rs`, `web/settings.js`, `web/appmark.js`, `docs/CONTRACT-41-local-mode.md`, `docs/CONTRACT-45-switch-button.md`, the UI rule
(simple, short labels, no hint/filler texts), `~/brain/Knowledge/Optimization rules.md`.

## Behaviour
- The chooser (first start, Switch button, right-click "Switch server") shows one simple list: **This PC** (Local, Linux only) and every
  saved server (a name, default = its host, and the address). Click one to open it. **Add server**: address (+ optional name), checked by
  reaching its `/healthz` before saving (short error if unreachable). Each saved server can be renamed and removed (small, unobtrusive
  controls). The last used entry is remembered and opened directly on the next start, as today.
- Existing users: the one address they have today becomes the first saved server (migrate prefs; keep old apps' prefs readable).
- Each server keeps its own login: today the app uses one Chromium profile; cookies are per origin anyway, so one profile is fine - check
  that switching between two servers on different addresses keeps both logins, and that the per-origin pre-allowances (`bambustudio`,
  `clad-desktop` from contracts 40/45) are written for **every** saved server's origin (no more waiting for history at the next start for
  servers added through the list).
- In the Clad window, the Settings "Server" card (contract 45) shows the current server's name and keeps the one **Switch** button.
  Nothing else in the web UI.
- Duplicate addresses are merged (normalise scheme/host/port/trailing slash). Max ~20 servers.
- Windows: same list without "This PC".

## Tests
Rust (`cargo test --features test-server -j 4`): prefs migration from one address, add/rename/remove, duplicate normalisation, healthz
check (fake server up/down), pre-allowances written for all saved origins, last used opens directly. A headless Chromium check of the
chooser page with 0, 1 and 3 servers (screenshots in /tmp/claude-1000/s/260324408677/scratchpad/shots/). **Each test may be run at most
20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.** Max 4 cores. Clean the cargo
target dir and any test browser at the end. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: files, screenshots, tests, what only a real desktop can verify.
