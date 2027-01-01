"""Server caches: world bbox (invalidated by mesh.json) and per-pair interference results."""
import json
import os

import numpy as np

from test_asmcheck import mk


def spy(monkeypatch):
    """Record the pairs each check hands to the worker."""
    from server import asmcheck
    real, seen = asmcheck.run, []

    def run(items, pairs, **kw):
        seen.append([(items[a]["name"], items[b]["name"]) for a, b in pairs])
        return real(items, pairs, **kw)
    monkeypatch.setattr(asmcheck, "run", run)
    return seen


def check(admin, slug):
    r = admin.get(f"/api/projects/{slug}/assembly/check")
    assert r.status_code == 200, r.text
    return r.json()


def test_pair_cache_after_a_move(admin, monkeypatch):
    from server import assembly
    slug = mk(admin, "perf pairs", [0, 10, 20, 200])
    seen = spy(monkeypatch)
    first = check(admin, slug)
    assert seen == [[("I0", "I1"), ("I1", "I2")]]
    i2 = next(i for i in admin.get(f"/api/projects/{slug}/assembly").json()["instances"] if i["name"] == "I2")
    assert admin.patch(f"/api/projects/{slug}/assembly/instances/{i2['id']}", json={"tx": 25}).status_code == 200
    moved = check(admin, slug)
    assert seen[1:] == [[("I1", "I2")]]                       # only the pair with the moved instance
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    assembly._pair_cache.clear()
    assembly._check_cache.pop(pid)
    assert check(admin, slug) == moved != first               # same answer, hits in the same order, as an uncached run
    assert seen[2] == [("I0", "I1"), ("I1", "I2")]
    assert admin.patch(f"/api/projects/{slug}/assembly/instances/{i2['id']}", json={"tx": 20}).status_code == 200
    assert check(admin, slug) == first and seen[3] == [("I1", "I2")]     # its old place was dropped by clear() above
    assembly._check_cache.pop(pid)
    assert check(admin, slug) == first and len(seen) == 4                 # every pair known: no worker at all


def test_errored_pairs_and_failed_runs_are_not_cached(admin, monkeypatch):
    from server import asmcheck, assembly
    slug = mk(admin, "perf failed pairs", [0, 10, 20])
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    calls = []

    def fake(kind):
        def run(items, pairs, **kw):
            calls.append(len(pairs))
            out = asmcheck.Outcome()
            out.kind, out.done, out.total = kind, len(pairs) if kind == "done" else 1, len(pairs)
            out.error = None if kind == "done" else "killed"
            a, b = pairs[0]                                   # pair 0 errors, pair 1 is clean
            out.hits = [{"a": items[a]["id"], "b": items[b]["id"], "a_name": "x", "b_name": "y", "volume_mm3": None,
                         "bbox": items[a]["bbox"], "error": "boom"}]
            return out
        return run

    assembly._pair_cache.clear()
    for kind in ("timeout", "memory"):
        monkeypatch.setattr(asmcheck, "run", fake(kind))
        r = admin.get(f"/api/projects/{slug}/assembly/check")
        assert r.status_code == 507 and r.json()["partial"]["pairs_checked"] == 1
        assert not assembly._pair_cache and pid not in assembly._check_cache
    monkeypatch.setattr(asmcheck, "run", fake("done"))
    assert check(admin, slug)["interferences"][0]["error"] == "boom"
    assert list(assembly._pair_cache.values()) == [{}]        # the clean pair only
    assembly._check_cache.pop(pid)
    check(admin, slug)
    assert calls == [2, 2, 2, 1]                              # the errored pair is tried again


def test_bbox_cache(tmp_path):
    from server import assembly

    def write(x):
        (tmp_path / "mesh.json").write_text(json.dumps({"positions": [0, 0, 0, x, 1, 1]}))
    write(2)
    M = assembly.matrix((10, 0, 0, 0, 0, 0))
    b = assembly.world_bbox(tmp_path, M)
    assert b == {"min": [10.0, 0.0, 0.0], "max": [12.0, 1.0, 1.0]}
    b["max"][0] = 99                                          # callers get their own copy
    assert assembly.world_bbox(tmp_path, M)["max"][0] == 12.0
    assert assembly.world_bbox(tmp_path, assembly.matrix((11, 0, 0, 0, 0, 0)))["max"][0] == 13.0
    st = os.stat(tmp_path / "mesh.json")
    write(5)                                                  # same size, and the old mtime put back
    os.utime(tmp_path / "mesh.json", ns=(st.st_atime_ns, st.st_mtime_ns))
    assert assembly.world_bbox(tmp_path, M)["max"][0] == 15.0
    assert np.array_equal(assembly.mesh_points(tmp_path)[1], [5, 1, 1])
    assembly.forget_project(-1, str(tmp_path))
    assert not [k for k in assembly._bbox_cache if k[0] == str(tmp_path)] and str(tmp_path) not in assembly._mesh_cache


def test_same_version_in_two_directories_is_not_one_cached_pair(tmp_path, monkeypatch):
    """One version id can have several shapes on disk (a spring at two lengths): the directory is part of the key."""
    from server import asmcheck, assembly
    calls = []

    def run(items, pairs, **kw):
        calls.append(list(pairs))
        out = asmcheck.Outcome()
        out.kind, out.done = "done", len(pairs)
        return out
    monkeypatch.setattr(asmcheck, "run", run)
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
    (tmp_path / "a" / "part.brep").write_text("shape")
    os.link(tmp_path / "a" / "part.brep", tmp_path / "b" / "part.brep")      # identical file stamp: only the path differs
    item = lambda d: {"vid": 7, "M": np.eye(4), "vd": tmp_path / d}
    specs = [{"id": 1, "name": "x"}, {"id": 2, "name": "y"}]
    assembly._pair_cache.clear()
    assembly._check_pairs([item("a"), item("a")], specs, [(0, 1)])
    assembly._check_pairs([item("a"), item("a")], specs, [(0, 1)])
    assert len(calls) == 1
    assembly._check_pairs([item("a"), item("b")], specs, [(0, 1)])
    assert len(calls) == 2 and len(assembly._pair_cache) == 2
    M = assembly.matrix((0, 0, 0, 0, 0, 0))                                   # the bbox cache is per directory too
    for d, x in (("a", 2), ("b", 3)):
        (tmp_path / d / "mesh.json").write_text(json.dumps({"positions": [0, 0, 0, x, 1, 1]}))
    assert [assembly.world_bbox(tmp_path / d, M)["max"][0] for d in ("a", "b")] == [2.0, 3.0]


def test_assembly_exports_give_memory_back(admin, monkeypatch):
    from server import assembly
    slug = mk(admin, "perf export", [0, 30])
    real, calls = assembly.release_memory, []
    monkeypatch.setattr(assembly, "release_memory", lambda: (calls.append(1), real()))
    for n, kind in enumerate(("stl", "3mf", "step"), 1):
        r = admin.get(f"/api/projects/{slug}/assembly/export.{kind}")
        assert r.status_code == 200 and len(r.content) > 500, (kind, r.text[:200])
        assert len(calls) == n, kind


def test_chat_gets_a_small_copy_of_a_snapshot(admin, appmod):
    import base64
    import io
    from PIL import Image
    slug = mk(admin, "perf snapshot", [0])
    buf = io.BytesIO()
    Image.frombytes("RGB", (1950, 1283), os.urandom(1950 * 1283 * 3)).resize((1950, 1283)).save(buf, "PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    m = admin.post(f"/api/projects/{slug}/messages", json={"text": "look", "snapshot": url}).json()
    full = admin.get(m["snapshot"])
    assert full.content == buf.getvalue() and full.headers["content-type"] == "image/png"      # stored and served as sent
    for _ in range(2):                                        # made, then reused
        small = admin.get(m["snapshot"] + "?small=1")
        assert small.headers["content-type"] == "image/webp" and len(small.content) < len(full.content) // 3
        assert Image.open(io.BytesIO(small.content)).size == (800, 526)
    stored = appmod.Path(m["snapshot_path"])
    stored.write_bytes(b"not a picture")                      # unreadable: served as it is, never an error
    os.utime(stored, ns=(2 ** 62, 2 ** 62))
    assert admin.get(m["snapshot"] + "?small=1").content == b"not a picture"
