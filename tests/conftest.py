"""Test environment: an isolated data dir, the real build pipeline, no model calls."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="clad-test-"))
os.environ.update(CLAD_DATA=str(TMP / "data"), CLAD_WORK=str(TMP / "work"), CLAD_BACKUP_DIR=str(TMP / "bk"),
                  CLAD_SIGNUP="open", CLAD_LIBRARY_SEED="0")
os.environ.pop("CLAD_TRUST_LOOPBACK", None)
os.environ.pop("CLAD_SECURE_COOKIES", None)
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    os.environ["LD_LIBRARY_PATH"] = f"{libs}:{os.environ.get('LD_LIBRARY_PATH', '')}"
if not os.environ.get("CLAD_CCX") and not shutil.which("ccx") and (ROOT / "tools/ccx-env/bin/ccx").exists():
    os.environ["CLAD_CCX"] = str(ROOT / "tools/ccx-env/bin/ccx")        # the solver installed by tools/ (tests only)
sys.path.insert(0, str(ROOT))

from starlette.testclient import TestClient  # noqa: E402

BOX = "from build123d import *\nsize = 20\npart = Box(size, size, size, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PNG_URL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg=="


@pytest.fixture(scope="session")
def appmod():
    import server.app as a
    return a


@pytest.fixture(scope="session")
def service(appmod):
    """Loopback client = the Claude Code session on this server / VM Manager (admin without login)."""
    return TestClient(appmod.app, client=("127.0.0.1", 50001))


@pytest.fixture(scope="session")
def seeded(service):
    """Old-style data: an unowned (host) project with a built part, a comment (with snapshot) and a chat message."""
    r = service.post("/api/projects", json={"name": "Old Project"})
    assert r.status_code == 201, r.text
    slug = r.json()["slug"]
    r = service.post(f"/api/projects/{slug}/versions", json={"source": BOX, "message": "v1"})
    assert r.status_code == 201, r.text
    vid = r.json()["version"]["id"]
    c = service.post(f"/api/projects/{slug}/comments",
                     json={"version_id": vid, "text": "nice", "selections": [], "snapshot": PNG_URL})
    assert c.status_code == 201, c.text
    m = service.post(f"/api/projects/{slug}/messages", json={"text": "hello"})
    assert m.status_code == 201, m.text
    return {"slug": slug, "vid": vid, "cid": c.json()["id"], "mid": m.json()["id"]}


@pytest.fixture(scope="session")
def admin(appmod, seeded):
    cl = TestClient(appmod.app)
    r = cl.post("/api/auth/signup", json={"email": "admin@example.com", "name": "Ada", "password": "correct horse"})
    assert r.status_code == 201, r.text
    assert r.json()["is_admin"] is True
    cl.user = r.json()
    return cl


def new_user(appmod, email, password="another pass 1"):
    cl = TestClient(appmod.app)
    r = cl.post("/api/auth/signup", json={"email": email, "name": email.split("@")[0], "password": password})
    assert r.status_code == 201, r.text
    cl.user = r.json()
    return cl


@pytest.fixture(scope="session")
def second(appmod, admin):
    return new_user(appmod, "second@example.com")
