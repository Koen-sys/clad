"""Sandboxed interference check of an assembly (OpenCascade booleans never run in the server process).

Server side: asmcheck.run(items, pairs, ...) writes a spec, starts `python -m server.asmcheck <spec>` through
sandbox.run (cgroup MemoryMax = CLAD_CHECK_MEM_MB, default 2048; timeout CLAD_CHECK_TIMEOUT s, default 300) and
parses the worker's stdout lines:
    @@pair <done> <total>       progress, after every candidate pair
    @@hit {json}                one interference (or a per-pair error entry)
    @@done                      the worker finished normally
A worker killed for memory or time leaves no @@done: the caller gets the hits found so far plus an error text.

Worker side: loads every part's BREP once, places an instance only when a candidate pair needs it, intersects the
pairs one at a time and frees the shapes in between.
"""
import gc
import json
import os
import sys
import tempfile
from pathlib import Path

MEM_MB = int(os.environ.get("CLAD_CHECK_MEM_MB", "2048"))
TIMEOUT = int(os.environ.get("CLAD_CHECK_TIMEOUT", "300"))
BBOX_TOL = 0.01          # mm: bbox overlap at or below this on any axis = not a candidate pair
MIN_VOL = 1.0            # mm3: smaller overlaps count as touching


def candidate_pairs(items, tol=BBOX_TOL):
    """Index pairs (a, b), a < b, whose world bboxes overlap by more than tol on every axis."""
    out = []
    for a in range(len(items)):
        A = items[a]["bbox"]
        for b in range(a + 1, len(items)):
            B = items[b]["bbox"]
            if all(min(A["max"][k], B["max"][k]) - max(A["min"][k], B["min"][k]) > tol for k in range(3)):
                out.append((a, b))
    return out


class Outcome:
    def __init__(self):
        self.hits, self.done, self.total, self.error, self.kind = [], 0, 0, None, None


def run(items, pairs, scratch_root=None, mem_mb=None, timeout=None, on_progress=None):
    """items: [{id, name, brep, matrix(4x4 lists), bbox}]; pairs: [(a, b)] indexes into items. -> Outcome."""
    from . import sandbox
    mem_mb, timeout = mem_mb or MEM_MB, timeout or TIMEOUT
    out = Outcome()
    out.total = len(pairs)
    with tempfile.TemporaryDirectory(prefix="clad-check-", dir=scratch_root) as td:
        spec = Path(td) / "spec.json"
        spec.write_text(json.dumps({"items": items, "pairs": pairs, "min_vol": MIN_VOL}))

        def on_line(line):
            if line.startswith("@@pair "):
                try:
                    out.done = int(line.split()[1])
                except (ValueError, IndexError):
                    return
                if on_progress:
                    on_progress(out.done, out.total)
            elif line.startswith("@@hit "):
                try:
                    out.hits.append(json.loads(line[6:]))
                except ValueError:
                    pass
            elif line.startswith("@@done"):
                out.kind = "done"
        proc = sandbox.run(["server.asmcheck", str(spec)], rw_dir=td, timeout=timeout, mem_mb=mem_mb,
                           ro_paths=[os.path.dirname(i["brep"]) for i in items], on_line=on_line)
    if out.kind == "done":
        return out
    n = f"{out.done} of {out.total} pairs done"
    err = (proc.stderr or "")[-300:].strip()
    if proc.sandbox_error:
        out.kind, out.error = "error", proc.sandbox_error
    elif proc.timed_out:
        out.kind = "timeout"
        out.error = (f"check timed out after {timeout} s: {n}. Raise CLAD_CHECK_TIMEOUT or check fewer instances "
                     "(hide or remove ones you do not need).")
    elif "MemoryError" in err or "bad_alloc" in err or "nanobind error" in err:
        out.kind = "memory"
        out.error = (f"check ran out of memory (limit {mem_mb} MB): {n}. Raise CLAD_CHECK_MEM_MB, or try again with "
                     "fewer or simpler instances.")
    elif proc.returncode in (-9, -6, 137, 134):
        out.kind = "memory"                   # killed: most likely the cgroup memory cap, but not certain
        out.error = (f"check worker was killed (exit {proc.returncode}), most likely by the memory limit ({mem_mb} MB): {n}. "
                     "Try again; if it repeats, raise CLAD_CHECK_MEM_MB or check fewer or simpler instances.")
    else:
        out.kind, out.error = "error", f"check worker failed (exit {proc.returncode}): {n}. {err}"
    return out


# ---------------------------------------------------------------- worker
def _emit(prefix, obj=None):
    print(prefix + (" " + json.dumps(obj, separators=(",", ":")) if obj is not None else ""), flush=True)


def _main(spec_path):
    from build123d import Matrix, import_brep
    gc.collect()
    gc.freeze()          # the CAD imports never become garbage: keeping them out of the per-pair collect halves the run
    spec = json.loads(Path(spec_path).read_text())
    items, pairs, min_vol = spec["items"], spec["pairs"], spec.get("min_vol", MIN_VOL)
    parts, placed = {}, {}

    def part(path):
        if path not in parts:                          # each BREP is read once per worker
            parts[path] = import_brep(path)
        return parts[path]

    def world(i, keep):
        if i in placed:
            return placed[i]
        shape = part(items[i]["brep"]).transform_shape(Matrix(items[i]["matrix"]))
        if keep:                                       # only the current "a" is kept; every "b" is placed and freed
            placed.clear()
            placed[i] = shape
        return shape

    total = len(pairs)
    for n, (a, b) in enumerate(pairs, 1):
        A, B = items[a], items[b]
        try:
            sb = world(b, False)
            inter = world(a, True) & sb
            vol = float(inter.volume)
            if vol >= min_vol:
                bb = inter.bounding_box()
                _emit("@@hit", {"a": A["id"], "b": B["id"], "a_name": A["name"], "b_name": B["name"],
                                "volume_mm3": round(vol, 2),
                                "bbox": {"min": [round(bb.min.X, 3), round(bb.min.Y, 3), round(bb.min.Z, 3)],
                                         "max": [round(bb.max.X, 3), round(bb.max.Y, 3), round(bb.max.Z, 3)]}})
            del inter, sb
        except Exception as ex:
            lo = [max(A["bbox"]["min"][k], B["bbox"]["min"][k]) for k in range(3)]
            hi = [min(A["bbox"]["max"][k], B["bbox"]["max"][k]) for k in range(3)]
            _emit("@@hit", {"a": A["id"], "b": B["id"], "a_name": A["name"], "b_name": B["name"], "volume_mm3": None,
                            "bbox": {"min": lo, "max": hi}, "error": str(ex)[:120]})
        gc.collect()
        _emit(f"@@pair {n} {total}")
    gc.unfreeze()        # or nanobind reports them as leaked at exit
    _emit("@@done")


if __name__ == "__main__" and len(sys.argv) > 1:
    _main(sys.argv[1])
