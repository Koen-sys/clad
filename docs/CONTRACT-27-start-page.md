# Contract 27: a new start page

User request: "Revamp the start menu for clad. I want it to look more in style and easier to manage parts from assemblies etc."

Today `#/` is a grid of project cards. A project with 81 parts is one line of text ("81 parts"); every part task needs the project opened first.
Goal: the start page is a workspace: pick a project on the left, see and manage its parts on the right, find any part by typing.

Work ONLY in `~/clad-home` (branch `start-page`, on main b61ce5e). `~/clad` is LIVE: only append log lines to its `docs/COORDINATION.md`.
Another session works on the account menu (branch render-menu-cleanup: `web/renderentry.js`): don't touch that file.

## 1. Layout (desktop, full width up to about 1500 px)
- **Top bar of the page**: one search field ("Search projects and parts", `/` focuses it), then New project (primary), Import STEP, Component library.
  The designer card becomes one compact status line (dot + text). Only when nothing is connected does it show the connect hint with its link; the sign-up
  banner from login.js keeps working. The "Tip: drag a .step" text moves into the empty state and the Import button's title; dropping files still works.
- **Left column, projects** (about 300 px, own scroll): compact rows sorted by last activity: small thumbnail, name, "81 parts · 17h ago", a small badge with the number of
  open edits when there are any. One is selected (last used, from localStorage; else the most recent). Click selects, double-click or Enter opens. The existing "⋯" menu
  (deleteproject.js) stays reachable on every row, also by right-click.
- **Right side, the selected project**: a header with the large assembly picture (click opens the project), name, description, counts
  (parts, placed instances, open edits, last change) and **Open assembly** / **Open part** as the primary button. Rename of project name and description inline via a pencil.
  Below it the **parts**, in their groups in the same order and with the same names as the project's parts tree (fold state remembered per project; ungrouped last;
  no group header when there is only one unnamed group). Users cannot regroup parts (existing decision): offer no way to do it.
- **Part tile**: picture, name, second line with size (X × Y × Z mm) and "×4 in assembly" or "not in assembly"; small marks only when true: failed build, open edits (count),
  library component. No version labels (existing decision). Click opens the part (`#/slug/part/part-slug`, a real link: middle-click works).
- **Filter chips** above the parts, shown only when their count is above 0 and there is more than one part: All, Not in assembly, Open edits, Failed build, Library.
- **Part menu** ("⋯" and right-click on a tile): Open, Show in assembly (opens the assembly with that part's instances selected), Rename, Add to assembly, Download STEP, Download STL,
  Print, Delete…. Use the routes that exist; leave out what does not apply (e.g. Show in assembly when it is not placed, Rename/Delete rules for library parts as in the app).
- **Several parts at once**: Ctrl/Shift-click or the tile's checkbox (visible on hover and once something is selected) selects; a bar then shows "3 selected", Download STEP, Download STL, Delete…, Clear.
- **Delete** asks for confirmation in a dialog that lists the parts, says how many placed instances, versions and edits go with them and that it can't be undone. For more than one part,
  or any part that is placed in the assembly, the user types `delete` first. Check that `DELETE .../parts/{part}` leaves no orphaned mates, spring seats or print rows; fix the route if it does, with a test.
  Refuse (409, clear message) while a build of that part is running.
- **Search**: as you type, matches in project names, part names and group names over all projects; the right side then shows part hits grouped by project, the left column the matching projects.
  Esc clears. Arrow keys and Enter work. No server round trip needed.
- **Empty states**: no projects (New project, Import STEP, drag hint), a project without parts, no search hits, filter without hits.
- **Narrow screens** (< 900 px): one column; the project list first, a selected project opens as a second screen with a back link. Usable by touch (menus reachable without hover).

## 2. Look
Follow the existing style guide in `web/style.css` (tokens at :root, dark only, Exo 2, outline icons from `web/icons.js`; add missing Lucide outlines there). Peach only for the primary action,
selection and focus. Reuse existing menu, dialog, chip and button classes. Calm and dense like the project window's left sidebar, not a marketing page: no gradients, no glow, no big headings,
no emoji, no uppercase labels except where the app already uses them. Pictures use the same dark background as today; keep `object-fit: contain`. Plain UI text in the app's wording ("the Designer", "edits").

## 3. Technical
- New `web/home.js` + `web/home.css`; take the home code out of `app.js` (keep `showHome` as a thin call). Update `newproject.js`, `deleteproject.js`, `login.js`, `library.js` where they hook into `#home`, `#projlist` or `.card.proj`.
- `/api/projects` is polled every few seconds (150 KB with the live data). Re-render only what changed: polling must never close a menu or dialog, lose focus, typed text, selection, scroll position or a fold,
  nor make pictures flicker. Pause polling while the tab is hidden.
- Small additive fields in the JSON are fine (e.g. open edits per part); watch the response time (now 40 ms with 90 parts). No schema change. Rendering 81 tiles must stay smooth (lazy pictures).
- Keyboard and screen reader: real links and buttons, visible focus, labels, `prefers-reduced-motion`.
- Permissions unchanged: everything goes through the existing routes and the auth middleware.

## 4. Tests
- **Each test may be run at most 20 times** in this task (a full-suite run counts as one run of every test). Iterate on single tests; still failing after 20 runs = stop and report. Full suite once at the end.
- `/tmp` is a small RAM disk: TMPDIR on the main disk inside the worktree, removed afterwards.
- Make slow work finish sooner without losing coverage: split the suite into independent groups of files, each with its own CLAD_DATA/CLAD_WORK/TMPDIR, and run at most 2-3 groups at the same time in one call
  (the VM has 7 GB RAM; keep at least 1.5 GB free; sandbox and simulation files not at the same time as each other).
- pytest: anything changed on the server (part delete with mates, springs and running build; new fields; another user's project stays 404).
- `tests/browser_home.py`, server on port **8862** with its own CLAD_DATA: every item in section 1, polling stability (menu, focus, scroll, typed text over two polls), keyboard, 390 px wide, no console errors.
- **Real-data look**: a copy of the live database made with the sqlite backup API, plus the pictures it needs (copied, never linked), so Desktop CNC with 81 parts is on the page. Live is read-only. Screenshots
  in `.shots/`: 1440x900, 1920x1080, 390x844, with a selection, a menu, the delete dialog, search results and empty states. LOOK at them critically, compare with the project window, and improve spacing,
  alignment, truncation and hierarchy until it looks finished. Keep this copy in `~/clad-home/.demo` (gitignored or untracked): the manager will show it to the user. Check browser_tools.py and browser_usage_robot.py too.
- Stop only processes you started, by process id. No questions in Clad chats or with AskUserQuestion: put them in the report. No commit, no push.
- README and the CLAUDE.md lines that mention the home page: update briefly.
- Report: files, decisions, real test output, screenshot paths, the command that starts the demo, what you did not verify.

## Follow-up: full screen, calmer
The live page felt "too small and cramped". Where this differs from the text above, this wins.
- **Full window:** no 1500 px limit, no framed cards. Project list flush left (`clamp(280px, 17vw, 380px)`), one hairline, the parts fill the rest.
- **Scale:** 15px on this page (16px from 1800px wide), nothing below 13px; tiles `clamp(200px, 10.5vw, 300px)` minimum, 22px apart (5 columns at 1440, 6 at 1920, 7 at 2560).
- **Tiles:** no border or box, only the picture on a dark well with name and size below; "×N" only above 1, "not placed" only when not filtering for it; the library mark is an icon.
  The full wording stays in the link's title and label.
- **Header and bars:** facts in one muted line without "changed"; "Add a description" and the pencils on hover or focus (always on touch); borderless filters;
  "Open assembly" is the only filled button (New project outlined, Import STEP and Component library as text).
- **Designer:** dot and short words, details in the tooltip; activity text only while it works (the Designer is not waiting for messages).
- **Pictures:** CSS makes old blue-grey and new beige pictures alike (`grayscale` + `sepia`, `mix-blend-mode: lighten` over the well). Files are not touched.
