# Contract 48: switching servers reloads the same window (user 2026-12-31)

User: "Any time I switch it opens a new window. Make it so it doesn't and just reloads this one but with another server."
Builds on contracts 41, 45, 46, 47B (`docs/CONTRACT-4[15678]*.md`, `desktop/`, `web/settings.js` server list, `web/appmark.js`).
App 1.1.2 is not released yet: this goes into 1.1.2. Branch `switch-in-place`, worktree `~/clad-inplace`
(`git -C ~/clad worktree add ~/clad-inplace -b switch-in-place main`). Don't merge, push, tag or release; never touch the real
signing key or `~/clad/data`. Read `~/clad/CLAUDE.md`, the UI rule, `~/brain/Knowledge/Optimization rules.md`.

## Behaviour
- Clicking a server in the Settings list (and choosing one in the chooser page opened by "Manage" / right-click "Switch server", where
  possible) loads the chosen server **in the same app window**: no second window, the old one doesn't close-and-reopen. Web -> Web,
  Web -> This PC, This PC -> Web, all on Linux. Windows: same window too if feasible, else report why not.
- Find out first why a new window opens today (the launcher starts a new browser window for the target), then design the in-place path.
  Likely: the page itself navigates (`location`) to the target, and the launcher is only involved where it must be (starting the local
  server). Keep the server list / app version hand-over (the fragment of contract 46/47B) working after the navigation: the next server
  must again know the list and that it is the app.
- **This PC**: the local server must be started by the launcher before the page goes there, and must still stop when it is no longer used
  (window closed or switched away), exactly once, no orphan, no second server (lock). The window must not end up on a "can't reach" page
  while it starts (a short wait page is fine; reuse the existing launcher pages).
- **Security, must hold:** the local server's one-time login link (`/login/once?t=`) must never be readable by a page of another origin
  (a remote server's JavaScript must not be able to obtain a login to This PC). E.g. hand over via a page the launcher serves on
  127.0.0.1 that redirects, not via anything the remote page can read. `clad-desktop --open-url` keeps accepting only the exact forms it
  accepts now (plus anything strictly needed, validated the same way). No new pre-allowances beyond saved server origins.
- Remembered "last used" server updates on an in-place switch, as today.

## Tests
Rust (`cargo test --features test-server -j 4`): the in-place paths (Web->Web hands over the list; to This PC starts one server and the
page lands logged in; leaving This PC stops it once; a foreign origin can't get the local login link). A headless Chromium check of a
real launcher with two test servers + local: count windows/targets before and after a switch (must stay 1). Screenshots in
/tmp/claude-1000/s/260324408677/scratchpad/shots/.
**Each test may be run at most 20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.**
Max 4 cores (`taskset -c 0-3 nice -n 10`, cargo `-j 4`), `TMPDIR=~/clad/.pytest-tmp`. Clean the cargo target dir and test browsers at the
end. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: the cause, the design, files, tests, what only a real desktop can verify, one line on performance.
