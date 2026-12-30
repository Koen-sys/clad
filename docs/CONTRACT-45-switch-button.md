# Contract 45: switch Local / Web from inside the desktop app's window (user 2026-12-31)

User: "I don't want a command switching from local to server, I want a button or a setting which makes that work."
Before: the switch existed only as `clad-desktop --switch-server` and the Linux launcher's right-click action (contract 41).

## Behaviour
- In the Clad window, only in the desktop app (`html.app`) and only for app versions that handle it (1.1.1+): Settings has a
  "Server" card ("This PC" for Local, else the server address) with one button **Switch**.
- Switch navigates to `clad-desktop://switch-server`, a URL scheme registered by the app (Linux: hidden `clad-desktop-url.desktop`
  with `MimeType=x-scheme-handler/clad-desktop`; Windows: `HKCU\Software\Classes\clad-desktop`), handled by
  `clad-desktop --open-url <url>`, which accepts only that exact URL. The scheme is pre-allowed in the app's Chromium profile for
  the Clad origin like `bambustudio` (contract 40), so there is no prompt.
- A running local server's launcher handles the switch itself (stops the server, closes the window, asks Local / Web); no second
  server. The right-click "Switch server" behaves the same.
- Version gate: the connect page adds the app version (`appv`, as `#appv=` for local servers because the login redirect drops a
  query), stored like `clad.app`; older apps show no button.
- `--uninstall` removes the scheme registration.

## Tests
Rust: `--open-url` accepts only the exact URL; registration written and removed; prefs contain the allowance; a switch while a
local server runs stops it once. Browser: `tests/browser_switch.py` (Server card only in app mode with a new enough version).
