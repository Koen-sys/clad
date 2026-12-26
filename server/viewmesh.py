"""Compact binary view mesh: a gzipped sidecar (view.bin.gz) next to a version's mesh.json, which is never modified.

mesh.json is real geometry (simulation, mates, bounding boxes, thumbnails read it) and always holds the full mesh. Only the
sidecar of a part with more than HEAVY_TRIS triangles gets a lighter one, re-tessellated from part.brep in the sandbox: on a
new build (build()) or with --remesh. A sidecar made lazily on first request, or when that step fails, holds the full mesh.

Layout before gzip (little endian):
    "CLVM" | u32 format | 32 bytes content hash (hex) | u32 flags | u32 json length        (48 byte header)
    JSON {"counts": [positions, indices, faces, edges, edge points], "meta": mesh.json without the binary arrays}, padded to 4
    f32 positions | u32 indices | u32 faceRanges (start, count) | u32 points per edge | f32 edge points (x, y, z)
The hash covers everything after the header. web/meshload.js is the decoder.

Command line (lighten heavy versions built earlier; writes only sidecars):
    python -m server.viewmesh --remesh PROJECT | --all [--dry-run]
Runs with the same environment as the server (CLAD_DATA, LD_LIBRARY_PATH). The CAD kernel only runs in the sandbox.
"""
import gzip
import hashlib
import io
import json
import logging
import os
import shutil
import struct
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import numpy as np

SIDECAR = "view.bin.gz"
MAGIC, FORMAT, HEADER = b"CLVM", 2, struct.Struct("<4sI32sII")     # 2: format 1 lightened every part
REMESHED = 1                       # flag: HEAVY_TRIS has been applied to the triangles, --remesh has nothing to do
HEAVY_TRIS = 100_000               # a mesh with strictly more triangles gets a lighter sidecar
BUILD_LIGHTEN_TIMEOUT = 120        # s: the most a heavy build waits for it
log = logging.getLogger("clad")
LIN_TOL = 0.05                     # mm (relative to edge size, as in build123d's Shape.mesh)
ANG_TOL = 0.2                      # rad
KEEP_S = 30 * 86400               # how long a browser may keep a mesh asked for by its content hash


# ------------------------------------------------------------------ format
def encode(mesh, flags=0):
    """mesh.json dict -> (content hash, gzipped sidecar bytes)."""
    edges, counts, points = [], [], []
    for e in mesh["edges"]:
        e = dict(e)
        p = e.pop("points")
        edges.append(e)
        counts.append(len(p))
        points.extend(p)
    pos = np.asarray(mesh["positions"], dtype="<f4")
    idx = np.asarray(mesh["indices"], dtype="<u4")
    ranges = np.asarray(mesh["faceRanges"], dtype="<u4").reshape(-1, 2)
    pts = np.asarray(points, dtype="<f4").reshape(-1, 3)
    meta = {k: v for k, v in mesh.items() if k not in ("positions", "indices", "faceRanges", "edges")}
    meta["edges"] = edges
    js = json.dumps({"counts": [pos.size, idx.size, len(ranges), len(edges), len(pts)], "meta": meta},
                    separators=(",", ":"), allow_nan=False).encode()
    js += b" " * (-len(js) % 4)
    body = b"".join((js, pos.tobytes(), idx.tobytes(), ranges.tobytes(),
                     np.asarray(counts, dtype="<u4").tobytes(), pts.tobytes()))
    key = hashlib.sha256(body).hexdigest()[:32]
    return key, gzip.compress(HEADER.pack(MAGIC, FORMAT, key.encode(), flags, len(js)) + body, 6, mtime=0)


def decode(blob):
    """gzipped sidecar -> dict like mesh.json (positions and edge points rounded back from float32)."""
    raw = gzip.decompress(blob)
    magic, fmt, _, _, jlen = HEADER.unpack_from(raw)
    if magic != MAGIC or fmt != FORMAT:
        raise ValueError("not a view mesh")
    head = json.loads(raw[HEADER.size:HEADER.size + jlen])
    npos, nidx, nf, ne, npts = head["counts"]
    off = HEADER.size + jlen

    def take(dtype, n):
        nonlocal off
        a = np.frombuffer(raw, dtype, n, off)
        off += a.nbytes
        return a
    pos, idx, ranges = take("<f4", npos), take("<u4", nidx), take("<u4", 2 * nf)
    counts, pts = take("<u4", ne), take("<f4", 3 * npts)
    pts = np.round(pts.astype(float), 4).reshape(-1, 3).tolist()
    mesh, k = head["meta"], 0
    for e, n in zip(mesh["edges"], counts.tolist()):
        e["points"] = pts[k:k + n]
        k += n
    mesh.update(positions=np.round(pos.astype(float), 5).tolist(), indices=idx.tolist(),
                faceRanges=ranges.reshape(-1, 2).tolist())
    return mesh


def read_header(path):
    """(content hash, flags) of a sidecar, or None when missing or unreadable. Decompresses only the first bytes."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f, gzip.GzipFile(fileobj=f) as z:
            magic, fmt, key, flags, _ = HEADER.unpack(z.read(HEADER.size))
        if magic != MAGIC or fmt != FORMAT:
            return None
        return key.decode("ascii"), flags
    except (OSError, EOFError, ValueError, struct.error):
        return None


# ------------------------------------------------------------------ the sidecar of a version dir
_gen = threading.BoundedSemaphore(1)          # one mesh.json is parsed at a time: each takes 10x its size in memory
_keys = {}                                    # sidecar path -> ((inode, mtime_ns, size), hash)


def write_sidecar(vdir, blob):
    """Atomic. The dir's mtime is restored: the server compares it with last_failed/ to tell that a build failed."""
    vdir = Path(vdir)
    st = vdir.stat()
    tmp = vdir / f".{SIDECAR}.{uuid.uuid4().hex}"
    try:
        tmp.write_bytes(blob)                 # FileNotFoundError when the version was pruned meanwhile: never mkdir
        os.replace(tmp, vdir / SIDECAR)
    finally:
        tmp.unlink(missing_ok=True)
        try:
            os.utime(vdir, ns=(st.st_atime_ns, st.st_mtime_ns))
        except OSError:
            pass


def ensure(vdir):
    """Path of the version's sidecar, created from mesh.json (the full mesh) when missing or unreadable."""
    from . import sandbox
    path = Path(vdir) / SIDECAR
    if not path.is_symlink() and read_header(path):
        return path
    with _gen:
        if path.is_symlink() or not read_header(path):
            write_sidecar(vdir, encode(sandbox.read_json(Path(vdir) / "mesh.json"))[1])
    return path


def build(vdir, scratch_root):
    """The sidecar of a fresh build. A heavy one is written in full first and then replaced through the same sandboxed,
    verified step as --remesh; when that fails or times out the full one stays (and --remesh can try again)."""
    from . import sandbox
    with _gen:
        mesh = sandbox.read_json(Path(vdir) / "mesh.json")
        heavy = len(mesh["indices"]) // 3 > HEAVY_TRIS
        write_sidecar(vdir, encode(mesh, 0 if heavy else REMESHED)[1])
        del mesh
    if heavy:
        res = remesh_version(vdir, scratch_root, timeout=BUILD_LIGHTEN_TIMEOUT)
        if res["status"] not in ("remeshed", "unchanged"):
            log.warning("%s: heavy view mesh not lightened, the viewer gets the full one: %s", vdir, res.get("why"))


def mesh_key(vdir):
    """Content hash of a version's view mesh (computed once, stored in the sidecar), None when there is none."""
    path = Path(vdir) / SIDECAR
    try:
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            st = os.lstat(ensure(vdir))
        stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        hit = _keys.get(str(path))
        if hit and hit[0] == stamp:
            return hit[1]
        head = read_header(ensure(vdir))
        if not head:
            return None
        _keys[str(path)] = (stamp, head[0])
        return head[0]
    except Exception:
        return None


def known_key(vdir):
    """mesh_key() of a sidecar that exists already, without creating one."""
    return mesh_key(vdir) if os.path.lexists(Path(vdir) / SIDECAR) else None


def response(vdir, request_headers, want=None):
    """(status, body, headers) for GET mesh.bin. The version id in the URL does not name the content (SQLite reuses the
    id of a deleted newest row, --remesh rewrites sidecars), so browsers revalidate (no-cache + ETag). Only when the URL
    also carries the content hash (?k=) of exactly what is served may the answer be kept without asking again. It then
    varies on the cookie, so after a logout or another login the browser asks the server, which checks access."""
    blob = ensure(vdir).read_bytes()
    key = gzip.GzipFile(fileobj=io.BytesIO(blob)).read(HEADER.size)[8:40].decode("ascii")
    accepts = "gzip" in request_headers.get("accept-encoding", "")
    etag = f'"{key}"' if accepts else f'"{key}-raw"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
    if want == key:
        headers.update({"Cache-Control": f"private, max-age={KEEP_S}, immutable", "Vary": "Accept-Encoding, Cookie"})
    tags = [t.strip().removeprefix("W/") for t in request_headers.get("if-none-match", "").split(",")]
    if etag in tags:
        return 304, b"", headers
    if accepts:
        headers["Content-Encoding"] = "gzip"
        return 200, blob, headers
    return 200, gzip.decompress(blob), headers


# ------------------------------------------------------------------ tessellation (needs the CAD kernel)
def triangulate(shape):
    """-> (positions, indices, faceRanges) at LIN_TOL/ANG_TOL, faces in shape.faces() order. Works on a copy without
    triangulation, so whatever finer mesh the shape carries (STL export) is neither reused nor touched."""
    import build123d.topology.shape_core as sc
    from nanocct.BRepBuilderAPI import BRepBuilderAPI_Copy
    from nanocct.BRepMesh import BRepMesh_IncrementalMesh
    copier = BRepBuilderAPI_Copy(shape.wrapped, False, False)
    BRepMesh_IncrementalMesh(copier.Shape(), LIN_TOL, True, ANG_TOL, True)
    positions, indices, ranges, vofs = [], [], [], 0
    for face in shape.faces():
        f = sc.downcast(copier.ModifiedShape(face.wrapped))
        loc = sc.TopLoc_Location()
        poly = sc.BRep_Tool.Triangulation_s(f, loc)
        start = len(indices) // 3
        if poly is None:
            ranges.append([start, 0])
            continue
        trsf = loc.Transformation()
        for i in range(1, poly.NbNodes() + 1):
            v = poly.Node(i).Transformed(trsf)
            positions.extend((round(v.X(), 5), round(v.Y(), 5), round(v.Z(), 5)))
        corners = np.array(poly.InternalTriangles()) + (vofs - 1)
        if face.wrapped.Orientation() == sc.ta.TopAbs_Orientation.TopAbs_REVERSED:     # the copy loses orientation
            corners = corners[:, [0, 2, 1]]
        indices.extend(corners.ravel().tolist())
        vofs += poly.NbNodes()
        ranges.append([start, len(corners)])
    return positions, indices, ranges


def lighten(shape, mesh):
    """Replace the triangles of a heavy mesh dict by triangulate()'s, when that gives fewer and no face is lost.
    -> None, or why it could not be done."""
    count = len(mesh["indices"]) // 3
    positions, indices, ranges = triangulate(shape)
    if len(ranges) != len(mesh["faceRanges"]) or any(n == 0 and o[1] for (_, n), o in zip(ranges, mesh["faceRanges"])):
        return "a face could not be triangulated"
    if len(indices) // 3 < count:
        mesh.update(positions=positions, indices=indices, faceRanges=ranges)
    return None


# ------------------------------------------------------------------ lightening old versions
def mismatch(old, new):
    """First difference between the entities of mesh.json and of a re-read BREP, or None. Order matters."""
    def near(a, b, tol=2e-3):
        return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))
    for kind in ("faces", "edges", "vertices"):
        if len(old[kind]) != len(new[kind]):
            return f"{kind}: {len(old[kind])} in mesh.json, {len(new[kind])} in part.brep"
    for i, (a, b) in enumerate(zip(old["faces"], new["faces"])):
        if a["type"] != b["type"] or abs(a["area"] - b["area"]) > max(2e-3, 1e-6 * a["area"]) \
                or not near(a["center"], b["center"]):
            return f"face {i} differs"
    for i, (a, b) in enumerate(zip(old["edges"], new["edges"])):
        if a["type"] != b["type"] or abs(a["length"] - b["length"]) > max(2e-3, 1e-6 * a["length"]) \
                or not near(a["start"], b["start"]) or not near(a["end"], b["end"]):
            return f"edge {i} differs"
    for i, (a, b) in enumerate(zip(old["vertices"], new["vertices"])):
        if not near(a["pos"], b["pos"]):
            return f"vertex {i} differs"
    return None


def remesh_worker(brep, mesh_json, out, heavy):
    """Sandboxed: write the version's sidecar to `out` and print one JSON line. Only a mesh.json of more than `heavy`
    triangles is re-tessellated, after verifying part.brep against it."""
    old = json.loads(Path(mesh_json).read_text())
    heavy = int(heavy)
    res = {"before": len(old["indices"]) // 3}
    why = None
    if res["before"] > heavy:
        if not Path(brep).is_file():
            why = "no part.brep"
        else:
            from build123d import import_brep
            from . import worker
            shape = import_brep(brep)
            new = {"faces": [worker.face_meta(i, f) for i, f in enumerate(shape.faces())],
                   "edges": [worker.edge_meta(i, e) for i, e in enumerate(shape.edges())],
                   "vertices": [{"id": i, "pos": worker.r3(v.center())} for i, v in enumerate(shape.vertices())]}
            why = mismatch(old, new) or lighten(shape, old)
    after = len(old["indices"]) // 3
    if why:
        res.update(status="kept", why=why)
    else:
        res["status"] = "remeshed" if after < res["before"] else "unchanged"
        Path(out).write_bytes(encode(old, REMESHED)[1])
    res["after"] = after
    print(json.dumps(res))


def remesh_version(vdir, scratch_root, dry_run=False, mem_mb=2048, timeout=300):
    """-> {"status": "remeshed"|"unchanged"|"kept"|"skipped"|"done", ...}. Only ever writes the sidecar."""
    from . import sandbox
    vdir = Path(vdir)
    head = read_header(vdir / SIDECAR)
    if head and head[1] & REMESHED:
        return {"status": "done"}
    brep, mesh = vdir / "part.brep", vdir / "mesh.json"
    if mesh.is_symlink() or not mesh.is_file() or brep.is_symlink():       # a light part needs no part.brep
        return {"status": "skipped", "why": "no mesh.json"}
    Path(scratch_root).mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="clad-remesh-", dir=scratch_root))
    try:
        r = sandbox.run(["server.viewmesh", "--worker", str(brep), str(mesh), str(scratch / SIDECAR), str(HEAVY_TRIS)],
                        rw_dir=scratch, ro_paths=[vdir], timeout=timeout, mem_mb=mem_mb)
        try:
            res = json.loads(r.stdout.strip().splitlines()[-1])
            assert res["status"] in ("remeshed", "unchanged", "kept")
        except Exception:
            why = "timed out" if r.timed_out else (r.sandbox_error or r.stderr or r.stdout or "no output")[-300:]
            return {"status": "kept", "why": why}
        out = scratch / SIDECAR
        if res["status"] != "kept" and not dry_run:
            if out.is_symlink() or not read_header(out):
                return {"status": "kept", "why": "worker wrote no sidecar"}
            write_sidecar(vdir, out.read_bytes())
        return res
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv):
    if argv[:1] == ["--worker"]:
        return remesh_worker(*argv[1:5])
    import argparse
    import sqlite3
    ap = argparse.ArgumentParser(prog="python -m server.viewmesh")
    ap.add_argument("--remesh", nargs="?", const="", metavar="PROJECT", required=False)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if bool(a.remesh) == a.all:
        ap.error("use --remesh PROJECT or --remesh --all")
    data = Path(os.environ.get("CLAD_DATA", Path(__file__).resolve().parent.parent / "data")).resolve()
    con = sqlite3.connect(f"file:{data / 'clad.db'}?mode=ro", uri=True, timeout=30)
    q = "SELECT v.project_id, v.part_id, v.num, p.slug, pt.slug FROM versions v JOIN projects p ON p.id=v.project_id " \
        "JOIN parts pt ON pt.id=v.part_id WHERE v.pruned=0"
    args = ()
    if not a.all:
        row = con.execute("SELECT id FROM projects WHERE slug=? OR CAST(id AS TEXT)=?", (a.remesh, a.remesh)).fetchone()
        if not row:
            sys.exit(f"no such project: {a.remesh}")
        q, args = q + " AND p.id=?", (row[0],)
    rows = con.execute(q + " ORDER BY p.slug, pt.slug, v.num", args).fetchall()
    con.close()
    totals = {"remeshed": 0, "unchanged": 0, "kept": 0, "skipped": 0, "done": 0, "before": 0, "after": 0}
    for pid, part_id, num, pslug, partslug in rows:
        vdir = data / "projects" / str(pid) / "parts" / str(part_id) / f"v{num}"
        try:
            res = remesh_version(vdir, data / "tmp", a.dry_run)
        except OSError as ex:
            res = {"status": "skipped", "why": str(ex)}
        totals[res["status"]] += 1
        totals["before"] += res.get("before", 0)
        totals["after"] += res.get("after", 0)
        print(f"{pslug}/{partslug} v{num}: {res['status']}"
              + (f" {res['before']} -> {res['after']} triangles" if "before" in res else "")
              + (f" ({res['why']})" if res.get("why") else ""), flush=True)
    print(("dry run, nothing written: " if a.dry_run else "") + json.dumps(totals))


if __name__ == "__main__":
    main(sys.argv[1:])
