"""Project thumbnails: an isometric render of the whole assembly (or the single part), made server-side.

The cards on the home page show data/projects/<id>/thumb.png. It is rendered headlessly (numpy + Pillow, the same
renderer and the same Iso direction as library_thumb / the viewer's Iso button) in a subprocess, in the background, whenever the
signature of what is shown (visible instances + their latest version ids + matrices, or the single part's latest version)
differs from the stored thumb.sig. Nobody has to open the project.

usage (subprocess): python -m server.projthumb <job.json> <out.png>
"""
import hashlib
import itertools
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger("clad.projthumb")
_running = {}                  # project dir -> epoch of the render in progress
_epochs = {}                   # project dir -> how often it was deleted: older renders are dropped
_renders = itertools.count()   # names the temp files of one render
_lock = threading.Lock()


def signature(items):
    """items: [(version_id, 4x4 matrix rows)] -> hex digest."""
    return hashlib.sha1(json.dumps([[v, m] for v, m in items], sort_keys=True).encode()).hexdigest()[:16]


def current(proj_dir, sig):
    d = Path(proj_dir)
    try:
        return (d / "thumb.png").is_file() and (d / "thumb.sig").read_text().strip() == sig
    except OSError:
        return False


def forget(proj_dir):
    """The project is being deleted (ids and paths are reused). Never waits for a render."""
    key = str(proj_dir)
    with _lock:
        _epochs[key] = _epochs.get(key, 0) + 1
        _running.pop(key, None)


def schedule(proj_dir, sig, jobs):
    """jobs: [(version_dir, matrix)]. Starts one background render per project at a time; returns immediately."""
    key = str(proj_dir)
    with _lock:
        if key in _running or not jobs or not Path(proj_dir).is_dir():
            return
        epoch = _running[key] = _epochs.get(key, 0)
    threading.Thread(target=_run, args=(Path(proj_dir), sig, jobs, epoch), daemon=True).start()


def _run(d, sig, jobs, epoch):
    key, n = str(d), next(_renders)
    job, tmp = d / f"thumb.job.{n}.json", d / f"thumb.tmp.{n}.png"
    try:
        job.write_text(json.dumps([[str(v), m] for v, m in jobs]))
        r = subprocess.run([sys.executable, "-m", "server.projthumb", str(job), str(tmp)], timeout=180,
                           capture_output=True, cwd=str(Path(__file__).resolve().parent.parent))
        with _lock:                    # no deletion between the check and the replace
            if _epochs.get(key, 0) != epoch:
                return
            if r.returncode == 0 and tmp.is_file():
                tmp.replace(d / "thumb.png")
                (d / "thumb.sig").write_text(sig)
            else:
                log.warning("project thumbnail failed: %s", r.stderr.decode(errors="replace")[-400:])
                (d / "thumb.sig").write_text("failed-" + sig) if not (d / "thumb.png").exists() else None
    except Exception:
        if _epochs.get(key, 0) == epoch:
            log.exception("project thumbnail failed")
    finally:
        job.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
        with _lock:
            if _running.get(key) == epoch:         # not the entry of a newer project's render
                del _running[key]


def main():
    import numpy as np
    from . import library_thumb
    job = json.loads(Path(sys.argv[1]).read_text())
    # Read and parse each geometry once, not once per instance. It is the version DIRECTORY that names a geometry (one
    # version can have several, e.g. a spring at two lengths); directories with a byte-identical mesh.json share one.
    by_dir, by_content = {}, {}
    for vd, _ in job:
        if vd in by_dir:
            continue
        raw = (Path(vd) / "mesh.json").read_bytes()
        key = (len(raw), hashlib.sha256(raw).digest())
        if key not in by_content:
            m = json.loads(raw)
            by_content[key] = (np.asarray(m["positions"], dtype=float).reshape(-1, 3),
                               np.asarray(m["indices"], dtype=np.int32).reshape(-1, 3))
            del m
        del raw
        by_dir[vd] = by_content[key]
    meshes = [by_dir[vd] for vd, _ in job]
    pos = np.empty((sum(len(p) for p, _ in meshes), 3))
    idx = np.empty((sum(len(i) for _, i in meshes), 3), dtype=np.int32)
    v = t = 0
    for (p, i), (_, M) in zip(meshes, job):
        M = np.asarray(M, dtype=float)
        pos[v:v + len(p)] = p @ M[:3, :3].T + M[:3, 3]
        idx[t:t + len(i)] = i
        idx[t:t + len(i)] += v
        v, t = v + len(p), t + len(i)
    del by_dir, by_content, meshes
    img = library_thumb.render_tris(pos, idx, 320)
    img.save(sys.argv[2], optimize=True)


if __name__ == "__main__":
    main()
