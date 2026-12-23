#!/bin/sh
# Run a browser test (tests/browser_*.py) with a Playwright Python and a Chromium that live outside the project venv.
#
#   CLAD_BROWSERS=<dir> [CLAD_PW_PYTHON=<python>] [FONTCONFIG_FILE=<fonts.conf>] CLAD_URL=... CLAD_DATA=... tests/pw.sh tests/browser_gen.py
#
# CLAD_BROWSERS    the Playwright browsers dir (holds chromium_headless_shell-<n>/); install with
#                  `PLAYWRIGHT_BROWSERS_PATH=<dir> <python> -m playwright install chromium`. If the machine lacks system libraries
#                  (libnspr4 and friends), unpack them into <dir>/root/ and they are picked up from there.
# CLAD_PW_PYTHON   a Python that has the `playwright` package (default: python3). Do not install it into the project venv.
# FONTCONFIG_FILE  only needed on a machine without system fonts.
: "${CLAD_BROWSERS:?set CLAD_BROWSERS to the Playwright browsers directory (see the comment in tests/pw.sh)}"
export PLAYWRIGHT_BROWSERS_PATH="$CLAD_BROWSERS"
lib="$CLAD_BROWSERS/root/usr/lib/x86_64-linux-gnu"
[ -d "$lib" ] && export LD_LIBRARY_PATH="$lib"
exec "${CLAD_PW_PYTHON:-python3}" "$@"
