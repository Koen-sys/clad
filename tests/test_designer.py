"""The design tools MCP and the other modules share (server/designer.py), called directly."""
import json

from conftest import BOX, PNG_URL


def tool(pid, name, /, **inp):
    from server import designer
    return designer.run_tool(pid, name, inp)


def test_build_rename_and_reply(appmod, admin):
    p = admin.post("/api/projects/generate", data={"prompt": "make a 20 mm cube"}).json()
    pid, slug = p["id"], p["slug"]
    assert p["name_auto"] is True
    out, err = tool(pid, "build_part", part="cube", code=BOX, message="20 mm cube")
    assert not err and json.loads(out)["version"] == 1 and "size_mm" in out, out
    assert tool(pid, "rename_project", name="Cube") == ("Project renamed to 'Cube'", False)
    assert tool(pid, "rename_project", name="Again")[1] is True            # only while the name is the automatic one
    proj = admin.get(f"/api/projects/{slug}").json()
    assert proj["name"] == "Cube" and proj["name_auto"] is False and proj["slug"] == slug
    vid = admin.get(f"/api/projects/{slug}/parts/cube").json()["latest"]["id"]
    c = admin.post(f"/api/projects/{slug}/comments",
                   json={"version_id": vid, "text": "bigger", "selections": [{"kind": "face", "id": 1}], "snapshot": PNG_URL})
    cid = c.json()["id"]
    assert tool(pid, "reply_comment", comment_id=cid, text="done") == ("reply posted", False)
    cm = next(x for x in admin.get(f"/api/projects/{slug}/comments?all=1").json() if x["id"] == cid)
    assert cm["replies"][-1]["author"] == "claude" and cm["replies"][-1]["text"] == "done"


def test_build_failure_and_code_gate_are_tool_errors(admin):
    pid = admin.post("/api/projects", json={"name": "Broken tool"}).json()["id"]
    out, err = tool(pid, "build_part", part="broken", code="from build123d import *\npart = Box(1, 2, 'x')\n", message="oops")
    assert err and "Build FAILED" in out and len(out) <= 8200
    out, err = tool(pid, "build_part", part="broken", code="import os\nos.system('id')\npart = None\n", message="evil")
    assert err and "not allowed" in out


def test_check_code_gate():
    from server.designer import check_code
    assert check_code(BOX) is None
    assert check_code("from build123d import *\nfrom pathlib import Path\npart = import_step(Path(__file__).parent / 'source.step')\n") is None
    for bad in ["import os", "import subprocess", "from os import path", "open('/etc/passwd')", "__import__('os')",
                "x = ().__class__", "export_step(part, '/tmp/x')", "import socket", "eval('1')"]:
        assert check_code("from build123d import *\n" + bad), bad
