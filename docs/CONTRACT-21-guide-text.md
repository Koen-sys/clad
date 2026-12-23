# Proposed text for CLAUDE.md (contract 21)

## Renders (contract 21: still images and clips)
Photorealistic stills and video clips made on the server. **Only when the user asks for a picture, render, video or animation; never
unasked.**
- `clad render PROJECT [--part SLUG] [--view iso|front|back|left|right|top|bottom|AZ,EL] [--size 1600x1000|small|fullhd|4k]
  [--look light|dark|transparent] [--explode 0.6] [--cut x=20] [--quality draft|standard|high] [--wait] [-o FILE]`
  prints the file path, time and size. **Read the PNG** before handing it over. 1600x1000 of a large assembly takes about 13 s (draft,
  grainy), 25 s (standard, the default) or 90 s (high, no visible grain: use it for a picture the user will keep); it waits its turn
  behind simulations. The user has the same in the "..." menu > Render.
- Clips: `clad render PROJECT --clip spin|explode|motion|cut [--mates 43,51] [--together] [--seconds 4] [--fps 16] [--gif] --wait`
  (MP4, or GIF up to 640 px; light or dark; 960x600 by default). `spin` turntable; `explode` opens and closes (`--explode 0.6`);
  `motion` runs mates through their limits one after another (`--together`; default all mates with limits, so set `--limits`
  on sliders and hinges; springs placed with `--between` follow); `cut` passes a plane through (`--cut x`, `-z`, `x=20` = turns back there).
  A clip takes minutes (for 4 s at 960x600: 2 for `explode` and `cut`, 6 for `spin` and `motion`; full HD about 3 times that): say so before starting. It can not be checked by reading the MP4: look at the
  poster (`GET .../renders/{id}/poster`) and report the notes the CLI prints (spring outside its range, part cut without a face).
- `--cut x=20` also cuts a still (cut faces closed, in the part's colour; `-x` cuts the low side away).
- Hidden instances stay hidden. A spring shows at its installed length. Azimuth 0 = front, positive towards the right side.
- `clad render material PROJECT` shows how each part will look and why; `... PROJECT PART PRESET [--color "#RRGGBB"]` sets it
  (print, aluminium, steel, brass, rubber, glass, wood, black_plastic; `auto` removes the choice). Guesses come from names,
  so check this list first. Glass is slightly grainy.
- `clad render list PROJECT`, `clad render cancel PROJECT [ID]`.
- API: `/api/projects/{ref}/renders` (+ `/{id}`, `/{id}/cancel`, `/{id}/file`, `/{id}/poster`; a clip: body field `clip`), `/render-materials`, `/api/render-status`.
  A viewer camera can be passed as `view: {camera: {position, target, up, fov}}`.
- Code: `server/render/` (store, scene, clip, motion, cutter = the only manifold3d code, worker = the only LuxCore code, tone, encode,
  runner, routes, agent), tests `tests/test_render*.py`.
  Never import pyluxcore into the server or pytest process: its bundled libraries clash with scipy's (abort).
  Server config: `CLAD_RENDER_THREADS/MEM_MB/TIMEOUT/SAMPLES/KEPT/CHUNK_S`.
