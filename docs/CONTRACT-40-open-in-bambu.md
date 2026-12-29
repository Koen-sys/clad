# Contract 40: "Open in Bambu Studio" in the print window, desktop app only (user 2026-12-29)

User: "when someone wants to print something the button just opens Bambu Studio directly" ... "only make it visible in the desktop app".
Branch `open-in-bambu`, worktree `~/clad-bambu` (`git -C ~/clad worktree add ~/clad-bambu -b open-in-bambu main`).
Do NOT merge into main, do NOT push. Read `~/clad/CLAUDE.md`, `docs/CONTRACT-23-print.md`, `server/print/` (routes, store), `web/print.*`,
`web/appmark.js` (sets `<html class="app">` in the desktop app window), and the user's UI preference: simple UI, short labels, no hint texts.

## Behaviour
- In the print window, when a job is ready (sliced 3MF exists), show a button **"Open in Bambu Studio"** next to the existing download
  action, **only when `html.app` is set** (CSS `html:not(.app) .open-bambu {display:none}` and not created at all outside the app is fine).
- Click: the client asks the server for a one-time link (`POST /api/projects/{p}/print/{job}/share` or similar under the project prefix so
  `auth.authorize` covers it) and then navigates to `bambustudio://open?file=<encodeURIComponent(absolute URL)>` (absolute = the address the
  user's browser uses, `location.origin`). Use a hidden anchor/`location.href` so Chromium shows its normal "Open Bambu Studio?" prompt.
- One-time link route, e.g. `GET /dl/{token}/{name}.3mf` (outside `/api`, no cookie needed): serves exactly that job's sliced 3MF with
  `Content-Type: model/3mf` and `Content-Disposition: attachment; filename="<project>-<part>.3mf"`. Token: random 32 bytes urlsafe, stored hashed,
  bound to that file, expires after 10 minutes, usable a small number of times (Bambu Studio may retry: allow 3 GETs within the window),
  then 404. The filename in the path must end in `.3mf` (Bambu Studio decides by extension). Add the route to the auth middleware's public
  allowlist in the smallest possible way (another branch, contract 39, is also editing `server/auth.py`: keep your change local and small).
- If the job has several plates/files, use the file the existing download action gives.
- No new text besides the button label; errors as the existing toast style.

## Tests
Unit/API tests: link only for the owner (404 for other users), token expiry, use limit, wrong token 404, file bytes identical to the
download, Content-Type/filename. A small JS check is enough for visibility (class `app`). Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3
nice -n 10 .venv/bin/python -m pytest tests/<file>`, with `CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer`.
**Each test may be run at most 20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.**
Run the print tests + your new file once at the end. Disk is short (~4 GB free): clean temp files. Don't touch the live service.
Optimization rules (`~/brain/Knowledge/Optimization rules.md`): one line on performance impact.
Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Report: files, the route, tests, a screenshot of the print window
in app mode (headless Chromium with `?app=1`, against a test server on another port with a copy of a small project) if practical.
