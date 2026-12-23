"""Sandboxed cut stage (python -m server.render.cutter JOBDIR): trims the meshes that the frames' cut planes go through and
closes the cut faces (manifold3d). Writes cut_<k>.npz and cut.json {frame: {object name: file, or null when nothing of
the object is left}}; objects that are not listed stay as they are. A mesh that is not watertight is clipped without a cap
and named in a "N {json}" line. Frames: chunk.json's, else all. Never imports pyluxcore (the two abort together)."""
import json
import os
import resource
import sys
from pathlib import Path

import numpy as np

EPS = 1e-4          # mm


def clip_open(p, i, n, nl, d):
    """Plain triangle clipping (keeps nl.p <= d), for meshes that enclose no volume. -> (p, i, n)."""
    s = p @ nl - d
    inside = s[i] <= 0
    count = inside.sum(axis=1)
    keep = [i[count == 3].astype(np.int64)]
    newp, newn, total = [p], [n], len(p)
    for want in (1, 2):
        tri = i[count == want].astype(np.int64)
        if not len(tri):
            continue
        # rotate each triangle so that its odd vertex (the only one in, or the only one out) comes first
        odd = np.argmax(inside[count == want] == (want == 1), axis=1)
        tri = np.take_along_axis(tri, (odd[:, None] + np.arange(3)) % 3, axis=1)
        a, b, c = tri.T

        def cross(u, v):
            nonlocal total
            t = (s[u] / (s[u] - s[v]))[:, None]
            nn = n[u] + (n[v] - n[u]) * t
            nn /= np.maximum(np.linalg.norm(nn, axis=1, keepdims=True), 1e-12)
            newp.append(p[u] + (p[v] - p[u]) * t)
            newn.append(nn)
            ids = np.arange(total, total + len(u))
            total += len(u)
            return ids
        ab, ac = cross(a, b), cross(a, c)
        if want == 1:
            keep.append(np.stack([a, ab, ac], axis=1))
        else:
            keep.append(np.stack([ab, b, c], axis=1))
            keep.append(np.stack([ab, c, ac], axis=1))
    return np.concatenate(newp), np.concatenate(keep), np.concatenate(newn)


class Solid:
    """A mesh as a manifold, or not (solid is None)."""

    def __init__(self, p, i, n):
        import manifold3d as mf
        self.p, self.i, self.n = p, i, n
        mesh = mf.Mesh(vert_properties=np.concatenate([p, n], axis=1).astype(np.float32), tri_verts=i.astype(np.uint32))
        mesh = mesh.merge()
        try:
            solid = mf.Manifold(mesh)
            ok = solid.status() == mf.Error.NoError and not solid.is_empty()
        except Exception:
            ok = False
        self.solid = solid if ok else None

    def trim(self, nl, d):
        """-> (p, i, n) of what satisfies nl.p <= d, or None when nothing does."""
        if self.solid is None:
            p, i, n = clip_open(self.p, self.i, self.n, nl, d)
            return (p, i, n) if len(i) else None
        out = self.solid.trim_by_plane(tuple(-float(x) for x in nl), -float(d)).to_mesh()      # keeps (-n).p >= -d
        v, i = np.asarray(out.vert_properties, dtype=np.float64), np.asarray(out.tri_verts, dtype=np.int64)
        if not len(i):
            return None
        p, n = v[:, :3], v[:, 3:6]
        length = np.linalg.norm(n, axis=1, keepdims=True)
        n = n / np.maximum(length, 1e-12)
        on = np.abs(p @ nl - d) < EPS * 10
        fn = np.cross(p[i[:, 1]] - p[i[:, 0]], p[i[:, 2]] - p[i[:, 0]])
        fl = np.linalg.norm(fn, axis=1)
        cap = on[i].all(axis=1) & (fn @ nl >= 0.999 * fl)
        if cap.any():                                     # the cap gets vertices of its own with the plane's normal
            ids = i[cap]
            used, back = np.unique(ids, return_inverse=True)
            i = i.copy()
            i[cap] = back.reshape(ids.shape) + len(p)
            p = np.concatenate([p, p[used]])
            n = np.concatenate([n, np.tile(nl, (len(used), 1))])
        return p, i, n


def save(path, p, i, n):
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as f:
        np.savez(f, p=p.astype(np.float32), i=i.astype(np.uint32), n=n.astype(np.float32))
    os.replace(tmp, path)


def main():
    root = Path(sys.argv[1])
    job = json.loads((root / "job.json").read_text())
    try:
        frames = json.loads((root / "chunk.json").read_text())["frames"]
    except FileNotFoundError:
        frames = list(range(len(job["frames"])))
    for f in root.glob("cut_*.npz"):                      # of the chunk before
        f.unlink()
    meshes, solids, cache, result, open_names = {}, {}, {}, {}, set()

    def mesh(k):
        if k not in meshes:
            with np.load(root / job["meshes"][k]) as d:
                meshes[k] = (d["p"].astype(np.float64), d["i"].astype(np.int64), d["n"].astype(np.float64))
        return meshes[k]

    for count, n in enumerate(frames):
        frame = job["frames"][n]
        if not frame.get("cut"):
            continue
        print("P " + json.dumps({"stage": "cutting", "frame": count + 1, "frames": len(frames)}), flush=True)
        normal, d = np.array(frame["cut"]["n"], dtype=float), float(frame["cut"]["d"])
        over, out = frame.get("set") or {}, {}
        for o in job["objects"]:
            x = {**o, **(over.get(o["name"]) or {})}
            k, M = x["mesh"], np.array(x["matrix"], dtype=float)
            p = mesh(k)[0]
            # the plane in the mesh's own coordinates (the matrix may stretch: a spring between two built lengths)
            nl = M[:3, :3].T @ normal
            dl = d - float(normal @ M[:3, 3])
            scale = np.linalg.norm(nl)
            nl, dl = nl / scale, dl / scale
            side = p @ nl - dl
            if side.max() <= EPS:
                continue
            if side.min() >= -EPS:
                out[o["name"]] = None
                continue
            key = (k, tuple(np.round(nl, 6)), round(float(dl), 4))
            if key not in cache:
                if k not in solids:
                    solids[k] = Solid(*mesh(k))
                trimmed = solids[k].trim(nl, dl)
                if trimmed is None:
                    cache[key] = None
                else:
                    name = f"cut_{len(cache)}.npz"
                    save(root / name, *trimmed)
                    cache[key] = name
            out[o["name"]] = cache[key]
            if solids.get(k) is not None and solids[k].solid is None:
                open_names.add(o["label"])
        result[str(n)] = out
    tmp = root / "cut.json.tmp"
    tmp.write_text(json.dumps(result))
    os.replace(tmp, root / "cut.json")
    if open_names:
        print("N " + json.dumps(sorted(open_names)), flush=True)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as ex:
        print(f"ERROR: cutting failed: {type(ex).__name__}: {str(ex)[:300]}", flush=True)
        code = 1
    print(f"PEAK {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}", flush=True)
    sys.stdout.flush()
    os._exit(code)
