"""GET /api/claude/limits (contract 25): the usage file of the host's Claude plan, admins only, never a 500."""
import json
import os
import time

import pytest
from starlette.testclient import TestClient

URL = "/api/claude/limits"
OFF = {"available": False}


def doc(**windows):
    now = time.time()
    w = windows or {"five_hour": {"used_percentage": 10, "resets_at": now + 3600},
                    "seven_day": {"used_percentage": 19.5, "resets_at": now + 86400}}
    return {"updated": now - 30, "windows": w, "source": {"session_id": "sess-secret", "model": "Opus 5.6"}}


@pytest.fixture
def usage(tmp_path, monkeypatch):
    f = tmp_path / "usage.json"
    monkeypatch.setenv("CLAD_USAGE_FILE", str(f))

    def put(content):
        f.write_text(content if isinstance(content, str) else json.dumps(content))
        return f
    put.path = f
    return put


def get(client):
    r = client.get(URL)
    assert r.status_code == 200, r.text
    return r.json()


def test_values_order_labels_and_nothing_private(service, usage):
    d = doc()
    d["windows"] = {"seven_day": d["windows"]["seven_day"], "spend_limit": {"used_percentage": 5, "resets_at": 1},
                    "five_hour": d["windows"]["five_hour"]}
    usage(d)
    r = service.get(URL)
    body = r.json()
    assert body["available"] is True and body["updated"] == d["updated"] and abs(body["now"] - time.time()) < 5
    assert [(w["key"], w["label"], w["used"]) for w in body["windows"]] == [
        ("five_hour", "5-hour limit", 10), ("seven_day", "Weekly limit", 19.5)]
    assert body["windows"][0]["resets_at"] == d["windows"]["five_hour"]["resets_at"]
    assert set(body) == {"available", "updated", "now", "windows"}
    assert "sess-secret" not in r.text and str(usage.path) not in r.text and "spend_limit" not in r.text


def test_clamped_reset_and_missing_window(service, usage):
    later = time.time() + 500
    usage(doc(five_hour={"used_percentage": 140, "resets_at": later}, seven_day={"used_percentage": -3, "resets_at": later}))
    assert [w["used"] for w in get(service)["windows"]] == [100, 0]
    usage(doc(five_hour={"used_percentage": 88, "resets_at": time.time() - 1}))
    assert get(service)["windows"] == [{"key": "five_hour", "label": "5-hour limit", "used": 0, "resets_at": None}]
    usage(doc(seven_day={"used_percentage": 7}))
    assert get(service)["windows"] == [{"key": "seven_day", "label": "Weekly limit", "used": 7, "resets_at": None}]


def test_a_bad_window_is_skipped(service, usage):
    usage(doc(five_hour={"used_percentage": "10", "resets_at": 1}, seven_day={"used_percentage": 3, "resets_at": time.time() + 9}))
    assert [w["key"] for w in get(service)["windows"]] == ["seven_day"]


@pytest.mark.parametrize("content", [
    "", "{", "[1,2]", "null", '"x"', "\udcff", "[" * 50000, "x" * 70000,
    '{"windows": {"five_hour": {"used_percentage": 1}}}',
    '{"updated": "now", "windows": {"five_hour": {"used_percentage": 1}}}',
    '{"updated": true, "windows": {"five_hour": {"used_percentage": 1}}}',
    '{"updated": 1}', '{"updated": 1, "windows": []}', '{"updated": 1, "windows": {}}',
    '{"updated": 1, "windows": {"spend_limit": {"used_percentage": 1}}}',
    '{"updated": 1, "windows": {"five_hour": 5}}',
    '{"updated": 1, "windows": {"five_hour": {}}}',
    '{"updated": 1, "windows": {"five_hour": {"used_percentage": NaN}}}',
    '{"updated": 1, "windows": {"five_hour": {"used_percentage": 1, "resets_at": "soon"}}}',
    '{"updated": 1e999, "windows": {"five_hour": {"used_percentage": 1}}}',
    '{"updated": 1' + "0" * 400 + ', "windows": {"five_hour": {"used_percentage": 1}}}',
])
def test_malformed_is_unavailable(service, usage, content):
    usage.path.write_bytes(content.encode("utf-8", "surrogateescape"))
    assert get(service) == OFF


def test_off_missing_and_unreadable(service, usage, monkeypatch, tmp_path):
    assert get(service) == OFF                                   # not written yet
    monkeypatch.setenv("CLAD_USAGE_FILE", str(tmp_path))         # a directory
    assert get(service) == OFF
    os.mkfifo(tmp_path / "pipe")                                 # must not block
    monkeypatch.setenv("CLAD_USAGE_FILE", str(tmp_path / "pipe"))
    assert get(service) == OFF
    f = usage(doc())
    monkeypatch.setenv("CLAD_USAGE_FILE", str(f))
    f.chmod(0)
    try:
        if os.geteuid() != 0:
            assert get(service) == OFF
    finally:
        f.chmod(0o600)
    monkeypatch.setenv("CLAD_USAGE_FILE", "")
    assert get(service) == OFF
    monkeypatch.delenv("CLAD_USAGE_FILE")                        # no default: the feature is off
    assert get(service) == OFF


def test_admin_only(appmod, service, admin, second, usage):
    usage(doc())
    assert get(admin)["available"] is True
    r = second.get(URL)
    assert r.status_code == 403 and "windows" not in r.text
    assert TestClient(appmod.app).get(URL).status_code == 401
