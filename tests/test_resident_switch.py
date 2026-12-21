"""Contract 7: resident (admin only) vs built-in Claude."""
import os
import subprocess
import sys
import time

import pytest

from conftest import FakeClient, PNG, ROOT, new_user, text_msg
from test_accounts import _free_port, live_server, run_cli  # noqa: F401  (fixtures)

KEY = "sk-ant-api03-" + "z" * 40


def gen(cl, **data):
    return cl.post("/api/projects/generate", data={"prompt": "a small bracket", **data},
                   files=[("image", ("a.png", PNG, "image/png"))])


def test_admin_default_is_resident_and_generate_needs_no_key(appmod, admin, service, live_server):
    from server import designer
    assert admin.get("/api/auth/me").json()["default_assistant"] == "resident"
    assert admin.get("/api/auth/me").json()["can_use_resident"] is True
    r = gen(admin)
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["assistant"] == "resident"
    assert designer.wait_idle(p["id"], 5)
    assert admin.get(f"/api/projects/{p['slug']}/designer").json() == {"assistant": "resident"}
    msgs = admin.get(f"/api/projects/{p['slug']}/messages").json()
    assert len(msgs) == 1 and msgs[0]["text"] == "a small bracket" and len(msgs[0]["images"]) == 1
    ev = service.get(f"/api/wait?project={p['slug']}&timeout=0").json()["events"]
    assert ev and ev[0]["type"] == "message" and len(ev[0]["images"]) == 1 and os.path.exists(ev[0]["images"][0])
    # the browser session never sees disk paths
    assert msgs[0]["image_paths"] == []
    out = run_cli(live_server, "inbox", p["slug"])
    assert out.returncode == 0, out.stdout + out.stderr
    lines = [l for l in out.stdout.splitlines() if l.startswith("    image: ")]
    assert len(lines) == 1, out.stdout
    path = lines[0][len("    image: "):]
    assert os.path.isabs(path) and os.path.exists(path) and "/uploads/" in path


def test_admin_can_choose_builtin_default_and_per_project(appmod, admin):
    assert admin.put("/api/me/settings", json={"default_assistant": "builtin"}).json()["default_assistant"] == "builtin"
    r = admin.post("/api/projects/generate", data={"prompt": "x"})
    assert r.status_code == 400                                  # builtin, no key
    r = gen(admin, assistant="resident")
    assert r.status_code == 201 and r.json()["assistant"] == "resident"
    assert admin.post("/api/projects", json={"name": "Plain builtin"}).json()["assistant"] == "builtin"
    assert admin.post("/api/projects", json={"name": "Plain res", "assistant": "resident"}).json()["assistant"] == "resident"
    assert admin.put("/api/me/settings", json={"default_assistant": "resident"}).json()["default_assistant"] == "resident"
    assert admin.put("/api/me/settings", json={"default_assistant": "bogus"}).status_code == 400


def test_non_admin_cannot_use_resident(appmod, admin):
    u = new_user(appmod, f"na{int(time.time() * 1000) % 10**9}@example.com")
    me = u.get("/api/auth/me").json()
    assert me["default_assistant"] == "builtin" and me["can_use_resident"] is False
    assert u.put("/api/me/settings", json={"default_assistant": "resident"}).status_code == 403
    assert u.put("/api/me/settings", json={"default_assistant": "builtin"}).status_code == 200
    assert gen(u, assistant="resident").status_code == 403
    assert gen(u).status_code == 400                             # no key
    assert u.post("/api/projects", json={"name": "N", "assistant": "resident"}).status_code == 403
    p = u.post("/api/projects", json={"name": "Mine"}).json()
    assert p["assistant"] == "builtin"
    assert u.patch(f"/api/projects/{p['slug']}", json={"assistant": "resident"}).status_code == 403
    assert u.post("/api/projects/import", files=[("file", ("x.step", b"x"))], data={"assistant": "resident"}).status_code == 403


def test_patch_builtin_to_resident_cancels_run_and_unread_reaches_wait(appmod, admin, service, monkeypatch):
    from server import designer
    cancelled = []
    monkeypatch.setattr(designer, "cancel", lambda pid, timeout=120: cancelled.append(pid) or True)
    p = admin.post("/api/projects", json={"name": "Switch me", "assistant": "builtin"}).json()
    assert p["assistant"] == "builtin"
    admin.post(f"/api/projects/{p['slug']}/messages", json={"text": "unread one"})
    ev = service.get(f"/api/wait?project={p['slug']}&timeout=0").json()["events"]
    assert not any(e["text"] == "unread one" for e in ev)
    r = admin.patch(f"/api/projects/{p['slug']}", json={"assistant": "resident"})
    assert r.status_code == 200 and r.json()["assistant"] == "resident"
    assert cancelled == [p["id"]]
    msgs = admin.get(f"/api/projects/{p['slug']}/messages").json()
    assert any(m["author"] == "system" and m["text"] == "Switched to the resident Claude; the built-in run was stopped." for m in msgs)
    ev = service.get(f"/api/wait?project={p['slug']}&timeout=0").json()["events"]
    assert [e["text"] for e in ev] == ["unread one"]             # the system message is already read
    assert admin.patch(f"/api/projects/{p['slug']}", json={"assistant": "nope"}).status_code == 400


def test_patch_resident_to_builtin_triggers_designer_run(appmod, admin, monkeypatch):
    from server import designer, keys
    u = admin
    holder = {"client": FakeClient([text_msg("Hello from the built-in Claude.")])}
    monkeypatch.setattr(keys, "make_client", lambda key: holder["client"])
    assert u.put("/api/me/settings", json={"api_key": KEY}).status_code == 200
    p = u.post("/api/projects", json={"name": "Back to builtin", "assistant": "resident"}).json()
    u.post(f"/api/projects/{p['slug']}/messages", json={"text": "please make a cube"})
    r = u.patch(f"/api/projects/{p['slug']}", json={"assistant": "builtin"})
    assert r.status_code == 200 and r.json()["assistant"] == "builtin"
    assert designer.wait_idle(p["id"], 60)
    msgs = u.get(f"/api/projects/{p['slug']}/messages").json()
    assert any(m["author"] == "claude" and "built-in" in m["text"] for m in msgs)
    assert any(m["author"] == "system" and m["text"].startswith("Switched to the built-in") for m in msgs)
    assert len(holder["client"].calls) == 1


def test_real_cancel_on_switch(appmod, admin, monkeypatch):
    """Without monkeypatching cancel: a switch with no run active just works."""
    p = admin.post("/api/projects", json={"name": "No run", "assistant": "builtin"}).json()
    assert admin.patch(f"/api/projects/{p['slug']}", json={"assistant": "resident"}).status_code == 200


def test_chat_images_in_resident_project(appmod, admin, service, live_server):
    p = admin.post("/api/projects", json={"name": "Resident chat", "assistant": "resident"}).json()
    r = admin.post(f"/api/projects/{p['slug']}/messages", data={"text": "see picture"},
                   files=[("image", ("a.png", PNG, "image/png"))])
    assert r.status_code == 201, r.text
    assert len(r.json()["images"]) == 1
    bad = admin.post(f"/api/projects/{p['slug']}/messages", data={"text": "x"},
                     files=[("image", ("a.png", b"not an image", "image/png"))])
    assert bad.status_code == 400
    ev = service.get(f"/api/wait?project={p['slug']}&timeout=0").json()["events"]
    assert len(ev[0]["images"]) == 1 and os.path.exists(ev[0]["images"][0])
    out = run_cli(live_server, "inbox", p["slug"])
    assert "    image: " in out.stdout and "see picture" in out.stdout, out.stdout + out.stderr
