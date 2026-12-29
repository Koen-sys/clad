# Which runtime should Clad use (Docker and local desktop app)?

Research, 2026-12-29. Nothing in Clad was changed.

## Recommendation
**Keep the Python server and ship it as it is (option a). Do not rewrite in Rust.** Ship one code base as (1) the Docker image and (2) a bundled Python runtime started by the existing Rust launcher. Get speed from two Python fixes. A Rust server would not make builds, simulations, renders or slicing faster.

## 1. Where time and memory go today (measured)
VM: Ryzen 7600X, measurements pinned to 4 cores with `nice`. Real data: `desktop-cnc` (97 parts, 161 instances).

| What | Measured | Where the time is |
|---|---|---|
| Static files, healthz, presence | 0.4-0.5 ms | not an issue |
| All 93 assembly meshes (14.7 MB), one after another | 0.12 s | sending files |
| Project list / project / assembly / parts | 54 / 42 / 55 / 22 ms (median of 10) | Python and SQLite; about one CPU-busy core for the whole time |
| Chat, unpaged, 933 messages | 32 ms | one query per message |
| Build history (44 real builds) | median 1.6 s, p90 10.4 s, max 32 s | |
| Build that fails at once (only start-up and `import build123d`) | 0.95 s (3 runs) | Python imports |
| `import build123d` alone / bare Python | 890 ms, 298 MB / 10 ms, 10 MB (median of 5) | |
| Fork from an already imported process + trivial solid | 10-14 ms (5 runs) | |
| Sandboxed build, 36 / 340 / 720 faces (3 runs each) | 1.4 / 7.4 / 6.3 s | see below |
| Profile, 340-face part (8.2 s) | 5.4 s in one OCCT boolean call | native |
| Profile, 720-face part (7.3 s) | 3.3 s in OCCT booleans | native |
| Simulations (35 real runs) | median 71 s, max 122 s; solve is most of it | ccx, gmsh (native) |
| Renders (31 stills) | median 25 s, p90 84 s; sampling about 90% | LuxCore (native) |
| Print jobs (12 ready) | 1 s to 23 min | Bambu Studio (native, time includes the whole job) |
| Server memory | 300 MB (250 MB private), peak 343 MB; 142 MB right after import | |
| Server idle CPU | 1.7% of one core over 30 s | |

**What a Rust server would save (estimate, not measured):**
- Project routes: perhaps 20-50 ms per request. Much of that can also be had in Python: one project request runs 635 SQL statements (about 30 ms when called directly).
- Server memory: roughly 250 MB.
- Builds, sims, renders, prints, mesh loading: nothing. `part.py` stays Python, so each build still needs Python and OCCT.

**Cheaper gains:**
1. **Spare build worker.** Keep one process that has already imported build123d, give it one job, then start the next. Small builds should drop from about 1.4 s to about 0.7 s, and the median real build from 1.6 s to about 1 s (estimate). It works on Windows too (no fork needed). It costs about 300 MB while waiting, so stop it after some idle time. The sandbox has to be applied for a job folder known at start; this is not prototyped.
2. **Batch the SQL** in `project_json` and `message_json`. Worth maybe 10-30 ms per request (estimate).

## 2. Options
Person-weeks are my judgement for an agent team, including tests. They are not measured.

| Option | Speed | Memory | Local install | Windows + Linux | Effort | Risk | Keeps build123d parts |
|---|---|---|---|---|---|---|---|
| **a. Python server, bundled** | as today; builds faster with a spare worker | 300 MB server | about 1.6 GB | yes; all wheels exist for Windows | Linux 1-2; Windows +4-6 (or +1-2 with WSL2) | low-medium (Windows sandbox) | yes |
| b. Rust (axum) server + Python workers | pages somewhat faster | about 50 MB server + workers | about the same (saves tens of MB) | same Windows work as a | a + 10-16 | high: auth, OAuth, MCP, mates, anchoring, 36k lines redone; many server parts use numpy/scipy | yes |
| c. All Rust including CAD | OCCT is the same speed | lower | smaller | unproven | 40-80+ | very high | **no** |
| d1. Go server + Python workers | like b | like b | like b | like b | like b | like b, no benefit over it | yes |
| d2. Tauri window instead of Chromium app mode | same | maybe lower | similar | Linux WebKitGTK has WebGL problems | 1-2 | medium | yes |
| d3. OCCT as wasm in the browser | slower than native | in the browser | small | yes | very large | very high | no (parts are Python) |

**Why not c:**
- [opencascade-rs](https://github.com/bschwind/opencascade-rs) calls itself a major work in progress (LGPL-2.1). A [Windows/MSVC build fix](https://github.com/bschwind/opencascade-rs/pull/234) was merged in 2026.
- [Fornjot](https://github.com/hannobraun/fornjot) is no longer developed.
- [Truck](https://github.com/ricosjp/truck) is active (Apache-2.0) and lists boolean operations, but I found no evidence that it could replace OCCT for Clad's parts (fillets, STEP).
- Every existing part is build123d Python. Replacing it means rewriting all parts and the Designer's instructions.

**Why not d2:** Tauri's own [Linux graphics guide](https://v2.tauri.app/develop/debug/linux-graphics/) warns that WebGL can silently become slow there. Clad is mostly WebGL. Keep the current launcher.

## 3. Sandbox on Windows
Landlock, seccomp and cgroups do not exist there.

| Way | Verdict |
|---|---|
| **Native: AppContainer + [Job Object](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)** | Target. [AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation) blocks network and files; the Job Object limits memory, CPU and process count. It suits a narrow job such as a build ([OpenAI rejected it](https://openai.com/index/building-codex-windows-sandbox/) only for open-ended developer tools). Needs a prototype: Python and OCCT under AppContainer. |
| WSL2 running the Linux build | Fastest first step, sandbox unchanged. The user must enable WSL2 (admin, reboot). |
| Docker Desktop | Works with today's image; heavy to ask of a desktop user. |
| Own Linux VM | Too large. |
| No sandbox | Not advised: projects and STEP files can come from others. |

Also needed for native Windows: `app.py` imports `resource` (Linux only), process-group kills, the ccx path ([conda-forge has a win-64 CalculiX 2.24](https://anaconda.org/conda-forge/calculix)), and the slicer ([Windows Bambu Studio](https://github.com/bambulab/BambuStudio/releases); its [command line](https://github.com/bambulab/BambuStudio/wiki/Command-Line-Usage) on Windows is untested here and is a risk).

## 4. Sizes
Measured on disk; "download" is zstd level 3.

| Piece | Installed | Download |
|---|---|---|
| Core: Python (about 80 MB, assumed), OCCT binding (196), numpy/scipy (174), build123d extras (190), rest | about 790 MB | about 290 MB |
| Renders: LuxCore + ffmpeg | 315 MB | 147 MB |
| Simulation: gmsh + CalculiX | 161 MB | 57 MB |
| Printing: Bambu Studio and its libraries | 371 MB | 144 MB |
| **Local app, everything** | **about 1.6 GB** | **about 0.65 GB** |

- Today's `.venv` is 1170 MB and includes test tools and an unused `anthropic` package (42 MB).
- Windows sizes will differ (the Bambu Studio installer alone is 402 MB).
- Ship renders, simulation and printing as packs downloaded on first use: the first download is then about 290 MB.
- **Docker image today: about 1.9 GB** (not built, estimated): base about 125 MB, system packages up to about 320 MB (Mesa/LLVM about 180), Python packages about 1.1 GB, slicer 371 MB. Options b and d1 change this by less than 5%. A Rust or Go server still needs the same Python CAD layer.

**Packaging method:** a relocatable Python from [python-build-standalone](https://astral.sh/blog/python-build-standalone) with packages installed by `uv` from a locked list. Not PyInstaller or Nuitka: the sandbox starts `python -m ...` and parts import freely, which a frozen program makes fragile (judgement, not tested).

**Licences (check before publishing bundles; not legal advice):** OCCT LGPL-2.1, LuxCore Apache-2.0, CalculiX and the ffmpeg build GPL, the gmsh wheel says AGPLv3+, Bambu Studio AGPL-3.0. The Clad folder has no LICENSE file. Separate downloaded packs help, but gmsh is imported as a library.

## 5. Plan
1. **Faster today:** spare build worker, batched SQL. Measure with the same builds and routes.
2. **Local on Linux:** bundle runtime + server; the launcher asks "Local" or "Web". Local starts the server on 127.0.0.1 with `CLAD_TRUST_LOOPBACK=0` and a token, and stops it on close. So the launcher stays running, unlike today.
3. **Claude bridge** (below). It works with Web mode and Linux local mode, so it can come before Windows.
4. **Windows:** first try the AppContainer prototype (about 1 week). If it fails, use WSL2.
5. **Optional packs** and a smaller Docker image (drop test-only and unused packages).

### What the Claude bridge needs
- **From the runtime:** only the existing `/mcp` endpoint and OAuth. Option a keeps them; b would mean rewriting them.
- **Claude Code:** installed and signed in by the user ([Windows is supported](https://code.claude.com/docs/en/setup)). Do not bundle it.
- **Terms, please read before building** ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)): apps may not offer Claude.ai login or handle users' Claude credentials; a user signing in to the unmodified Claude Code with their own plan is allowed. The same page says "preinstalling or running Claude Code in your products or services" requires agreeing to Anthropic's Commercial Terms. A launcher that starts Claude Code may fall under that. Ask Anthropic if unsure. Keep the name "Designer"; do not use Claude branding for the feature.
- **Starting it** ([CLI flags](https://code.claude.com/docs/en/cli-reference)): one folder and session per project; `claude -p` with `--input-format stream-json --output-format stream-json`, `--session-id` / `--resume`, `--mcp-config` + `--strict-mcp-config`, `--tools ""` (no shell or file access on the user's PC) and `--allowedTools "mcp__clad__*"`. Comments from others are untrusted text, so keep it that narrow.
- **Sign-in:** reuse the browser OAuth (one click, once). It needs `localhost` or HTTPS, so a Web-mode server must use HTTPS.
- **Trigger:** the web page cannot start programs. The launcher keeps a connection to the server (or a local endpoint with a secret) and starts or resumes Claude when a message arrives. That needs a small new server endpoint and token. It is cheaper in tokens than letting Claude wait in a loop.
- **Parity:** add MCP tools for renders, print review and STEP import (including file upload).

## Assumptions and limits
- "Windows" means x64 Windows 10/11. Nothing was run on Windows.
- Request times are on localhost. The VM has no GPU; browser drawing was not measured.
- Builds ran through `server/sandbox.py` on copies (the database and small files copied to `~/clad/.pytest-tmp`, removed afterwards). The first pick of a "large" part failed because of my script (a library part, then without its STEP file); I changed the pick. No measurement ran more than 20 times.
- No performance impact on Clad from this research: no code changed.
