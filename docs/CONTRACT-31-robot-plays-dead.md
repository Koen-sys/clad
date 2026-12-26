# Contract 31: the robot plays dead, a quiet status line, full messages

User request, 2026-12-26: remove Show more / Show less in the chat, remove "The designer is listening", and let the robot play dead
when the Designer isn't connected. Client only, apart from "Real presence" at the end. Extends contracts 25 and 30; replaces the clamping line of contract 9.

## Chat
- Every message is shown in full (no clamp, no button). Long words wrap; the chat never scrolls sideways. Auto-scroll and the
  "New messages" pill are unchanged.
- The status line (`#cstatus`) says nothing when the Designer is listening, connected or not connected (the yellow `#cwarn` box says
  the last one). It still says: working, building, asked a question, chat unavailable. Empty: no dot; without the robot no row.

## When the Designer is away
- `CladLive.gone`: true exactly when the `#cwarn` box shows (not connected and not working), false when not, null while not known
  (page load, project switch, chat unavailable). "Known" needs the live state and, on a host project, the presence poll; after 6 s
  without them it is decided with what there is. The box waits for the same, so box and robot agree and neither flashes on load.
- The robot (`web/robotdead.js`, `web/robotdead.css`) then lies on its back on the warning box: X eyes, tongue out, one limp arm,
  legs in the air, a flower, antenna on the floor with its light off. The status row is 52 px (44 px when small).
- Seen going away: it sways, topples, bounces once, the legs go up and the light flickers out (2 s). Away already on load, after a
  project switch or with the chat tab hidden: it just lies there. About every 10 s one eye opens for a moment.
- Back again: it springs up into its peeking pose. Work starting: straight to work. Work ending while away: cheer, leave, then down.
- Hover, focus or tap opens the bubble with the limits; it stays down and says one of its own lines. The aria label adds
  "The Designer is not connected."
- `window.CladRobot.now.phase` is `fall` or `dead`. Only transform and opacity move in the drawing; `prefers-reduced-motion`: a still
  picture, no peeking.

## Real presence
A watcher that wakes the host session polls for it, so its polling says nothing about the session itself.
- `GET /api/wait?watcher=1` (`clad wait --watcher`): the same events, but no presence, no read receipts, no working state.
- `POST /api/presence {"ready": bool}` (service only). `true`: connected and listening for 45 s; not a heartbeat.
  `false`: not connected at once; the heartbeat, activity text and waits in flight are dropped. A later `clad` call counts
  as usual. Without a new report the readiness runs out. Every change is pushed as the `presence` event.
- Without these, everything behaves as before (plain `clad wait` counts as listening).
