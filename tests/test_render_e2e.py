"""Contract 21 end to end with the real engine, sandboxed, at small sizes: image content, looks, no flicker, cancel and
delete while rendering."""
import importlib.util
import io
import time

import numpy as np
import pytest
from PIL import Image

from server.render import store
from test_render_api import BLOCK, PIN, idle, make_project, pid_of, wait

# only look: loading pyluxcore into the test process clashes with scipy's libraries (the server never loads it either)
if importlib.util.find_spec("pyluxcore") is None:
    pytest.skip("pyluxcore is not installed", allow_module_level=True)
SMALL = {"size": "240x150", "samples": 8}


@pytest.fixture(scope="module")
def box(admin):
    slug = make_project(admin, "Render e2e")
    assert admin.put(f"/api/projects/{slug}/render-materials", json={"part": "steel-pin", "preset": "glass"}).status_code == 200
    return slug


def shot(client, slug, **body):
    r = client.post(f"/api/projects/{slug}/renders", json={**SMALL, **body})
    assert r.status_code == 201, r.text
    r = wait(client, slug, r.json()["id"])
    assert r["status"] == "done", r["error"]
    f = client.get(f"/api/projects/{slug}/renders/{r['id']}/file")
    assert f.status_code == 200 and f.headers["content-type"] == "image/png"
    return r, Image.open(io.BytesIO(f.content))


def test_looks(appmod, admin, box):
    r, light = shot(admin, box)
    assert light.size == (240, 150) and light.mode == "RGB"
    a = np.asarray(light, dtype=float)
    assert a.std() > 8 and 60 < a.mean() < 220                                  # not blank, not burnt out
    assert np.abs(a[75, 120] - a[5, 5]).max() > 10                               # the model is in the middle
    st = r["stats"]
    assert st["objects"] == 2 and st["peak_mb"] > 0 and st["seconds"] > 0
    assert [p.name for p in store.run_dir(appmod, pid_of(appmod, box), r["id"]).iterdir()] == ["render.png"]
    _, dark = shot(admin, box, look="dark")
    assert np.asarray(dark, dtype=float).mean() < a.mean() - 50
    _, clear = shot(admin, box, look="transparent")
    assert clear.mode == "RGBA"
    alpha = np.asarray(clear)[..., 3].astype(float)
    assert alpha[:10, :10].max() <= 6 and alpha.max() == 255          # clear corner (at most a trace of noise)
    soft = (alpha > 10) & (alpha < 200)
    assert soft.sum() > 100                                                      # the ground shadow (and the glass)
    neighbours = np.abs(np.diff(alpha, axis=1))[soft[:, 1:] & soft[:, :-1]]
    assert np.median(neighbours) < 8                                             # smooth, not speckled


def test_no_flicker(admin):
    """The same request twice: what step 2's clips need (fixed seed and sample count). Without glass: LuxCore's glass
    stays grainy (about 0.5 grey levels at this size)."""
    slug = make_project(admin, "Still")
    a = np.asarray(shot(admin, slug, size="480x300", samples=24)[1], dtype=float)
    b = np.asarray(shot(admin, slug, size="480x300", samples=24)[1], dtype=float)
    assert (a - b).std() < 0.3


def long_render(client, slug):
    idle()
    rid = client.post(f"/api/projects/{slug}/renders", json={"size": "960x600", "samples": 256}).json()["id"]
    wait(client, slug, rid, until=("rendering",) + store.FINAL, timeout=60)
    time.sleep(1.5)
    assert client.get(f"/api/projects/{slug}/renders/{rid}").json()["status"] == "rendering"
    return rid


def test_cancel_while_rendering(appmod, admin, box):
    rid = long_render(admin, box)
    assert admin.post(f"/api/projects/{box}/renders/{rid}/cancel").json()["cancelled"] is True
    idle(15)                                                                     # the sandbox is killed, not waited for
    assert admin.get(f"/api/projects/{box}/renders/{rid}").json()["status"] == "cancelled"
    assert not store.run_dir(appmod, pid_of(appmod, box), rid).exists()


def test_delete_while_rendering(appmod, admin, box):
    rid = long_render(admin, box)
    pid = pid_of(appmod, box)
    assert admin.delete(f"/api/projects/{box}/renders/{rid}").status_code == 204
    idle(15)
    assert not store.run_dir(appmod, pid, rid).exists()


def test_project_delete_while_rendering(appmod, admin):
    slug = make_project(admin, "Doomed", parts=(("block", BLOCK), ("steel-pin", PIN)))
    rid = long_render(admin, slug)
    pid = pid_of(appmod, slug)
    r = admin.request("DELETE", f"/api/projects/{slug}")
    assert r.status_code in (200, 204), r.text
    idle(15)
    assert not (appmod.DATA / "projects" / str(pid)).exists()
    with appmod.db() as con:
        assert not con.execute("SELECT 1 FROM renders WHERE id=?", (rid,)).fetchone()
