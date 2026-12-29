#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Builds the runtime of local mode (contract 41): clad-local-<version>-linux-x86_64.tar.zst and the optional packs
# clad-pack-{sim,render,print}-<version>-linux-x86_64.tar.zst. No sudo. Needs curl, uv, zstd (else xz), tar, ldd, dpkg-deb.
#
#   tools/build_local_bundle.sh [--version V] [--out DIR] [--work DIR] [--packs sim,render,print|none] [--only-packs]
#
# Defaults: version from desktop/Cargo.toml, out dist/, work <out>/../build, all packs.
#   CLAD_CCX_ENV    a conda environment with bin/ccx (default: made from the pinned packages in tools/local/ccx-lock.txt)
#   The packs' system libraries are Ubuntu 24.04 packages (CLAD_UBUNTU_MIRROR, default archive.ubuntu.com), so that they
#   run on older systems than the one that builds.
#   UV              the uv program
# The release manifest is signed by whoever publishes (desktop/sign.sh); this script never touches a key.
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
exec python3 -I "$dir/local/build.py" "$@"
