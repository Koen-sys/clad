"""Contract 44: a project exported to one .cladproj file and imported again, on this server and on a fresh one."""
import hashlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import BOX, PNG, PNG_URL, ROOT, new_user
from test_accounts import _free_port

from server import transfer
from server.print import profiles
from server.sim.solvers import available

A = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
BLOCK = A + "part = Box(20, 20, 5, align=MIN)\n"
BLOCK2 = A + "part = Box(20, 20, 5, align=MIN) - Cylinder(3, 5, align=MIN)\n"
CUP = A + "part = Cylinder(10, 28, align=MIN) - Pos(0, 0, 3) * Cylinder(7, 25, align=MIN)\n"
SPRING = "part = compression_spring(od=12, wire=0.8, free=50, coils=8.5)\n"
SLICER = profiles.slicer_status()[0]


def ok(r, code=(200, 201)):
    assert r.status_code in code, f"{r.status_code} {r.text[:500]}"
    return r.json() if "json" in r.headers.get("content-type", "") else r


def wait(cl, url, done=("done", "ready", "failed", "cancelled"), timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        r = ok(cl.get(url))
        if r["status"] in done:
            return r
        time.sleep(0.4)
    raise AssertionError(f"{url} stayed {r['status']}")


def build(cl, slug, part, source):
    return ok(cl.post(f"/api/projects/{slug}/parts/{part}/versions", json={"source": source, "message": part}))["version"]["id"]


def face(cl, vid, z, nz):
    mesh = ok(cl.get(f"/api/versions/{vid}/mesh"))
    return next(f["id"] for f in mesh["faces"] if f["type"] == "PLANE" and abs(f["center"][2] - z) < 1e-3 and f["normal"][2] == nz)


def projects_on_disk(appmod):
    with appmod.db() as con:
        rows = con.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        lib = con.execute("SELECT COUNT(*) FROM library_items").fetchone()[0]
    return (rows, lib, sorted(p.name for p in (appmod.DATA / "projects").iterdir()),
            sorted(p.name for p in appmod.WORK.iterdir()))


@pytest.fixture(scope="module")
def owner(appmod, admin):
    return new_user(appmod, "transfer@example.com")


@pytest.fixture(scope="module")
def small(owner):
    """A project with one built part and a comment: cheap, for access and hostile-file tests."""
    slug = ok(owner.post("/api/projects", json={"name": "Transfer Small"}))["slug"]
    ok(owner.post(f"/api/projects/{slug}/parts", json={"name": "block"}))
    vid = build(owner, slug, "block", BLOCK)
    ok(owner.post(f"/api/projects/{slug}/parts/block/comments",
                  json={"version_id": vid, "text": "hi", "selections": [], "snapshot": PNG_URL}))
    r = ok(owner.get(f"/api/projects/{slug}/export"))
    return {"slug": slug, "vid": vid, "file": r.content}


@pytest.fixture(scope="module")
def rich(appmod, service, admin):
    """One project with every kind of data."""
    cl = admin
    slug = ok(cl.post("/api/projects", json={"name": "Transfer Rich", "description": "everything"}))["slug"]
    p = f"/api/projects/{slug}"
    for name in ("block", "cup", "spring"):
        ok(cl.post(f"{p}/parts", json={"name": name}))
    build(cl, slug, "block", BLOCK)
    vid = build(cl, slug, "block", BLOCK2)
    build(cl, slug, "cup", CUP)
    build(cl, slug, "spring", SPRING)

    # an imported STEP part, a library component (placed, and used by code)
    step = ok(cl.get(f"/api/versions/{vid}/files/part.step")).content
    ok(cl.post(f"{p}/import", files={"file": ("bought.step", step, "application/step")}))
    comp = ok(cl.post("/api/library", files={"file": ("ring.step", step, "application/step")},
                      data={"name": "Transfer ring", "generic": "true"}))
    ok(cl.post(f"{p}/library", json={"slug": comp["slug"], "name": "ring"}))
    ok(cl.post(f"{p}/parts", json={"name": "holder"}))
    build(cl, slug, "holder", A + f"part = Box(30, 30, 8, align=MIN) - library({comp['slug']!r})\n")

    ok(cl.put(f"{p}/assembly", json=[]))          # the imports placed parts already: start empty
    ok(cl.put(f"{p}/assembly", json=[{"part": "block", "name": "base", "at": [0, 0, 0]}, {"part": "block", "name": "top", "at": [0, 0, 35]},
                                     {"part": "spring", "name": "spring", "at": [60, 0, 0]}, {"part": "bought", "at": [100, 0, 0]},
                                     {"part": "ring", "at": [140, 0, 0]}, {"part": "cup", "at": [-60, 0, 0]}]))
    inst = {i["name"]: i["id"] for i in ok(cl.get(f"{p}/assembly"))["instances"]}
    top, bottom = f"{inst['base']}:face:{face(cl, vid, 5, 1)}", f"{inst['top']}:face:{face(cl, vid, 0, -1)}"
    ok(service.post(f"{p}/mates", json={"type": "slider", "a": top, "b": bottom, "value": 30, "limits": "0:80"}))
    ok(service.patch(f"{p}/assembly/instances/{inst['spring']}/flex", json={"between": [top, bottom]}))
    ok(cl.put(f"{p}/printlist/instances/{inst['base']}", json={"printed": True}))

    sel = {"kind": "face", "id": face(cl, vid, 5, 1), "instance": inst["base"]}
    c = ok(cl.post(f"{p}/parts/block/comments", json={"version_id": vid, "text": "thicker", "selections": [sel],
                                                      "instance_id": inst["base"], "world_point": [1, 2, 5],
                                                      "snapshot": PNG_URL, "images": [PNG_URL]}))
    ok(service.post(f"/api/comments/{c['id']}/replies", json={"text": "why?", "author": "claude"}))
    ok(cl.post(f"{p}/parts/block/comments", json={"version_id": vid, "text": "later", "selections": [], "draft": True}))
    ok(cl.post(f"{p}/parts/block/comments", json={"version_id": vid, "text": "in batch", "selections": [], "draft": True}))
    ok(cl.post(f"{p}/batches/send", json={"note": "both"}))
    ok(cl.post(f"{p}/messages", data={"text": "look", "selections": json.dumps([{"kind": "part", "instance": inst["cup"]}])},
               files={"image": ("a.png", PNG, "image/png")}))
    ok(cl.post(f"{p}/messages", json={"text": "with snapshot", "snapshot": PNG_URL}))
    ok(service.post(f"{p}/ask", json={"question": "which one?", "options": ["a", "b"], "comment_id": c["id"]}))
    ok(cl.post(f"{p}/messages", json={"text": "a"}))

    if available()[0]:
        sid = ok(cl.post(f"{p}/sims", json={"name": "hold"}))["id"]
        mate = ok(service.get(f"{p}/mates"))["mates"][0]["id"]
        ok(cl.patch(f"/api/sims/{sid}", json={
            "bodies": [{"instance": inst["base"], "material": {"key": "PLA"}}], "mates": {str(mate): "locked"},
            "bcs": [{"id": "fix", "kind": "fixed", "name": "f", "face_ids": [face(cl, vid, 0, -1)], "version_id": vid},
                    {"id": "load", "kind": "force", "name": "l", "face_ids": [face(cl, vid, 5, 1)], "version_id": vid,
                     "magnitude": 10, "dir": {"mode": "normal_in"}}]}))
        n = ok(cl.post(f"/api/sims/{sid}/run"), (200, 201, 202))["n"]
        run = wait(cl, f"/api/sims/{sid}/runs/{n}")
        assert run["status"] == "done", run.get("error")
    rid = ok(cl.post(f"{p}/renders", json={"size": "160x100", "quality": "draft"}), (200, 201, 202))["id"]
    assert wait(cl, f"{p}/renders/{rid}")["status"] == "done"
    ok(cl.put(f"{p}/render-materials", json={"part": "cup", "preset": "steel"}))
    if SLICER:
        ok(cl.put(f"{p}/prints/setup", json={"parts": [{"part": "block", "material": "Bambu PLA Basic"}]}))
        jid = ok(cl.post(f"{p}/prints", json={"printer": "Bambu Lab A1 mini", "nozzle": "0.4", "part": "block",
                                              "materials_confirmed": True, "review": False}))["id"]
        job = wait(cl, f"{p}/prints/{jid}")
        assert job["status"] == "ready", job

    # what the UI cannot make cheaply: a generative study with a finished run, a given stiffness value
    with appmod.db() as con:
        pid = con.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()[0]
        part = con.execute("SELECT id FROM parts WHERE project_id=? AND slug='block'", (pid,)).fetchone()[0]
        gid = con.execute("INSERT INTO gen_studies(project_id, name, config, created, updated) VALUES(?,?,?,1,1)", (
            pid, "shape", json.dumps({"design": {"part": "block", "version": vid}, "regions": [], "supports": [], "cases": [],
                                      "settings": {}}))).lastrowid
        con.execute("INSERT INTO gen_runs(study_id, project_id, n, status, snapshot, log, summary, created) VALUES(?,?,1,'done',?,'','{}',1)",
                    (gid, pid, json.dumps({"design": {"part": "block", "part_id": part, "version_id": vid, "version_num": 2}})))
        con.execute("INSERT INTO sim_known(project_id, key, text, created) VALUES(?,?,?,1)",
                    (pid, f"fixed:inst:{inst['base']}||100", "datasheet"))
    d = appmod.DATA / "projects" / str(pid) / "gens" / str(gid) / "runs" / "1"
    d.mkdir(parents=True)
    (d / "results.json").write_text(json.dumps({"version_id": vid, "cases": []}))
    r = ok(cl.get(f"{p}/export"))
    assert r.headers["content-disposition"].startswith(f'attachment; filename="{slug}-') and ".cladproj" in r.headers["content-disposition"]
    return {"slug": slug, "pid": pid, "file": r.content}


class Fresh:
    """Another Clad server with its own, empty data directory."""
    def __init__(self, tmp):
        self.data, self.work, port = tmp / "data", tmp / "work", _free_port()
        env = {**os.environ, "CLAD_DATA": str(self.data), "CLAD_WORK": str(self.work), "CLAD_BACKUP_DIR": str(tmp / "bk")}
        self.url = f"http://127.0.0.1:{port}"
        self.log = open(tmp / "server.log", "w")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                                     cwd=ROOT, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(200):
            try:
                urllib.request.urlopen(self.url + "/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        self.cl = httpx.Client(base_url=self.url, timeout=300)
        ok(self.cl.post("/api/auth/signup", json={"email": "new@example.com", "name": "New", "password": "another pass 1"}))

    def db(self):
        con = sqlite3.connect(self.data / "clad.db")
        con.row_factory = sqlite3.Row
        return con

    def stop(self):
        self.cl.close()
        self.proc.terminate()
        self.proc.wait(30)
        self.log.close()


@pytest.fixture(scope="module")
def fresh(tmp_path_factory):
    f = Fresh(tmp_path_factory.mktemp("fresh"))
    # other data first, so that the ids of the imported project differ from the exported ones
    for name in ("one", "two"):
        slug = ok(f.cl.post("/api/projects", json={"name": name}))["slug"]
        ok(f.cl.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}))
    ok(f.cl.post("/api/projects/one/messages", json={"text": "unrelated"}))
    yield f
    f.stop()


def post_file(cl, data):
    return cl.post("/api/projects/import", content=data, headers={"content-type": "application/zip"})


def hashes(root, pid, con):
    """{(part slug, version num, file): sha256} of every stored version file."""
    out = {}
    for v in con.execute("SELECT v.num, v.part_id, pt.slug FROM versions v JOIN parts pt ON pt.id=v.part_id "
                         "WHERE v.project_id=? AND v.pruned=0", (pid,)):
        d = root / "projects" / str(pid) / "parts" / str(v["part_id"]) / f"v{v['num']}"
        for f in d.rglob("*"):
            if f.is_file() and not f.name.startswith(".") and not f.name.endswith(".failed") and ".tmp." not in f.name:
                out[(v["slug"], v["num"], str(f.relative_to(d)))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def renders(cl, slug):
    r = ok(cl.get(f"/api/projects/{slug}/renders"))
    return r["renders"] if isinstance(r, dict) else r


def summary(cl, slug):
    """What the API shows of a project, without ids."""
    p = f"/api/projects/{slug}"
    pj = ok(cl.get(p))
    asm = ok(cl.get(f"{p}/assembly"))
    names = {i["id"]: i["name"] for i in asm["instances"]}
    comments = ok(cl.get(f"{p}/comments", params={"all": 1}))
    messages = ok(cl.get(f"{p}/messages"))
    messages = messages["messages"] if isinstance(messages, dict) else messages
    mates = ok(cl.get(f"{p}/mates"))
    return {
        "parts": sorted((x["slug"], x["kind"], x["version_count"], x["status"], x["instances"], x["group"]) for x in pj["parts"]),
        "instances": sorted((i["name"], [round(v, 3) for row in i["matrix"] for v in row], (i.get("flex") or {}).get("status"),
                             (i.get("flex") or {}).get("length")) for i in asm["instances"]),
        "mates": sorted((m["type"], m["status"]) for m in mates["mates"]),
        "comments": sorted((c["text"], c["status"], c["match"], names.get(c["instance_id"]), c["version_num"],
                            tuple(r["text"] for r in c["replies"]), len(c["images"]), bool(c["snapshot"]),
                            tuple((s["kind"], s.get("id"), names.get(s.get("instance"))) for s in c["selections"])) for c in comments),
        "messages": [(m["author"], m["text"], len(m.get("images") or []), bool(m["snapshot"]), m.get("kind"),
                      tuple(names.get(s.get("instance")) for s in m["selections"])) for m in messages],
        "sims": sorted((s["name"], s["type"]) for s in ok(cl.get(f"{p}/sims"))),
        "renders": len(renders(cl, slug)),
        "printed": sorted(names[i["id"]] for i in asm["instances"] if i.get("printed")),
    }


def test_round_trip_on_a_fresh_server(appmod, admin, rich, fresh):
    r = post_file(fresh.cl, rich["file"])
    res = ok(r)
    slug = res["project"]["slug"]
    assert slug == rich["slug"] and res["parts"] == 6 and res["library_added"] == ["Transfer ring"]
    pid = res["project"]["id"]
    assert pid != rich["pid"]
    a, b = summary(admin, rich["slug"]), summary(fresh.cl, slug)
    for key in a:
        assert a[key] == b[key], key
    assert b["printed"] == ["base"] and b["mates"] == [("slider", "ok")]

    with appmod.db() as src, fresh.db() as dst:
        u = dst.execute("SELECT id FROM users").fetchone()[0]
        assert dst.execute("SELECT owner_id FROM projects WHERE id=?", (pid,)).fetchone()[0] == u
        for table in transfer.SPEC:
            q = "SELECT COUNT(*) FROM {} WHERE {}".format(table, {
                "render_materials": "part_id IN (SELECT id FROM parts WHERE project_id=?)",
                "comment_anchors": "comment_id IN (SELECT id FROM comments WHERE project_id=?)",
                "replies": "comment_id IN (SELECT id FROM comments WHERE project_id=?)"}.get(table, "project_id=?"))
            assert src.execute(q, (rich["pid"],)).fetchone()[0] == dst.execute(q, (pid,)).fetchone()[0], table
        # code and every version file, byte for byte
        a_files, b_files = hashes(appmod.DATA, rich["pid"], src), hashes(fresh.data, pid, dst)
        late = {k for k in set(a_files) ^ set(b_files) if k[2] == "thumb.png"}      # pictures are also drawn later
        assert {k: x for k, x in a_files.items() if k not in late} == {k: x for k, x in b_files.items() if k not in late}
        assert len(b_files) > 60
        inst = {r[0] for r in dst.execute("SELECT id FROM instances WHERE project_id=?", (pid,))}
        versions = {r[0] for r in dst.execute("SELECT id FROM versions WHERE project_id=?", (pid,))}
        flex = json.loads(dst.execute("SELECT flex FROM instances WHERE project_id=? AND flex IS NOT NULL", (pid,)).fetchone()[0])
        assert {flex["a"]["inst"], flex["b"]["inst"]} <= inst
        for m in dst.execute("SELECT * FROM mates WHERE project_id=?", (pid,)):
            assert {m["a_inst"], m["b_inst"], json.loads(m["a_conn"])["inst"], json.loads(m["b_conn"])["inst"]} <= inst
        for s in dst.execute("SELECT * FROM sim_runs WHERE project_id=?", (pid,)):
            snap = json.loads(s["snapshot"])
            assert snap["study"]["id"] == s["study_id"]
            assert all(x["version_id"] in versions and x["instance"] in inst for x in snap["bodies"])
        gen = json.loads(dst.execute("SELECT snapshot FROM gen_runs WHERE project_id=?", (pid,)).fetchone()[0])
        assert gen["design"]["version_id"] in versions
        gid = dst.execute("SELECT id FROM gen_studies WHERE project_id=?", (pid,)).fetchone()[0]
        out = json.loads((fresh.data / "projects" / str(pid) / "gens" / str(gid) / "runs" / "1" / "results.json").read_text())
        assert out["version_id"] == gen["design"]["version_id"]
        key = dst.execute("SELECT key FROM sim_known WHERE project_id=?", (pid,)).fetchone()[0]
        assert int(key.split(":")[2].split("|")[0]) in inst
        mate = dst.execute("SELECT id FROM mates WHERE project_id=?", (pid,)).fetchone()[0]
        if available()[0]:
            cfg = json.loads(dst.execute("SELECT config FROM sim_studies WHERE project_id=?", (pid,)).fetchone()[0])
            assert cfg["mates"] == {str(mate): "locked"} and cfg["bodies"][0]["instance"] in inst
        assert not dst.execute("SELECT 1 FROM messages WHERE project_id=? AND read_by_claude=0", (pid,)).fetchone()
        paths = [r[0] for r in dst.execute("SELECT snapshot FROM comments WHERE project_id=? AND snapshot IS NOT NULL", (pid,))]
        assert paths and all(Path(x).is_file() and str(fresh.data) in x for x in paths)
        assert dst.execute("SELECT f.name FROM library_folders f JOIN library_items i ON i.folder_id=f.id "
                           "WHERE i.name='Transfer ring'").fetchone()[0] == "Imported"

    # work dirs, meshes, stored results: all served without building anything
    for part in ok(fresh.cl.get(f"/api/projects/{slug}"))["parts"]:
        assert (Path(part["work_dir"]) / "part.py").is_file(), part["slug"]
        assert ok(fresh.cl.get(part["mesh"]))["faces"]
        ok(fresh.cl.get(part["mesh"] + ".bin"), (200,))
    assert (fresh.work / slug / "bought" / "source.step").is_file()
    for i in ok(fresh.cl.get(f"/api/projects/{slug}/assembly"))["instances"]:
        assert not str(i.get("geom_key", "")).endswith("~"), "the built length of the spring came along"
    for c in ok(fresh.cl.get(f"/api/projects/{slug}/comments", params={"all": 1})):
        for url in ([c["snapshot"]] if c["snapshot"] else []) + c["images"]:
            ok(fresh.cl.get(url), (200,))
    rid = renders(fresh.cl, slug)[0]["id"]
    assert ok(fresh.cl.get(f"/api/projects/{slug}/renders/{rid}/file"), (200,)).content.startswith(b"\x89PNG")
    if available()[0]:
        sid = ok(fresh.cl.get(f"/api/projects/{slug}/sims"))[0]["id"]
        ok(fresh.cl.get(f"/api/sims/{sid}/runs/1/results"), (200,))
        ok(fresh.cl.get(f"/api/sims/{sid}/runs/1/surface"), (200,))
    if SLICER:
        with fresh.db() as dst:
            jid = dst.execute("SELECT id FROM print_jobs WHERE project_id=?", (pid,)).fetchone()[0]
        ok(fresh.cl.get(f"/api/projects/{slug}/prints/{jid}/file"), (200,))
        ok(fresh.cl.get(f"/api/projects/{slug}/prints/{jid}/mesh/block"), (200,))

    # again: a second project, the identical component is reused
    again = ok(post_file(fresh.cl, rich["file"]))
    assert again["project"]["slug"] == f"{rich['slug']}-2" and again["library_added"] == []
    with fresh.db() as dst:
        assert dst.execute("SELECT COUNT(*) FROM library_items WHERE name='Transfer ring'").fetchone()[0] == 1


def test_component_name_taken_by_another(fresh, rich):
    """The destination has a different component under the same slug: the import gets its own and the code follows."""
    ok(post_file(fresh.cl, rich["file"]))         # the component is here ...
    with fresh.db() as dst:                        # ... but no longer usable, and its name stays taken
        dst.execute("UPDATE library_items SET deleted=1, deleted_at=? WHERE slug='transfer-ring'", (time.time(),))
    res = ok(post_file(fresh.cl, rich["file"]))
    slug = res["project"]["slug"]
    assert res["library_added"] == ["Transfer ring"]
    code = (fresh.work / slug / "holder" / "part.py").read_text()
    assert 'library("transfer-ring-2")' in code
    part = next(p for p in ok(fresh.cl.get(f"/api/projects/{slug}"))["parts"] if p["slug"] == "holder")
    stored = ok(fresh.cl.get(f"/api/versions/{part['latest']['id']}/files/part.py"), (200,)).text
    assert stored == code and part["latest"]["stats"]["library"][0]["slug"] == "transfer-ring-2"


def test_cli(fresh, small, tmp_path):
    env = {**os.environ, "CLAD_URL": fresh.url, "CLAD_DATA": str(fresh.data)}
    env.pop("CLAD_TOKEN", None)

    def clad(*args):
        return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], env=env, capture_output=True, text=True, timeout=120)

    f = tmp_path / "in.cladproj"
    f.write_bytes(small["file"])
    r = clad("import-project", str(f))
    assert r.returncode == 0 and "transfer-small" in r.stdout, r.stdout + r.stderr
    with fresh.db() as dst:
        assert dst.execute("SELECT owner_id FROM projects WHERE slug='transfer-small'").fetchone()[0] is None   # service: unowned
    out = tmp_path / "out.cladproj"
    r = clad("export", "transfer-small", str(out))
    assert r.returncode == 0 and zipfile.ZipFile(out).testzip() is None, r.stdout + r.stderr
    r = clad("export", "no-such", str(tmp_path / "x.cladproj"))
    assert r.returncode != 0 and not (tmp_path / "x.cladproj").exists() and not (tmp_path / "x.cladproj.part").exists()


def test_access(appmod, admin, owner, second, small):
    assert second.get(f"/api/projects/{small['slug']}/export").status_code == 404
    anon = TestClient(appmod.app)
    assert anon.get(f"/api/projects/{small['slug']}/export").status_code == 401
    assert post_file(anon, small["file"]).status_code == 401
    token = (appmod.DATA / "designer.token").read_text().strip()
    designer = TestClient(appmod.app, client=("10.9.0.2", 40000), headers={"Authorization": "Bearer " + token})
    host = ok(admin.post("/api/projects", json={"name": "Designer host"}))["slug"]
    before = projects_on_disk(appmod)
    assert designer.get(f"/api/projects/{host}/export").status_code == 403
    assert post_file(designer, small["file"]).status_code == 403
    assert designer.post("/api/projects/import", files={"file": ("a.cladproj", small["file"], "application/zip")}).status_code == 403
    assert projects_on_disk(appmod) == before
    # the importer owns the new project; the multipart form works too
    r = ok(second.post("/api/projects/import", files={"file": ("a.cladproj", small["file"], "application/zip")}))
    slug = r["project"]["slug"]
    assert slug != small["slug"]
    assert second.get(f"/api/projects/{slug}").status_code == 200 and owner.get(f"/api/projects/{slug}").status_code == 404
    assert second.get(f"/api/projects/{small['slug']}").status_code == 404


def rezip(data, change=None, add=()):
    """The archive with entries changed (change(name, bytes) -> bytes or None to drop) and added."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for zi in src.infolist():
            b = src.read(zi)
            b = change(zi.filename, b) if change else b
            if b is not None:
                dst.writestr(zi.filename, b)
        for name, b in add:
            dst.writestr(name, b)
    return out.getvalue()


def edit_json(member, fn):
    def change(name, b):
        if name != member:
            return b
        x = json.loads(b)
        fn(x)
        return json.dumps(x)
    return change


def symlink_entry(data):
    out = io.BytesIO(data)
    with zipfile.ZipFile(out, "a") as z:
        zi = zipfile.ZipInfo("files/work/block/link.py")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(zi, "/etc/passwd")
    return out.getvalue()


def test_hostile_files_write_nothing(appmod, owner, small, monkeypatch, tmp_path):
    f = small["file"]

    def part_slug(d):
        d["parts"][0]["slug"] = "../../escape"

    def print_run(d):
        d["print_jobs"].append({"id": 1, "status": "ready", "printer": "p", "nozzle": "0.4", "config": "{}", "review": "none",
                                "review_seen": 0, "created": 1.0, "result": json.dumps({"run": "../../..", "chosen": "x"})})

    def render_file(d):
        d["renders"].append({"id": 1, "kind": "still", "config": "{}", "status": "done", "files": '["../../secret.key"]',
                             "created": 1.0})

    def wrong_type(d):
        d["versions"][0]["num"] = "1; DROP TABLE projects"

    def doubled(d):
        d["parts"].append(dict(d["parts"][0]))

    cases = {
        "not a zip": b"hello, this is not a project",
        "traversal": rezip(f, add=[("files/data/../../../escape.py", "x")]),
        "parent": rezip(f, add=[("../escape.py", "x")]),
        "absolute": rezip(f, add=[(str(tmp_path / "escape.py"), "x")]),
        "backslash": rezip(f, add=[("files/work/block/..\\..\\escape.py", "x")]),
        "hidden": rezip(f, add=[("files/work/block/.bashrc.py", "x")]),
        "file type": rezip(f, add=[("files/work/block/run.sh", "x")]),
        "symlink": symlink_entry(f),
        "not a png": rezip(f, lambda n, b: b"<script>" if "/snapshots/" in n else b),
        "bad json": rezip(f, lambda n, b: b"{" if n == "data.json" else b),
        "deep json": rezip(f, lambda n, b: b"[" * 200000 if n == "data.json" else b),
        "bad mesh json": rezip(f, lambda n, b: b"{" if n.endswith("mesh.json") else b),
        "no manifest": rezip(f, lambda n, b: None if n == "manifest.json" else b),
        "part slug": rezip(f, edit_json("data.json", part_slug)),
        "print run": rezip(f, edit_json("data.json", print_run)),
        "render file": rezip(f, edit_json("data.json", render_file)),
        "wrong type": rezip(f, edit_json("data.json", wrong_type)),
        "repeated ids": rezip(f, edit_json("data.json", doubled)),
        "truncated": f[:len(f) // 2],
    }
    before = projects_on_disk(appmod)
    for name, data in cases.items():
        r = post_file(owner, data)
        assert r.status_code == 400, f"{name}: {r.status_code} {r.text[:300]}"
    newer = rezip(f, edit_json("manifest.json", lambda m: m.update(version=2)))
    r = post_file(owner, newer)
    assert r.status_code == 400 and "newer Clad" in r.json()["detail"]
    # size limits: the file itself, and what it unpacks to
    monkeypatch.setenv("CLAD_IMPORT_MAX_MB", "1")
    r = post_file(owner, b"x" * (2 * 1024 * 1024))
    assert r.status_code == 413, r.text
    bomb = rezip(f, add=[("files/work/block/zeros.txt", b"\0" * (3 * 1024 * 1024))])
    assert len(bomb) < 1024 * 1024
    r = post_file(owner, bomb)
    assert r.status_code == 413 and "unpacks" in r.json()["detail"], r.text
    assert projects_on_disk(appmod) == before
    assert not list(tmp_path.rglob("escape*")) and not list(appmod.DATA.parent.rglob("escape*"))
    assert not list((appmod.DATA / "tmp").glob("import-*"))


def test_foreign_ids_point_at_nothing(appmod, owner, small):
    """A file cannot reach another project through the ids stored in it."""
    with appmod.db() as con:            # a real version of somebody else's project
        other = con.execute("SELECT v.id FROM versions v JOIN projects p ON p.id=v.project_id WHERE p.slug NOT LIKE "
                            "'transfer-small%' ORDER BY v.id LIMIT 1").fetchone()[0]

    def evil(d):
        d["print_jobs"].append({"id": 1, "status": "failed", "printer": "p", "nozzle": "0.4", "review": "waiting", "review_seen": 0,
                                "created": 1.0, "config": json.dumps({"parts": [{"part": "block", "version_id": str(other)}]})})
    res = ok(post_file(owner, rezip(small["file"], edit_json("data.json", evil))))
    with appmod.db() as con:
        r = con.execute("SELECT * FROM print_jobs WHERE project_id=?", (res["project"]["id"],)).fetchone()
    assert json.loads(r["config"])["parts"][0]["version_id"] == -1 and r["review"] == "none"


def test_every_project_column_is_carried(appmod):
    """A new table or column of a project must be added to transfer.SPEC (or named as left out)."""
    with appmod.db() as con:
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({t})")}
            if "project_id" not in cols and t not in ("comment_anchors", "replies", "render_materials"):
                continue
            if t in transfer.SKIPPED_TABLES:
                continue
            assert t in transfer.SPEC, t
            assert cols - {"project_id"} - set(transfer.SPEC[t]) - ({"id"} if t == "sim_guard" else set()) == set(), t
        cols = {r[1] for r in con.execute("PRAGMA table_info(projects)")}
        assert cols - {"id", "owner_id"} == set(transfer.PROJECT_SPEC)


def test_rewrite_library():
    src = 'a = library("old")  # library("old")\nb = library(\'old\', rev=2) - library("other")\ns = "library(\\"old\\")"\n'
    out = transfer.rewrite_library(src, {"old": ("new-1", {2: 5})})
    assert out == 'a = library("new-1")  # library("old")\nb = library("new-1", rev=5) - library("other")\ns = "library(\\"old\\")"\n'
