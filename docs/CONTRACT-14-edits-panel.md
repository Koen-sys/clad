# Contract 14: Edits replaces Comments, batch progress that lasts, editable comment selections

The user's words: "Remove the comments section. The edits section should take over that space and when sent you have to wait until its
finished. I also stopped seeing the progress glow or tag when pushing an edit. I think this is due to the fact the claude agent is
publishing agents to do the work. When editing a comment, I want to be able to select extra or deselect reference components."

## 1. The Edits panel replaces the Comments section
- Remove the "Comments" list section from the right panel's Comments tab (web/index.html, web/app.js renderComments and friends).
  Comments still exist as data, and their **pins stay in the 3D view**; clicking a pin still opens the edit tray (contract
  "edit tray", web/edittray.js).
- The **new-comment composer stays** at the top: "Add to edits" and "Send now" (which sends just that one as a batch of 1).
- The **Edits section takes over the freed space**, full height, scrolling inside itself. Top to bottom:
  1. **Drafts** (collected, not sent): as now. Click opens the edit tray. The note field and "Send N edits to Claude" sit at the bottom
     of the drafts block.
  2. **In progress:** the batch currently being worked on.
     - A progress card with each edit's state: waiting, being worked on (with the step text), addressed (with the version that
       addressed it), or Claude's reply/question.
     - Elapsed time, and an overall progress bar (addressed / total).
  3. **History:** finished batches, collapsed, newest first. Expanding one shows its edits with Claude's replies, and lets the user
     resolve or reopen each one (the actions that used to live in the Comments list). Open comments that aren't part of any batch
     (older ones, from before batches) are listed here too, under "Older comments", so nothing becomes unreachable.
- **"You have to wait until it's finished":** while a batch is in progress, Send (and "Send now") is disabled, with the reason shown
  ("Claude is working on batch #N, 2 of 5 done").
  - The user can keep collecting drafts meanwhile.
  - The batch counts as finished when every edit in it is addressed or resolved, or Claude replied asking a question on it, or the user
    presses **"Stop waiting"** (a small link on the card, so a stuck batch can never lock the UI forever).
  - Finished → Send is enabled again, and the card moves to History.
- Part view and Assembly view, light and dark, no page scroll at 1280 and 1920 wide.

## 2. The working glow and tag must last while a batch is worked on
- **Cause:** `server/activity.py` ends the "working" state 90 s after the first `clad say` (ACK_GRACE) unless another `clad` call
  comes in. The resident Claude now acknowledges and then delegates to subagents that may not call `clad` for minutes, so the 3D glow
  and the "Claude is working on this" tags disappear.
- **Fix it on the server, independent of how Claude organises its work:**
  - While a sent batch (or a single sent comment) has edits not yet addressed, resolved or replied to, its project stays "working"
    with those comment ids (the glow on the affected parts, and the tags on those edits). The ACK_GRACE soft expiry does not apply then.
  - The TTL for a batch-driven working state is longer: `CLAD_BATCH_TTL`, default 45 min without ANY `clad` call for that project. It
    then shows "Claude seems stuck. Stop waiting?" instead of silently stopping.
  - Any `clad` call touching the project (build, activity, say, measure, asm, sim, inbox) refreshes it, including calls from
    subagents. Builds keep their own stage display as now.
  - When the last edit of the batch is addressed or replied to, the working state ends with "Done".
- Update `~/clad/CLAUDE.md` (Live mode / Edit batches): when you delegate Clad work to a subagent, tell it the project, part and
  comment ids and to report steps with `clad activity <p> --part <slug> --comments ...`. Don't send a final `clad say` until the batch
  is done. The server keeps the glow alive anyway, so this is about better step text.
- Tests: a batch stays "working" past ACK_GRACE with no calls; ends on the last addressed; the stuck state appears after the TTL (use a
  small TTL in tests); Stop waiting ends it.

## 3. Edit a comment's selections in the edit tray
- **Change from the previous contract:** selections are no longer frozen in the tray. The tray shows them as chips, each with a **×**
  to deselect it.
- **Adding selections:** while the tray is open, a toggle "Add to this edit" (on by default once the tray is open; Esc or Cancel ends
  it). Clicking geometry adds the pick to the edited comment instead of to the new-comment selection. That covers faces, edges,
  vertices, points, and **whole parts/instances ("Part" mode, key 5)**, including library components placed in the assembly (contract
  13, `kind: library` parts: they are the "reference components"). Shift-click adds several. Picks of any type on any
  instance can be mixed; a face/edge/vertex/point on another instance than the comment's carries `instance` and is
  fingerprinted against that instance's part.
  - The tray chips update live, and the viewer highlights the edited comment's selections in the edit colour.
  - Keep the "kept as is" wording only when nothing changed.
- **Save** sends `selections` together with text and images in `PATCH /api/comments/{cid}`. Server:
  - accept `selections`;
  - re-fingerprint them against the version each pick was made on (picks carry their version or instance; use the current version of
    that part), and update `comments.selections` plus the comment_anchors row(s) so re-anchoring keeps working;
  - for an already-sent comment, mark it edited and unread for Claude, as the text edit does now;
  - validate as on create: an unknown instance gives a 400, and an empty selection list is allowed (the comment then applies to the
    whole part).
- Tests: add and remove selections via PATCH, re-anchoring after a rebuild, the edited flag, part and instance selections, and a
  library part selection (if contract 13's library parts exist when you test; otherwise a normal part).

## Rules
- Read and follow `docs/COORDINATION.md`. **The component-library agent (contract 13) is working in parallel** (server/library.py,
  web/library.*, small edits in app.py, auth.py, designer.py, bin/clad, web/index.html). Make only small targeted Edits in shared
  files, re-read each one before every edit, and log in COORDINATION at start, before restart, and when done.
- The edit-tray code (web/edittray.js and .css) and web/edits.js are yours to change.
- Test on port **8830** with a copy of the live data.
- Run the full pytest alone with the unit's env (check `pgrep -af pytest` first): `LD_LIBRARY_PATH=$HOME/clad/syslibs/root/usr/lib/x86_64-linux-gnu
  CLAD_CCX=$HOME/clad/tools/ccx-env/bin/ccx .venv/bin/python -m pytest -q --ignore=tests/browser_sim2.py tests`. It must stay green.
- Playwright, light and dark:
  - the composer and the Edits panel layout;
  - sending a batch, which disables Send, shows the progress card, and keeps the glow and tags (simulate Claude with the CLI: inbox, a
    pause longer than ACK_GRACE with a small env value, then a build addressing the edits);
  - finishing moves the card to History;
  - Stop waiting;
  - pins opening the tray;
  - add and remove selections in the tray (a face, an edge, a whole part in assembly).

  Screenshots to `docs/screens/edits-*.png`.
- Restart live once at the end, following the rules: back up the DB, no live builds or sim runs, and not while the library agent is
  mid-restart. Then verify.
