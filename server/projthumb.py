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
import queue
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


# Part pictures. A version built without an open viewer has no thumb.png: the start page would show an older one (often the
# placeholder cube). One background worker renders the missing ones, one at a time.
_parts, _wanted = queue.Queue(), set()          # _wanted: queued, running or failed: not scheduled again
_part_worker = None


def schedule_part(version_dir):
    """Render version_dir/thumb.png in the background; returns immediately."""
    global _part_worker
    d = Path(version_dir)
    with _lock:
        if str(d) in _wanted or not (d / "mesh.json").is_file():
            return
        _wanted.add(str(d))
        if _part_worker is None or not _part_worker.is_alive():
            _part_worker = threading.Thread(target=_render_parts, daemon=True, name="clad-part-thumbs")
            _part_worker.start()
    _parts.put(d)


def _render_parts():
    while True:
        d = _parts.get()
        try:
            if _render_part(d):
                with _lock:
                    _wanted.discard(str(d))
        except Exception:
            log.warning("part thumbnail failed: %s", d, exc_info=True)


def _render_part(d):
    """-> False when it failed and should not be tried again."""
    n = next(_renders)
    tmp = d / f"thumb.tmp.{n}.png"
    try:
        if not (d / "mesh.json").is_file() or (d / "thumb.png").exists():      # deleted or pictured meanwhile
            return True
        stamp = (d / "mesh.json").stat().st_mtime_ns
        r = _render("--part", d, tmp)
        if not (d / "mesh.json").is_file() or (d / "mesh.json").stat().st_mtime_ns != stamp:
            return True                                                       # the path now holds something else
        if r.returncode or not tmp.is_file():
            log.warning("part thumbnail failed: %s", r.stderr.decode(errors="replace")[-400:])
            return False
        if not (d / "thumb.png").exists():                                    # the viewer's own picture wins
            tmp.replace(d / "thumb.png")
        return True
    except FileNotFoundError:
        return True
    finally:
        tmp.unlink(missing_ok=True)


def _render(*args):
    return subprocess.run([sys.executable, "-m", "server.projthumb", *map(str, args)], timeout=180,
                          capture_output=True, cwd=str(Path(__file__).resolve().parent.parent))


def _run(d, sig, jobs, epoch):
    key, n = str(d), next(_renders)
    job, tmp = d / f"thumb.job.{n}.json", d / f"thumb.tmp.{n}.png"
    try:
        job.write_text(json.dumps([[str(v), m] for v, m in jobs]))
        r = _render(job, tmp)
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


def render_part(mesh, width=400, height=300):
    """One part from its mesh.json like the viewer draws it (z-buffer, flat shading, dark edges), transparent around it."""
    import numpy as np
    from PIL import Image
    pos = np.asarray(mesh["positions"], dtype=float).reshape(-1, 3)
    idx = np.asarray(mesh["indices"], dtype=np.int64).reshape(-1, 3)
    w, h = width * 2, height * 2                                  # supersampled
    d = np.array([1.0, -1.2, 0.9]) / np.linalg.norm([1.0, -1.2, 0.9])        # towards the camera (the viewer's Iso)
    right = np.cross([0, 0, 1.0], d)
    right /= np.linalg.norm(right)
    basis = np.stack([right, -np.cross(d, right), d])             # x right, y down, z nearer
    center = (pos.min(axis=0) + pos.max(axis=0)) / 2
    q = (pos - center) @ basis.T
    lo, hi = q.min(axis=0), q.max(axis=0)
    s = 0.86 / max((hi[0] - lo[0]) / w, (hi[1] - lo[1]) / h, 1e-9)
    off = np.array([w / 2 - s * (lo[0] + hi[0]) / 2, h / 2 - s * (lo[1] + hi[1]) / 2, 0])
    q = q * s + off
    light = np.array([0.35, -0.55, 0.75]) / np.linalg.norm([0.35, -0.55, 0.75])
    nrm = np.cross(pos[idx[:, 1]] - pos[idx[:, 0]], pos[idx[:, 2]] - pos[idx[:, 0]])
    shade = 0.38 + 0.62 * np.abs(nrm @ light) / np.maximum(np.linalg.norm(nrm, axis=1), 1e-12)
    zbuf = np.full((h, w), -np.inf)
    img = np.zeros((h, w, 4), dtype=np.uint8)
    base = np.array([207, 200, 191])
    for t, tri in enumerate(q[idx]):
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tri
        x0, x1 = max(int(min(ax, bx, cx)), 0), min(int(max(ax, bx, cx)) + 1, w)
        y0, y1 = max(int(min(ay, by, cy)), 0), min(int(max(ay, by, cy)) + 1, h)
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if x0 >= x1 or y0 >= y1 or abs(area) < 1e-9:
            continue
        x, y = np.arange(x0, x1) + 0.5, np.arange(y0, y1)[:, None] + 0.5
        u = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
        v = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
        z = az + u * (bz - az) + v * (cz - az)
        cover = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6) & (z > zbuf[y0:y1, x0:x1])
        zbuf[y0:y1, x0:x1][cover] = z[cover]
        img[y0:y1, x0:x1][cover] = (*(base * shade[t]).astype(int), 255)
    for edge in mesh.get("edges", []):                            # 2 px lines where nothing is in front of them
        e = (np.asarray(edge["points"], dtype=float) - center) @ basis.T * s + off
        for a, b in zip(e[:-1], e[1:]):
            steps = int(np.abs(b[:2] - a[:2]).max()) + 2
            p = a + (b - a) * np.linspace(0, 1, steps)[:, None]
            px, py = p[:, 0].astype(int), p[:, 1].astype(int)
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                x, y = np.clip(px - dx, 0, w - 1), np.clip(py - dy, 0, h - 1)
                seen = p[:, 2] >= zbuf[y, x] - 3.0                # tolerance in pixels of depth
                img[y[seen], x[seen]] = (43, 48, 58, 255)
    return Image.fromarray(img, "RGBA").resize((width, height), Image.LANCZOS)


def main():
    if sys.argv[1] == "--part":
        render_part(json.loads((Path(sys.argv[2]) / "mesh.json").read_text())).save(sys.argv[3], optimize=True)
        return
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
