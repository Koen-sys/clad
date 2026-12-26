# Contract 33: Printlist

A "Printlist" button in the toolbar, assembly view only. It is a colour filter: no geometry, version, comment or part
data changes by switching it. It is on per tab, not stored, and ends on leaving the assembly or project, or with Measure.

## Colours
Grey = to be printed, green = printed, black (with light edges) = not a printed part. Cut faces take the same colour.
Cosmetic threads and the "working" glow are not drawn while it is on.

## Clicks
- Click (also with Ctrl, Cmd or Shift): mark or unmark one instance. On a black one: only a toast.
- Right-click without drag: switch the whole part between printed and not a printed part.
- Nothing is selected, no part moves, no context menu, no lasso, no double-click to open. Orbit, pan, zoom, views,
  section, hide, isolate and the parts list work as before.

## Data and API
- `instances.printed` (time or NULL), `parts.print_override` (1, 0 or NULL = the rule).
- The rule is `why_excluded()` of the Print window (library part, spring, `ref-` slug, no shape yet). The Print window's
  saved include ticks are not used.
- Project JSON: `printed` and `not_printed` on assembly instances, `not_printed` on parts.
- `PUT /api/projects/{ref}/printlist/instances/{id}` `{"printed": bool}`
- `PUT /api/projects/{ref}/printlist/parts/{part}` `{"print": bool}` (stores NULL when it equals the rule)
- A change sends only the `assembly` event, so other tabs repaint. No message, `clad wait` event, step or working state.
- Marks survive rebuilds, moves, mates and `asm set` when the instance keeps its id.

Code: `server/printlist.py`, `web/printlist.js` (`window.CladPrintlist.on`). Tests: `tests/test_printlist.py`,
`tests/browser_printlist.py`.
