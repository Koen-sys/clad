"""Contract 10: images (snips, screenshots) on comments."""
import base64
import os
import subprocess
import sys
import time

import pytest

from conftest import BOX, PNG, PNG_URL, ROOT, new_user
from test_accounts import _free_port


def mkproject(service, name):
    slug = service.post("/api/projects", json={"name": name}).json()["slug"]
    vid = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    return slug, vid


def url(data=PNG, mime="image/png"):
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 40
GIF = b"GIF89a" + b"\x00" * 40
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 40


def mk(client, slug, vid, images, **kw):
    return client.post(f"/api/projects/{slug}/comments",
                       json={"version_id": vid, "text": "see picture", "selections": [], "images": images, **kw})


def test_create_with_images_and_serve(appmod, service):
    slug, vid = mkproject(service, "Cimg create")
    r = mk(service, slug, vid, [url(), url(JPG, "image/png"), url(GIF), url(WEBP)])      # MIME in the URL is ignored
    assert r.status_code == 201, r.text
    c = r.json()
    assert len(c["images"]) == 4 and len(c["image_paths"]) == 4
    assert all(u.startswith(f"/api/comments/{c['id']}/images/") for u in c["images"])
    assert [p.rsplit(".", 1)[1] for p in c["image_paths"]] == ["png", "jpg", "gif", "webp"]
    assert all(os.path.isfile(p) for p in c["image_paths"])
    got = service.get(c["images"][1])
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg" and got.content == JPG
    assert service.get(c["images"][3]).headers["content-type"] == "image/webp"
    # listing carries them too; a comment without images has empty lists
    assert service.get(f"/api/projects/{slug}/comments").json()[0]["images"] == c["images"]
    assert mk(service, slug, vid, []).json()["images"] == []


def test_validation(appmod, service):
    slug, vid = mkproject(service, "Cimg bad")
    assert mk(service, slug, vid, [url(b"not an image at all")]).status_code == 400            # not by magic bytes
    assert mk(service, slug, vid, [url(b"<svg/>", "image/png")]).status_code == 400
    assert mk(service, slug, vid, ["https://example.com/x.png"]).status_code == 400
    assert mk(service, slug, vid, ["data:image/png;base64,@@@"]).status_code == 400
    assert mk(service, slug, vid, [url()] * 7).status_code == 400
    assert mk(service, slug, vid, [url()] * 6).status_code == 201
    big = url(PNG + b"\x00" * (5 * 1024 * 1024))
    r = mk(service, slug, vid, [big])
    assert r.status_code == 413 and "5 MB" in r.text
    # nothing half-written: only the six from the good call exist
    assert len(service.get(f"/api/projects/{slug}/comments").json()) == 1


def test_patch_add_remove_user_comments_only(appmod, service):
    slug, vid = mkproject(service, "Cimg patch")
    c = mk(service, slug, vid, [url()], draft=True).json()
    keep = c["images"][0]
    r = service.patch(f"/api/comments/{c['id']}", json={"images": [keep, url(JPG)]})
    assert r.status_code == 200 and len(r.json()["images"]) == 2 and r.json()["images"][0] == keep
    old = c["image_paths"][0]
    # remove the first one: its file goes away, the new one stays
    new_urls = r.json()["images"]
    r = service.patch(f"/api/comments/{c['id']}", json={"images": new_urls[1:], "text": "changed"})
    assert r.json()["text"] == "changed" and len(r.json()["images"]) == 1 and not os.path.exists(old)
    assert service.get(keep).status_code == 404
    assert service.get(r.json()["images"][0]).status_code == 200
    # unknown name, too many, bad content
    assert service.patch(f"/api/comments/{c['id']}", json={"images": ["/api/comments/1/images/" + "0" * 32 + ".png"]}).status_code == 400
    assert service.patch(f"/api/comments/{c['id']}", json={"images": [url()] * 7}).status_code == 400
    assert service.patch(f"/api/comments/{c['id']}", json={"images": [url(b"junk")]}).status_code == 400
    # clearing
    assert service.patch(f"/api/comments/{c['id']}", json={"images": []}).json()["images"] == []
    # not for comments written by claude
    cl = mk(service, slug, vid, [], author="claude").json()
    assert service.patch(f"/api/comments/{cl['id']}", json={"images": [url()]}).status_code == 400


def test_other_user_gets_404_owner_gets_image(appmod, admin, second):
    p = admin.post("/api/projects", json={"name": "Cimg private"})
    assert p.status_code == 201, p.text
    slug = p.json()["slug"]
    vid = admin.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).json()["version"]["id"]
    c = mk(admin, slug, vid, [url()]).json()
    assert admin.get(c["images"][0]).status_code == 200
    assert second.get(c["images"][0]).status_code == 404
    assert second.patch(f"/api/comments/{c['id']}", json={"images": []}).status_code == 404
    name = c["images"][0].rsplit("/", 1)[1]
    for bad in (f"/api/comments/{c['id']}/images/..%2F..%2Fclad.db", f"/api/comments/{c['id']}/images/{'0' * 32}.png",
                f"/api/comments/{c['id']}/images/x.png"):
        assert admin.get(bad).status_code == 404
    assert name


def test_cleanup_on_delete(appmod, service):
    slug, vid = mkproject(service, "Cimg cleanup")
    c1 = mk(service, slug, vid, [url()]).json()
    c2 = mk(service, slug, vid, [url(JPG)]).json()
    assert service.delete(f"/api/comments/{c1['id']}").status_code == 204
    assert not os.path.exists(c1["image_paths"][0]) and os.path.exists(c2["image_paths"][0])
    # part delete
    parts = service.get(f"/api/projects/{slug}/parts").json()
    assert service.delete(f"/api/projects/{slug}/parts/{parts[0]['slug']}").status_code == 204
    assert not os.path.exists(c2["image_paths"][0])
    # project delete
    slug2, vid2 = mkproject(service, "Cimg cleanup 2")
    c3 = mk(service, slug2, vid2, [url()]).json()
    d = os.path.dirname(c3["image_paths"][0])
    assert os.path.isdir(d)
    assert service.delete(f"/api/projects/{slug2}").status_code == 204
    assert not os.path.exists(d)


def test_pending_events_and_batch_carry_images(appmod, service):
    slug, vid = mkproject(service, "Cimg events")
    c = mk(service, slug, vid, [url()]).json()
    ev = service.get(f"/api/wait?project={slug}&timeout=0").json()["events"]
    assert ev[0]["type"] == "comment" and ev[0]["images"] == c["image_paths"]
    d = mk(service, slug, vid, [url(JPG)], draft=True).json()
    b = service.post(f"/api/projects/{slug}/batches/send", json={"comment_ids": [d["id"]]}).json()
    item = b["comments"][0]
    assert item["images"] == d["images"] and item["image_paths"] == d["image_paths"]


@pytest.fixture(scope="module")
def live(appmod, admin, seeded):
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    import urllib.request
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield port
    proc.terminate()
    proc.wait(10)


def cli(port, *args):
    e = {**os.environ, "CLAD_URL": f"http://127.0.0.1:{port}"}
    e.pop("CLAD_TOKEN", None)
    return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], capture_output=True, text=True, env=e, timeout=60)


def test_cli_prints_image_lines(appmod, service, live):
    slug, vid = mkproject(service, "Cimg cli")
    c = mk(service, slug, vid, [url(), url(JPG)], snapshot=PNG_URL).json()
    r = cli(live, "comments", slug)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    i = next(n for n, l in enumerate(lines) if l.startswith("    snapshot:"))
    assert lines[i + 1] == f"    image: {c['image_paths'][0]}" and lines[i + 2] == f"    image: {c['image_paths'][1]}"
    r = cli(live, "inbox", slug)
    assert f"    image: {c['image_paths'][0]}" in r.stdout and f"    image: {c['image_paths'][1]}" in r.stdout, r.stdout
    d = mk(service, slug, vid, [url()], draft=True).json()
    service.post(f"/api/projects/{slug}/batches/send", json={"comment_ids": [d["id"]]})
    b = service.get(f"/api/projects/{slug}/batches").json()[0]
    r = cli(live, "batch", slug, str(b["id"]))
    assert f"image: {d['image_paths'][0]}" in r.stdout, r.stdout
    r = cli(live, "inbox", slug)
    assert f"    image: {d['image_paths'][0]}" in r.stdout, r.stdout


def test_designer_content_blocks(appmod, service):
    from server import designer
    slug, vid = mkproject(service, "Cimg designer")
    old = mk(service, slug, vid, [url(JPG)], snapshot=PNG_URL).json()
    new = mk(service, slug, vid, [url(), url(GIF)]).json()
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
        cms = [con.execute("SELECT * FROM comments WHERE id=?", (new["id"],)).fetchone()]
        content = designer.build_first_message(con, p, [], cms)
    imgs = [b for b in content if b["type"] == "image"]
    assert len(imgs) == 4                      # old snapshot, old image, 2 new images
    assert [b["source"]["media_type"] for b in imgs] == ["image/png", "image/jpeg", "image/png", "image/gif"]
    text = content[-1]["text"]
    assert f"attached by the user to comment #{new['id']}" in text and f"attached by the user to comment #{old['id']}" in text
    assert "image 1: snapshot of comment" in text
    assert "images the user attached" in designer.SYSTEM_PROMPT


def test_designer_budget_counts_comment_images(appmod, service):
    from server import designer
    slug, vid = mkproject(service, "Cimg budget")
    olds = [mk(service, slug, vid, [url()]).json() for _ in range(6)]
    new = mk(service, slug, vid, [url()]).json()
    with appmod.db() as con:
        p = appmod.project_row(con, slug)
        cms = [con.execute("SELECT * FROM comments WHERE id=?", (new["id"],)).fetchone()]
        content = designer.build_first_message(con, p, [], cms)
    assert len([b for b in content if b["type"] == "image"]) == 5          # 4 old (budget) + 1 new
