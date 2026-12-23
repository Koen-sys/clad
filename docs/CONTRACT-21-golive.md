# Going live with renders (contract 21)

Branch `renders` in `~/clad-render`, on top of `00db281` of `~/clad-next`. That base has to go live first or together with it.

1. **Backup** `data/clad.db`. The change only adds two tables (`renders`, `render_materials`) and an index; existing tables are not altered.
2. **Packages** in the live environment (about 340 MB on disk; the server starts without them, renders then say what to install):
   - `uv pip install --python .venv/bin/python -r requirements.txt` (unchanged by this contract, but the live environment does not have
     `manifold3d` from the base yet; cut planes need it)
   - `uv pip install --python .venv/bin/python --no-deps -r requirements-render.txt` (`pyluxcore` 2.11.2, `imageio-ffmpeg` 0.8.2)
3. **Restart** the service. No new settings are needed. Optional: `CLAD_RENDER_THREADS` 4, `CLAD_RENDER_MEM_MB` 2048, `CLAD_RENDER_TIMEOUT` 600,
   `CLAD_RENDER_SAMPLES` 24, `CLAD_RENDER_KEPT` 20 per project, `CLAD_RENDER_CHUNK_S` 60.
4. **Check**: `clad render desktop-cnc --quality draft -o /tmp/x.png` (about 15 s), then "..." menu > Render in the browser.
5. **CLAUDE.md**: add the text of `docs/CONTRACT-21-guide-text.md`.

**Existing files changed**: `bin/clad`, `server/app.py`, `server/projectdelete.py`, `server/sandbox.py` (one optional argument), `web/index.html` (one
script tag), Dockerfile, docker-compose.yml, README.md. Everything else is new.
**Way back**: put the old code back and restart. The two tables and the render files may stay.
**Load**: one heavy job at a time, shared with simulations and generative runs; 4 threads, about 1 GB (4K: 1.9 GB). A video hands over its turn
about every minute.
**Disk**: a still is 1 to 2 MB, a video 0.3 to 1 MB; the newest 20 per project are kept. Working files are removed afterwards.
**Docker**: the Dockerfile installs both packages and the compose file has the settings; the image needs no GPU. It has NOT been built (no Docker here).
**Licences**: LuxCore Apache 2.0. The ffmpeg program in imageio-ffmpeg is a GPL build that Clad only runs; an image passed on to others contains it.

## Known limits
Not tested: hinges in a video, a GIF playing in the window, smoothness of the preview on a real computer, a real LuxCore crash (simulated only),
a full HD turntable (expected: about 18 minutes). A second video waits until the first is finished. Glass is slightly grainy.

## Later, as a proposal: tools for the designer and MCP
`render_create` (view, look, quality, optional clip; answers at once with an id and the expected time) and `render_get` (state; the picture or poster when
finished). Only on the user's request, and at most one waiting render per project. Not built.
