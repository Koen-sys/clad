# Contract 18: springs and other compressible parts

User request (2026-12-21): "Add a way for the agent to account for springs. Like when they are compressed a specific part
might fit inside a much tighter space. The agent should account for this when building an assembly for example."

Example: project spring-nuts-leadscrew. A 12 x 50 mm spring sits between two nuts. Today it is a rigid 50 mm solid, so the
agent fastened the nuts 50 mm apart. Really the spring is squeezed and the assembly is much shorter.

## Model
A **flexible part** has a real shape for every length within a range. The agent sets this up; the UI gets no new controls.

### Part code (worker side, new module server/springs_runtime.py, injected like `library`)
1. `flex(free=50, min=9.6, max=None, rate=None)` returns the length to model NOW: `free` in a normal build, the requested length
   in a length build. The part code uses the returned value for its geometry. `max` defaults to `free` (compression spring);
   `max > free` allows extension springs. `rate` is N/mm, optional. Works for rubber feet, foam, bellows, wave springs, plungers.
   Call it at most once per part; validate 0 < min <= free <= max, all finite.
2. `compression_spring(od, wire, free, coils, ends="closed", G=79300, min=None, rate=None)` calls flex() and returns the solid.
   `coils` = total coils. ends: "closed" (closed end turns, unground), "ground" (closed and ground flat), "open".
   Solid length: closed wire*(coils+1), ground wire*coils, open wire*(coils+1). Active coils: closed/ground coils-2, open coils
   (raise a clear error when <= 0). rate = G*wire^4 / (8*D^3*active), D = od-wire (music wire default G in N/mm2).
   Reuse the helix (spline sweep with ramped pitch) of the spring part quoted at the end of this file. It must be a valid solid
   whose Z extent is the asked length within 0.05 mm at free length, half-way and close to solid (at solid, coils touch: keep a
   tiny gap so that the solid stays valid).
Convention: the part's axis is +Z, bottom seat at z = 0, top seat at z = length, centred on the Z axis.
The worker writes the spec to result.json stats: `stats.flex = {"free","min","max","rate"|null}`. It fails the build with a clear
message when the shape's Z extent does not match the length flex() returned (tolerance max(0.1, 1%)).
Length builds pass the length to the worker as an extra argument or a file in the build dir (the sandbox env stays closed).

### Length geometry (server, new module server/springs.py)
- `<version dir>/flex/<length with 2 decimals>/` holds the same artifacts as a version dir (part.brep, part.stl, mesh.json, geom.json),
  built by the normal sandboxed worker from the version's own part.py plus aux files and library BREPs (see ensure_brep in app.py
  and run_build), without the printability checks. Lengths are rounded to 0.01 mm. The free length uses the version dir itself.
  Keep at most 6 per version, plus every length in use; pruning a version removes them because they live in its dir.
- Lengths are clamped to [min, max] for the GEOMETRY only; the real gap is still reported.
- `ensure(vd, length)` builds synchronously (locked per dir, like ensure_brep). `provisional(vd, length)`: until the build is ready, use the
  free mesh with Z scaled by length/free, so that the viewer never waits. Queue the exact build in the background; when it is
  ready, open viewers must pick it up (use the existing project poll/event mechanism). A failed length build must not loop:
  remember the failure, keep the scaled shape, and report it.
- One helper returns the geometry dir of an INSTANCE, and every per-instance consumer uses it: instance_json bbox, insert_instance, run_check
  (incl. the _check_cache key), bodies(), step_spec(), the assembly measure route, sim/multibody + sim/runner (incl. geometry_key),
  thumbnails if they use instances. Check, exports, measure and sims use the EXACT geometry (ensure first), never the scaled one.
  Do not hold a DB write transaction open during a build.

### Instances
New nullable column `instances.flex` (JSON, additive idempotent migration). Modes:
- none (null): free length, today's behaviour.
- `{"mode":"length","length":L}`: fixed installed length.
- `{"mode":"between","a":{inst,conn},"b":{inst,conn}}`: the spring sits between two seats. Refs have the same syntax as mates and are parsed
  and stored with mates' connector code, so they survive rebuilds through the same re-find logic. Bottom goes to seat A's origin, the axis runs
  along seat A's Z (turned towards B when needed), length = distance to seat B along that axis. Transform and length are DERIVED: recomputed after anything
  moves or rebuilds instances (mates.resolve/write_results, drive incl. preview if cheap, after_build, patch/put/delete instance).
  Find all writers; one hook at each. A spring in this mode must not be positioned by mates or by `asm move` (409 with a helpful
  text), and may not be the seat of itself. Seats on other springs are refused.
  PUT assembly keeps ids; it must keep flex too. If a seat instance is deleted or its reference is lost: status `broken`, the spring stays put.
- Status per flexible instance: `ok`; `solid` (gap < min: it does NOT fit, tell by how much); `tight` (within 10% of the travel above min);
  `loose` (gap > max: rattles, tell the gap); `misaligned` (seat B is more than 0.5 mm off axis or 3 degrees from parallel); `broken`.
- instance_json gains, only for flexible parts: `flex: {free,min,max,rate,mode,length,gap,compression_mm,compression_pct,force_n|null,status,note}` and `geom_key`
  (changes when the shown shape changes: version, length, provisional or exact). `mesh` points to `/api/versions/{vid}/mesh?length=L`.

## Agent interface
- CLI: `clad spring PROJECT` lists the flexible parts and instances: free/min/max, installed length, compression, force, status.
  `clad spring PROJECT INST --length 22`, `--between A-REF B-REF`, `--force N` (length from the rate), `--free` (back to free).
  `clad spring PROJECT INST --fit GAP` changes nothing and answers whether it fits: length, compression, force, status.
  `clad asm` and `clad parts` show the length range in short form. PATCH route under /api/projects/{ref}/assembly/instances/{iid}/flex.
- Built-in designer: ONE tool `spring_set` (instance, length | between | force | free) plus flex data in the existing assembly/mate results.
- Writes are agent-only, like mates: logged-in users get 403 (server/auth.py). Users can still drag mated parts; springs follow.
- `clad asm check`: new list `springs` with every instance that is not ok. `solid`, `misaligned` and `broken` make the check fail; `tight` and
  `loose` are warnings. Seat contact must not be reported as interference.
- Guidance, in CLAUDE.md and (max 2 short bullets) the designer SYSTEM_PROMPT: model springs with compression_spring()/flex(), never as a rigid part; never
  size a housing or gap from the free length: decide the installed length (typically 20-70% of the travel, or from the force needed), check it at BOTH
  ends of the motion, leave radial clearance for the coils (they grow slightly when compressed), use `--between` so that it follows the assembly; bought springs: take free length,
  wire and coils from the datasheet, and say in chat when values are estimated.

## Viewer (web/)
loadAsmGeo and the rec comparison in renderAsm are keyed by version_id: key them by `geom_key ?? version_id` and load `inst.mesh`. asmSig must include geom_key. Selecting, commenting,
hover, section and lasso keep working on a compressed spring. Same for web/sim.js. No new buttons or panels. describe() of a whole flexible instance may add "32 of 50 mm".
Selection fingerprints for a compressed instance (app.py fingerprint_sels / fingerprint_foreign) keep using the version mesh ids: length builds of one source are expected to have the same
topology. When the face/edge/vertex counts differ from the free build, do not silently mis-map: record it, and return whole-part info plus the clicked point instead.

## Out of scope
Torsion springs, bending, solving positions from force balance, spring preload in simulations (when a study contains a compressed spring, add a plain note that
its preload force is not modelled), new UI, seeding the component library.

## Tests (tests/test_springs.py; keep builds few, reuse fixtures)
flex() free vs length build; compression_spring Z extents, validity and rate at free/mid/near-solid; bad specs give a readable build error; --length and --between; the length follows a slider
mate being driven and a seat part being rebuilt; all statuses; check: a housing that the free spring would pierce passes with the compressed spring, and fails with status solid when the gap is under min; STEP/STL export
and measure use the compressed shape; PUT assembly keeps flex; users get 403; deleting a seat gives broken; version pruning leaves no orphan; parts without flex are unchanged (no new keys).

## Existing spring code to reuse
```python
"""Compression spring Ø12 x 50, wire Ø0.8, 8.5 turns, closed flat ends."""
from math import cos, sin, pi
from build123d import *

OUTER_D, WIRE_D = 12.0, 0.8
FREE_LEN, TURNS = 50.0, 8.5
END_TURNS = 0.75        # closed turns at each end (pitch = wire Ø)
BLEND = 0.4             # turns over which the pitch ramps up
STEPS = 36              # spline points per turn

R = (OUTER_D - WIRE_D) / 2
RISE = FREE_LEN - WIRE_D


def ramp(u):
    """0 in the closed end turns, 1 in the active coils, smooth in between."""
    d = min(u, TURNS - u)
    s = min(max((d - (END_TURNS - BLEND / 2)) / BLEND, 0.0), 1.0)
    return s * s * (3 - 2 * s)


n = int(TURNS * STEPS)
du = TURNS / n
area = sum(ramp((i + 0.5) * du) for i in range(n)) * du
extra = (RISE - WIRE_D * TURNS) / area      # added pitch in the active coils
z = WIRE_D / 2
pts = []
for i in range(n + 1):
    a = 2 * pi * i * du
    pts.append(Vector(R * cos(a), R * sin(a), z))
    z += (WIRE_D + extra * ramp((i + 0.5) * du)) * du

path = Spline(*pts)
profile = Plane(origin=path @ 0, z_dir=path % 0) * Circle(WIRE_D / 2)
part = sweep(profile, path=path, is_frenet=True)
part = Pos(0, 0, -part.bounding_box().min.Z) * part
```
