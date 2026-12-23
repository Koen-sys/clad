# Contract 8: send several edits to Claude at once

What the user said: "Make it possible to send out multiple edits."

## The problem today

Every comment is posted immediately, with status `open`, and wakes the resident Claude through `clad wait`. When the user wants 5 changes, Claude starts working after the first one. It then builds a version for that one and works through the rest piecemeal. The user wants to collect several edits (on different faces, parts or instances, in part view and assembly view) and send them together. Claude then handles them as one batch, in one build per part where possible.

## 1. Server

- Comments get a new status **`draft`**. Add it without breaking the existing statuses (open, addressed, resolved, ...).
  - Drafts are visible only in the UI. They are excluded from `pending_events`/`clad wait`, `clad inbox`, `clad comments` and the counts that Claude sees.
  - Drafts keep their anchors, snapshots, world point and instance exactly as normal comments do. Re-anchoring after builds also applies to drafts.
- **New table** `batches(id, project_id, created, sent, note, status)`. Comments get a nullable `batch_id` column.
- **Batch endpoints:**
  - `POST /api/projects/{ref}/batches/send` takes `{comment_ids?: [...], note?: str}`.
    - It turns all drafts of that project (or only the given ones) into one batch: status `open`, `batch_id` set, sent time set.
    - It posts ONE chat message from the user: "Sent N edits" followed by the optional note. It refers to the batch, so the chat shows it as a card listing the edits.
    - It wakes `clad wait` once, not N times.
  - `GET /api/projects/{ref}/batches`
  - `GET .../batches/{id}`
  - CRUD on drafts works through the existing comment endpoints: create with `draft: true`, edit text, delete.
- **`clad inbox`** groups a batch: "Batch #3 (5 edits, note: ...)". Then each comment with its part, instance, selection, snapshot path and any images. It ends with a hint to address them together and to build each part once with `-a <all ids>`.
- **`clad batches <project>`** and **`clad batch <project> <id>`** show batches and the state of each edit.
  - A batch is done when all its comments are addressed or resolved.
  - Live activity (`--comments`) works for batch comments as before.
- A single comment can still be sent immediately (the "Send now" path = a draft plus a send with that one id). Old clients that post without `draft` keep the current behaviour (open immediately).
- Migration is additive and idempotent. Log it in `docs/COORDINATION.md` before the restart.

## 2. UI

- **The comment box gets two actions:**
  - **"Add to edits"** is the primary action. Enter does the same (Shift+Enter is a newline). It creates a draft.
  - **"Send now"** is secondary and sends just this one.
- **An "Edits" tray** shows all drafts in the project, across parts and the assembly. It is pinned at the bottom of the Comments tab, or as a collapsible bar above the chat composer, whichever fits the fit-to-screen layout better.
  - Each draft row shows its pin number, the part (and instance), and its text. Clicking a row focuses that pin, switching part or assembly view if needed.
  - Each row can be edited inline and has an × to delete it.
  - At the bottom: an optional note field ("Anything general?") and a primary button **"Send N edits to Claude"**. It is disabled when there are none.
  - The draft count shows as a badge on the Comments tab.
- **Draft pins** in the 3D view are visually distinct (dashed or outlined, grey-orange) from sent pins.
- **After sending:**
  - The tray empties.
  - The chat shows the batch card ("Sent 5 edits", with the list and the note).
  - Live activity takes over: read receipts, "working on this" for each comment and the banner, all of which exist already.
  - The batch card shows progress ("2 of 5 addressed") and turns green when done.
- **Drafts persist** on the server, so a reload or another device still has them.
- **Warn before navigating away?** Not needed, since drafts persist.
- Keep the fit-to-screen layout (no page scroll), and keep the style. Respect the other agent's chat image attachment work, which is happening now in the chat composer area: coordinate through COORDINATION.md and make small edits only.

## 3. Instructions for Claude

- Update the `~/clad/CLAUDE.md` live-mode section:
  - A batch arrives as one event. Acknowledge it once ("On it: 5 edits on 2 parts").
  - Plan all the edits, change each affected part.py once, and build each part once with `-a` listing all the comment ids for that part. Report steps with `clad activity --comments`.
  - If some edits conflict or are unclear, `clad reply` to those comments and still do the others.
  - Finish with one `clad say` summary per batch.
- Don't edit `~/agent/AGENT.md`, `~/CLAUDE.md` or settings.

## 4. Coordination

Another Claude agent (the resident "VM Manager") is working on Clad right now: chat image attachments for resident projects (the chat composer, the messages endpoint, `clad inbox` image lines). Read `docs/COORDINATION.md` first and follow it:
- In shared files, only small, targeted Edits. Re-read each file right before you edit it, and never Write a whole existing file.
- Don't touch auth, sandbox, designer or delete code.
- Log before the schema change and the restart, and re-read the log right before restarting.
- Restarts are fast now (a 3 s graceful-shutdown timeout).

## 5. Tests (report numbers)

1. **pytest:** a new `tests/test_batches.py`, plus the full suite stays green (130 passed now).
   - Drafts are hidden from wait, inbox and comments.
   - Sending a batch gives exactly 1 wake-up and 1 chat message.
   - Sending with a subset of ids works.
   - Old-style immediate comments still work.
   - Re-anchoring of drafts after a build works.
   - Batch progress and completion are reported correctly.
   - Migration is idempotent.
2. **CLI:** `clad inbox` grouping, `clad batches`, and `clad batch`.
3. **Headless browser** on port **8815**, with copies of data and work under `$S/p8/`. Use the test-user pattern from `$S/p6`/`$S/p7`.
   - Add 3 drafts in part view and 1 in assembly view, check that the draft pins are distinct, edit one, delete one, add a note, and send.
   - Check the batch card, the receipts and the progress as a simulated Claude addresses them via the CLI.
   - Reload persistence: drafts survive a reload before sending.
   - "Send now" for a single comment works.
   - No console errors, no page scroll at 1280×720 and 1920×1080.
   - Save screenshots as `$S/p8/p8_*.png` and look at them yourself.
4. `node --check` on the changed JS. Node is at `$S/nodeenv/lib/python3.13/site-packages/nodejs_wheel/bin/node`.

Go live only after everything passes: log, back up, `systemctl --user restart clad`, verify.

## 6. Report back (under 300 words)

Files changed, test numbers, deviations, limitations, screenshot paths.
