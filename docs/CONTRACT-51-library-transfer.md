# Contract 51: export and import the component library between Clad servers (user 2026-12-31)

Goal: move library components (the whole library, a folder, or a selection) from one Clad server to another, like contract 44 does
for projects. Branch `library-transfer`, worktree `~/clad-libxfer` (`git -C ~/clad worktree add ~/clad-libxfer -b library-transfer main`).
Don't merge into main, don't push, don't restart the live service. Read `~/clad/CLAUDE.md` (library, folders, revisions, project
export/import), `docs/CONTRACT-13-component-library.md`, `docs/CONTRACT-44-project-export-import.md`, `server/library.py`,
`server/transfer.py` (reuse its zip writing/streaming, validation, limits and `_brep_hash` matching: do not duplicate that code, factor it
out where needed), `web/library.js`, the UI preference (simple UI, short labels, no hint texts), `~/brain/Knowledge/Optimization rules.md`.

## Behaviour
- **Export** -> `<server-ish name>-library-<date>.cladlib` (zip, format `clad-library 1`, `manifest.json` with format version, Clad
  version, export time, counts):
  - Library page header: **Export** (whole library, not deleted items).
  - Folder menu (⋯ / right-click): **Export folder** (the folder and its subfolders).
  - Select bar: **Export N**.
  - `GET /api/library/export[?folder=ID|&items=slug,slug]` (any logged-in user; library is readable by all users already; not on the
    designer token allowlist). CLI `clad library export OUT.cladlib [--folder PATH] [--items a,b]`.
  - Contents per item: metadata (slug, name, category, description, tags, specs, generic, source kind, generator, creator name, created),
    **all revisions** with their files as stored (STEP, meshes, thumbnail, stats, note, creator name), and the folder path (names from the
    export root down, e.g. `Bearings/Linear`). Stream it (no full copy in RAM).
- **Import**: library page header **Import** (also drop a `.cladlib` onto the library page). `POST /api/library/import`, CLI
  `clad library import FILE.cladlib`. Logged-in users only (service token and designer token refused: library writes are user actions).
  Result toast: "Imported N, updated M, skipped K".
  Per item, in this order:
  1. An existing item whose revisions all match by content hash (same count, same hashes) -> skipped.
  2. An existing item with the same slug whose revisions are an exact prefix of the imported ones (same hashes for rev 1..n) -> the
     newer revisions are appended (rev numbers continue), current_rev moves to the newest; metadata updated only if the importer can
     edit that item (`can_edit`), otherwise only the revisions are skipped too and it counts as skipped with reason.
     Projects that pin a revision keep it (nothing else changes for them).
  3. Otherwise -> a new item (slug made unique, e.g. `-2`), creator = the importer, original creator name kept as `creator_name` text.
  - Folders: recreate the folder path under the library root, reusing existing folders with the same name at the same place; nothing is
    moved for skipped/updated items.
  - Seeded starter components (generator items) that already exist on the target count as rule 1/2 by hash, never duplicated.
  - Never deletes or overwrites anything; never runs code from the file (no build; revisions are viewable from the stored files).
- Validation as in contract 44: zip-slip/path traversal, symlinks, size limits (`CLAD_IMPORT_MAX_MB`), uncompressed total limit,
  JSON schema, allowed file types, newer format -> clear error, nothing written on any error (stage then commit; no half-imports).
- Project export (contract 44) is unchanged; its library matching should use the same shared code.

## Tests
- Round trip: library with nested folders, a STEP item with 3 revisions, a generator item, specs/tags -> export -> import on a fresh
  server: counts, folders, revision files, viewer mesh loads, STEP download works.
- Re-import of the same file: everything skipped. Export after adding a revision on the source -> import: rev appended (rule 2).
  Diverged history -> new item with unique slug (rule 3). A project pinned to an older revision still uses it.
- Folder export and selection export contain only those items.
- Access: logged out -> 401/403; designer token and service token cannot import; a non-admin importing over another user's item
  does not change its metadata.
- Malicious archives (traversal, symlink, huge, bad JSON, newer format) -> refused, nothing written.
- Browser test: Export/Import buttons, folder menu entry, Export N in select mode; screenshot of the library page after an import.
- Real data: a COPY of the VM library (read-only source, never the live data dir): measure export size, time, peak RSS, and import
  time on a fresh test server. Report the numbers.

Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`, with
`CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer`. **Each test may be run at most 20 times while working on this task
(strict, counted); if it still fails after 20 runs, stop and report.** Max 4 cores (`-n` none, taskset 0-3). Clean temp copies.
Update `CLAUDE.md` (short section next to project export) and `README.md`. Commit as
`Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Report: files, format, rules as built, measured numbers, tests, deviations.
