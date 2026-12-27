# Contract 37: the robot sleeps at the usage limit

User request, 2026-12-27: when the usage limit is hit, the robot gets into bed and sleeps until the limit is back.
Client only (`web/robotsleep.js`, `web/robotsleep.css`). Extends contracts 25, 30 and 31. Same data and poll as before.

## When
- A window (5-hour or weekly) shows 100% used (the rounded value of the bubble) and its reset is still ahead. It sleeps until
  no window is full any more: with both full, until the later reset. The one-second tick sees a reset time pass.
- Priority: working (`work.busy()`) > sleeping > playing dead > moods. Work finishes first, then to bed. At the limit it sleeps
  also while the Designer is not connected; the `#cwarn` box stays, and after waking it falls as usual.

## What
- The status row grows to 60 px (50 px when small) and holds a bed on the ledge.
- Seen happening: going to bed (2.8 s: the bed comes up, a yawn, it climbs in, night cap, blanket, the light dims), then the
  sleep loop (breathing, z's). Waking (1.5 s): eyes open, a stretch, out of bed, the bed goes, back to peeking.
- No animation into or out of bed on page load, project switch, while the chat tab or page is hidden or within 3 s of coming
  back, or with `prefers-reduced-motion` (a still picture). Hidden page: paused.
- Hover, focus or tap: the bubble, one eye opens, a sleepy line plus "Back in 2h 14m." (the latest reset of the full windows).
  The aria label adds "Sleeping until the limit resets."
- `window.CladRobot.now.phase` is `tobed`, `asleep` or `wake`. Only transform and opacity move, by CSS keyframes; the drawing is
  removed when it is up.
- Tests: `tests/browser_robot_sleep.py`.
