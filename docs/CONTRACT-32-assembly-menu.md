# Contract 32: select components and a right-click menu in assemblies, with Print on one bed

User request (2026-12-26): select components in an assembly, right-click them, and at least have **Print**, which puts those
components together on **one** print bed.

## Selecting components (assembly view)
- A plain click and Shift+click in the 3D view keep working as they do now (faces, edges, points for comments).
- **Ctrl/Cmd+click** in the 3D view toggles the whole component under the pointer (`{kind:'part', inst}` in `S.selection`).
  When the selection holds face/edge/point picks of that instance, Ctrl+click replaces those by the whole component.
  Not while measuring, and the edit tray (`CladEditTray.pick`) keeps priority.
- In the parts list: Ctrl/Cmd+click or Shift+click on an instance row toggles that component in the selection; on the row of a part with several
  instances it toggles all of them. Ctrl+click on a category stays as it is. Every selected instance's row is visibly selected, not only `S.selInst`.
- `selInsts()` in web/app.js is the one source of "the selected components".
- Selected whole components are clearly highlighted in 3D (reuse what `kind:'part'` already gives).

## Menu
- Right-click on a component in 3D or on its row in the parts list. On a component that is part of the selection: the menu is for the
  whole selection, which stays. On another one: that one is selected first. Right-drag still pans and opens no menu.
- Same `.ctxmenu` look, one implementation for both places. Kept inside the window near an edge (also when the list is scrolled). Escape and a
  click elsewhere close it. role=menu/menuitem, arrow keys + Enter work.
- First line, not clickable: the component's name, or "3 components".
- Items: **Print** (one) / **Print together on one bed** (several); Hide (or Show when all are hidden); Show only this / these; then for one component only:
  Move with triad, Open part, Remove from assembly (last, as now). Nothing destructive for several components at once.
- Hide / Show only use the existing PATCH visible calls and one reload at the end.

## Print window for a selection
- Address: `/print.html#/<project>/~<instance ids, comma separated>`; `~` never starts a part slug. Opened through `openWindow` like the Print link
  (same window name), so the desktop app's rules hold. The hash's first segment stays the project slug (appwindow.js relies on it).
- What is printed: each selected component's part, quantity = the number of *selected* instances. Everything selected is included, also library
  parts, springs and `ref-` parts. A part without a shape is listed as not printable. Quantities stay editable.
- Title/crumb: "3 components". The user sees which parts and how many.
- **One material for the whole bed**: a single choice, without "Some parts use another material" (one slice job = one material). Preselect as now
  (most used saved answer); when the saved answers differ, say in one line that one bed means one material.
- A checkbox "Everything on one bed", on by default. Off = the ordinary plate division.
- Saving the answer (`PUT prints/setup?inst=...`) stores only the material. It never changes `include`, `qty` or `single_qty`.

## Server
- `GET|PUT prints/setup?inst=12,13` and `POST prints {instances: [12, 13], one_plate: true, quantities?: {slug: n}, ...}`. Ids must be integers of
  instances in this project (404 otherwise, 400 for nonsense, at most 500), `part` and `instances` together = 400.
- `one_plate: true` with more than one material = 400. Job config keeps `instances` and `one_plate`; job JSON returns both. No schema change
  (`part_id` null). `apply_change` (Claude's review) refuses a change that would give a one-plate job two materials. `agent.brief` says
  "one plate: the user wants all of it on one bed".
- `runner.pipeline`, one_plate: no split into with/without supports; all pieces go through one `orient.pack`; supports are on for the plate when any
  piece needs them, and in the downloaded project they are switched on per object only for the pieces that need them. First pack with the
  roomy gap if supports are needed; **if that does not fit on one plate, try the smaller gaps (GAP) before giving up**. The re-packing in `reference_pass` must
  never split a one-plate job: on "needs supports" keep the pieces on the plate with supports on; on a conflict try more room if it still fits one plate.
- Does not fit: the job fails with `error` "These 5 pieces do not fit together on one bed of the <printer>." and job JSON `one_plate_failed: true`.
  The same when a piece fits no pose at all or is left out for another reason: never silently print fewer pieces on "one bed".
  The window then offers **Use several beds** (prepares again with one_plate false) next to going back.
- A job without `one_plate` behaves exactly as before (same cache keys, same plates).
- File name: `<project>-selection.3mf`. `clad print` CLI is unchanged.

## Tests (each test at most 20 runs, single tests while iterating)
- Server: extend `tests/test_print_api.py` / `test_print_units.py` with at most 6 tests: quantity from selected instances; foreign/invalid ids; prefs untouched
  except material; two parts of which one needs supports -> 1 plate with one_plate, 2 without; too much -> clear failure; two materials -> 400.
- Browser: `tests/browser_asm_menu.py` in the style of `browser_category_follow.py` (own server and data, never port 8801): Ctrl+click in 3D and list, right-click keeps the
  selection / selects another, right-drag opens no menu, menu near the edge, Print opens the right address, window shows the right quantities, one plate result.

## Amendment 1 (user, 2026-12-26): one menu for the whole 3D view. Replaces "Menu" above where they differ
User: "I mean i can rightclick anywhere on the 3d view. It shows a set of tools or selection options and when some parts are selected, an option is added
to the list called "print together" which makes it so the selected parts are taken to the 3d printer slicer together on one bed."

- Right-click **anywhere in the 3D view** opens the menu, also on empty space, in the assembly and in the part view. Right-drag still pans without a menu;
  Printlist on = no menu. It also opens while measuring (it is a way to turn Measure off).
- **A right-click never changes an existing selection.** Only when nothing is selected and a component is under the pointer is that component selected first
  (whole part), so its actions are at hand.
- Content, in groups with a thin line between them:
  1. Only in the assembly with components selected, first in the list: a small heading ("3 parts selected", or the name of the one), then
     **Print together** (two or more) or **Print** (one), Hide / Show, Show only these / this; for one component also Move with triad, Open part, Remove from assembly.
  2. Heading "Select": Face, Edge, Vertex, Point, Part (radio items, the current mode marked), and Clear selection when anything is selected (same as Escape does).
  3. Heading "Tools": Section, Measure (marked when on), Zoom to fit; in the assembly also Show all parts when some are hidden.
- The items call what the toolbar and the keys already use (`setMode`, `setMeasure`, `#secbtn`, `setView('fit')`, `#showall`), no second implementation.
- Rows are compact; the select modes may stand on one row as small buttons so that the menu stays short. It never leaves the window; in a very low window it scrolls.
- "Selected" = `selInsts()`: components of which a face, edge or point is picked count too.
- Parts list: right-click on a row keeps its present behaviour with only group 1, with the new label "Print together".
- The first focus must not look like a chosen item after a mouse right-click: focus the menu itself; the arrow keys then go to the first item.
