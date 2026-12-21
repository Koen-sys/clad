# Contract 13: component library

The user's request: "A component library. On the main menu you can enter the library and add common components like motors, also in
the form of a step file. A claude agent working on a project or part is able to look through the library and use/measure components it
needs. It is not able to edit them."

## Concepts
- **Component:** a reusable, **read-only** solid (motor, bearing, screw, extrusion, rail, PCB, ...). It has:
  - name, category, description, tags;
  - key specs as key/value pairs with units (e.g. `shaft_d: 5 mm`, `hole_pitch: 31 mm`, `mass: 280 g`);
  - a source (STEP upload, or a built-in generator script), the geometry derived from it (BREP, mesh for the viewer, thumbnail, bbox,
    volume, face list for measuring);
  - who added it and when, and a `generic` flag ("approximate generic model" vs "exact manufacturer model");
  - **revisions:** replacing the STEP or editing the geometry creates a new revision. Older revisions stay, because projects pin the
    revision they use. Specs, name and tags can be edited without a new revision.
- **The library is global to the Clad instance:** all logged-in users see it.
  - Any user can add a component.
  - Only its creator or an admin can edit or delete it.
  - Deleting hides it from the library, but the revisions still used by projects keep working.
- **Agents (the built-in designer, and the resident Claude via the CLI) can search, read, measure and USE components, never edit
  them.** Enforce this on the server: agent and service tool paths have no write access to library items, and the designer has no such
  tool. Don't rely only on the prompt.

## Using a component in a project
- **Add to project:** creates a part of kind `library` that **references** the component and a pinned revision. The geometry is not
  copied into part code, and its part.py is not editable.
  - `clad build` and the designer's `build_part` refuse it, with a clear message ("library parts are read-only; place, measure or
    reference them").
  - It gets assembly instances like any part (placement, rotation), works in comments, whole-part selections, measure, asm check and
    simulations (as a body).
  - The Parts list shows a "library" badge.
  - "Update to latest revision" is a user action.
- **Reference from part code:** a script part's `part.py` may use a component's geometry for booleans (e.g. cut a motor pocket or
  mounting holes). Provide `library("nema-17", rev=None)`, which returns the build123d Shape loaded from a read-only copy that the build
  pipeline places in the build dir.
  - The sandbox stays closed: copy the needed BREP(s) into the build dir before the build. The build reads only its own dir.
  - The build records which component revisions it used, and the version shows them.
  - Parse the `library(...)` calls statically (AST) to know what to copy. Unknown names give a clear build error that lists close
    matches.

## The library page (main menu)
- A "Library" entry on the home page and in the top bar, leading to `#/library`.
- **Grid view:** thumbnails, name, category and key specs; search (name, tags, specs); category filter.
- **Detail view:**
  - a 3D viewer reusing the existing viewer, with picking and **measure** (distance, angle, radius, area) but no comments;
  - the specs table, revisions, and "used in" (projects);
  - the buttons "Add to project ..." (pick a project; it creates the part and an instance) and Download STEP.
- **Add component:**
  - Drop or upload a STEP/STP file, then fill in name, category, description, tags and specs. It goes through the existing sandboxed
    STEP inspection. A multi-solid STEP stays ONE component (a compound), with the solid count shown.
  - Thumbnail and mesh are generated like imported parts.
- Edit metadata, replace the STEP (new revision), and delete, for the creator or an admin only.
- Theme: light and dark, the themed scrollbars, and no page scroll at 1280 and 1920 wide.

## Starter set
Ship a small seed set made by build123d generator scripts, every one marked `generic`, with correct standard dimensions:
- NEMA 17 (42.3 mm body, 31 mm hole pitch, M3, 5 mm D-shaft 24 mm, 22 mm boss) and NEMA 23 steppers;
- 608 and 625 bearings; LM8UU;
- M3/M4/M5 socket head screws (20 mm), M3/M5 nuts;
- 2020 V-slot extrusion (200 mm) and an MGN12H rail and carriage (200 mm);
- a 20T GT2 pulley.

Put the generators in `server/library_seed/`. Seed them only when the library is empty, with an admin action to re-seed missing ones.

## Agent and CLI access (efficient, compact)
- **Designer tools (read and use only):**
  - `library_search(query, category?)`: at most ~15 hits, one line each: slug, name, category, bbox, key specs.
  - `library_get(slug)`: specs, bbox, revision, and a compact face summary (the largest and most distinctive faces with type,
    radius, centre, normal; capped), so the model can pick mounting faces.
  - `library_measure(slug, refs)`: the same as the part `measure`.
  - `library_add(slug, at?, rot?, name?)`: adds the component to the current project (part + instance).
  - Using `library()` inside part code needs no tool; document it in SYSTEM_PROMPT in ONE sentence, plus a one-line mention of the
    library tools.
  - Keep the results small: each typically under 1,500 characters.
- **CLI:** `clad lib list [--category C]`, `clad lib search Q`, `clad lib show SLUG`, `clad lib measure SLUG face:3 face:7`,
  `clad lib add PROJECT SLUG [--at x,y,z] [--rot rx,ry,rz] [--name N]`, `clad lib download SLUG out.step`.
  - No create, edit or delete from the CLI's service access path for agents. The server enforces it: service-token requests are
    read-only on the library, except `lib add` to a project.
  - The user adds components in the UI.
- **`CLAUDE.md`:** a short "Component library" section: search before modelling standard parts, and use `library()` for cutouts and
  mounting features.

## Storage, API, security
- `data/library/<id>/rev-<n>/` holds `source.step`, `part.brep`, `mesh.json`, `thumb.png`, `meta.json`. Tables: `library_items`,
  `library_revisions`, and a `library_ref` on parts. Schema changes are additive and idempotent.
- REST under `/api/library...`. Auth: any logged-in user may read; writes go to the creator or an admin, and never to service or agent
  requests (except adding to a project). Check `server/auth.py`: `/api/library` routes are not project-scoped, so add explicit rules
  and tests (another user can't edit or delete; the service token can't write).
- STEP upload limits are the same as project import. Everything geometric runs in the sandbox (inspection, meshing, measuring,
  generator scripts).
- No VM-specific defaults. Update the README (feature, storage) and the Docker bundle if needed. Data lives under CLAD_DATA, so the
  Docker volume covers it.

## Rules
- Read and follow `docs/COORDINATION.md`. **Another agent is working right now** on the comment edit tray and the middle-click paste
  guard (web/app.js, web/edits.js, web/index.html, web/nopaste.js, small server/app.py edits for edited comments). Put your work in new
  files (server/library.py, server/library_seed/, web/library.js, web/library.css); make only small targeted Edits in shared files,
  re-read before every edit, log in COORDINATION when you start and before any restart, and don't restart while the other agent's log
  says it's mid-restart.
- Test on port **8829** with a copy of the live data.
- Tests:
  - the API and auth rules;
  - revisions and pinning;
  - a library part refusing builds;
  - `library()` in part code (the cutout volume is correct, and the build records the revision);
  - the designer tools (read-only, sizes);
  - the CLI;
  - the seed set dimensions (spot-check the NEMA 17 hole pitch and shaft diameter, and the 608 bearing 8/22/7 mm);
  - asm check and a sim body with a library part.
- Run the full pytest alone with the unit's env (`LD_LIBRARY_PATH=$HOME/clad/syslibs/root/usr/lib/x86_64-linux-gnu
  CLAD_CCX=$HOME/clad/tools/ccx-env/bin/ccx`); it must stay green.
- Headless browser check, light and dark: browse, search, view, measure, add a STEP, add to a project, and the library badge in the
  Parts list. Screenshots to `docs/screens/library-*.png`.
- Restart live once at the end (back up the DB first; no live builds or sim runs), then verify.
