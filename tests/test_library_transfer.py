"""Contract 51: the component library exported to a .cladlib file and imported on another server."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import ROOT, new_user
from test_project_transfer import Fresh, rezip, edit_json, ok

from server import library

A = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
SEEDED = "bearing-608"


def step_bytes(cl, project, size):
    r = ok(cl.post(f"/api/projects/{project}/versions", json={"source": A + f"part = Box({size}, {size}, 5, align=MIN)\n", "message": "v"}))
    return ok(cl.get(f"/api/versions/{r['version']['id']}/files/part.step")).content


def add(cl, name, step, folder=None, **fields):
    data = {"name": name, "folder_id": "" if folder is None else str(folder), **fields}
    return ok(cl.post("/api/library", files={"file": (f"{name}.step", step, "application/step")}, data=data))


def revise(cl, slug, step, note):
    return ok(cl.post(f"/api/library/{slug}/revisions", files={"file": ("new.step", step, "application/step")}, data={"note": note}))


def export(cl, query=""):
    r = ok(cl.get("/api/library/export" + query))
    assert r.headers["content-disposition"].endswith('.cladlib"') and "-library-" in r.headers["content-disposition"]
    return r.content


def contents(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    return json.loads(z.read("manifest.json")), {i["slug"]: i for i in json.loads(z.read("data.json"))["items"]}


def send(cl, data):
    return cl.post("/api/library/import", content=data, headers={"content-type": "application/zip"})


def snapshot(server):
    """What an import could change: rows and files."""
    with server.db() as con:
        rows = [tuple(r) for t in ("library_items", "library_revisions", "library_folders")
                for r in con.execute(f"SELECT * FROM {t} ORDER BY id")]
    files = sorted((str(p.relative_to(server.data)), p.stat().st_size) for p in (server.data / "library").rglob("*"))
    return rows, files


def rev_hashes(root, iid):
    return {str(p.relative_to(root / str(iid))): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (root / str(iid)).rglob("*") if p.is_file()}


@pytest.fixture(scope="module")
def source(appmod, admin):
    """The exporting server: nested folders, an item with 3 revisions, specs and tags, a generator item."""
    project = ok(admin.post("/api/projects", json={"name": "Lib transfer source"}))["slug"]
    steps = [step_bytes(admin, project, s) for s in (10, 11, 12, 13, 14, 15, 16)]
    top = ok(admin.post("/api/library/folders", json={"name": "TL Bearings"}))["id"]
    sub = ok(admin.post("/api/library/folders", json={"name": "Linear", "parent_id": top}))["id"]
    three = add(admin, "TL three", steps[0], sub, tags="alpha,beta", description="three revisions",
                specs=json.dumps([{"key": "bore", "value": "8", "unit": "mm"}]))["slug"]
    revise(admin, three, steps[1], "second")
    revise(admin, three, steps[2], "third")
    one = add(admin, "TL block", steps[3], top)["slug"]
    loose = add(admin, "TL loose", steps[4])["slug"]
    seeded = library.seed_missing([SEEDED]) == [SEEDED]
    yield {"project": project, "steps": steps, "top": top, "sub": sub, "three": three, "one": one, "loose": loose}
    # leave the shared test server's library as it was: other test files count its items and folders
    ok(admin.delete(f"/api/projects/{project}"), code=(204,))
    with appmod.db() as con:
        slugs = [three, one, loose] + ([SEEDED] if seeded else [])
        rows = con.execute(f"SELECT id FROM library_items WHERE slug IN ({','.join('?' * len(slugs))}) OR slug LIKE 'tl-%'",
                           slugs).fetchall()
        for (iid,) in rows:
            con.execute("DELETE FROM library_revisions WHERE item_id=?", (iid,))
            con.execute("DELETE FROM library_items WHERE id=?", (iid,))
            shutil.rmtree(library.LIBDIR / str(iid), ignore_errors=True)
        con.execute("DELETE FROM library_folders WHERE id IN (?, ?)", (sub, top))


@pytest.fixture(scope="module")
def target(tmp_path_factory):
    f = Fresh(tmp_path_factory.mktemp("libtarget"))
    yield f
    f.stop()


@pytest.fixture(scope="module")
def whole(source, admin):
    return export(admin)


def item(server, slug):
    return ok(server.cl.get(f"/api/library/{slug}"))


def test_round_trip(appmod, admin, source, whole, target):
    manifest, items = contents(whole)
    assert manifest["format"] == "clad-library" and manifest["version"] == 1 and manifest["counts"]["left_out"] == 0
    mine = ok(admin.get("/api/library"))["items"]
    assert set(items) == {i["slug"] for i in mine} and manifest["counts"]["items"] == len(mine)
    assert items[source["three"]]["folder"] == ["TL Bearings", "Linear"] and len(items[source["three"]]["revisions"]) == 3
    assert items[SEEDED]["generator"] == SEEDED
    # a starter component that the target built itself is the same component
    env = {**os.environ, "CLAD_DATA": str(target.data), "CLAD_WORK": str(target.work)}
    subprocess.run([sys.executable, "-c", f"from server import app, library; assert library.seed_missing([{SEEDED!r}])"],
                   cwd=ROOT, env=env, check=True, capture_output=True, timeout=180)

    res = ok(send(target.cl, whole))
    assert (res["imported"], res["updated"], res["skipped"]) == (len(mine) - 1, 0, 1), res
    assert res["items"]["skipped"][0]["slug"] == SEEDED
    there = {i["slug"]: i for i in ok(target.cl.get("/api/library"))["items"]}
    assert set(there) == set(items)
    for slug in (source["three"], source["one"], source["loose"]):
        a, b = ok(admin.get(f"/api/library/{slug}")), item(target, slug)
        for k in ("name", "description", "tags", "specs", "generic", "rev", "folder_path", "created", "solids", "size"):
            assert a[k] == b[k], (slug, k)
        assert [(r["rev"], r["note"], r["creator"]) for r in a["revisions"]] == [(r["rev"], r["note"], r["creator"]) for r in b["revisions"]]
        with appmod.db() as con:
            iid = con.execute("SELECT id FROM library_items WHERE slug=?", (slug,)).fetchone()[0]
        assert rev_hashes(library.LIBDIR, iid) == rev_hashes(target.data / "library", b["id"])
        assert ok(target.cl.get(f"/api/library/{slug}/mesh?rev=1"))["faces"]
        assert ok(target.cl.get(f"/api/library/{slug}/step?rev=1")).content == ok(admin.get(f"/api/library/{slug}/step?rev=1")).content
        assert target.cl.get(b["thumbnail"]).status_code == 200 or b["thumbnail"] is None
    assert item(target, source["three"])["folder_path"] == "TL Bearings / Linear"


def test_again_changes_nothing(source, whole, target):
    before = snapshot(target)
    res = ok(send(target.cl, whole))
    assert (res["imported"], res["updated"]) == (0, 0) and res["skipped"] == len(contents(whole)[1])
    assert snapshot(target) == before


def test_new_revision_is_appended(admin, source, target):
    project = ok(target.cl.post("/api/projects", json={"name": "Pins"}))["slug"]
    ok(target.cl.post(f"/api/projects/{project}/library", json={"slug": source["one"], "name": "pinned"}))
    revise(admin, source["one"], source["steps"][5], "newer")
    ok(admin.patch(f"/api/library/{source['one']}", json={"description": "now with a second revision"}))
    res = ok(send(target.cl, export(admin)))
    assert res["items"]["updated"] == [source["one"]] and res["imported"] == 0, res
    b = item(target, source["one"])
    assert b["rev"] == 2 and b["description"] == "now with a second revision" and b["revision"]["note"] == "newer"
    assert ok(target.cl.get(f"/api/library/{source['one']}/step?rev=2")).content == \
        ok(admin.get(f"/api/library/{source['one']}/step?rev=2")).content
    part = next(p for p in ok(target.cl.get(f"/api/projects/{project}"))["parts"] if p["slug"] == "pinned")
    assert part["library"]["rev"] == 1 and part["library"]["outdated"]


def test_older_file_is_skipped(source, whole, target):
    """The target is ahead (it has the newer revision): an older export changes nothing and makes no copy."""
    res = ok(send(target.cl, whole))
    assert res["imported"] == 0 and {"slug": source["one"], "reason": "newer here"} in res["items"]["skipped"], res
    assert item(target, source["one"])["rev"] == 2


def test_diverged_history_is_a_new_item(admin, source, target):
    revise(target.cl, source["loose"], source["steps"][5], "theirs")
    revise(admin, source["loose"], source["steps"][6], "ours")
    theirs = item(target, source["loose"])
    res = ok(send(target.cl, export(admin, f"?items={source['loose']}")))
    assert res["items"]["imported"] == [source["loose"] + "-2"], res
    assert item(target, source["loose"]) == {**theirs}
    assert item(target, source["loose"] + "-2")["revision"]["note"] == "ours"
    res = ok(send(target.cl, export(admin, f"?items={source['loose']}")))
    assert (res["imported"], res["skipped"]) == (0, 1)


def test_folder_and_selection(admin, source, target):
    _, items = contents(export(admin, f"?folder={source['top']}"))
    assert set(items) == {source["three"], source["one"]}
    _, items = contents(export(admin, f"?folder={source['sub']}"))
    assert set(items) == {source["three"]} and items[source["three"]]["folder"] == ["Linear"]     # from the export root down
    _, items = contents(export(admin, f"?items={source['one']},{source['loose']}"))
    assert set(items) == {source["one"], source["loose"]}
    assert admin.get("/api/library/export?items=no-such").status_code == 404
    assert admin.get("/api/library/export?folder=999999").status_code == 404
    with target.db() as con:
        folders = con.execute("SELECT COUNT(*) FROM library_folders").fetchone()[0]
    ok(send(target.cl, export(admin, f"?folder={source['top']}")))
    with target.db() as con:
        assert con.execute("SELECT COUNT(*) FROM library_folders").fetchone()[0] == folders


def test_access(appmod, admin, source, whole, target):
    anon = TestClient(appmod.app)
    assert anon.get("/api/library/export").status_code == 401
    assert send(anon, whole).status_code == 401
    token = (appmod.DATA / "designer.token").read_text().strip()
    designer = TestClient(appmod.app, client=("10.9.0.2", 40000), headers={"Authorization": "Bearer " + token})
    assert designer.get("/api/library/export").status_code == 403
    assert designer.get(f"/api/library/export?items={source['one']}").status_code == 403
    assert send(designer, whole).status_code == 403
    service = TestClient(appmod.app, client=("127.0.0.1", 50009))
    assert service.get("/api/library/export").status_code == 200 and send(service, whole).status_code == 403
    assert ok(new_user(appmod, "libreader@example.com").get("/api/library/export")).content[:2] == b"PK"


def test_not_your_item(admin, source, target):
    """A user who may not edit an item gets neither its new revisions nor its metadata."""
    other = httpx.Client(base_url=target.url, timeout=300)
    ok(other.post("/api/auth/signup", json={"name": "Other", "password": "another pass 1"}))
    revise(admin, source["three"], source["steps"][3], "fourth")
    ok(admin.patch(f"/api/library/{source['three']}", json={"name": "Renamed"}))
    data = export(admin, f"?items={source['three']}")
    before = snapshot(target)
    res = ok(send(other, data))
    assert (res["imported"], res["updated"], res["skipped"]) == (0, 0, 1), res
    assert "admin" in res["items"]["skipped"][0]["reason"]
    assert snapshot(target) == before
    # under another slug it is still a copy of the same component: no second item, and still not theirs to extend
    res = ok(send(other, rezip(data, edit_json("data.json", lambda d: d["items"][0].update(slug="tl-copy")))))
    assert (res["imported"], res["updated"], res["skipped"]) == (0, 0, 1), res
    assert other.get("/api/library/tl-copy").status_code == 404 and snapshot(target) == before
    other.close()


def test_hostile_files_write_nothing(source, admin, target, monkeypatch, tmp_path):
    f = export(admin, f"?items={source['one']}")
    f = rezip(f, edit_json("data.json", lambda d: d["items"][0].update(slug="tl-hostile", folder=["TL Hostile"])))
    # geometry the target does not have, so that a file that got through would be seen
    f = rezip(f, lambda n, b: b + b"\n" if n.endswith(".brep") else b)

    def item_change(**kw):
        return edit_json("data.json", lambda d: d["items"][0].update(**kw))

    def rev_change(**kw):
        return edit_json("data.json", lambda d: d["items"][0]["revisions"][-1].update(**kw))

    def symlink(data):
        out = io.BytesIO(data)
        with zipfile.ZipFile(out, "a") as z:
            zi = zipfile.ZipInfo("files/library/1/rev-1/link.py")
            zi.create_system, zi.external_attr = 3, (0o120777 << 16)
            z.writestr(zi, "/etc/passwd")
        return out.getvalue()

    cases = {
        "not a zip": b"hello",
        "traversal": rezip(f, add=[("files/library/../../../escape.py", "x")]),
        "parent": rezip(f, add=[("../escape.py", "x")]),
        "absolute": rezip(f, add=[(str(tmp_path / "escape.py"), "x")]),
        "other area": rezip(f, add=[("files/data/x/escape.py", "x")]),
        "file type": rezip(f, add=[("files/library/1/rev-1/run.sh", "x")]),
        "symlink": symlink(f),
        "bad json": rezip(f, lambda n, b: b"{" if n == "data.json" else b),
        "deep json": rezip(f, lambda n, b: b"[" * 200000 if n == "data.json" else b),
        "no manifest": rezip(f, lambda n, b: None if n == "manifest.json" else b),
        "project file": rezip(f, edit_json("manifest.json", lambda m: m.update(format="clad-project"))),
        "no mesh": rezip(f, lambda n, b: None if n.endswith("/mesh.json") else b),
        "bad mesh": rezip(f, lambda n, b: b"{" if n.endswith("/mesh.json") else b),
        "slug": rezip(f, item_change(slug="../../escape")),
        "folder name": rezip(f, item_change(folder=["a/b"])),
        "folder type": rezip(f, item_change(folder="x")),
        "bbox": rezip(f, rev_change(bbox="{}")),
        "stats": rezip(f, rev_change(stats="[1]")),
        "rev": rezip(f, rev_change(rev="1; DROP TABLE library_items")),
        "twice": rezip(f, edit_json("data.json", lambda d: d["items"].append(dict(d["items"][0])))),
        "truncated": f[:len(f) // 2],
    }
    before = snapshot(target)
    for name, data in cases.items():
        r = send(target.cl, data)
        assert r.status_code == 400, f"{name}: {r.status_code} {r.text[:300]}"
    r = send(target.cl, rezip(f, edit_json("manifest.json", lambda m: m.update(version=2))))
    assert r.status_code == 400 and "newer Clad" in r.json()["detail"] and "library" in r.json()["detail"]
    assert snapshot(target) == before
    assert not list(target.data.parent.rglob("escape*")) and not list((target.data / "tmp").glob("import-*"))
    assert ok(send(target.cl, f))["imported"] == 1            # the file they were made from is fine


def test_size_limits(appmod, admin, source, monkeypatch):
    """In this process, where the limit can be set."""
    f = export(admin, f"?items={source['one']}")
    monkeypatch.setenv("CLAD_IMPORT_MAX_MB", "1")
    assert send(admin, b"x" * (2 * 1024 * 1024)).status_code == 413
    r = send(admin, rezip(f, add=[("files/library/1/rev-1/zeros.txt", b"\0" * (3 * 1024 * 1024))]))
    assert r.status_code == 413 and "unpacks" in r.json()["detail"], r.text


def test_failure_half_way_writes_nothing(appmod, admin, source, monkeypatch):
    from server import libtransfer
    data = rezip(export(admin, f"?folder={source['top']}"), lambda n, b: b + b"\n\n" if n.endswith(".brep") else b)
    real, calls = libtransfer.add_revision, []

    def breaks(*args):
        calls.append(1)
        if len(calls) == 3:
            raise OSError("disk gone")
        real(*args)
    monkeypatch.setattr(libtransfer, "add_revision", breaks)

    def state():
        with appmod.db() as con:
            rows = [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("library_items", "library_revisions", "library_folders")]
        return rows, sorted(p.relative_to(library.LIBDIR) for p in library.LIBDIR.rglob("*"))
    before = state()
    with pytest.raises(OSError):
        send(admin, data)
    assert len(calls) == 3 and state() == before


def test_cli(admin, source, target, tmp_path):
    env = {**os.environ, "CLAD_URL": target.url, "CLAD_DATA": str(target.data), "CLAD_PASSWORD": "another pass 1"}
    env.pop("CLAD_TOKEN", None)
    env.pop("CLAD_USER", None)

    def clad(*args, **extra):
        return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], env={**env, **extra}, capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL)

    out = tmp_path / "out.cladlib"
    r = clad("library", "export", str(out), "--folder", "TL Bearings/Linear")
    assert r.returncode == 0, r.stdout + r.stderr
    got = set(contents(out.read_bytes())[1])
    assert source["three"] in got and source["one"] not in got
    r = clad("library", "export", str(out), "--items", source["one"])
    assert r.returncode == 0 and set(contents(out.read_bytes())[1]) == {source["one"]}
    r = clad("library", "export", str(tmp_path / "no.cladlib"), "--folder", "Nope")
    assert r.returncode != 0 and not (tmp_path / "no.cladlib").exists()
    r = clad("library", "import", str(out))
    assert r.returncode != 0 and "--user" in r.stderr, r.stdout + r.stderr
    r = clad("library", "import", str(out), "--user", "New")
    assert r.returncode == 0 and "Imported 0, updated 0, skipped 1" in r.stdout, r.stdout + r.stderr


def test_project_import_then_library_import_makes_no_copy(admin, source, tmp_path_factory):
    """A project brings the components it uses; a later library import finds those copies (whatever their slug) and only
    adds the revisions they lack. The other way round, a project import reuses what a library import brought."""
    project = ok(admin.post("/api/projects", json={"name": "Uses three"}))["slug"]
    ok(admin.post(f"/api/projects/{project}/library", json={"slug": source["three"], "name": "three-part"}))
    cladproj = ok(admin.get(f"/api/projects/{project}/export")).content
    other = Fresh(tmp_path_factory.mktemp("libboth"))
    try:
        ok(other.cl.post("/api/projects/import", content=cladproj, headers={"content-type": "application/zip"}))
        n = ok(admin.get(f"/api/library/{source['three']}"))["rev"]
        have = item(other, source["three"])
        assert have["rev"] == n and have["folder_path"] == "Imported"
        res = ok(send(other.cl, export(admin, f"?items={source['three']}")))
        assert res["imported"] == 0 and res["items"]["skipped"] == [{"slug": source["three"], "reason": "already here"}], res
        revise(admin, source["three"], source["steps"][6], "fourth")
        res = ok(send(other.cl, export(admin, f"?items={source['three']}")))
        assert res["items"]["updated"] == [source["three"]] and res["imported"] == 0, res
        assert item(other, source["three"])["rev"] == n + 1
        assert not ok(other.cl.get("/api/library", params={"q": "TL three"}))["items"][1:]   # still one
        # and the other way: a second project import attaches to that component instead of adding one
        ok(other.cl.post("/api/projects/import", content=cladproj, headers={"content-type": "application/zip"}))
        assert len(ok(other.cl.get("/api/library", params={"q": "TL three"}))["items"]) == 1
    finally:
        other.stop()
        ok(admin.delete(f"/api/projects/{project}"), code=(204,))
