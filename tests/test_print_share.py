"""Contract 40: the one-time link Bambu Studio fetches. A ready job is written by hand, so no slicer is needed."""
import json
import re
import time
from pathlib import Path

import pytest

from conftest import new_user

from server.print import share, store

DATA = b"PK\x03\x04 sliced project " * 100
WEB = Path(__file__).resolve().parent.parent / "web"


def ready_job(appmod, client, slug, materials=("Bambu PLA Basic",)):
    with appmod.db() as con:
        pid = con.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()[0]
        res = {"run": "r1", "chosen": "a", "materials": [{"key": k, "name": k} for k in materials],
               "variants": {"a": {}}}
        jid = con.execute("INSERT INTO print_jobs(project_id, status, printer, nozzle, config, result, created) "
                          "VALUES(?,'ready','x','0.4',?,?,?)",
                          (pid, json.dumps({"part": "block", "parts": []}), json.dumps(res), time.time())).lastrowid
    d = store.job_dir(appmod, pid, jid) / "r1" / "a"
    d.mkdir(parents=True)
    for i in range(len(materials)):
        (d / f"m{i}.3mf").write_bytes(DATA)
    return f"/api/projects/{slug}/prints/{jid}"


@pytest.fixture(scope="module")
def owner(appmod, admin):
    return new_user(appmod, "share-owner@example.com")


@pytest.fixture(scope="module")
def project(owner):
    return owner.post("/api/projects", json={"name": "Share Me"}).json()["slug"]


@pytest.fixture
def base(appmod, owner, project):
    return ready_job(appmod, owner, project)


@pytest.fixture
def nobody(appmod):
    from starlette.testclient import TestClient
    return TestClient(appmod.app)


def link(client, base):
    r = client.post(base + "/share")
    assert r.status_code == 200, r.text
    return r.json()["path"]


def test_link_serves_the_download_without_login(owner, nobody, base, project):
    path = link(owner, base)
    assert re.fullmatch(rf"/dl/[A-Za-z0-9_-]{{43}}/{project}-block\.3mf", path)
    r = nobody.get(path)
    assert r.status_code == 200 and r.content == owner.get(base + "/file").content == DATA
    assert r.headers["content-type"] == "model/3mf"
    assert r.headers["content-disposition"] == f'attachment; filename="{project}-block.3mf"'
    assert "content-encoding" not in r.headers


def test_only_the_owner_gets_a_link(appmod, nobody, base):
    other = new_user(appmod, "share-other@example.com")
    assert other.post(base + "/share").status_code == 404
    assert nobody.post(base + "/share").status_code == 401


def test_use_limit(owner, nobody, base):
    path = link(owner, base)
    assert nobody.head(path).status_code == 200           # does not count
    assert [nobody.get(path).status_code for _ in range(4)] == [200, 200, 200, 404]
    assert nobody.head(path).status_code == 404


def test_expiry(owner, nobody, base, monkeypatch):
    path = link(owner, base)
    later = time.time() + share.TTL + 1
    monkeypatch.setattr(share.time, "time", lambda: later)
    assert nobody.get(path).status_code == 404


def test_wrong_token_or_name(owner, nobody, base):
    path = link(owner, base)
    _, _, token, name = path.split("/")
    assert nobody.get(f"/dl/{token[::-1]}/{name}").status_code == 404
    assert nobody.get(f"/dl/{token}/other.3mf").status_code == 404
    assert token not in str(share._links)                 # only its hash is kept


def test_several_materials_have_no_link(appmod, owner, project):
    base = ready_job(appmod, owner, project, materials=("Bambu PLA Basic", "Bambu PETG HF"))
    assert owner.post(base + "/share").status_code == 409


def test_button_only_in_the_app():
    css = (WEB / "print.css").read_text()
    assert "html:not(.app) #rfoot .open-bambu{display:none}" in css
    assert 'class="open-bambu"' in (WEB / "print.js").read_text()
