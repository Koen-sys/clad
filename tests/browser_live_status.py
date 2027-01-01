"""Browser checks for the live status bar (contract 24). Needs Playwright; starts its own test server (the project venv) on
127.0.0.1:8855 with temporary data and a synthetic resident transcript, and drives one delegated request through it.

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_live_status.py
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8855"
OUT = ROOT / ".shots"
SID = "sess-demo"
BOX = "from build123d import *\npart = Box({0}, {0}, 20)\n"
results, errors = [], []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None, agent=False):
    h = {"Content-Type": "application/json", **({"X-Clad-Agent": "claude"} if agent else {})}
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(), h)
    with urllib.request.urlopen(req, timeout=120) as f:
        return json.loads(f.read())


tmp = Path(tempfile.mkdtemp(prefix="clad-live-"))
sub = tmp / "transcripts" / SID / "subagents"
sub.mkdir(parents=True)
main = tmp / "transcripts" / f"{SID}.jsonl"
main.touch()
n = 0


def line(type_, path=main, **kw):
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with open(path, "a") as f:
        f.write(json.dumps({"type": type_, "timestamp": ts, **kw}) + "\n")


def tool(name, inp, path=main):
    global n
    n += 1
    line("assistant", path, message={"content": [{"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": inp}]})
    return f"toolu_{n}"


def bash(description, path=main):
    tool("Bash", {"command": "true", "description": description}, path)


def user(text):
    line("user", message={"role": "user", "content": text})


def end(pending=0):
    line("system", subtype="turn_duration", **({"pendingBackgroundAgentCount": pending} if pending else {}))


def launch(*agents):
    tids = [tool("Agent", {"description": d, "prompt": "work on live-demo"}) for _, d in agents]
    for tid, (aid, d) in zip(tids, agents):
        line("user", message={"content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]},
             toolUseResult={"status": "async_launched", "agentId": aid, "description": d})


def notify(aid):
    line("queue-operation", operation="enqueue",
         content=f"<task-notification>\n<task-id>{aid}</task-id>\n<status>completed</status>\n")


env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
       "CLAD_HOST": "127.0.0.1", "CLAD_PORT": "8855", "CLAD_LIBRARY_SEED": "0", "CLAD_CLAUDE_TRANSCRIPTS": str(tmp / "transcripts"),
       "CLAD_RESIDENT_SESSION": SID, "TMPDIR": str(tmp)}
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    env["LD_LIBRARY_PATH"] = str(libs)        # the server's libraries, not the browser's
server = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "server.serve"], cwd=ROOT, env=env,
                          stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(200):
        try:
            api("/api/projects")
            break
        except OSError:
            time.sleep(0.2)
    OUT.mkdir(exist_ok=True)
    api("/api/projects", {"name": "Live Demo"})
    api("/api/projects/live-demo/versions", {"source": BOX.format(30), "message": "first"})
    part = api("/api/projects/live-demo")["parts"][0]["slug"]

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_context(viewport={"width": 1300, "height": 800}, color_scheme="dark").new_page()
        pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
        pg.goto(f"{BASE}/#/live-demo/part/{part}")
        pg.wait_for_function("window.CladLive && window.CladLive.ok && !document.querySelector('#proj').hidden", timeout=30000)

        def bar():
            return pg.evaluate("""() => { const w = document.querySelector('#workbanner'), t = s => w.querySelector(s);
              const vis = e => e && !e.hidden ? e.textContent : '';
              return {hidden: w.hidden, cls: w.className, text: vis(t('.wb-text')), part: vis(t('.wb-part')), agents: vis(t('.wb-ag')),
                el: vis(t('.wb-el')), req: vis(t('.wb-tl .wb-req')), rows: [...w.querySelectorAll('.wb-tl > div:not(.wb-req):not(.wb-agent):not(.mute) .s')].map(e => e.textContent),
                arows: [...w.querySelectorAll('.wb-tl:not([hidden]) .wb-agent')].map(e => [...e.children].map(c => c.textContent)),
                pill: document.querySelector('#pill').textContent.trim(), status: document.querySelector('#cstatus').textContent, typing: [...document.querySelectorAll('.msg.typing:not([hidden])')].map(e => e.title).join('')} }""")

        def expand(on):
            if pg.evaluate("document.querySelector('#workbanner').classList.contains('open')") != on:
                pg.click("#workbanner .wb-main")
                time.sleep(0.3)

        def stage(name, ok, wait=2.2):
            """Collapsed and expanded checks of one stage; ok(state, expanded) -> bool."""
            time.sleep(wait)
            for on in (False, True):
                expand(on)
                s = bar()
                check(f"{name}, {'expanded' if on else 'collapsed'}", ok(s, on), s)
                pg.screenshot(path=str(OUT / f"live-{name.replace(' ', '-')}-{'open' if on else 'closed'}.png"))
            expand(False)

        def working(s, step):
            return (not s["hidden"] and "working" in s["cls"] and s["text"] == step and s["pill"] == "Designer: working"
                    and s["typing"] and s["status"].endswith(step) and s["el"])

        # 1. the message is picked up
        user("[wake] new events")
        mid = api("/api/projects/live-demo/messages", {"text": "Optimize the design for PCB <etching> & \"drilling\""})["id"]
        api("/api/projects/live-demo/messages/read", {"upto": mid}, agent=True)
        stage("1 picked up", lambda s, o: working(s, "Read your message") and not s["agents"]
              and (not o or s["req"] == 'Your message: “Optimize the design for PCB <etching> & "drilling"”' and s["rows"] == ["Read your message"]))
        # 2. two agents
        bash("Read inbox and record the decision")
        launch(("aaa", "Lower gantry"), ("bbb", "PCB spoilboard"))
        bash("Measuring the rails", sub / "agent-aaa.jsonl")
        time.sleep(0.2)
        bash("Cutting the clamp grid", sub / "agent-bbb.jsonl")
        stage("2 two agents", lambda s, o: working(s, "PCB spoilboard: Cutting the clamp grid") and s["agents"] == "· 2 agents"
              and (not o or [r[:2] for r in s["arows"]] == [["Lower gantry", "Measuring the rails"], ["PCB spoilboard", "Cutting the clamp grid"]]))
        # 3. the turn ends
        end(pending=2)
        api("/api/projects/live-demo/messages", {"text": "Two helpers are on it.", "author": "claude"}, agent=True)
        stage("3 turn ended", lambda s, o: working(s, "PCB spoilboard: Cutting the clamp grid") and s["agents"] == "· 2 agents")
        # 4. silence: no "Done", the clock keeps running
        before = bar()["el"]
        stage("4 silence", lambda s, o: working(s, "PCB spoilboard: Cutting the clamp grid") and s["agents"] == "· 2 agents"
              and s["el"] != before, wait=8)
        # 5. an agent builds (and one build fails)
        api("/api/projects/live-demo/versions", {"source": BOX.format(40), "message": "bigger board"}, agent=True)
        stage("5 build", lambda s, o: not s["hidden"] and "working" in s["cls"] and s["agents"] == "· 2 agents"
              and "Done" not in s["text"] and (not o or any(r.startswith("v2 built") for r in s["rows"])
                                               and not any("Building the shape" in r for r in s["rows"])))
        try:
            api("/api/projects/live-demo/versions", {"source": "raise ValueError('bad slot')\n", "message": "x"}, agent=True)
        except urllib.error.HTTPError as e:
            assert e.code == 422
        stage("5b failed build", lambda s, o: "working" in s["cls"] and s["agents"] == "· 2 agents"
              and (not o or any(r.startswith("Build failed") for r in s["rows"]) and len(s["rows"]) <= 5))
        # 6. --done from an agent
        api("/api/projects/live-demo/activity", {"done": True}, agent=True)
        stage("6 agent done call", lambda s, o: "working" in s["cls"] and s["agents"] == "· 2 agents", wait=5)
        # 7. both agents end
        notify("aaa")
        user("A subagent finished")
        stage("7a one agent left", lambda s, o: "working" in s["cls"] and s["agents"] == "· 1 agent")
        api("/api/projects/live-demo/versions", {"source": BOX.format(45), "message": "final board"}, agent=True)
        notify("bbb")
        user("A subagent finished")
        bash("Final verification")
        stage("7b agents ended", lambda s, o: working(s, "Final verification") and not s["agents"] and not s["arows"], wait=5)
        # 8. the closing turn
        end()
        time.sleep(1.5)
        s = bar()
        check("8 settling: still working on the same step", working(s, "Final verification"), s)
        time.sleep(4)
        s = bar()
        check("8 finished: not working any more", "working" not in s["cls"] or s["hidden"], s)
        check("8 finished: pill, status line and typing line agree",
              s["pill"] != "Designer: working" and "working" not in s["status"] and not s["typing"], s)
        pg.screenshot(path=str(OUT / "live-8-finished.png"))
        # 9. presence per project: a report about this project's own session counts instead of the server-wide one
        def presence():
            return pg.evaluate("""() => ({pill: document.querySelector('#pill').textContent.trim(),
                warn: !document.querySelector('#cwarn').hidden, gone: window.CladLive.gone})""")

        def reported(name, everywhere, here, connected):
            api("/api/presence", {"ready": everywhere})
            api("/api/presence", {"ready": here, "project": "live-demo"})
            time.sleep(6.5)                                  # past the presence poll of the page
            s = presence()
            check(name, s["warn"] is not connected and s["gone"] is not connected and ("not connected" in s["pill"]) is not connected, s)

        reported("9 this project's session is blocked", True, False, False)
        reported("9 this project's session is ready, the global value is not", False, True, True)
        check("no console errors", not [e for e in errors if "422" not in e], errors[:6])
        b.close()
finally:
    server.terminate()
    try:
        server.wait(30)
    except subprocess.TimeoutExpired:
        server.kill()
    if not all(results) or not results:
        print((tmp / "server.log").read_text()[-3000:])
    shutil.rmtree(tmp, ignore_errors=True)

print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if results and all(results) else 1)
