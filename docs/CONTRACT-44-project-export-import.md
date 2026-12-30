# Contract 44: export a project to one file and import it on any Clad server (user 2026-12-31, "option 3")

Goal: move single projects between Clad servers (this VM, the Docker server, the desktop app's local mode) without copying whole
servers. Branch `project-transfer`, worktree `~/clad-transfer` (`git -C ~/clad worktree add ~/clad-transfer -b project-transfer main`).
Don't merge into main, don't push, don't restart the live service. Read `~/clad/CLAUDE.md` (all sections: parts, versions, assembly,
mates, springs, comments/anchors, chat, batches, sims, renders, print jobs, library, printlist, designer access), `README.md`,
`server/auth.py` (ownership, host projects), `server/designeraccess.py`, the UI preference (simple UI, short labels, no hint texts),
`~/brain/Knowledge/Optimization rules.md`.

## Behaviour
- **Export**: in a project's "..." menu (where delete is) an entry **Export project**: downloads `<slug>-<date>.cladproj` (a zip). Also
  `clad export PROJECT out.cladproj` and the route `GET /api/projects/{ref}/export` (owner or admin, under the project prefix so
  `auth.authorize` covers it; NOT on the designer token's allowlist).
- **Import**: on the home page next to the existing STEP drop, accept a `.cladproj` (drop or a short **Import** button): creates a NEW project
  owned by the importing user (slug made unique if taken), never overwrites anything. `clad import-project file.cladproj` and
  `POST /api/projects/import` (logged-in user; the service token imports as an unowned project). Progress for big files; a clear error for a
  file from a newer format version.
- **What goes in** (format `clad-project 1`, a `manifest.json` with format version, Clad version, export time, counts; then data as JSON +
  files): project settings, groups, every part with its `part.py` (and `source.step` for imported parts) and **all its versions** (code,
  meshes/STEP/thumbnails the version needs to be viewed without rebuilding; reuse the files as they are), the assembly (instances, mates,
  grounding, springs, flex), comments with anchors and images, chat messages with uploads, questions/answers, batches, simulation studies
  and runs (results), renders (files), print jobs (results/3MF), the printlist marks, cosmetic threads metadata. Library components used by
  the project: include the referenced revisions' files and metadata, and on import attach to an identical existing component (same content
  hash) or add it to the importing user's library in a folder "Imported" (library writes are allowed here because it is the user's own
  import, not an agent). Generative design data if present.
- **What stays out**: accounts, sessions, tokens, other projects, server settings, printer settings, the Designer's transcripts, activity logs.
  User ids inside the data are remapped: authors become the importing user or "claude" as before; foreign users become a plain name.
- All ids are remapped on import (parts, versions, instances, mates, comments, messages, studies...) consistently, so references stay valid.
  Version numbers per part stay the same.
- Import must not run any code from the file (no build on import; parts are viewable from the stored versions). Validate everything:
  zip-slip/path traversal, size limits (configurable `CLAD_IMPORT_MAX_MB`, default 4096), zip bombs (total uncompressed limit), JSON schema,
  file types. A malicious file must not be able to write outside the new project's dirs or touch other projects.
- Big projects: stream the export (no full copy in RAM); desktop-cnc (97 parts, many versions) must export and import within reasonable
  time and memory: measure (size, time, peak RSS) on a COPY of desktop-cnc on a test server, report before/after none -> numbers.

## Tests
Round trip on a fixture project with every kind of data (parts+versions, imported STEP part, library part, assembly+mates+spring, comments
with anchors+images, chat+uploads, question, batch, sim study+run, render, print job, printlist): export -> import on a fresh server ->
compare (counts, part code, version files, mate refs resolve, comments anchored, viewer mesh loads). Access: other users can't export your
project (404), import makes a project owned by the importer, the designer token can neither export nor import. Malicious archives: path
traversal, symlinks, huge sizes, bad JSON, newer format -> refused, nothing written. Real-data check on a copy of desktop-cnc (read-only
source, never the live data dir).
Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`, with
`CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer`. **Each test may be run at most 20 times while working on this task
(strict, counted); if it still fails after 20 runs, stop and report.** Max 4 cores. Disk ~12 GB free: clean temp copies.
Update `CLAUDE.md` (short section) and `README.md`. Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: files, format description, measured numbers for desktop-cnc, tests, what is not included and why.
