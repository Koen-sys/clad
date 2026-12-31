# Contract 49: "Update" button in Settings, only when an update is available (user 2026-12-31)

User: "Add an update button to the app so you can do it manually in settings, only show it when an update is available."
App 1.1.2 is not released yet: this goes into 1.1.2. Builds on the update flow (`desktop/src/update.rs`, `desktop/README.md`
"Updates": the signed manifest, the Update / Later popup) and contract 48 (resident launcher `desktop/src/app.rs`, its 127.0.0.1
page whose address is handed to the page in the fragment, `web/settings.js` server list). Branch `update-button`, worktree
`~/clad-updbtn` (`git -C ~/clad worktree add ~/clad-updbtn -b update-button main`). Don't merge, push, tag or release; never read or
touch the real signing key or `~/clad/data`. Read `~/clad/CLAUDE.md`, the UI rule (simple, short labels, no hint texts),
`~/brain/Knowledge/Optimization rules.md`.

## Behaviour
- Settings (desktop app only) shows a small **Update to 1.x.y** button **only when the launcher knows a newer signed release is
  available** (same check as today: at most once an hour, quiet offline, never older). No update: nothing shown (no "up to date"
  text). The current app version may be shown small next to it only if it fits without clutter; prefer not.
- Pressing it installs the update the same safe way as the popup's Update (manifest signature, size, hash, the new program runs,
  `.old` kept), shows progress in the button ("Updating…") and an error in a short line if it fails, then **restarts the app into the
  same window on the same server** if feasible (else: "Restart Clad to finish" short line). In Local mode, the local bundle/packs
  update as after a popup update.
- How the page learns about it: the launcher is resident and already hands its 127.0.0.1 page address to the page; the page must not
  be able to trigger anything cross-origin. Use the same pattern as the server switch (navigate the window to the launcher page /
  same-origin POST there, which redirects back), or have the launcher include `update=<version>` in what it hands over when known.
  A remote server's JavaScript must not be able to make the app install anything other than the signed release, nor learn anything
  sensitive. Keep the popup as is (Later still works; the button is the manual path).
- If the update becomes known after the page loaded (the hourly check runs later), it should appear without the user reloading if
  that is cheap (no polling faster than the existing check; e.g. on the next Settings open is fine).

## Tests
Rust (`cargo test --features test-server -j 4`, the existing fake release server): button info only when newer; install through the
new path verifies the signature (a bad signature is refused); restart path. Browser check of Settings with and without an update in
app mode (screenshots in /tmp/claude-1000/s/260324408677/scratchpad/shots/upd-*.png).
**Each test may be run at most 20 times while working on this task (strict, counted); if it still fails after 20 runs, stop and report.**
Max 4 cores (`taskset -c 0-3 nice -n 10`, cargo `-j 4`), `TMPDIR=~/clad/.pytest-tmp`. Clean the cargo target dir and test browsers at the
end. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: design, files, tests, what only a real desktop can verify, one line on performance.
