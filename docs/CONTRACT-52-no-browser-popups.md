# Contract 52: no browser popups in the Clad app (user 2026-12-31: "i dont want to see any browser popup inside the clad app")

Branch `no-popups`, worktree `~/clad-nopopups` (`git -C ~/clad worktree add ~/clad-nopopups -b no-popups main`). Don't merge, don't
push, don't tag, don't restart the live service, never touch the signing key. Read `~/clad/CLAUDE.md`, `desktop/README.md`,
`desktop/src/prefs.rs`, `desktop/src/browser.rs`, the UI preference (simple UI, short labels, no hint texts),
`~/brain/Knowledge/Optimization rules.md`. Contract 51 (library transfer) is built in parallel on another branch: keep changes to
`web/library.js` to the dialog/toast lines.

## 1. Web UI: no native dialogs
- Replace every `alert()`, `confirm()` and `prompt()` in `web/` (app, edits, edittray, gen, genentry, sim, render, printer, library,
  deleteproject, and any other found with `grep -rnE '\b(alert|confirm|prompt)\(' web`) with Clad's own UI:
  - errors and notices -> the existing toast (`CladApp.toast` / `#toast`; pages without it get the same small toast);
  - questions -> one shared in-page dialog module (e.g. `web/dialog.js`, styled like the existing modals: `ask(text, {ok, danger})` ->
    Promise<bool>, `askText(label, value)` -> Promise<string|null>), Enter = OK, Esc = Cancel, focus trapped, works in every window
    (main app, sim, gen, render, print, library). Reuse an existing modal helper if one fits (library.js has `modal`/confirm helpers).
  - Callers become async where needed; keep behaviour (edittray's "discard unsaved changes" guard must still block navigation until answered).
- `beforeunload` in `gen.js`/`sim.js`: no "Leave site?" dialog. Save without asking (keepalive fetch / sendBeacon) and drop `preventDefault`.
- A test (unit or browser) that fails when `alert(`, `confirm(` or `prompt(` (as globals) or `beforeunload` + `preventDefault` appear in `web/`.

## 2. Desktop launcher: no Chromium bubbles or bars (both profiles, `prefs.rs`, written like the existing download prefs; values already
there are overwritten only where needed for this)
- Password manager off: no "Save password?" bubble after login (`credentials_enable_service=false`,
  `profile.password_manager_enabled=false`), no autofill/address/card bubbles.
- Translate off (`translate.enabled=false`).
- No "Restore pages?" bubble after a crash or kill (mark the profile as exited cleanly before start).
- Download bubble does not pop open when a download finishes (`download_bubble.partial_view_enabled=false` or the current equivalent);
  Clad shows its own toast for downloads it starts if it does not already.
- Notifications, geolocation, camera/mic, MIDI etc.: blocked by default for the profile (no permission prompt). Clipboard: allowed
  for the Clad origin(s) the app opens (incl. saved servers and local mode), so paste/snip never prompts. Check which permissions the web
  UI really uses (clipboard read for pasted screenshots?) and handle each.
- Check also: "Chrome is being controlled", default browser, first run, sign-in promo, "Chrome didn't shut down correctly", sync promo,
  search engine choice screen. Add flags/prefs for any that can appear (`--disable-features=...` only for real features of current
  Chromium/Edge/Brave; verify names against the version present).
- Links: list every `window.open` / `target="_blank"` in `web/`. Same-server pages (sim, print, render...) keep their own Clad windows as
  now; external links (GitHub, docs) open in the user's normal browser rather than a bare Chromium popup if the launcher can do that
  simply (launcher page route or scheme), else leave them and report.
- OS file pickers (Import, Attach image) are not browser popups: keep them.

## Tests
- Web: the grep test above; browser test that the new dialog works (OK/Cancel/Enter/Esc) on one confirm (delete sim run) and one prompt
  (new part name) and that the edittray guard still blocks.
- Launcher: cargo tests for the written prefs (fresh profile, existing profile with other values kept), `cargo clippy` clean,
  build Linux (and Windows cross-check if the toolchain is there, as before). Real check: run the launcher against a test server in
  Xvfb with the Chromium on this VM, log in (no save-password bubble), kill it, start again (no restore bubble), trigger a download;
  screenshots in /tmp/claude-1000/s/260324408677/scratchpad/shots/.
Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`, cargo with `-j 4`, with
`CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer`. **Each test may be run at most 20 times while working on this task
(strict, counted); if it still fails after 20 runs, stop and report.** Max 4 cores. Never print the phrase "Do you want" anywhere.
Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Report: files, every dialog replaced, launcher prefs/flags added
and which were verified on screen, links found, tests and run counts, one line on performance.
