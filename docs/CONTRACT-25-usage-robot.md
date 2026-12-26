# Contract 25: usage limit robot

A small robot peeks its head over the chat composer. On hover it jumps up and a speech bubble shows how much of the Claude plan's
usage limits (5-hour and weekly) is used. User request, 2026-12-25: "a little futuristic funny way of showing".

## Data
The host's Claude Code status line writes this JSON (atomic replace, about every minute while a session runs):
`{"updated": 1798198753.8, "windows": {"five_hour": {"used_percentage": 10, "resets_at": 1798213800}, "seven_day": {"used_percentage": 19, "resets_at": 1798642800}}, "source": {"session_id": "...", "model": "Opus 5.6"}}`
Times are epoch seconds. Other window keys can occur (`spend_limit`); any window can be missing.

## Server: `server/usagelimits.py`, `GET /api/claude/limits`
- Path from env `CLAD_USAGE_FILE`. No default: unset means the feature is off (Clad is standalone).
- Admin only, since these are the host owner's subscription limits (same rule as resident mode): 403 for a logged-in non-admin.
- Off, missing, unreadable, malformed or wrong-typed file: 200 `{"available": false}`, never a 500.
- Else `{"available": true, "updated": <epoch>, "now": <server epoch>, "windows": [{"key","label","used","resets_at"}]}`, five_hour
  ("5-hour limit") then seven_day ("Weekly limit"); ignore other keys. `used` clamped to 0..100. A window whose `resets_at` has passed
  is returned with `used: 0, resets_at: null` (it has reset). No known windows: `available: false`.
- Never return `source` or the path.

## Web: `web/robot.js`, `web/robot.css` (own files; index.html only gets the two tags)
- Shown only when: the project uses the resident assistant, the user may use it (`can_use_resident`, or no accounts/loopback), and
  `available` is true. Otherwise not in the layout at all, and no polling when the user can't use it.
- Inline SVG robot, drawn by hand, in Clad's palette variables (style.css `:root`): rounded head, dark visor with two glowing eyes,
  antenna with a light, two small hands gripping the edge. Charming and readable at small size, not generic clip art.
- **Idle**: it stands behind the composer's top edge, at the right, over the `#cstatus` row: only the antenna, eyes and hands show.
  It must not cover messages, the status text (give the text room on the right, ellipsis if long), the "New messages" pill, attached
  image thumbnails or the Send button. It blinks and glances around now and then. While the
  Designer is not connected it lies on the ledge instead (CONTRACT-31).
- **Hover, keyboard focus, or tap**: it jumps up with a springy overshoot (squash and stretch, arms up, a small landing bounce), now showing its body, and the
  bubble pops out above it. Leaving closes it after a short grace period, so the pointer can move onto the bubble. No flicker when the
  robot moves away from under the pointer: the hover target is a fixed hit area. Esc closes; a tap outside closes.
- **Bubble**: futuristic HUD look within Clad's style. One funny line, then per window: label, percentage, a segmented energy bar, and "resets in 4h 12m"
  (also weekday and time for the weekly one). If the data is older than 10 minutes: "Last seen 25 min ago". Say "used" clearly, so nobody reads 10% as "10% left".
  Stays fully inside the window at 1300x800 and at 900x600; `#right` clips its overflow, so position it accordingly.
- **Mood** by the highest `used`: under 50 cheerful, 50 to 79 focused, 80 to 94 worried (sweat drop, warn colour), 95 and up exhausted
  (droopy eyes, error colour, flickering antenna). The idle head already shows the mood (antenna light and eye colour).
  A few short lines per mood, picked once per opening. Simple English, no em dashes, no jokes that hide the facts.
- Poll every 60 s while the page is visible and the chat tab is open; refresh on opening when older than 15 s. A failed poll keeps the
  last values, no error toast. Count down on the client using `now` from the server for clock skew.
- Accessible: a real `<button>` with an aria-label that includes the numbers, `aria-expanded`, bubble linked with `aria-describedby`.
  `prefers-reduced-motion`: no jump, blink or flicker; it just appears raised with the bubble.
- Animate only transform and opacity; no JS frame loop; nothing may trigger renders of the 3D view.

## Tests
- `tests/test_usage_limits.py`: every server rule above, non-admin 403 included.
- `tests/browser_usage_robot.py` (pattern: `tests/browser_live_status.py`, port 8857): idle, hover, focus, Esc, touch, each mood, stale data, unavailable,
  bubble inside the window at both sizes, no overlap with the status text and Send, reduced motion, no console errors. Screenshots to `.shots/`.
