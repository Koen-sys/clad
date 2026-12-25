# Contract 29: the printer (step 1: settings, status, connection test)

User request, 2026-12-25: set up a Bambu Lab printer in Clad's settings, see its status in Clad, later send prints from the print
window and keep a queue. **Bambu Handy must keep working**, so the printer stays in normal cloud mode, WITHOUT Developer Mode, on
the latest firmware. There Bambu blocks start/pause/stop commands from other software: Clad never sends them. The user starts
a print in Bambu Handy, Bambu Studio or on the printer's screen, by selecting the file Clad put on the printer.

Step 1 (this contract) must let the user prove that last sentence on the real printer. "Send to printer" in the print window
and the queue are step 2 and 3: do NOT build them, but keep the upload code reusable.

Unknown until tested on the real printer: whether MQTT status and FTPS upload work in this mode. So every failure must say clearly
which step failed and what it means; never report something as working that was not observed.

## Rules
- Never send a control command. The only MQTT message Clad publishes is `{"pushing": {"sequence_id": "0", "command": "pushall"}}`
  to `device/<serial>/request`. One function publishes, and it takes no payload argument. A test asserts this.
- No keys or certificates extracted from Bambu's software, no pretending to be Bambu's software (client id: `clad-<random>`).
- **Admin with a browser session only** for everything here: 403 for non-admins, and 403 for the service token (CLI/resident) and
  for MCP/OAuth tokens on every route. Look in server/auth.py how those principals differ and test each of them.
- The access code is write-only: stored, never returned by any route, never logged, never in an error text, SSE event, or
  exception. Answers only have `has_code: true`. Stored encrypted (Fernet from `cryptography`, already installed) with a key derived from the existing
  `data/secret.key` (HKDF, own info string); do not change how secret.key itself is made or used. Changing the host or serial requires entering the code
  again (else a changed host could be used to collect the code).
- Host: an IPv4/IPv6 address or a plain hostname, validated strictly (no scheme, port, path, spaces); serial `[A-Z0-9]{8,32}`;
  code `[A-Za-z0-9]{4,32}`. Refuse loopback, link-local, multicast and unspecified addresses, also after resolving a name, and connect to the resolved
  address that was checked. Env `CLAD_PRINTER_ALLOW_LOOPBACK=1` lifts only the loopback rule, for tests. Ports fixed: 8883 (MQTT) and 990 (FTPS), overridable only by env for tests.
- TLS: the printer uses a certificate of Bambu's own CA, not verifiable with the public CAs. Trust on first use: the first successful test
  (made by the user) stores the SHA-256 fingerprint of the MQTT and the FTPS certificate; afterwards another certificate stops the
  connection BEFORE the code is sent, with a clear message and a "Trust the new certificate" action. Changing the host or serial clears the fingerprints.
- The repo is PUBLIC: no real IP address, serial, code, name or email in code, tests, docs or screenshots. Use 192.0.2.x and `01P00A000000000`.

## Server: package `server/printer/` (register(app, m) like the others; wire in server/app.py before the static mount)
Table `printer` (idempotent migration, one row, id=1): name, model, host, serial, code_enc, fp_mqtt, fp_ftps, created, updated.
Dependency: `paho-mqtt==2.2.0` (add to requirements.txt; the import is lazy, so Clad still starts without it and the routes say what is missing).

- `GET /api/printer` -> `{configured, name, model, host, serial, has_code, trusted}`.
- `PUT /api/printer` `{name, model, host, serial, code?}`; `DELETE /api/printer` (forgets it all, stops the connection).
  Model is one of the slicer's machines (`profiles.presets().machines()`), default "Bambu Lab X2D" in the form.
- `POST /api/printer/test` -> runs in the background, one at a time; `GET /api/printer/test` -> steps, each `{key, label, state: waiting|running|ok|failed|skipped, detail}`:
  1. `reach`: TCP to both ports (which one fails is in the detail; mention the same network / router / VM);
  2. `login`: MQTT over TLS with user `bblp` and the code. Tell a wrong code from a refused connection;
  3. `status`: a real status report arrived after pushall within 15 s;
  4. `storage`: FTPS login and listing (a missing USB drive / SD card is its own message when it can be told);
  5. `upload`: a tiny file `clad-test-<random>.txt` is copied, its size is checked, then it is deleted. Only ever delete that exact name, made in this run.
  Later steps run where they still make sense (storage is independent of login). Whole test under 60 s, every network call has a timeout.
- `POST /api/printer/testprint` `{material, nozzle}` -> slices a small flat tag (about 20 x 20 x 2 mm with a chamfered corner, one
  material, no supports) with the existing slicer code for the saved model, and copies it as `Clad-test-<HHMM>.gcode.3mf` to the root of the
  printer's external storage. Never overwrite: if the name exists, add `-2` and so on. `GET` the same path -> `{state: idle|slicing|sending|sent|failed, percent, file, sent_at, detail, seen}`.
  `seen` becomes true with the time when a status report shows this file as the current job: the proof that starting it outside Clad works.
  The file must be a REAL sliced file: `Metadata/plate_1.gcode` and its `.md5`, `slice_info.config` with the right `printer_model_id`,
  thumbnails if the slicer can make them headless. Note: the print window's download is a project WITHOUT G-code (runner.py exports without --slice), so it can't be used as it is.
  Find out with `--help` of the installed Bambu Studio which options give what the desktop program calls "Export plate sliced file" (look at `--min-save` and similar). Report what you found and what is missing compared to it.
- `GET /api/printer/status` -> `{configured, online, error, updated, state, job, percent, remaining_s, layer, layers, nozzles: [{temp, target}], bed: {temp, target}, chamber, filaments: [{slot, type, color, remain, active}], errors: [{code, text}]}`.
  Missing values are null, never guessed. `state` is one of idle, preparing, printing, paused, finished, failed, unknown.

Connection: one background thread, started when a printer is saved and trusted (also at Clad's start), clean shutdown (tests/test_shutdown.py must still pass).
Reports are partial: merge them deeply into the last full state. Reconnect with backoff 5 s to 5 min; after a wrong code stop retrying until the settings change.
Nothing received for 90 s = offline, keep the last values with their time. `pushall` at connect and at most every 5 min.
A dead or wild printer can't harm Clad: cap a message at 1 MB, tolerate wrong types, never raise out of the thread. Dual-nozzle models (X2D, H2D) report nozzles
differently from single-nozzle ones: support both, and mark in the code which field names come from public documentation or community projects and which you could not verify.

## FTPS
Implicit TLS on 990, user `bblp`, passive mode, protected data channel. Python's ftplib only does explicit TLS: wrap it. The data connection must reuse the
TLS session of the control connection (many servers demand it; Python 3.13 with TLS 1.3 has pitfalls: test it). Ignore the address in the PASV answer, use the host. Upload with progress, check the size
afterwards, a cut-off upload is deleted if possible and reported as failed.

## Web
- Settings page (`web/settings.js`, own new file `web/printer.js` + `web/printer.css` for the card): card "Printer", admins only. Fields: name, model, IP address, serial number, access code
  (password field, placeholder "Saved" when there is one). One line each on where to find these on the printer's screen, general wording since menus differ per model. Buttons: Save, Test connection, Remove (with confirmation).
  Test results as a short list with a mark per step. Below, once the test passed: "Test print": material (existing list from `/api/print-materials`) and nozzle, button "Send test file".
  After sending, steps for the user: open Bambu Handy, open the printer, the menu with the three dots, Files, pick `<file>`; the same in Bambu Studio (Device page, Storage); or on the printer's screen.
  Say that the bed must be clear and that Clad doesn't start anything. When `seen`: "Your printer is printing this file, so starting it outside Clad works."
- Status: in that card, and as one compact line in the print window (`web/print.*`), only when a printer is configured and the user is an admin: state, percent, time left, or "offline since".
  Polls every 5 s while printing, every 20 s otherwise, only while the page is visible.
- No start, pause or stop buttons. Clad's style (style.css variables, outline icons, dark only). Simple English, no em dashes. Works at 1300x800 and 900x600.

## Tests (each test at most 20 runs; run single files while iterating)
- A fake printer in `tests/fakeprinter.py`: a minimal MQTT broker over TLS (own small implementation or an existing test-only package) and an implicit FTPS server that REQUIRES TLS session
  reuse, both with self-signed certificates made at run time. Switches: wrong code, no report, upload refused (550), storage missing, new certificate, drops halfway.
- `tests/test_printer.py`: every rule above, including the only-pushall rule, all principals, code never in any answer or log, SSRF rules, never overwriting, deleting only its own file.
- One test slices the real tag file for the X2D with the installed slicer and checks its contents.
- `tests/browser_printer.py` (pattern tests/browser_usage_robot.py, port 8863): card, test with success and each failure, test print until `seen`, status line in the print window, non-admin sees nothing. Screenshots in `.shots/`.
- Afterwards once: test_print_api, test_print_units, test_accounts, test_mcp, test_shutdown, browser_print.py.

## Docs
README: a section "Printer" (setup, what works in cloud mode, the limit, the env variables), docker-compose.yml comments where useful. CLAUDE.md only one line: agents can't use the printer.
