# RESEARCH brief: which codebase/runtime should Clad run on, to ship both as a Docker container AND a local desktop app

Requested by the user 2026-12-29. Read-only research: **do not change any Clad code, config, service or data.** Output is one report.

## Context
- Clad today: FastAPI/uvicorn server (`~/clad/server`, ~36k lines Python), web UI (`~/clad/web`, ~97k lines JS, three.js),
  `bin/clad` CLI, MCP server (`server/mcp_server.py`), Rust desktop launcher (`~/clad/desktop`, a thin client that opens a
  Chromium app window on a server). Docs: `~/clad/README.md`, `~/clad/CLAUDE.md`, `~/clad/docs/CONTRACT-*.md`.
- Dependencies (requirements.txt): build123d (OCCT via OCP), gmsh + CalculiX (sims), pyluxcore (renders), manifold3d, trimesh,
  numpy/scipy, Bambu Studio headless slicer (`slicer/`, `tools/install_slicer.sh`), imageio-ffmpeg, paho-mqtt (printer), mcp, cryptography.
- Parts are **user/agent-written build123d Python** (`part.py`), run in a sandbox (`server/sandbox.py`: Landlock, seccomp, cgroups).
  Whatever the server language, part code stays build123d Python unless you find a strong reason; say what that implies.
- The user's goal: desktop app asks "Local" or "Web". Web = log in to a remote Clad server (hard work done there). Local = the
  server runs bundled on the user's own PC (Linux + Windows). Same server also ships as a Docker container. The user suggests
  Rust ("a lot faster") and wants to know what is efficient to ship both ways.

## Questions to answer (with evidence)
1. **Where does time and memory actually go today?** Measure on this VM (do not overload: `taskset -c 0-3 nice`, see
   memory note "Clad test load"; use `TMPDIR=~/clad/.pytest-tmp` for temp files, /tmp is a small RAM disk):
   request latency of common API routes (curl timing against the running :8801 with the service token, read-only GETs only),
   a part build (`clad build` is a write: instead time the sandboxed build of an existing part.py through
   `server/sandbox.py` in a throwaway dir, or time `python part.py` with build123d directly), mesh/tessellation time, server
   RSS, idle CPU. Identify what is Python-overhead vs native kernel (OCCT, gmsh, ccx, LuxCore, slicer).
   Conclusion needed: how much would a Rust server actually save, for the things the user waits on?
2. **Options**, compared on speed, memory, install size, Windows+Linux support, Docker image size, rewrite effort (person-weeks
   for an agent team), risk, and keeping build123d part code:
   a. Keep Python server, ship it properly: python-build-standalone / uv-managed venv / PyInstaller / Nuitka inside a Tauri or the
      existing Rust launcher; Docker as today.
   b. Hybrid: Rust (axum) server for HTTP, auth, DB, websockets, file serving, MCP; Python worker pool only for build123d builds,
      sims, renders (process boundary already exists via the sandbox).
   c. Full Rust incl. CAD: OCCT bindings from Rust (opencascade-rs / occt-sys), Truck, Fornjot; is replacing build123d realistic?
   d. Anything else worth it (e.g. Go server, Tauri + WebView instead of Chromium app mode, wasm OCCT in the browser for local).
   Check current state of the relevant projects on the web (maintenance, Windows support, licences) and cite sources.
3. **Sandbox on Windows**: Landlock/seccomp/cgroups are Linux-only. What would a local Windows build use (Job Objects, AppContainer,
   WSL2, a Linux VM, Docker Desktop)? This affects every option.
4. **Packaging sizes**: estimate install size of the local app per option (OCCT + Python + gmsh + ccx + LuxCore + slicer), and
   the Docker image size today vs option (check `Dockerfile`; do not build images, estimate from wheels/site-packages sizes on disk).
5. **Recommendation**: one option, with a staged plan (what first, what can stay), and what the Claude bridge in the desktop app
   (starting the user's own Claude Code per project, connected to the server through the app's login) needs from that choice.

## Report
Write `~/clad/docs/RESEARCH-runtime-report.md`: max ~2 pages + tables; plain language; a before/after or measured table for
question 1; a comparison table for question 2; sources as links. No code changes.
Test-run limit: each measurement script or test may be run at most 20 times (strict, counted); stop and report if something fails.
Read `~/brain/Knowledge/Optimization rules.md` first (measure before optimizing, report both numbers).
