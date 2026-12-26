# Contract 28: desktop app (Linux and Windows) that connects to a Clad server

User request: a desktop app for Linux and Windows that shows exactly the same as Clad in the browser, while all processing stays on the
computer running Clad ("kind of like remote access"). "Just make it so you can put in an IP address and it finds the Clad instance."
As light as possible, GPU accelerated. No Rust, no Electron. Network access (VPN, port forwards) is the user's own concern: no code for it.

Work ONLY in `~/clad-desktop` (branch `desktop-app`). `~/clad` is LIVE: only append log lines to `~/clad/docs/COORDINATION.md`.
No commits, pushes, restarts, or changes to `~/clad/data`, `~/clad/.venv`, `~/agent`, systemd units. No sudo.

## 1. Design
No program of our own runs. The app = an icon that starts an installed Chromium-based browser in app mode (`--app=file:///.../connect.html`)
with its own profile (`--user-data-dir`), so it has its own window, icon, login and saved address. `connect.html` finds Clad and navigates to it.
Everything lives in `desktop/`: `connect.html` (self-contained: inline CSS/JS, logo beside it or inline), `linux/install.sh`, `linux/uninstall.sh`,
`windows/install.ps1` + `Install Clad.cmd` (double-click), `windows/uninstall.ps1`, icons (png, ico), `README.md` (short, for end users),
`build.sh` that makes `desktop/dist/clad-desktop-linux.tar.gz` and `clad-desktop-windows.zip` (dist gitignored).

## 2. connect.html
- One field "Clad address", Connect button, Enter works. Accept: IPv4, IPv6 (with or without brackets), host name, any of them with `:port`, or a full
  http(s) URL. Reject anything else with a clear message; never navigate to a scheme other than http/https.
- Finding: if a port or scheme was given, try that (without a scheme: http, then https). Otherwise try in parallel http :8801, https :443, https :8801,
  http :80, and take the first in THAT order that is Clad. About 5 s timeout. "Looking for Clad at ..." while busy, with Cancel.
- Recognising Clad: `/healthz` has no CORS header, and today's servers must work without an update. So load `/favicon.png` as an image and compare its
  natural size with Clad's. Never load a script from the address. Add a small server-side test that pins the favicon's size, with a comment saying why.
- Found: save the origin (localStorage), go there with `location.replace`. Next start: straight to the saved address after the check.
- Not found: "Can't reach Clad at <address>", Retry, and the field to change it. A saved address is never lost because of a failure.
- Changing the address later: a second launcher action ("Change address": `connect.html#change`) that shows the filled field and does not connect by itself.
- Style: like the login page in `web/` (dark, peach accent, same font fallback stack, outline icons). Accessible labels, keyboard, status by aria-live.
- Chromium's Local Network Access checks may prompt for or block file:// -> private address. Test it on a current Chromium with a non-loopback
  address of this VM. If a flag is needed, use the narrowest one, only in the app's own profile, and report it.

## 3. Installers (per user, no admin rights, safe to run again, keep the saved address)
- Linux: find Chrome, Chromium, Brave, Edge or Vivaldi: native, then flatpak and snap. Snap and flatpak browsers cannot read hidden folders in $HOME:
  put the page and profile where that browser can read them. Files in `~/.local/share/clad-desktop`, a `.desktop` entry with icon, a "Change address"
  action and a matching StartupWMClass (check what Chromium really sets). Paths with spaces must work. No browser found: say what to install, change nothing.
- Windows 10/11: Edge first, then Chrome/Brave. Files in `%LOCALAPPDATA%\CladDesktop`, Start menu shortcuts "Clad" and "Clad - change address", desktop
  shortcut "Clad". The .cmd runs the .ps1 with a process-scoped execution policy only. PowerShell 5.1 compatible, ASCII only, CRLF.
- Do not disable the GPU, the sandbox or web security. Do not force GPU flags: default hardware acceleration is right; the README says how to check it (`chrome://gpu`).
- Uninstallers remove only what the installer made, and say that the profile (login, address) goes too.

## 4. Idle redraw in the simulation and generative windows
`web/sim.js` and `web/gen.js` render every frame even when nothing changes. Use `createFrames` from `web/ondemand.js` like `web/app.js` does (extend it
if needed without changing app.js behaviour). Playing animations, drags, hover highlights, theme of results, and late loaded meshes must still show at once.
Overlays (`updateMarks`) must follow. Prove it with `CLAD_FRAMES` counters: idle draws at most about 1 per second; animation still runs.

## 5. Tests
- **Each test may be run at most 20 times** in this task (a full-suite run counts for every test in it). Iterate on single tests; still failing after 20: stop
  and report. `/tmp` is a small RAM disk: TMPDIR=`~/clad-desktop/.tmp`, clean up afterwards. RAM is short: nothing heavy in parallel.
- Environment as in the other worktrees (symlink `syslibs`, `tools`; you may run with `~/clad/.venv/bin/python` read-only). Test port **8861**, own CLAD_DATA.
- `tests/browser_desktop.py` (Playwright; see how the other `tests/browser_*.py` find Chromium): connect.html from file:// for: bare IP finds port 8801-style
  default (make the default port injectable for the test, not user visible), ip:port, URL, bad input, `javascript:` input, a server that is not Clad, unreachable with Retry,
  saved address on restart with the same profile, `#change`, login works and survives a restart. Also that windows Clad opens itself (Simulate, print, render) open.
  Look at the screenshots.
- `install.sh` / `uninstall.sh` in a temporary HOME with a fake browser on PATH, including a path with spaces and a second run. `desktop-file-validate` if present.
- The .ps1 files: parse them with a portable PowerShell (official GitHub release, unpacked under `.tmp`, checksum verified, removed afterwards). They cannot be run
  for real here: say so. Existing sim/gen browser tests once at the end, for section 4.

Stop only processes you started, by process id. No AskUserQuestion, no Clad chats: questions go in the report.
Report: files, decisions, real test output, exactly what was not verified.

## 6. Amendment (user, 2026-12-25): "write it in rust and make it updateable through github"
This replaces "No Rust", "No program of our own runs" and section 3's scripts. Sections 2, 4 and the behaviour asked for in 1 stay as they are.
- **`desktop/` becomes a small Rust crate** `clad-desktop` (one binary, Linux x86_64 and Windows x86_64), able to live in a repo of its own: nothing in it may
  depend on files outside `desktop/`. It embeds connect.html and the icons and still opens Clad in an installed Chromium-based browser in app mode
  with its own profile (no Electron, no webview toolkit). Port the browser search, the snap/flatpak folder rules and the lessons of the scripts; then
  remove the scripts. It starts the browser, does the update check and exits: nothing stays running.
- **Commands:** no argument = open; `--change-address`; `--install` / `--uninstall` (per user, no admin: copies itself to a stable place, shortcuts as in section 3);
  `--check-update`; `--version`. Double-clicking the downloaded Windows .exe must install and open it (no console window; a message box for errors).
  On Linux, the same: running the downloaded binary installs and opens it.
- **Updates from GitHub Releases** of a public repository, `owner/name` fixed at build time (`CLAD_DESKTOP_REPO`; without it updating is off and says so). No token
  is ever embedded or asked for. Checked after the window is started, at most once a day, never delaying or blocking the start; offline = silent.
  A newer release (semver, never a downgrade or prerelease) is downloaded, verified, and put in place atomically for the NEXT start; the previous binary
  is kept, and restored if the new one cannot run `--version`. Windows: a running .exe can be renamed, not overwritten. Two starts at once must not collide.
- **Signature:** each release holds the binaries and a signed manifest (version, file name, size, SHA-256; ed25519). The public key is compiled in; an update with
  a missing or wrong signature, hash, size or version is refused. HTTPS only, size cap. Tests use a throwaway key pair generated at run time. Do NOT create the real
  key, and commit no private key: the build takes the public key from `CLAD_DESKTOP_PUBKEY`.
- **GitHub Actions** in `desktop/.github/workflows/`: `ci.yml` (test and clippy on Ubuntu and Windows) and `release.yml` (on a `v*` tag: build both, sign with the secret
  `CLAD_DESKTOP_SIGNING_KEY`, publish the release). Minimal permissions, actions pinned by commit SHA, the signing secret only in the signing job. Only write
  them: no push, no repository, no secret, no release.
- Few, well-known dependencies; `Cargo.lock` kept; small release profile (strip, lto). Report the binary sizes.
- **Toolchain:** no Rust and no C compiler on this VM. Install rustup (official, checksum verified) with RUSTUP_HOME and CARGO_HOME under `~/clad-desktop/.tmp/rust`
  (gitignored, no shell profile changes); a linker without sudo, e.g. gcc from micromamba (`~/clad/tools/micromamba`, own prefix under `.tmp`).
  Cross-check Windows if practical (`cargo check --target x86_64-pc-windows-gnu`, or a mingw prefix); a real Windows run comes from CI later.
- **Tests:** a fake GitHub server on localhost (its address injectable in test builds only, not in release builds): newer, same and older version, prerelease, bad
  signature, wrong hash, truncated download, offline, new binary that does not start (rollback), two starts at once. Install, uninstall and a second install in a
  temporary HOME with spaces. The limit of 20 runs per test stays. `tests/browser_desktop.py` keeps testing connect.html, now started through the binary where possible.

## 7. One logo, and a GNOME title bar (user, 2026-12-25: "I see double the clad logo and header. I want to see it once and have it work nicely with the standard gnome interface of fedora")
Found: in GNOME (Wayland) the browser draws a pale title bar with icon + "Clad", and Clad's own header repeats logo + name below it.
- **Web** (`web/style.css`, small markup changes only if needed): inside `@media (display-mode: standalone)` (true in the app window, false in a normal tab)
  Clad's header shows no logo and no name. `.brand` is also the way home: on every page except the project list it becomes an outline home icon in the style of
  `web/icons.js`, same link, accessible name and tooltip "All projects". On the project list it is gone, and the header bar there (it only holds the account
  menu) blends into the page: no panel colour, no line, as low as the menu allows. The login card keeps its logo. index, sim, gen, render and print pages. In a normal
  browser tab nothing changes. Note: `~/clad-home` (branch start-page-calm) changes web/home.* and one line of index.html: do not touch those.
- **Launcher, Linux only:** the profile gets Chromium's GTK look: `extensions.theme.system_theme = 1` and `browser.custom_chrome_frame = true` in
  `<profile>/Default/Preferences`. New profiles before the first start; existing ones once, at the next start while no browser uses the profile (SingletonLock).
  Done once (remembered next to browser.txt), so a theme the user picks later stays. Everything else in the file stays, the write is atomic, an unreadable
  file is left alone, and a failure never stops the start. `serde_json` is fine. Windows: unchanged.
- Version 1.0.1 in Cargo.toml and Cargo.lock.
- Tests: extend tests/cli.rs (new profile, existing one keeps its other settings, only once, in use = skipped and tried again, broken file) and
  tests/browser_desktop.py (app window vs normal tab: logo count, home icon goes home, project list, login, sim/gen/render/print headers). Max 20 runs per test.

## 8. Same window, and a popup for updates (user, 2026-12-25: "When pressing buttons like print, it doesnt open in the window itself but opens in a webbrowser tab. Also make it so when an update is available, clad shows a popup asking for an update.")
Replaces the popups of section 7 and the silent update of section 6. Base: branch desktop-app = origin/main 8e23277. The printer work (contract 29) is only on
the local main and must not get into this branch.
- **Same window (web):** in the app window, print, simulation, generative design and render open in the SAME window (`openWindow` in `web/appwindow.js` navigates instead of
  opening anything). Nothing in the app may open a browser tab or a second window; the render window's "Open full size" picture links become a full-size view inside
  the page that closes with Escape and a button. The project name in the header leads back to where the user came from (that part or the assembly), the home icon to all
  projects. No work is lost: sim.js and gen.js save on `beforeunload` and then ask "leave?"; in the app a header link saves first and then goes, without that question, and
  stays with a message if saving fails. Running renders, sims and slicing go on and are shown again on return. A normal browser tab behaves exactly as today.
- **Knowing it is the app:** `display-mode: standalone` may not hold in every browser, so connect.html also marks it (goes to `<origin>/?app=1`; the page remembers it for this
  profile, removes it from the address, and sets a class on `<html>`). The app look and the same-window rule follow either sign. Older servers ignore the mark. No flash of the double logo.
- **Update popup (launcher):** at a start, after the browser is started, look for a newer release (at most once an hour; offline = silent). The check reads and verifies the signed
  manifest only. If there is one, show a small Clad window: "Clad <new> is available", "You have <old>", buttons **Update** and **Later**. Nothing is downloaded or installed
  without Update. Later or closing it: ask again at the next start that is at least a day later. Update: progress, then "Updated. Close Clad and open it again to use it.", or the error with Retry.
  The verified install code of section 6 stays as it is. `--check-update` keeps installing at once, from a terminal.
- How: the launcher serves the popup page itself on 127.0.0.1, a random port, and opens it as an app window of the same browser and profile (small `--window-size`). Every
  request needs a random token in the path and the exact Host header; answers only what the page needs; changes only by POST with a matching Origin. It ends when the
  popup is closed (the page polls; no poll for about 15 s = gone), after an answer, or after 30 minutes. No new dependency for the server if a small std one will do.
  Two starts at once show one popup. Same dark style as connect.html; keyboard, focus and aria-live as there. Works with flatpak and snap browsers (they share the network).
- Version 1.0.2. README: updates now ask.
- Tests: cli.rs with the fake release server and a fake browser that records its arguments, then plays the page over HTTP: newer version = popup and nothing installed; Update; Later and
  the day after; closed; wrong token, Host, Origin; bad signature = no popup; offline; two starts. browser_desktop.py: every tool opens in the same window, no second page
  appears, ways back, unsaved changes, with and without display-mode, normal tab as before; the popup page in a real window, with pictures. Max 20 runs per test.

## 9. Downloads without "keep?", and the app's own name in Alt+Tab (user, 2026-12-26: "When downloading something it asks if I want to keep the file due to security" and "when doing alt+tab in linux fedora, it doesnt show up as clad but as brave browser")
- **Downloads.** Why: Clad is served over plain http, so Chromium holds back .3mf/.step/.stl/.zip as insecure. How: `<profile>/Default/Preferences` gets
  `profile.content_settings.exceptions.mixed_script["http://*,*"] = {"setting": 1}` before the browser starts, Linux and Windows (`src/prefs.rs`, was `look.rs`).
  Added at any start where the key is missing (also existing profiles); a value already there stays. Skipped while a browser uses the profile
  (SingletonLock; Windows: a `lockfile` that cannot be removed). Only the app's own profile; no command line switches. The GTK look stays Linux only and once.
- **Alt+Tab.** Why: on Wayland current Chromium-based browsers ignore `--class` for `--app` windows and make the app id from the executable and the page's path.
  How: that id (`Browser::window_id`) is used for `--class` and `StartupWMClass`. Flatpak: GNOME wants the desktop file named `<flatpak id>.…`, so the browser is
  started with `CHROME_WEB_APP_DESKTOP_ID_PREFIX=<flatpak id>.` and the file is `<window id>.desktop`. An update only replaces the program, so each start of the
  installed program rewrites a differing desktop file (never recreates a removed one). Uninstall removes every name.
- Version 1.0.3.
- Tests: cli.rs (both settings, existing profile, not rewritten, user's value, in use, broken file; desktop file for native and flatpak, 1.0.2 file, removed file,
  browser change, uninstall) and unit tests of the window id. Max 20 runs per test.

## 10. The download setting is really written (user, 2026-12-26: "the browser notification for downloading security is still there. Get rid of it and make downloads smoother")
- **Cause.** 1.0.3 skipped the settings whenever `SingletonLock` existed. That link stays behind after a crash, SIGKILL or a shutdown with Clad open.
- **In use** (Linux) now means: the lock is there and a process in `/proc` has exactly `--user-data-dir=<profile>`. Not the pid in the lock (Flatpak and
  Snap count their own). Unreadable entries are ignored; `/proc` not readable counts as in use. The lock is not removed. Windows as before.
- **Also added**, only where the key is missing: `download.prompt_for_download = false` and
  `profile.content_settings.exceptions.automatic_downloads["http://*,*"] = {"setting": 1}`. Safe Browsing stays on; no switches.
- **Browser really running** without the `mixed_script` setting (Linux): a notification asks to close all Clad windows and open Clad again, at most once a day
  (`told-restart` next to `browser.txt`).
- Version 1.0.4.
- Tests: cli.rs (stale lock, running browser with NUL and space separated arguments, other and longer profile paths, the new keys, user's values, once a
  day). Max 20 runs per test.

## 11. Starts maximized, and GNOME's own title bar (user, 2026-12-26: "the desktop app doesn't start in fullscreen yet, make it so it does; the title bar doesn't look like a normal GNOME one, fix that")
- **Maximized.** `--start-maximized` for the app window (Linux and Windows); F11 gives real full screen. It also wins over a saved smaller size;
  `maximized: true` in the profile's window placement is ignored on Linux.
- **Update popup.** A running browser applies its `--start-maximized` to every later window, so the popup would be maximized (and crashes the browser on some
  compositors). It now has its own profile, `popup-profile` next to `profile`: removed and made new before each popup (left alone if a browser still uses it),
  same settings and look, plus `Local State` with only `brave.p3a` from the app's profile (an answered Brave notice does not return). Uninstall removes it, on
  Windows the app's profile too (it was left behind there).
- **Title bar.** Cause: Chromium < 160 draws a thin, left-aligned bar of its own in the GTK look; from 160 it is a proper GNOME header bar. How: "system frame" =
  native browser, not Vivaldi, GNOME in `XDG_CURRENT_DESKTOP`, `DISPLAY` set, `--version` below 160. Then `--ozone-platform=x11` and
  `browser.custom_chrome_frame = false`, and mutter draws GNOME's title bar. Flatpak and Snap: as before.
- `gtk-look` holds the profile path, plus a second line `system` for the system frame. The theme is written once as before; `custom_chrome_frame` also whenever
  that look changes (existing profiles switch, and switch back at 160). Otherwise the user's choice stays.
- Version 1.0.5.
- Tests: cli.rs (maximized app window only, popup profile, system frame on and off, marker changes, uninstall) and a unit test of the version number. Max 20
  runs per test.
