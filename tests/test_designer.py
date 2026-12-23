import json
import sqlite3
import time

import anthropic
import httpx2
import pytest

from conftest import BOX, FakeClient, PNG, new_user, text_msg, tool_msg


def api_err(cls, status, msg="x"):
    return cls(msg, response=httpx2.Response(status, request=httpx2.Request("POST", "http://x")), body=None)


@pytest.fixture()
def setup(appmod, admin, monkeypatch):
    """A user with a (fake) key, a builtin project made via /generate. Returns (client, helper)."""
    from server import designer, keys
    holder = {}
    monkeypatch.setattr(keys, "make_client", lambda key: holder["client"])
    holder["client"] = FakeClient([])
    from server import auth as _auth
    _auth.reset_rate_limits()                      # the suite signs up many users: stay below the sign-up limit
    email = f"d{int(time.time() * 1000) % 10**9}@example.com"
    u = new_user(appmod, email)
    r = u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "z" * 40, "model": "claude-opus-5-5"})
    assert r.status_code == 200

    def run(script, prompt="make a 20 mm cube", **kw):
        holder["client"] = FakeClient(script)
        r = u.post("/api/projects/generate", data={"prompt": prompt, **kw})
        assert r.status_code == 201, r.text
        p = r.json()
        assert designer.wait_idle(p["id"], 120)
        return p

    return u, run, holder


def chat(u, slug):
    return u.get(f"/api/projects/{slug}/messages").json()


def test_build_part_loop_posts_text_and_creates_version(appmod, setup):
    u, run, holder = setup
    p = run([tool_msg("build_part", {"part": "cube", "code": BOX, "message": "20 mm cube"}, text="Building a cube."),
             tool_msg("rename_project", {"name": "Cube"}, tid="toolu_2"),
             text_msg("Done: a 20 mm cube.")])
    client = holder["client"]
    msgs = chat(u, p["slug"])
    claude = [m["text"] for m in msgs if m["author"] == "claude"]
    assert claude == ["Building a cube.", "Done: a 20 mm cube."]
    assert any(m["author"] == "system" and "v1 built" in m["text"] for m in msgs)
    proj = u.get(f"/api/projects/{p['slug']}").json()
    assert proj["name"] == "Cube" and proj["name_auto"] is False and proj["slug"] == p["slug"]
    part = u.get(f"/api/projects/{p['slug']}/parts/cube").json()
    assert part["version_count"] == 1 and part["latest"]["num"] == 1
    assert u.get(f"/api/projects/{p['slug']}/parts/cube/mesh").status_code == 200
    # the tool result sent back has size/checks and no error
    second_call = client.calls[-1]["messages"][2]["content"][0]
    assert second_call["type"] == "tool_result" and "is_error" not in second_call
    assert '"version": 1' in second_call["content"] and "size_mm" in second_call["content"]
    # request settings from the contract
    kw = client.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 32000
    assert kw["output_config"] == {"effort": "high"} and kw["fallbacks"] == "default"
    assert kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert "temperature" not in kw and "tool_choice" not in kw and "thinking" not in kw
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert [t["name"] for t in kw["tools"] if t.get("strict")] == ["build_part", "measure", "rename_project", "ask_user", "reply_comment"]
    assert all(t["input_schema"]["additionalProperties"] is False for t in kw["tools"] if t["name"] != "set_part_groups")
    assert [t["name"] for t in kw["tools"]] == ["build_part", "set_part_groups", "measure", "sim_setup", "sim_run", "sim_results", "sim_improve", "library_search", "library_get", "library_measure", "library_add", "assembly_list", "assembly_add", "assembly_move", "assembly_remove", "assembly_check", "measure_assembly", "mate_list", "mate_add", "mate_update", "mate_remove", "instance_ground", "spring_set", "rename_project", "ask_user", "reply_comment"]
    first = kw["messages"][0]["content"]
    assert first[-1]["type"] == "text" and "make a 20 mm cube" in first[-1]["text"] and "NEW" in first[-1]["text"]
    # usage recorded and shown on the settings page
    usage = u.get("/api/me/usage").json()
    assert usage["runs"] == 1 and usage["input_tokens"] == 200 + 200 + 100 and usage["cache_read_tokens"] == 5
    con = sqlite3.connect(appmod.DB_PATH)
    row = con.execute("SELECT model, iterations, status FROM designer_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert row == ("claude-opus-5-5", 3, "ok")
    # activity cleared, state idle
    st = u.get(f"/api/projects/{p['slug']}/designer").json()
    assert st["state"] == "idle" and st["activity"] is None


def test_images_go_to_the_model_as_base64_blocks(appmod, setup):
    u, run, holder = setup
    import base64
    r_holder = {}
    holder["client"] = FakeClient([text_msg("It looks like a cube.")])
    r = u.post("/api/projects/generate", data={"prompt": "like this"}, files=[("image", ("a.png", PNG, "image/png"))])
    from server import designer
    assert designer.wait_idle(r.json()["id"], 60)
    content = holder["client"].calls[0]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"] == {
        "type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(PNG).decode()}
    assert content[-1]["type"] == "text"


def test_build_failure_is_returned_to_claude(appmod, setup):
    u, run, holder = setup
    p = run([tool_msg("build_part", {"part": "broken", "code": "from build123d import *\npart = Box(1, 2, 'x')\n", "message": "oops"}),
             tool_msg("build_part", {"part": "broken", "code": "import os\nos.system('id')\npart = None\n", "message": "evil"}, tid="t2"),
             text_msg("I could not build it.")])
    calls = holder["client"].calls
    r1 = calls[-1]["messages"][2]["content"][0]
    assert r1["is_error"] is True and "Build FAILED" in r1["content"] and len(r1["content"]) <= 8200
    r2 = calls[-1]["messages"][4]["content"][0]
    assert r2["is_error"] is True and "not allowed" in r2["content"]
    assert [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"] == ["I could not build it."]


def test_refusal_path(appmod, setup):
    u, run, holder = setup
    refusal = text_msg("secret partial text", stop="refusal")
    p = run([refusal])
    msgs = chat(u, p["slug"])
    assert [m["text"] for m in msgs if m["author"] == "system"] == ["Claude declined this request."]
    assert not [m for m in msgs if m["author"] == "claude"]            # content is not read on refusal
    assert u.get(f"/api/projects/{p['slug']}/designer").json()["activity"] is None


@pytest.mark.parametrize("exc,expected", [
    (api_err(anthropic.AuthenticationError, 401), "Your API key was rejected. Update it in Settings."),
    (api_err(anthropic.BadRequestError, 400, "Your credit balance is too low to access the API"),
     "Your Anthropic account has no credits left (Console → Billing)."),
    (api_err(anthropic.RateLimitError, 429), "Rate limited by Anthropic, try again in a minute."),
    (api_err(anthropic.InternalServerError, 500), "Anthropic returned an error (HTTP 500). Try again in a moment."),
    (api_err(anthropic.PermissionDeniedError, 403), "permission denied"),
    (anthropic.APIConnectionError(request=httpx2.Request("POST", "http://x")), "Could not reach Anthropic"),
])
def test_api_errors_post_system_message_and_clear_activity(appmod, setup, exc, expected):
    u, run, holder = setup
    p = run([exc])
    sys_msgs = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "system"]
    assert len(sys_msgs) == 1 and expected in sys_msgs[0], sys_msgs
    st = u.get(f"/api/projects/{p['slug']}/designer").json()
    assert st["activity"] is None and st["state"] == "idle"
    con = sqlite3.connect(appmod.DB_PATH)
    assert con.execute("SELECT status FROM designer_runs ORDER BY id DESC LIMIT 1").fetchone()[0] == "error"


def test_crash_in_a_run_does_not_leave_activity(appmod, setup, monkeypatch):
    u, run, holder = setup
    p = run([RuntimeError("boom with sk-ant-secret")])
    texts = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "system"]
    assert texts == ["The designer hit an unexpected error. Try again."]
    assert "boom" not in texts[0]
    assert u.get(f"/api/projects/{p['slug']}/designer").json()["activity"] is None


def test_chat_message_triggers_run_and_messages_queue(appmod, setup):
    u, run, holder = setup
    p = run([text_msg("Hello!")], prompt="hi")
    holder["client"] = FakeClient([text_msg("Answer to the follow-up.")])
    r = u.post(f"/api/projects/{p['slug']}/messages", json={"text": "and a question?"})
    assert r.status_code == 201
    from server import designer
    assert designer.wait_idle(p["id"], 60)
    claude = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"]
    assert claude == ["Hello!", "Answer to the follow-up."]
    last = holder["client"].calls[0]["messages"][0]["content"][-1]["text"]
    assert "and a question?" in last and "Hello!" in last                # history has the earlier answer


def test_comment_triggers_run_with_snapshot_and_reply_tool(appmod, setup):
    u, run, holder = setup
    p = run([tool_msg("build_part", {"part": "cube", "code": BOX, "message": "cube"}), text_msg("ok")])
    vid = u.get(f"/api/projects/{p['slug']}/parts/cube").json()["latest"]["id"]
    from conftest import PNG_URL
    holder["client"] = FakeClient([tool_msg("reply_comment", {"comment_id": 0, "text": "placeholder"}), text_msg("replied")])
    c = u.post(f"/api/projects/{p['slug']}/comments", json={
        "version_id": vid, "text": "make the top face bigger", "selections": [{"kind": "face", "id": 1}], "snapshot": PNG_URL})
    assert c.status_code == 201, c.text
    cid = c.json()["id"]
    holder["client"].script[0].content[0].input["comment_id"] = cid
    from server import designer
    assert designer.wait_idle(p["id"], 60)
    first = holder["client"].calls[0]["messages"][0]["content"]
    assert first[0]["type"] == "image"                                   # the comment snapshot
    text = first[-1]["text"]
    assert f"comment #{cid} NEW" in text and "make the top face bigger" in text and "face #1" in text
    cm = [c for c in u.get(f"/api/projects/{p['slug']}/comments?all=1").json() if c["id"] == cid][0]
    assert cm["status"] == "open" and cm["replies"][-1] == {**cm["replies"][-1], "author": "claude", "text": "placeholder"}


def test_iteration_cap(appmod, setup):
    from server import designer
    u, run, holder = setup
    script = [tool_msg("measure", {"part": "x", "refs": ["face:1"]}, tid=f"t{i}") for i in range(designer.MAX_ITERATIONS)]
    p = run(script)
    sys_msgs = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "system"]
    assert any("stopped after 15 steps" in t for t in sys_msgs)
    assert len(holder["client"].calls) == 15


def test_haiku_gets_no_fallback_params(appmod, setup):
    u, run, holder = setup
    assert u.put("/api/me/settings", json={"model": "claude-haiku-5-5"}).status_code == 200
    run([text_msg("hi")])
    kw = holder["client"].calls[0]
    assert kw["model"] == "claude-haiku-5-5" and "fallbacks" not in kw and "betas" not in kw


def test_no_key_posts_hint_and_run_starts_after_key_is_saved(appmod, admin, monkeypatch):
    from server import designer, keys
    holder = {"client": FakeClient([text_msg("welcome")])}
    monkeypatch.setattr(keys, "make_client", lambda key: holder["client"])
    u = new_user(appmod, "nokey@example.com")
    p = u.post("/api/projects", json={"name": "Waiting"}).json()
    u.post(f"/api/projects/{p['slug']}/messages", json={"text": "please start"})
    assert designer.wait_idle(p["id"], 30)
    assert u.get(f"/api/projects/{p['slug']}/designer").json()["state"] == "no_key"
    assert [m["author"] for m in chat(u, p["slug"])] == ["user", "system"]
    assert u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "q" * 40}).status_code == 200
    time.sleep(0.2)
    assert designer.wait_idle(p["id"], 60)
    assert [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"] == ["welcome"]


def test_one_run_per_project_at_a_time(appmod, setup, monkeypatch):
    from server import designer
    u, run, holder = setup
    p = run([text_msg("first")], prompt="one")
    import threading
    gate, entered = threading.Event(), threading.Event()
    orig = designer.call_model
    calls = []

    def slow(client, model, messages):
        calls.append(len(calls))
        entered.set()
        gate.wait(10)
        return text_msg(f"reply {len(calls)}")
    monkeypatch.setattr(designer, "call_model", slow)
    u.post(f"/api/projects/{p['slug']}/messages", json={"text": "A"})
    assert entered.wait(10)
    u.post(f"/api/projects/{p['slug']}/messages", json={"text": "B"})
    u.post(f"/api/projects/{p['slug']}/messages", json={"text": "C"})
    assert u.get(f"/api/projects/{p['slug']}/designer").json()["state"] == "working"
    gate.set()
    assert designer.wait_idle(p["id"], 30)
    assert len(calls) == 2                                              # B and C were handled together
    claude = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"]
    assert claude == ["first", "reply 1", "reply 2"]


def test_check_code_gate():
    from server.designer import check_code
    assert check_code(BOX) is None
    assert check_code("from build123d import *\nfrom pathlib import Path\npart = import_step(Path(__file__).parent / 'source.step')\n") is None
    for bad in ["import os", "import subprocess", "from os import path", "open('/etc/passwd')", "__import__('os')",
                "x = ().__class__", "export_step(part, '/tmp/x')", "import socket", "eval('1')"]:
        assert check_code("from build123d import *\n" + bad), bad


# ---------------------------------------------------------------- contract 12: simulation tools in the loop
def _has_sim(kw):
    import test_sim
    return test_sim.solver_ok() and test_sim.gmsh_ok()


def test_sim_tools_in_the_designer_loop(appmod, setup):
    if not _has_sim(None):
        pytest.skip("no solver")
    u, run, holder = setup
    p = run([tool_msg("build_part", {"part": "cube", "code": BOX, "message": "cube"}),
             tool_msg("sim_setup", {"name": "free", "type": "modal", "modes": 3, "mesh": "coarse",
                                    "bodies": ["cube"], "materials": [{"body": "all", "material": "AL6061"}]}, tid="t2"),
             tool_msg("sim_run", {"study": "free", "wait_s": 120}, tid="t3"),
             text_msg("The cube's first free-free mode is above 50 kHz.")])
    calls = holder["client"].calls
    assert len(calls) == 4
    msgs = calls[-1]["messages"]                      # the same list grows over the calls: user, then (assistant, results) pairs
    setup_res, run_res = msgs[4]["content"][0], msgs[6]["content"][0]
    assert "is_error" not in setup_res and '"ready":true' in setup_res["content"] and '"type":"modal"' in setup_res["content"]
    assert "is_error" not in run_res and "modes Hz" in run_res["content"] and len(run_res["content"]) < 1300
    assert [t["name"] for t in calls[0]["tools"]][3:6] == ["sim_setup", "sim_run", "sim_results"]
    from server import designer
    assert "Never run a simulation unasked" in designer.SYSTEM_PROMPT and "at most 2 sentences" in designer.SYSTEM_PROMPT
    assert [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"] == ["The cube's first free-free mode is above 50 kHz."]


def test_sim_runs_get_a_higher_iteration_limit(appmod, setup):
    if not _has_sim(None):
        pytest.skip("no solver")
    from server import designer
    u, run, holder = setup
    script = [tool_msg("build_part", {"part": "cube", "code": BOX, "message": "cube"}, tid="a"),
              tool_msg("sim_setup", {"name": "m", "type": "modal", "modes": 2, "mesh": "coarse", "bodies": ["cube"]}, tid="b")] + \
             [tool_msg("measure", {"part": "cube", "refs": ["face:1"]}, tid=f"t{i}") for i in range(40)]
    p = run(script)
    sys_msgs = [m["text"] for m in chat(u, p["slug"]) if m["author"] == "system"]
    assert designer.MAX_ITERATIONS == 15 and designer.MAX_ITERATIONS_SIM == 25
    assert any("stopped after 25 steps" in t for t in sys_msgs)
    assert len(holder["client"].calls) == 25
