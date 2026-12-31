# Contract 47: feedback on 1.1.1 (user 2026-12-31)

Two builders, two branches. Read `~/clad/CLAUDE.md`, the UI rule (simple, short labels, no hint/filler texts),
`~/brain/Knowledge/Optimization rules.md`. Don't merge, push, tag or release; never touch the real signing key.
**Each test may be run at most 20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.**
Max 4 cores (`taskset -c 0-3 nice -n 10`, cargo `-j 4`), `TMPDIR=~/clad/.pytest-tmp`, in worktrees `CLAD_CCX=~/clad/tools/ccx-env/bin/ccx
CLAD_SLICER=~/clad/slicer`. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Screenshots in
/tmp/claude-1000/s/260324408677/scratchpad/shots/. Report: files, screenshots, tests, before/after or one line on performance.

## A. Web (branch `ui-feedback`, worktree `~/clad-uifb`)
1. **Printer: "Not available: Internal Server Error"** in Settings on the user's Docker server (fresh data volume, image from
   `Dockerfile`, runs as a non-root user, `CLAD_SLICER` as the Dockerfile sets it). Reproduce: a fresh data dir, and the Docker
   conditions as far as possible without Docker (e.g. no slicer profiles at the Dockerfile's path, read-only code dir). Find the real
   cause of the 500 on `GET /api/printer` (and the other printer routes), fix it, and make the card show a short plain message
   instead of a raw error when something is truly missing. Add a test.
2. **No email at sign-up and login: name + password only.** The login/registration form asks for a name (unique, case-insensitive,
   3-40 chars, letters/digits/space/`-_.`) and a password. Existing accounts keep working: they log in with their current name, and
   with their email too (so nobody is locked out); a name clash among existing accounts is resolved once at migration (append `-2`),
   printed in the log. Remove email from Settings' profile line, the admin user list and the invite flow where it is only an
   identifier; keep anything that truly needs it working (check `server/accounts*`, MCP OAuth, designer, tests). The first account
   is still the admin. Update tests.
3. **Home page header (2nd screenshot of the user): too much empty space at the top and top left.** Remove the separate top row:
   the user name dropdown moves into the toolbar row, right of "Component library". "Designer connected" moves to the far left of
   that row. One row only. Same on the project page if it has the same empty top row (check; keep it consistent).
4. **Designer status at the far left gets the robot** (`web/robot*.js`, contract 25: it already has work / sleep / dead poses).
   A small robot beside the status: **working** (some animation from robotwork) while the Designer is busy on something
   (designer-status / live progress the page already has), **chilling: sunbathing** (deck chair, sunglasses, a small sun) when
   connected and idle, and the existing dead pose when not connected. Small (toolbar height), no text bubble, the status text
   stays. Respect `prefers-reduced-motion`. No new polling: use the status the page already receives.

## B. Server list (desktop + web; branch `server-list`, worktree `~/clad-srvlist`; app 1.1.2)
Builds on contracts 45/46 (`docs/CONTRACT-45-switch-button.md`, `docs/CONTRACT-46-saved-servers.md`, `desktop/`).
1. **Remove the Settings "Server" card with its Switch button.** Replace it with a **list**: "This PC" (Local; Linux only) and every
   saved server (name + address), the current one **selected** (highlighted, a check). Clicking another entry switches to it
   directly, without the chooser page. "Add server" and rename/remove stay in the app's chooser page; the Settings list has one
   small "Manage" link that opens that page. Only in the desktop app (`html.app`) with an app version that supports it.
2. The page can't read the launcher's prefs, so the launcher hands the list to the page: when it opens a server it adds the saved
   list (names, addresses, which is "This PC") in the URL fragment the way contract 45/46 pass `appv`, the page keeps it in
   sessionStorage for that window. Clicking an entry navigates to `clad-desktop://open?server=<index or normalised address>`,
   handled by `clad-desktop --open-url` (accept only `switch-server` and `open?server=` with a server that is in the saved list;
   anything else ignored). A running local server stops cleanly when leaving Local, as for Switch.
3. **"Cannot switch back"**: the user switched to their Docker server, whose web pages are older (no Server card), so there was no
   way back except the app icon's right-click. Make sure a way back always exists from the app itself, also on a server with old or
   foreign web pages: e.g. a launcher keyboard shortcut is not possible in a browser window, so check what is: the right-click
   "Switch server" on the launcher/taskbar entry, and on Linux the window's app menu. Report what you chose; keep it simple.
4. Bump the app to 1.1.2 (`desktop/Cargo.toml`, `Cargo.lock`). Tests: Rust (`cargo test --features test-server -j 4`): `open?server=`
   accepts only saved servers, the fragment is written, a switch from Local stops the server once; browser check of the Settings
   list (0, 1, 3 servers, current one selected) in app mode. Clean the cargo target dir and test browser at the end.
Stay out of the home page header and the robot (builder A).
