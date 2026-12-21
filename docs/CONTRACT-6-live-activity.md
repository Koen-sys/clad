# Contract 6: show Claude working, live

What the user said: "When editing a part, I want to see that Claude is running and working on it a little more actively."

Today Clad has a presence pill (connected or not, polled every 5 s) and one activity string (`clad activity`, a 10 min TTL, global in memory in `PRESENCE`). The chat polls every 2.5 s and the project every 3 s. What the user sees: a message is sent, then nothing happens for minutes, then a new version appears.

**Goal:** from the moment Claude picks up a message or comment until the new version loads, the user continuously sees **what** Claude is doing, **on which part** and **for how long**. This must work **even if Claude forgets to report its steps**: derive steps automatically from the `clad` calls the server already receives.

**Another agent is editing Clad at the same time** (the build sandbox, `server/sandbox.py`, changes to `run_build`/`inspect_step` and the start of `worker.py` main, project DELETE and a delete modal). Read `docs/COORDINATION.md` and follow it:
- Only small, targeted Edits in the shared files. Re-read each file right before editing it. Never Write a whole existing file.
- Don't touch sandbox, auth, login or delete code.
- For build stage reporting, hook in **around** `run_build`, not inside the sandbox code. If you can't avoid editing inside `run_build`, keep it to a minimal hook.
- Log in COORDINATION.md before any schema change or live restart, and re-read it first.

## 1. Server: an activity stream per project

- **New table** `activity(id, project_id, part_id NULL, ts, kind, text, ref TEXT NULL, active INTEGER)`. Plus an in-memory "current work" state per project: `{state: idle|listening|working|building, step, part, started_at, comment_ids, message_id}`. A new module `server/activity.py` holds this logic and its routes.
- **Steps are recorded automatically** from CLI and API calls, all attributed to the project, plus the part when known:
  - `clad inbox` / `wait` returning events: "Read your message" / "Read comment #N". It also sets `seen_by_claude_at` on those messages, for **read receipts**.
  - `clad comments`: "Reading comments"
  - `clad source --part p`: "Opened <part>/part.py"
  - `clad measure`: "Measuring face 6 ↔ face 9" (the picks are summarised)
  - `clad build`: build stages, see section 2
  - `clad asm ...` (check, set, move): "Checking assembly", "Moving <instance>"
  - `clad say`: ends the "working" state if no build is running, so the chat answer arrives and the work indicator stops
- **Explicit steps:** `clad activity <project> [--part p] [--comments 3,4] "text"` adds a step and sets the state to working.
  - `--done` (or `--clear`) ends it.
  - Working times out after 10 min without any call. A heartbeat from `clad wait` alone means "listening", not working.
- `GET /api/projects/{ref}/activity?since=<id>` returns the current state plus steps newer than `since`, at most 50.
- **Live push:** add `GET /api/projects/{ref}/events`, a Server-Sent Events stream that pushes activity, messages, versions and presence changes. The UI uses it, with a fallback to the existing polling when SSE fails.
  - Keep it in-process: an asyncio queue per subscriber, and a keepalive every 15 s.
  - Check that the auth dependency of the other agent covers it: it lives under `/api/projects/{ref}`.
- `/api/presence` keeps its shape for VM Manager. The global `activity` field keeps working: the latest one across projects.

## 2. Build progress

- `run_build` (or its caller) reports stages to the activity stream: queued → running part.py → meshing/exporting → print checks → re-anchoring comments → done (vN) / failed (with the first error line).
  - Include the elapsed seconds.
  - The worker already does these steps in order. Let it print progress lines (for example `@@stage meshing`) to stdout or a progress file, and let the server pick them up while the build runs. The build is a subprocess, so you can read its output incrementally.
  - Do this without breaking the sandbox work: check COORDINATION.md and the current code first.
- When the build finishes, push a "version" event so open viewers load the new version immediately, not after the 3 s poll.

## 3. UI (web/)

- **Work banner in the viewer** (part view and assembly view): a pill at the top centre of the 3D view while the state is working or building. It shows:
  - a pulsing Claude dot, the current step text, the part name and the elapsed time (counting live)
  - during a build, a stage indicator (5 small segments filling up)
  - Clicking it expands a small timeline with the last 8 steps (time, text, ✓ when done).
  - It fades out 4 s after done.
  - On failure it turns red with the error line and links to the error.
- **The part being worked on** gets a subtle animated outline or glow in part view, and a spinner next to its name in the parts list and instance tree. Keep it subtle and cheap (no heavy postprocessing).
- **Chat:**
  - Read receipts under the user's own messages: "Sent" → "Seen by Claude ✓".
  - A typing or working indicator bubble ("Claude is working… · step text", animated dots) after the last message while working. It disappears when Claude's reply arrives.
  - Step events are **not** posted as chat messages. The timeline is the place for them.
- **Comments:** a comment that Claude is working on (`--comments`, or picked up through inbox) shows "Claude is working on this" with a small spinner. After the build that addresses it: "Addressed in vN".
- **The presence pill** gets four states: Not connected (grey), Listening (green, steady), Working (blue, pulsing, with the short step text in a tooltip), Building (blue with a progress ring).
- **New version arrives while the user is viewing that part:** auto-load it while keeping the camera, section and selection mode. Show a toast "v3 loaded: <build message>" with a "What changed" button.
  - "What changed" opens a small panel with the unified diff of part.py between the two versions (use the stored sources; Python difflib on the server: `GET .../versions/{v}/diff?against=v-1`), plus the parameter changes at the top when the named top-level constants differ.
- Keep the fit-to-screen layout and the current style. Respect `prefers-reduced-motion` (no pulsing then).

## 4. Instructions for Claude

- Update `~/clad/CLAUDE.md` live mode:
  - Immediately after reading an event, send a one-line `clad say` acknowledgment ("On it: making the shelf 6 mm thick").
  - Then report each meaningful step with `clad activity <p> --part <slug> [--comments ids] "…"` (a short present-tense sentence).
  - Use `--done` at the end if no build follows.
  - Automatic steps cover the rest.
- Update the README.
- Do NOT edit `~/agent/AGENT.md`, ~/CLAUDE.md or settings. The main session handles those.

## 5. Tests (report the numbers)

1. **API:** simulate a full Claude cycle with the CLI against a test server on port **8813**, with copies of data and work under `$S/p6/`:
   - the user posts a message, then `clad inbox`, then `clad say`, then `clad activity --part`, `clad source`, `clad measure`, then `clad build` (watch the stages arrive in order through `/activity` and through SSE), then `clad say`
   - check: the read receipt is set, the states move through listening → working → building → idle, failed builds report failed with the error, and the 10 min timeout works (make the TTL configurable for the test)
2. **SSE:** a client receives the activity, message and version events within 1 s, keepalives arrive, and disconnects are cleaned up (no leaked queues after 20 connect/disconnect cycles).
3. **Diff endpoint:** the right diff and parameter changes between v1 and v2 of l-bracket-demo, on the copy.
4. **Headless browser:** run the same cycle while the page is open in part view.
   - Screenshots of: the banner during a step, during a build (stages), the expanded timeline, the chat typing indicator plus read receipt, the comment "working on this", the toast and the diff panel after the build, and the failed-build banner.
   - Also the same in assembly view.
   - No console errors (except known 401s from auth if they apply), no page scroll at 1280×720 and 1920×1080.
   - Screenshots go to `$S/p6/p6_*.png`. **Look at them yourself.**
   - Runner: see Contract 2 section 6. Node is at `$S/nodeenv/lib/python3.13/site-packages/nodejs_wheel/bin/node` for `--check`.
   - Auth: the other agent added accounts. Find out how the CLI and tests authenticate (data/service.token, a login) and use that.
5. **Go live** only after all of this passes: re-read COORDINATION.md and log there, back up, run `systemctl --user restart clad`, then check that the live presence and activity endpoints answer.

## 6. Report back (under 400 words)

Files changed, test numbers, deviations, limitations, screenshot paths, and any conflicts with the other agent's edits.
