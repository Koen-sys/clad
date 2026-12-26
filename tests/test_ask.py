"""Questions from Claude in the chat: `clad ask` / ask_user, answers via reply_to, batch completion."""
import importlib.machinery
import importlib.util
import json
import types
from pathlib import Path

import pytest

from conftest import BOX, PNG, PNG_URL
from test_batches import draft, events, mkproject

ROOT = Path(__file__).resolve().parent.parent


def ask(service, slug, q="Which finish?", **kw):
    r = service.post(f"/api/projects/{slug}/ask", json={"question": q, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_question_message_fields_and_validation(appmod, service):
    slug, vid = mkproject(service, "Ask fields")
    cid = draft(service, slug, vid, "x")["id"]
    m = ask(service, slug, "Matte or glossy?", options=["Matte", "Glossy"], comment_id=cid, part="ask-fields")
    assert (m["kind"], m["author"], m["options"], m["comment_id"], m["ask_part"]) == ("question", "claude", ["Matte", "Glossy"], cid, "ask-fields")
    assert m["answer_id"] is None
    assert any(x["id"] == m["id"] and x["kind"] == "question" for x in service.get(f"/api/projects/{slug}/messages").json())
    for bad in ({"options": ["only one"]}, {"options": list("abcdefg")}, {"comment_id": 999999}, {"part": "nope"}, {"question": " "},
                {"question": "x" * 700}):
        r = service.post(f"/api/projects/{slug}/ask", json={"question": "q", **bad})
        assert r.status_code == 400, bad


def test_only_the_agent_may_ask(appmod, admin):
    r = admin.post("/api/projects", json={"name": "Ask 403"})
    slug = r.json()["slug"]
    assert admin.post(f"/api/projects/{slug}/ask", json={"question": "hi?"}).status_code == 403


def test_option_answer_links_reply_to_and_wakes_wait(appmod, service):
    slug, _ = mkproject(service, "Ask option")
    q = ask(service, slug, options=["A", "B"])
    assert events(service, slug) == []                                   # a question is not an event
    r = service.post(f"/api/projects/{slug}/messages", json={"text": "B", "author": "user", "reply_to": q["id"]})
    assert r.status_code == 201 and r.json()["reply_to"] == q["id"] and r.json()["question_text"] == q["text"]
    ev = events(service, slug)
    assert [(e["type"], e["text"]) for e in ev] == [("message", "B")]
    msgs = service.get(f"/api/projects/{slug}/messages").json()
    qm = [m for m in msgs if m["id"] == q["id"]][0]
    assert qm["answer"] == "B" and qm["answer_id"] == r.json()["id"]
    assert service.post(f"/api/projects/{slug}/messages", json={"text": "x", "reply_to": 999999}).status_code == 400
    assert service.post(f"/api/messages/{r.json()['id']}/read").status_code == 200
    assert events(service, slug) == []


def test_free_text_links_to_the_open_question(appmod, service):
    slug, _ = mkproject(service, "Ask free")
    plain = service.post(f"/api/projects/{slug}/messages", json={"text": "before"}).json()
    assert plain["reply_to"] is None and plain["kind"] == "message"
    q1 = ask(service, slug, "first?")
    q2 = ask(service, slug, "second?")
    a = service.post(f"/api/projects/{slug}/messages", json={"text": "typed answer"}).json()
    assert a["reply_to"] == q2["id"]                                      # most recent open question
    b = service.post(f"/api/projects/{slug}/messages", json={"text": "typed again"}).json()
    assert b["reply_to"] == q1["id"]                                      # next open one
    c = service.post(f"/api/projects/{slug}/messages", json={"text": "no question left"}).json()
    assert c["reply_to"] is None


FACE = [{"kind": "face", "id": 0}]


def test_message_with_selection_does_not_answer_the_open_question(appmod, service):
    slug, vid = mkproject(service, "Ask selection")
    q = ask(service, slug, "Which finish?")
    body = {"text": "Make a cable hole here", "version_id": vid, "selections": FACE}
    a = service.post(f"/api/projects/{slug}/messages", json=body).json()
    assert a["reply_to"] is None and len(a["description"]) == 1
    m = service.post(f"/api/projects/{slug}/messages", data={"text": "and here", "version_id": str(vid), "selections": json.dumps(FACE)},
                     files={"image": ("a.png", PNG, "image/png")}).json()
    assert m["reply_to"] is None and len(m["images"]) == 1              # multipart: same rule
    qm = [x for x in service.get(f"/api/projects/{slug}/messages").json() if x["id"] == q["id"]][0]
    assert qm["answer_id"] is None
    b = service.post(f"/api/projects/{slug}/messages", json={"text": "matte", "selections": []}).json()
    assert b["reply_to"] == q["id"]                                      # typed, no selection: answers


def test_answer_with_selection_shows_it_in_inbox_and_wait(appmod, service, capsys, monkeypatch):
    cli = load_cli()
    slug, vid = mkproject(service, "Ask answer selection")

    def call(method, path, body=None, timeout=300):
        r = service.request(method, path, json=body)
        return r.json() if r.content else {}
    monkeypatch.setattr(cli, "call", call)
    q = ask(service, slug, "Which face?")
    a = service.post(f"/api/projects/{slug}/messages", json={"text": "this one", "version_id": vid, "selections": FACE,
                                                              "snapshot": PNG_URL, "reply_to": q["id"]}).json()
    assert a["reply_to"] == q["id"]
    extras = [f"(v1 of ", f"answer to question #{q['id']}: this one", f"→ {a['description'][0]}", "snapshot: ", f"m{a['id']}.png"]
    cli.cmd_inbox(types.SimpleNamespace(project=slug))
    out = capsys.readouterr().out
    assert all(x in out for x in extras) and "(question: Which face?)" in out, out
    monkeypatch.setattr(cli, "call", lambda m, p, b=None, timeout=300: {"id": q["id"]} if p.endswith("/ask") else call(m, p, b, timeout))
    cli.cmd_ask(types.SimpleNamespace(project=slug, question="Which face?", option=None, comment=None, part=None, wait=5))
    out = capsys.readouterr().out
    assert all(x in out for x in extras), out


def test_ask_comment_counts_like_a_reply_for_batches(appmod, service):
    slug, vid = mkproject(service, "Ask batch")
    ids = [draft(service, slug, vid, f"e{i}")["id"] for i in range(2)]
    bid = service.post(f"/api/projects/{slug}/batches/send", json={}).json()["id"]
    service.post("/api/comments/seen", json={"ids": ids})
    ask(service, slug, "Which one do you mean?", comment_id=ids[0])
    b = service.get(f"/api/projects/{slug}/batches/{bid}").json()
    assert (b["asked"], b["status"]) == (1, "open")
    service.post(f"/api/projects/{slug}/versions", json={"source": BOX.replace("20", "22"), "message": "v2", "addresses": ids[1:]})
    b = service.get(f"/api/projects/{slug}/batches/{bid}").json()
    assert b["status"] == "done"


def load_cli():
    loader = importlib.machinery.SourceFileLoader("clad_cli", str(ROOT / "bin/clad"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("clad_cli", loader))
    loader.exec_module(mod)
    return mod


def test_cli_ask_inbox_and_wait(appmod, service, capsys, monkeypatch):
    cli = load_cli()
    slug, vid = mkproject(service, "Ask cli")
    cid = draft(service, slug, vid, "x")["id"]

    def call(method, path, body=None, timeout=300):
        r = service.request(method, path, json=body)
        return r.json() if r.content else {}
    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(time=__import__("time").time, sleep=lambda s: None))
    a = types.SimpleNamespace(project=slug, question="Which color?", option=["Red", "Blue"], comment=cid, part=None, wait=None)
    cli.cmd_ask(a)
    out = capsys.readouterr().out
    qid = int(out.split("#")[1].split()[0])
    q = [m for m in service.get(f"/api/projects/{slug}/messages").json() if m["id"] == qid][0]
    assert q["options"] == ["Red", "Blue"] and q["comment_id"] == cid
    service.post(f"/api/projects/{slug}/messages", json={"text": "Blue", "reply_to": qid})
    cli.cmd_inbox(types.SimpleNamespace(project=slug))
    out = capsys.readouterr().out
    assert f"user answer to question #{qid}: Blue\n    (question: Which color?)\n" in out     # plain answer: no extra lines
    assert "snapshot: " not in out.split("(question: Which color?)")[1].split("comment #")[0]
    # --wait: the answer is already there -> printed and marked read; a new unanswered question times out with exit 2
    service.post(f"/api/projects/{slug}/messages", json={"text": "plain"})
    q2 = ask(service, slug, "again?")
    service.post(f"/api/projects/{slug}/messages", json={"text": "yes", "reply_to": q2["id"]})
    n = {"i": 0}
    real = types.SimpleNamespace(time=lambda: n.__setitem__("i", n["i"] + 1) or n["i"], sleep=lambda s: None)
    monkeypatch.setattr(cli, "time", real)

    def call2(method, path, body=None, timeout=300):
        if method == "POST" and path.endswith("/ask"):
            return {"id": q2["id"]}
        return call(method, path, body, timeout)
    monkeypatch.setattr(cli, "call", call2)
    cli.cmd_ask(types.SimpleNamespace(project=slug, question="again?", option=None, comment=None, part=None, wait=5))
    assert "answer to question" in capsys.readouterr().out
    q3 = ask(service, slug, "never answered?")
    monkeypatch.setattr(cli, "call", lambda m, p, b=None, timeout=300: {"id": q3["id"]} if p.endswith("/ask") else call(m, p, b, timeout))
    with pytest.raises(SystemExit) as ex:
        cli.cmd_ask(types.SimpleNamespace(project=slug, question="never answered?", option=None, comment=None, part=None, wait=3))
    assert ex.value.code == 2


def test_ask_user_tool_posts_a_question(service):
    from server import designer
    slug, _vid = mkproject(service, "Ask tool")
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    out, err = designer.run_tool(pid, "ask_user", {"question": "Which hole size?", "options": ["M3", "M4"]})
    assert not err and "Question posted" in out, out
    q = [m for m in service.get(f"/api/projects/{slug}/messages").json() if m["kind"] == "question"]
    assert len(q) == 1 and q[0]["text"] == "Which hole size?" and q[0]["options"] == ["M3", "M4"]
    out, err = designer.run_tool(pid, "ask_user", {"question": "q", "options": ["one"]})
    assert err and "options" in out, out
    assert len([m for m in service.get(f"/api/projects/{slug}/messages").json() if m["kind"] == "question"]) == 1
