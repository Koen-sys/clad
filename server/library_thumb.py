"""Thumbnail of a library revision, rendered without a GPU from its mesh.json (runs sandboxed).

usage: python -m server.library_thumb <rev_dir>   ->  writes <rev_dir>/thumb.png (transparent background, 256x256)
Painter's algorithm with flat shading, isometric-ish view from +X -Y +Z; a pure numpy + Pillow renderer.
"""
import json
import sys
from pathlib import Path

import numpy as np

SIZE = 256
SS = 2                      # supersampling
MAX_TRIS = 120000
CHUNK = 200000              # triangles measured at a time when choosing which to keep (bounds the temporaries)
BASE = np.array([207, 200, 191], dtype=float)   # warm grey, matches the viewer model colour


def render(mesh, size=SIZE):
    pos = np.asarray(mesh["positions"], dtype=float).reshape(-1, 3)
    idx = np.asarray(mesh["indices"], dtype=np.int64).reshape(-1, 3)
    return render_tris(pos, idx, size)


def render_tris(pos, idx, size=SIZE, aspect=1.0):
    """pos (N,3), idx (M,3): painter's render in the viewer's Iso direction, fitted to the bounding box, transparent."""
    if len(idx) > MAX_TRIS:                       # keep the biggest triangles
        a = np.empty(len(idx))
        for k in range(0, len(idx), CHUNK):
            j = idx[k:k + CHUNK]
            p0 = pos[j[:, 0]]
            a[k:k + CHUNK] = np.linalg.norm(np.cross(pos[j[:, 1]] - p0, pos[j[:, 2]] - p0), axis=1)
        idx = idx[np.argsort(-a)[:MAX_TRIS]]
        del a
    d = np.array([1.0, -1.2, 0.9])
    d /= np.linalg.norm(d)                        # direction from the object to the camera
    right = np.cross([0, 0, 1.0], d)
    right /= np.linalg.norm(right)
    up = np.cross(d, right)
    c = (pos.min(axis=0) + pos.max(axis=0)) / 2
    q = pos - c
    xy = np.stack([q @ right, q @ up], axis=1)
    depth = q @ d                                 # larger = nearer the camera
    del q
    ext = max(np.ptp(xy[:, 0]), np.ptp(xy[:, 1]), 1e-6)
    s = (size * SS) * 0.88 / ext
    pts = xy * s
    del xy
    pts += size * SS / 2
    pts[:, 1] = size * SS - pts[:, 1]
    tri = pts[idx]
    n = np.cross(pos[idx[:, 1]] - pos[idx[:, 0]], pos[idx[:, 2]] - pos[idx[:, 0]])
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-12
    n = n / np.where(ok, ln, 1)[:, None]
    light = np.array([0.35, -0.55, 0.75])
    light /= np.linalg.norm(light)
    shade = 0.38 + 0.62 * np.clip(np.abs(n @ light), 0, 1)
    facing = n @ d
    order = np.argsort(depth[idx].mean(axis=1))   # far first
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    for t in order:
        if not ok[t]:
            continue
        col = tuple(int(v) for v in np.clip(BASE * shade[t] * (1.0 if facing[t] >= 0 else 0.85), 0, 255)) + (255,)
        p = tri[t]
        dr.polygon([(p[0, 0], p[0, 1]), (p[1, 0], p[1, 1]), (p[2, 0], p[2, 1])], fill=col, outline=col)
    return img.resize((size, size), Image.LANCZOS)


def main():
    d = Path(sys.argv[1])
    mesh = json.loads((d / "mesh.json").read_text())
    render(mesh).save(d / "thumb.png", optimize=True)


if __name__ == "__main__":
    main()
