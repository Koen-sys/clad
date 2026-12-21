"""Project thumbnails: an isometric render of the whole assembly (or the single part), made server-side.

The cards on the home page show data/projects/<id>/thumb.png. It is rendered headlessly (numpy + Pillow, the same
renderer and the same Iso direction as library_thumb / the viewer's Iso button) in a subprocess, in the background, whenever the
signature of what is shown (visible instances + their latest version ids + matrices, or the single part's latest version)
differs from the stored thumb.sig. Nobody has to open the project.

usage (subprocess): python -m server.projthumb <job.json> <out.png>
"""
import hashlib
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger("clad.projthumb")
_running = set()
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


def schedule(proj_dir, sig, jobs):
    """jobs: [(version_dir, matrix)]. Starts one background render per project at a time; returns immediately."""
    key = str(proj_dir)
    with _lock:
        if key in _running or not jobs:
            return
        _running.add(key)
    threading.Thread(target=_run, args=(Path(proj_dir), sig, jobs), daemon=True).start()


def _run(d, sig, jobs):
    key = str(d)
    try:
        d.mkdir(parents=True, exist_ok=True)
        job = d / "thumb.job.json"
        job.write_text(json.dumps([[str(v), m] for v, m in jobs]))
        tmp = d / "thumb.tmp.png"
        r = subprocess.run([sys.executable, "-m", "server.projthumb", str(job), str(tmp)], timeout=180,
                           capture_output=True, cwd=str(Path(__file__).resolve().parent.parent))
        job.unlink(missing_ok=True)
        if r.returncode == 0 and tmp.is_file():
            tmp.replace(d / "thumb.png")
            (d / "thumb.sig").write_text(sig)
        else:
            log.warning("project thumbnail failed: %s", r.stderr.decode(errors="replace")[-400:])
            (d / "thumb.sig").write_text("failed-" + sig) if not (d / "thumb.png").exists() else None
    except Exception:
        log.exception("project thumbnail failed")
    finally:
        with _lock:
            _running.discard(key)


def main():
    import numpy as np
    from . import library_thumb
    job = json.loads(Path(sys.argv[1]).read_text())
    P, I, off = [], [], 0
    for vd, M in job:
        m = json.loads((Path(vd) / "mesh.json").read_text())
        pos = np.asarray(m["positions"], dtype=float).reshape(-1, 3)
        idx = np.asarray(m["indices"], dtype=np.int64).reshape(-1, 3)
        M = np.asarray(M, dtype=float)
        P.append(pos @ M[:3, :3].T + M[:3, 3])
        I.append(idx + off)
        off += len(pos)
    img = library_thumb.render_tris(np.concatenate(P), np.concatenate(I), 320)
    img.save(sys.argv[2], optimize=True)


if __name__ == "__main__":
    main()
