"""Server-rendered iso thumbnail of a project (cards on the home page)."""
import time

from conftest import BOX


def test_project_thumbnail_rendered_and_refreshed(service):
    slug = service.post("/api/projects", json={"name": "Thumb Project"}).json()["slug"]
    assert service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"}).status_code == 201
    service.get(f"/api/projects/{slug}")             # triggers the background render
    url = None
    for _ in range(60):
        url = service.get(f"/api/projects/{slug}").json()["thumbnail"]
        if url and "thumbnail?s=" in url:
            break
        time.sleep(0.5)
    assert url and url.startswith(f"/api/projects/{slug}/thumbnail?s="), url
    r = service.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    # a new version changes the signature: a new url once re-rendered
    big = BOX.replace("size = 20", "size = 40")
    assert service.post(f"/api/projects/{slug}/versions", json={"source": big, "message": "v2"}).status_code == 201
    for _ in range(60):
        u2 = service.get(f"/api/projects/{slug}").json()["thumbnail"]
        if u2 and "thumbnail?s=" in u2 and u2 != url:
            break
        time.sleep(0.5)
    assert u2 != url


def test_project_thumbnail_needs_login(appmod):
    from starlette.testclient import TestClient
    assert TestClient(appmod.app).get("/api/projects/nope/thumbnail").status_code in (401, 403)
