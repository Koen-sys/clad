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
