"""What the start page (contract 27) needs from the server: edits per part, part pictures, and a part delete that
leaves nothing behind and is refused while the part is being built."""
import json
import os
import sqlite3
import time

from conftest import BOX, PNG_URL, new_user


def project(cl, name, parts=("a", "b")):
    slug = cl.post("/api/projects", json={"name": name}).json()["slug"]
    for p in parts:
        assert cl.post(f"/api/projects/{slug}/parts", json={"name": p}).status_code == 201
        assert cl.post(f"/api/projects/{slug}/parts/{p}/versions", json={"source": BOX, "message": "v1"}).status_code == 201
    return slug


def part(cl, slug, name):
    return next(x for x in cl.get(f"/api/projects/{slug}").json()["parts"] if x["slug"] == name)


def rows(appmod, sql, *args):
    con = sqlite3.connect(appmod.DB_PATH)
    try:
        out = con.execute(sql, args).fetchall()
        con.commit()
        return out
    finally:
        con.close()


def test_edits_per_part(service):
    slug = project(service, "Edit Counts")
    vid = part(service, slug, "a")["latest"]["id"]
    ids = [service.post(f"/api/projects/{slug}/parts/a/comments",
                        json={"version_id": vid, "text": t, "selections": [], "snapshot": PNG_URL}).json()["id"] for t in ("x", "y")]
    assert service.patch(f"/api/comments/{ids[0]}", json={"status": "resolved"}).status_code == 200
    a, b = part(service, slug, "a"), part(service, slug, "b")
    assert (a["edits"], a["open_edits"], b["edits"], b["open_edits"]) == (2, 1, 0, 0)
    assert service.get(f"/api/projects/{slug}/parts/a").json()["open_edits"] == 1
    listed = next(p for p in service.get("/api/projects").json() if p["slug"] == slug)
    assert [x["open_edits"] for x in listed["parts"]] == [1, 0]


def test_delete_leaves_no_mates_or_print_rows(appmod, service):
    slug = project(service, "Delete Clean", ("base", "arm"))
    for name, at in (("base", [0, 0, 0]), ("arm", [40, 0, 0]), ("base", [80, 0, 0])):
        assert service.post(f"/api/projects/{slug}/assembly/instances", json={"part": name, "at": at}).status_code == 201
    insts = service.get(f"/api/projects/{slug}/assembly").json()["instances"]
    ids = [i["id"] for i in insts]
    r = service.post(f"/api/projects/{slug}/mates", json={"type": "fastened", "a": f"{ids[0]}:face:1", "b": f"{ids[1]}:face:0"})
    assert r.status_code == 201, r.text
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    arm = part(service, slug, "arm")
    rows(appmod, "INSERT INTO print_prefs(part_id, project_id, qty) VALUES(?,?,2)", arm["id"], pid)
    cfg = json.dumps({"part": "arm", "parts": []})
    for part_id in (arm["id"], None):
        rows(appmod, "INSERT INTO print_jobs(project_id, part_id, status, printer, nozzle, config, created) "
                     "VALUES(?,?,'ready','x','0.4',?,?)", pid, part_id, cfg, time.time())
    job = rows(appmod, "SELECT id FROM print_jobs WHERE part_id=?", arm["id"])[0][0]
    folder = appmod.DATA / "projects" / str(pid) / "prints" / str(job)
    folder.mkdir(parents=True)
    assert service.delete(f"/api/projects/{slug}/parts/arm").status_code == 204
    assert rows(appmod, "SELECT COUNT(*) FROM mates WHERE project_id=?", pid) == [(0,)]
    assert rows(appmod, "SELECT COUNT(*) FROM print_prefs WHERE project_id=?", pid) == [(0,)]
    assert rows(appmod, "SELECT part_id FROM print_jobs WHERE project_id=?", pid) == [(None,)]      # the project's job stays
    assert not folder.exists()
    left = service.get(f"/api/projects/{slug}").json()
    assert [p["slug"] for p in left["parts"]] == ["base"] and len(left["assembly"]["instances"]) == 2


def test_delete_marks_a_spring_seat_broken(service):
    slug = project(service, "Seat Gone", ("floor", "lid"))
    assert service.post(f"/api/projects/{slug}/parts", json={"name": "spring"}).status_code == 201
    src = "part = compression_spring(od=12, wire=0.8, free=50, coils=8.5)\n"
    assert service.post(f"/api/projects/{slug}/parts/spring/versions", json={"source": src, "message": "v"}).status_code == 201
    add = lambda p, at: service.post(f"/api/projects/{slug}/assembly/instances", json={"part": p, "at": at}).json()["id"]
    a, b, s = add("floor", [0, 0, 0]), add("lid", [0, 0, 45]), add("spring", [60, 0, 0])

    def face(part_slug, z, up):
        mesh = service.get(part(service, slug, part_slug)["mesh"]).json()
        return next(f["id"] for f in mesh["faces"] if abs(f["center"][2] - z) < 1e-3 and f["normal"][2] == up)

    r = service.patch(f"/api/projects/{slug}/assembly/instances/{s}/flex",
                      json={"between": [f"{a}:face:{face('floor', 20, 1)}", f"{b}:face:{face('lid', 0, -1)}"]})
    assert r.status_code == 200, r.text
    assert service.delete(f"/api/projects/{slug}/parts/lid").status_code == 204
    spring = next(i for i in service.get(f"/api/projects/{slug}/assembly").json()["instances"] if i["id"] == s)
    assert spring["flex"]["status"] == "broken"


def test_delete_refused_while_the_part_is_built(appmod, service, monkeypatch):
    slug = project(service, "Busy Build")
    real, seen = appmod.run_build, []

    def slow(*args, **kw):                        # a request that arrives in the middle of the build
        seen.append((service.delete(f"/api/projects/{slug}/parts/a"), dict(appmod.BUILDING)))
        return real(*args, **kw)

    monkeypatch.setattr(appmod, "run_build", slow)
    assert service.post(f"/api/projects/{slug}/parts/a/versions", json={"source": BOX, "message": "v2"}).status_code == 201
    r, building = seen[0]
    assert r.status_code == 409 and "being built" in r.json()["detail"]
    assert building == {part(service, slug, "a")["id"]: 1} and not appmod.BUILDING
    assert service.delete(f"/api/projects/{slug}/parts/a").status_code == 204
    # a part that is not being built can be deleted right after, and a failed build releases it too
    monkeypatch.setattr(appmod, "run_build", real)
    assert service.post(f"/api/projects/{slug}/parts/b/versions", json={"source": "part = nope\n"}).status_code == 422
    assert not appmod.BUILDING and part(service, slug, "b")["status"] == "failed"


def test_other_users_project_stays_404(appmod, admin):
    owner = new_user(appmod, "home-owner@example.com")
    slug = project(owner, "Private Parts", ("a",))
    stranger = new_user(appmod, "home-stranger@example.com")
    assert stranger.delete(f"/api/projects/{slug}/parts/a").status_code == 404
    assert stranger.patch(f"/api/projects/{slug}/parts/a", json={"name": "mine"}).status_code == 404
    assert all(p["slug"] != slug for p in stranger.get("/api/projects").json())
    assert part(owner, slug, "a")["name"] == "a"


def test_newest_version_gets_a_picture(appmod, service):
    """No viewer was open: the start page must not keep showing the version before."""
    slug = project(service, "Newest Picture", ("a",))
    old = part(service, slug, "a")["latest"]["id"]
    assert service.post(f"/api/versions/{old}/thumbnail", json={"image": PNG_URL}).status_code in (200, 201, 204)
    tall = BOX.replace("Box(size, size, size", "Box(size, size, 3 * size")
    vid = service.post(f"/api/projects/{slug}/parts/a/versions", json={"source": tall, "message": "v2"}).json()["version"]["id"]
    end = time.time() + 40
    while part(service, slug, "a")["thumbnail"] != f"/api/versions/{vid}/thumbnail":
        assert time.time() < end, "no picture of the newest version"
        time.sleep(0.3)
    png = service.get(f"/api/versions/{vid}/thumbnail").content
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and int.from_bytes(png[16:20], "big") == 400


def test_part_picture_renderer():
    from server import projthumb
    cube = {"positions": [c for z in (0, 10) for y in (0, 10) for x in (0, 10) for c in (x, y, z)],
            "indices": [0, 2, 1, 1, 2, 3, 4, 5, 6, 5, 7, 6, 0, 1, 4, 1, 5, 4, 2, 6, 3, 3, 6, 7, 0, 4, 2, 2, 4, 6, 1, 3, 5, 3, 7, 5],
            "edges": [{"points": [[0, 0, 10], [10, 0, 10]]}]}
    img = projthumb.render_part(cube)
    assert img.size == (400, 300)
    assert img.getpixel((200, 150))[3] == 255 and img.getpixel((5, 5))[3] == 0


def test_failure_survives_a_later_write_into_the_version_folder(appmod, service):
    slug = project(service, "Failed Stays", ("a",))
    assert service.post(f"/api/projects/{slug}/assembly/instances", json={"part": "a"}).status_code == 201

    def state():
        inst = service.get(f"/api/projects/{slug}/assembly").json()["instances"][0]
        return part(service, slug, "a")["status"], inst["status"]

    url = f"/api/projects/{slug}/parts/a/versions"
    assert service.post(url, json={"source": "raise ValueError('no')\n", "message": "bad"}).status_code == 422
    v = appmod.DATA / "projects" / str(service.get(f"/api/projects/{slug}").json()["id"]) / "parts" / str(part(service, slug, "a")["id"])
    later = (v / "last_failed").stat().st_mtime + 60      # what a thumbnail written after the failure does to the folder
    os.utime(v / "v1", (later, later))
    assert state() == ("failed", "failed")
    assert service.post(url, json={"source": BOX, "message": "v2"}).status_code == 201
    assert state() == ("ok", "ok")
