"""Test environment: an isolated data dir, the real build pipeline, no real Anthropic calls."""
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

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
    """Loopback client = the resident Claude / VM Manager (admin without login)."""
    return TestClient(appmod.app, client=("127.0.0.1", 50001))


@pytest.fixture(scope="session")
def seeded(service):
    """Old-style data: an unowned resident project with a built part, a comment (with snapshot) and a chat message."""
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


class FakeClient:
    """Stands in for anthropic.Anthropic: scripted responses (or exceptions) for beta.messages.stream."""

    def __init__(self, script, list_error=None):
        self.script, self.calls, self.list_error = list(script), [], list_error
        outer = self

        class _Stream:
            def __init__(s, kw):
                s.kw = kw

            def __enter__(s):
                outer.calls.append(s.kw)
                return s

            def __exit__(s, *a):
                return False

            def get_final_message(s):
                item = outer.script.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: _Stream(kw)))
        self.models = SimpleNamespace(list=self._list)

    def _list(self, **kw):
        if self.list_error:
            raise self.list_error
        return []


def text_msg(text, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=5,
                                                 cache_creation_input_tokens=7))


def tool_msg(name, inp, tid="toolu_1", text=None):
    content = ([SimpleNamespace(type="text", text=text)] if text else []) + \
              [SimpleNamespace(type="tool_use", id=tid, name=name, input=inp)]
    return SimpleNamespace(stop_reason="tool_use", content=content,
                           usage=SimpleNamespace(input_tokens=200, output_tokens=50, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))
