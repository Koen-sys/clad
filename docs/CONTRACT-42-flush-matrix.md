# Contract 42: sliced 3MF opens in Bambu Studio without the flush_volumes_matrix NaN error (user 2026-12-29)

User report (screenshot): opening Clad's sliced 3MF in Bambu Studio (desktop, via "Open in Bambu Studio") shows
`Failed to serialize option "flush_volumes_matrix": Serializing NaN (type=16385 nullable=0 size=2 values=[0,#1:NaN])`.
Example file: `~/clad/data/projects/3/prints/20/run-1798583434778/0.2/m0.3mf` (read only; copy it to scratch). Printer **Bambu Lab X2D**
(two extruders: `extruder_type ['Direct Drive','Bowden']`, `nozzle_volume_type` 2 entries), **one** filament, but
`Metadata/project_settings.config` has `flush_volumes_matrix` with 16 entries (4x4), `flush_volumes_vector` 8, `flush_multiplier` 1:
lengths that don't fit 1 filament x 2 extruders, so Bambu Studio reads a value it doesn't have (NaN).

Branch `flush-matrix`, worktree `~/clad-flush` (`git -C ~/clad worktree add ~/clad-flush -b flush-matrix main`). Don't merge, don't push,
don't restart the live service.

1. Find the rule in Bambu Studio's source (github.com/bambulab/BambuStudio, PrintConfig.cpp / the flush matrix code, the version matching
   the installed `~/clad/slicer`, see its version file): for N filaments and E extruders what length and layout `flush_volumes_matrix`,
   `flush_volumes_vector`, `flush_multiplier` (and any related per-extruder keys) must have. Cite the source lines in the report.
2. Find where the wrong lengths come from (Clad's recipe/profile merge in `server/print/` - profiles, recipe, slicer - or the slicer CLI
   output itself) and fix it at the cause if it's Clad's; otherwise normalise `project_settings.config` in the produced 3MF right after
   slicing (keep the zip otherwise byte-identical: same entries, order, compression). Values: diagonal 0, off-diagonal from the profile
   where available, multiplier 1 per extruder.
3. Check other printers/filament counts too: single-extruder printers (A1 mini, P1S, X1C) with 1 and 4 filaments, X2D/H2D with 1, 2 and 4
   filaments. Use the existing print tests/fixtures; add a test that asserts consistent lengths for each case.
4. Verify with the installed headless Bambu Studio if possible: load the fixed 3MF and re-export/re-slice it (`~/clad/slicer` CLI) without
   the serialize error, and show the original file reproduces the error the same way. If the CLI can't reproduce it, say so.
Tests: `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>` with
`CLAD_CCX=~/clad/tools/ccx-env/bin/ccx CLAD_SLICER=~/clad/slicer`. **Each test may be run at most 20 times while working on this task
(strict, counted); if it still fails after 20 runs, stop and report.** Max 4 cores; two other agents are running. Read
`~/brain/Knowledge/Optimization rules.md` (one line on performance). Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`.
Report: the rule with sources, the cause, the fix, tests, the slicer check result.
