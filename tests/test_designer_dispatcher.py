"""Contract 39: the designer container's dispatcher (fake Clad server, fake claude, a private tmux socket) and its files."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from conftest import ROOT

D = ROOT / "designer"
FAKE = r'''import json, os, re, sys
log = os.environ["HOME"] + "/claude.log"
if sys.argv[1:3] == ["auth", "status"]:
    sys.exit(0 if os.path.exists(os.environ["HOME"] + "/logged-in") else 1)
args = sys.argv[1:]
sid = args[args.index("--session-id" if "--session-id" in args else "--resume") + 1]
d = os.environ["HOME"] + "/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
os.makedirs(d, exist_ok=True)
def write(text):
    with open(log, "a") as f:
        f.write(json.dumps({"sid": sid, "args": args, "cwd": os.getcwd(), "text": text, "token": os.environ.get("CLAD_TOKEN")}) + "\n")
    with open(d + "/" + sid + ".jsonl", "a") as f:
        f.write(json.dumps({"type": "user", "message": {"content": text}}) + "\n")
write(args[-1])
for line in sys.stdin:
    if line.strip() == "/exit":
        break
    write(line.strip())
'''


class Clad:
    def __init__(self):
        self.events, self.presence, self.auth = [], [], set()
        self.projects = [{"id": 1, "slug": "stand", "name": "Stand; rm", "host": True},
                         {"id": 2, "slug": "other", "name": "Other", "host": False}]
        clad = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, data):
                clad.auth.add(self.headers.get("Authorization"))
                body = json.dumps(data).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/api/projects"):
                    return self.answer(clad.projects)
                self.answer({"events": [e for e in clad.events if "project=" not in self.path or e["project"] in self.path]})

            def do_POST(self):
                clad.presence.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.answer({})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("no tmux")
    clad = Clad()
    fake = tmp_path / "claude"
    fake.write_text(f"#!{sys.executable}\n" + FAKE)       # a direct shebang: the process is named "claude"
    fake.chmod(0o755)
    sock = f"cladtest-{uuid.uuid4().hex[:8]}"
    work = tmp_path / "work"
    work.mkdir()
    marker = tmp_path / "isolation-ok"
    marker.touch()
    values = {"DISPATCH_ISOLATED": str(marker), "HOME": str(tmp_path), "CLAD_URL": clad.url, "CLAD_TOKEN": "designer-token", "DISPATCH_CLAUDE": str(fake),
              "DISPATCH_TMUX_SOCKET": sock, "DISPATCH_WORK": str(work), "DISPATCH_START_TIMEOUT": "20",
              "DISPATCH_AUTH_CHECK": "0", "DISPATCH_EXIT_WAIT": "5"}
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("DISPATCH_CLAD_URL", raising=False)
    monkeypatch.syspath_prepend(str(D))
    sys.modules.pop("dispatcher", None)
    import dispatcher
    yield dispatcher, clad, tmp_path, work
    subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)
    clad.server.shutdown()
    sys.modules.pop("dispatcher", None)


def entries(home):
    f = home / "claude.log"
    return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []


def test_not_logged_in_means_not_ready_and_nothing_starts(env):
    m, clad, home, _ = env
    d = m.Dispatcher()
    d.healthy = True
    assert d.deliver("stand", [{"type": "message", "id": 1, "project": "stand", "text": "hi"}]) == "Claude is not logged in"
    d.report({}, {})
    assert clad.presence == [{"ready": False}] and not entries(home) and not m.our_sessions()


def test_one_session_per_host_project_and_wake(env):
    m, clad, home, work = env
    (home / "logged-in").touch()
    d = m.Dispatcher()
    d.healthy = True
    event = [{"type": "message", "id": 1, "project": "stand", "text": "hi"}]
    assert d.deliver("stand", event) is None
    first = entries(home)[0]
    assert first["cwd"] == str(work) and first["token"] == "designer-token"
    assert first["args"][first["args"].index("--permission-mode") + 1] == "dontAsk"
    assert '"stand"' in first["args"][-1] and "--remote-control" not in first["args"]
    assert d.deliver("other", event) is None and set(m.our_sessions()) == {"stand"}     # not a host project: dropped
    for _ in range(50):
        d.report({}, {})
        if {"ready": True, "project": "stand"} in clad.presence:
            break
        time.sleep(0.2)
    assert {"ready": True, "project": "stand"} in clad.presence
    assert d.deliver("stand", event) is None
    for _ in range(50):
        if len(entries(home)) > 1:
            break
        time.sleep(0.2)
    woke = entries(home)[-1]
    assert woke["text"].startswith("[wake] Clad: 1 new event(s) in stand") and woke["sid"] == first["sid"]
    assert clad.auth == {"Bearer designer-token"}
    # closed, then resumed with the same session
    d.close("stand", "idle")
    assert not m.our_sessions()
    assert d.deliver("stand", event) is None
    assert entries(home)[-1]["args"][:2] == ["--resume", first["sid"]]


def test_no_session_without_the_isolation_check(env):
    m, clad, home, _ = env
    (home / "logged-in").touch()
    (home / "isolation-ok").unlink()
    d = m.Dispatcher()
    why = d.deliver("stand", [{"type": "message", "id": 1, "project": "stand", "text": "hi"}])
    assert why == "the isolation check has not passed" and not m.our_sessions()
    with pytest.raises(SystemExit):
        m.main()


def test_session_limit(env, monkeypatch):
    m, clad, home, _ = env
    (home / "logged-in").touch()
    monkeypatch.setattr(m, "MAX_OPEN", 1)
    clad.projects.append({"id": 3, "slug": "third", "name": "Third", "host": True})
    d = m.Dispatcher()
    assert d.deliver("stand", [{"type": "message", "id": 1, "project": "stand", "text": "a"}]) is None
    assert "none is idle" in d.deliver("third", [{"type": "message", "id": 2, "project": "third", "text": "b"}])
    assert set(m.our_sessions()) == {"stand"}


def test_entrypoint_seeds_first_run_answers(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(D))
    import entrypoint
    entrypoint.seed(tmp_path, tmp_path / "work", {"ANTHROPIC_API_KEY": "sk-" + "x" * 40})
    entrypoint.seed(tmp_path, tmp_path / "work", {"ANTHROPIC_API_KEY": "sk-" + "x" * 40})
    cfg = json.loads((tmp_path / ".claude.json").read_text())
    assert cfg["hasCompletedOnboarding"] and cfg["projects"][str(tmp_path / "work")]["hasTrustDialogAccepted"]
    assert cfg["customApiKeyResponses"]["approved"] == ["x" * 20]


def test_claude_may_only_use_clad():
    s = json.loads((D / "managed-settings.json").read_text())
    p = s["permissions"]
    assert p["defaultMode"] == "dontAsk" and p["disableBypassPermissionsMode"] == "disable"
    assert [a for a in p["allow"] if a.startswith("Bash")] == ["Bash(clad:*)"]
    assert {"WebFetch", "WebSearch"} <= set(p["deny"])
    assert s["allowManagedPermissionRulesOnly"] and s["allowManagedHooksOnly"] and s["allowManagedMcpServersOnly"]


def test_compose_isolation():
    c = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    s, nets = c["services"], c["networks"]
    d, px, clad = s["designer"], s["egress-proxy"], s["clad"]
    assert d["networks"] == ["designer"] and nets["designer"]["internal"] is True
    assert nets["designer"]["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    assert set(px["networks"]) == {"designer", "egress"} and set(clad["networks"]) == {"default", "designer"}
    assert clad["environment"]["CLAD_DESIGNER_NET"] == nets["designer"]["ipam"]["config"][0]["subnet"]
    assert d["volumes"] == ["clad-designer-home:/home/designer"] and "clad-designer-home" in c["volumes"]
    for x in (d, px):
        assert x["read_only"] is True and x["cap_drop"] == ["ALL"] and "no-new-privileges:true" in x["security_opt"]
        assert x["profiles"] == ["designer"] and x["pids_limit"] and x["mem_limit"] and x["cpus"]
        assert not {"ports", "privileged", "network_mode", "cap_add", "devices", "extra_hosts", "pid"} & set(x)
    assert "volumes" not in px
    assert "ALL" in clad["cap_drop"]
    for f in (ROOT / "Dockerfile", D / "Dockerfile"):
        text = f.read_text()
        assert "USER " in text and "HEALTHCHECK" in text
        assert not [ln for ln in text.splitlines() if ln.startswith("FROM ") and ":" not in ln.split()[1]]


def test_answered_dialog_is_delivered_without_a_growing_wait(env, monkeypatch):
    """A dialog the user answers on the screen: the dispatcher checks again every DIALOG_POLL s, not 5, 10, 20, 40 s."""
    m, clad, home, work = env
    monkeypatch.setattr(m, "DIALOG_POLL", 0.05)
    monkeypatch.setattr(m, "RETRY_MIN", 5)
    d = m.Dispatcher()
    answers = [m.DIALOG_WHY] * 4 + [None]
    calls = []
    def deliver(slug, events):
        calls.append(time.time())
        return answers.pop(0)
    monkeypatch.setattr(d, "deliver", deliver)
    sent = {"done": False}
    def waiting(slug):
        return {} if sent["done"] else {1: {"type": "message", "id": 1, "project": slug}}
    monkeypatch.setattr(d, "waiting", waiting)
    monkeypatch.setattr(d, "unread", lambda slug: 1)
    real = d.deliver
    def deliver_and_mark(slug, events):
        why = real(slug, events)
        if why is None:
            sent["done"] = True
        return why
    monkeypatch.setattr(d, "deliver", deliver_and_mark)
    d.workers["stand"] = threading.current_thread()
    t0 = time.time()
    d.work("stand")
    assert len(calls) == 5 and time.time() - t0 < 2
    assert d.fails.get("stand", 0) == 0
