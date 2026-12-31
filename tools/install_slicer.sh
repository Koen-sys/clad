#!/usr/bin/env bash
# Install the pinned Bambu Studio (headless slicing for the Print window). No sudo, nothing outside TARGET.
#   tools/install_slicer.sh [--all-libs] [TARGET]      (default TARGET: <clad>/slicer)
#   --all-libs        also copy the system libraries (not glibc), to carry the slicer into another image (Dockerfile)
#   CLAD_SLICER_CACHE directory that already has dl/bs.AppImage and/or libs/usr/lib/... (no download then)
#   CLAD_SLICER_LIBDIRS further library directories to take shared libraries from (colon separated)
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
VERSION=02.09.02.65
URL=https://github.com/bambulab/BambuStudio/releases/download/v$VERSION/BambuStudio_ubuntu24.04-v$VERSION-20261208142859.AppImage
SHA=7a94fed5e851157dd6ec18877a7657dd6d6407284c592736d3144555ed5bc04c
PKGS="libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libcairo-gobject2 libcairo2 libdatrie1 libegl1 libenchant-2-2 libepoxy0
libfontconfig1 libfribidi0 libgdk-pixbuf-2.0-0 libgraphite2-3 libgstreamer-gl1.0-0 libgstreamer-plugins-base1.0-0 libgtk-3-0t64
libharfbuzz-icu0 libharfbuzz0b libhwy1t64 libhyphen0 libjavascriptcoregtk-4.1-0 libjpeg-turbo8 libjxl0.11 liblcms2-2 liborc-0.4-0t64
libpango-1.0-0 libpangocairo-1.0-0 libpangoft2-1.0-0 libpixman-1-0 libsecret-1-0 libsharpyuv0 libsoup-3.0-0 libthai0 libwayland-cursor0
libwayland-egl1 libwayland-server0 libwebkit2gtk-4.1-0 libwebp7 libwebpdemux2 libwebpmux3 libxcb-render0 libxcomposite1 libxcursor1
libxdamage1 libxfixes3 libxi6 libxinerama1 libxrandr2 libxrender1 libxslt1.1 libgl1 libglx0 libglvnd0 libx11-6 libxau6 libxdmcp6 libxcb1"

ALL=0
if [ "${1:-}" = "--all-libs" ]; then ALL=1; shift; fi
TARGET=$(mkdir -p "${1:-$ROOT/slicer}" && cd "${1:-$ROOT/slicer}" && pwd)
CACHE=${CLAD_SLICER_CACHE:-}
WORK=$TARGET/.install
rm -rf "$WORK" "$TARGET/app" "$TARGET/libs" "$TARGET/VERSION"
mkdir -p "$WORK" "$TARGET/libs"
trap 'rm -rf "$WORK"' EXIT

if [ -n "$CACHE" ] && [ -f "$CACHE/dl/bs.AppImage" ]; then
  APP=$CACHE/dl/bs.AppImage
else
  APP=$WORK/bs.AppImage
  echo "downloading $URL"
  if command -v curl >/dev/null; then curl -fL --retry 3 -o "$APP" "$URL"; else
    python3 -c 'import sys,urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$URL" "$APP"; fi
fi
echo "$SHA  $APP" | sha256sum -c - >/dev/null || { echo "checksum of $APP does not match" >&2; exit 1; }
cp "$APP" "$WORK/x.AppImage"; chmod +x "$WORK/x.AppImage"
(cd "$WORK" && ./x.AppImage --appimage-extract >/dev/null)
mv "$WORK/squashfs-root" "$TARGET/app"
chmod -R a+rX "$TARGET/app"   # the AppImage unpacks folders as 0700: the server's user (not the owner, Docker) could not enter them
# GUI-only resources (error texts, translations, pictures, web pages): not read when slicing
rm -rf "$TARGET"/app/resources/{hms,i18n,images,web,tooltip}

BIN=$TARGET/app/bin
[ -x "$BIN/bambu-studio" ] || { echo "no bambu-studio binary in the AppImage" >&2; exit 1; }

POOL=""
add_pool() { local d; for d in "$1" "$1/pulseaudio"; do [ -d "$d" ] && POOL="$POOL${POOL:+:}$d"; done; return 0; }
[ -n "$CACHE" ] && add_pool "$CACHE/libs/usr/lib/x86_64-linux-gnu"
IFS=: read -ra EXTRA <<< "${CLAD_SLICER_LIBDIRS:-}"
for d in "${EXTRA[@]}"; do [ -n "$d" ] && add_pool "$d"; done

missing() { LD_LIBRARY_PATH="$BIN:$TARGET/libs:$POOL" ldd "$BIN/bambu-studio" | awk '/not found/ {print $1}' | sort -u; }

if [ -n "$(missing)" ]; then
  echo "fetching the libraries the slicer needs (apt-get download, no sudo)"
  mkdir -p "$WORK/debs" "$WORK/root"
  (cd "$WORK/debs" && for p in $PKGS; do apt-get download "$p" >/dev/null 2>&1 || echo "  not available: $p"; done)
  for f in "$WORK"/debs/*.deb; do [ -e "$f" ] && dpkg-deb -x "$f" "$WORK/root"; done
  add_pool "$WORK/root/usr/lib/x86_64-linux-gnu"
fi

# the closure: everything resolved from the pool (with --all-libs: everything but glibc) goes into TARGET/libs
GLIBC='^(ld-linux.*|libc|libm|libdl|librt|libpthread|libresolv)\.so'
LD_LIBRARY_PATH="$BIN:$POOL" ldd "$BIN/bambu-studio" "$BIN"/*.so* 2>/dev/null | awk '$2=="=>" && $3 ~ /^\// {print $1, $3}' | sort -u |
while read -r name path; do
  case "$path" in "$BIN"/*) continue ;; esac
  if [[ "$name" =~ $GLIBC ]]; then continue; fi
  if [ $ALL = 0 ]; then
    inpool=0; IFS=: read -ra P <<< "$POOL"
    for d in "${P[@]}"; do [[ "$path" == "$d"/* ]] && inpool=1; done
    [ $inpool = 1 ] || continue
  fi
  cp -L "$path" "$TARGET/libs/$name"
done
POOL=""
if [ -n "$(missing)" ]; then echo "still missing: $(missing | tr '\n' ' ')" >&2; exit 1; fi
rm -rf "$WORK"
echo "$VERSION" > "$TARGET/VERSION"
echo "Bambu Studio $VERSION installed in $TARGET ($(du -sh "$TARGET" 2>/dev/null | cut -f1))"
