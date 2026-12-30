# Contract 43: release pipeline for local mode + finishing touches (user 2026-12-29: AGPL-3.0-or-later chosen)

Main now has contract 41 (local mode, both parts) and `LICENSE` (AGPL-3.0-or-later). Branch `local-release`, worktree
`~/clad-release2` (`git -C ~/clad worktree add ~/clad-release2 -b local-release main`). Don't merge, don't push, don't tag, don't
create releases, never touch the real signing key (`~/.config/clad-desktop-signing/`; in CI it is the existing GitHub secret).
Read `~/clad/CLAUDE.md`, `desktop/README.md`, `.github/workflows/desktop-*.yml`, `desktop/sign.sh`, `tools/build_local_bundle.sh`,
`tools/local/`, `docs/CONTRACT-41-local-mode.md`, the memory note in `desktop/README.md` about releases ("every non-prerelease must be a
desktop release"), `~/brain/Knowledge/Optimization rules.md`.

1. **Release workflow** (`desktop-release.yml`, tag `v*`): besides the two app binaries, build on `ubuntu-24.04` runners the core bundle and
   the three packs with `tools/build_local_bundle.sh` (it needs a CalculiX env: make CI create it, e.g. micromamba/conda-forge `calculix`
   pinned, the same way `tools/ccx-env` was made locally - find how, or package ccx from Ubuntu 24.04 `calculix-ccx` with its libs, whatever
   gives a portable ccx; document it), the slicer via `tools/install_slicer.sh`. Attach them to the release; `sign.sh` must sign over all of
   them (it already lists them when present). Keep the job order so the manifest is signed after all files exist. Watch runner disk space
   (free it at the start if needed: the archives need several GB while building).
2. **Source for the copyleft parts** (AGPL/GPL duty): for every bundled AGPL/GPL component (gmsh, Bambu Studio, CalculiX, the ffmpeg build in
   imageio-ffmpeg, and any GPL/LGPL Ubuntu libraries in the packs - take the list from the archives' `LICENSES/INDEX.txt`), attach to the
   same release the exact corresponding source: download the upstream source archive of the exact version (and Ubuntu source packages via
   `apt-get source` / snapshot.debian.org-style URLs or Launchpad for the Ubuntu libs) plus our build scripts. One archive
   `clad-sources-<ver>.tar` is fine. Add a `SOURCES.txt` to every bundle/pack listing where each component's source is (release asset name
   + upstream URL). If a source can't be found automatically, fail the job with a clear message rather than publish without it.
3. **Clad's own licence notice**: SPDX header `# SPDX-License-Identifier: AGPL-3.0-or-later` is NOT required in every file; add it only to the
   entry points (`server/serve.py`, `bin/clad`, `desktop/src/main.rs`, `tools/build_local_bundle.sh`) and the web UI's About/Settings: one
   short line "AGPL-3.0" with a link to the source (the GitHub repo). Include `LICENSE` in the bundle (`LICENSES/clad.txt`) and the Docker image.
4. **ocpsvg** states no licence: find its real licence (PyPI metadata, upstream repo, its LICENSE in sdist). If none, check whether Clad
   needs it at runtime (what imports it; build123d's SVG export?) and propose replacing or dropping it; report.
5. **Stable local port**: in local mode, `clad-local serve --port 0` reuses the port it had last time if it is free (remember it in the data
   dir), else picks a new one, so the web UI's localStorage survives restarts. The desktop app needs no change (it reads the ready file).
6. **Version**: bump the desktop app to `1.1.0` in `desktop/Cargo.toml` and `Cargo.lock` (bundle version follows it). Don't tag.
Checks: `actionlint` on the workflow if you can fetch its static binary into scratch (delete after); a dry run of the bundle build steps that
don't need CI (the source-collection script against the local archives in `~/clad/.pytest-tmp/local-mode/dist/` - don't rebuild the 500 MB
archives unless needed). Tests: Python `TMPDIR=~/clad/.pytest-tmp taskset -c 0-3 nice -n 10 .venv/bin/python -m pytest tests/<file>`,
Rust `cargo test --features test-server -j 4` in `desktop/`. **Each test may be run at most 20 times while working on this task (strict,
counted); if it still fails after 20 runs, stop and report.** Max 4 cores. Clean your build dirs (cargo target, toolchains) at the end.
Commit as `Koen-sys <178902807+Koen-sys@users.noreply.github.com>`. Report: files, what the release will contain (asset list + sizes),
the source list, ocpsvg result, what can only be verified by a real CI run.
