"""Browser checks for the robot at work (contract 30). Needs Playwright; starts its own test server (the project venv) on
127.0.0.1:8864 with temporary data and its own usage JSON file. Real states come from the activity API and real builds (as the
agent); single stages and the rotation are driven by faking `CladLive.work` and, for the long timers, Playwright's clock.

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_robot_work.py
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8864"
OUT = ROOT / ".shots"
ROTATE = ["shovel", "hammer", "saw", "blueprint"]
results, errors = [], []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None):
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-Clad-Agent": "claude"})
    with urllib.request.urlopen(req, timeout=120) as f:
        return json.loads(f.read())


def work(text="Widening the base plate so the two mounting holes clear the wall by at least two millimetres all round"):
    api("/api/projects/robot-demo/activity", {"text": text})


def done():
    api("/api/projects/robot-demo/activity", {"done": True})


def build(source):
    def run():
        try:
            api("/api/projects/robot-demo/versions", {"source": source, "message": "next"})
        except urllib.error.HTTPError:
            pass                                    # the failing build answers 422
    t = threading.Thread(target=run)
    t.start()
    return t


tmp = Path(tempfile.mkdtemp(prefix="clad-work-"))
usage = tmp / "usage.json"


def limits(five):
    now = time.time()
    usage.write_text(json.dumps({"updated": now, "windows": {"five_hour": {"used_percentage": five, "resets_at": now + 9000}}}))


env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
       "CLAD_HOST": "127.0.0.1", "CLAD_PORT": "8864", "CLAD_LIBRARY_SEED": "0", "CLAD_USAGE_FILE": str(usage), "TMPDIR": str(tmp)}
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    env["LD_LIBRARY_PATH"] = str(libs)        # the server's libraries, not the browser's
limits(10)
server = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "server.serve"], cwd=ROOT, env=env,
                          stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)

GEOM = """() => { const box = e => { if (!e || !e.getClientRects().length) return null; const b = e.getBoundingClientRect();
    return {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height}; };
  const r = s => box(document.querySelector(s));
  const cs = document.querySelector('#cstatus'), rg = document.createRange(); rg.selectNodeContents(cs);
  const lines = [...rg.getClientRects()], s = cs.getBoundingClientRect(), pr = parseFloat(getComputedStyle(cs).paddingRight);
  const m = document.querySelector('#msgs');
  return {status: r('#cstatus'), msgs: r('#msgs'), send: r('#msend'), comp: r('#chatcomp'), pill: r('#newpill'), thumb: r('#chatimgs .thumb'),
    svg: r('.rw-svg'), bot: r('.rw-bot'), stage: r('.rw'), clips: getComputedStyle(document.querySelector('.rw')).overflowY, btn: r('#robo-btn'), bubble: r('#robo-bubble'),
    textRight: Math.min(Math.max(...lines.map(l => l.right)), s.right - pr), lines: lines.length,
    scroll: m.scrollTop, gap: m.scrollHeight - m.scrollTop - m.clientHeight} }"""
STATE = """() => ({...window.CladRobot.now, atwork: document.querySelector('#tab-chat').classList.contains('atwork'),
  scenes: document.querySelectorAll('.rw svg.rw-svg').length, label: document.querySelector('#robo-btn').getAttribute('aria-label'),
  row: document.querySelector('#cstatus').getBoundingClientRect().height})"""
RUNNING = """() => [...document.querySelector('.rw').getAnimations({subtree: true})].filter(a => a.effect.target.classList.contains('rw-t'))
  .map(a => a.playState)"""
# how far the antenna's glow, the highest thing, stays under the top of the row, over one loop of a scene (below 0: cut off)
HEAD = """id => { CladRobot.scene(id); const st = document.querySelector('.rw'), c = st.querySelector('.halo');
  const row = document.querySelector('#cstatus').getBoundingClientRect().top; let min = 1e9;
  for (const a of st.getAnimations({subtree: true})) { a.pause(); a.currentTime = 5000; }
  const loop = st.getAnimations({subtree: true}).filter(a => a.effect.target.classList.contains('rw-t'));
  for (let i = 0; i < 48; i++) { for (const a of loop) a.currentTime = a.effect.getComputedTiming().duration * i / 48;
    const m = c.getScreenCTM(); min = Math.min(min, m.b * c.cx.baseVal.value + m.d * c.cy.baseVal.value + m.f - c.r.baseVal.value * Math.hypot(m.b, m.d) - row); }
  return min; }"""
FAKE = """() => { window.__w = null; Object.defineProperty(window.CladLive, 'work', {get: () => window.__w, configurable: true}); }"""
SET = """w => { window.__w = w && {slug: 'robot-demo', ...w}; dispatchEvent(new Event('clad-work')); }"""


def overlap(a, b):
    return bool(a and b) and a["l"] < b["r"] and b["l"] < a["r"] and a["t"] < b["b"] and b["t"] < a["b"]


try:
    for _ in range(200):
        try:
            api("/api/projects")
            break
        except OSError:
            time.sleep(0.2)
    OUT.mkdir(exist_ok=True)
    api("/api/projects", {"name": "Robot Demo"})
    box = "from build123d import *\npart = Box(40, 30, {})\n"
    api("/api/projects/robot-demo/versions", {"source": box.format(12), "message": "first"})
    part = api("/api/projects/robot-demo")["parts"][0]["slug"]
    for i in range(14):
        api("/api/projects/robot-demo/messages", {"text": f"Message {i}: please make the box a bit wider."})
    url = f"{BASE}/#/robot-demo/part/{part}"

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def page(w=1300, h=800, clock=False, connected=True, **kw):
            ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme="dark", **kw)
            pg = ctx.new_page()
            pg.set_default_timeout(60000)
            # the Designer's presence is faked: connected, or away (the robot then plays dead, contract 31)
            pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": connected, "waiting": False, "activity": None,
                                                                 "last_seen": None, "seconds_ago": None}))
            pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 4" not in m.text else None)
            if clock:
                pg.clock.install()
            pg.goto(url)
            pg.wait_for_function("window.CladLive && window.CladLive.ok && window.CladRobot && !document.querySelector('#proj').hidden")
            pg.wait_for_selector("#robo-btn", state="visible")
            time.sleep(1)
            return pg

        state = lambda pg: pg.evaluate(STATE)
        geom = lambda pg: pg.evaluate(GEOM)
        phase = lambda pg, name, t=12000: pg.wait_for_function(f"window.CladRobot.now.phase === '{name}'", timeout=t)
        scene = lambda pg, name, t=12000: pg.wait_for_function(f"window.CladRobot.now.scene === '{name}'", timeout=t)

        # ---- every scene keeps its head under the messages
        for w, h in ((1300, 800), (900, 600)):
            pg = page(w, h)
            pg.evaluate("CladRobot.scene('weld')")
            time.sleep(0.6)                                     # the row has grown
            low = {i: round(pg.evaluate(HEAD, i), 1) for i in pg.evaluate("CladRobot.scenes")}
            check(f"{w}x{h} every scene stays in the row", len(low) == 11 and min(low.values()) > -1, low)
            pg.context.close()

        # ---- the real states at both sizes: room, overlaps, scroll position
        for w, h in ((1300, 800), (900, 600)):
            tag = f"{w}x{h}"
            pg = page(w, h)
            s = state(pg)
            check(f"{tag} at rest: only peeking, low status row", s["phase"] == "rest" and not s["atwork"] and not s["scenes"] and s["row"] < 40, s)
            g = geom(pg)
            check(f"{tag} at rest: chat at the bottom", g["gap"] < 2, g["gap"])
            work()
            phase(pg, "work")
            time.sleep(1.2)
            s, g = state(pg), geom(pg)
            check(f"{tag} working: a work scene, one in the DOM", s["scene"] in ROTATE and s["scenes"] == 1 and s["atwork"], s)
            check(f"{tag} working: aria label says so", s["label"].endswith("Working."), s["label"])
            check(f"{tag} working: the row grew, at most 84 px", 60 <= s["row"] <= 84.5, s["row"])
            check(f"{tag} working: still at the bottom", g["gap"] < 2, g["gap"])
            check(f"{tag} working: nothing over the messages or Send",
                  g["clips"] == "hidden" and g["stage"]["t"] >= g["msgs"]["b"] - 1 and not overlap(g["svg"], g["send"]) and not overlap(g["btn"], g["send"]), g)
            check(f"{tag} working: the text ends before the job site, two lines at most",
                  g["textRight"] <= g["svg"]["l"] + 1 and g["textRight"] - g["status"]["l"] > 110, g)
            pg.screenshot(path=str(OUT / f"work-window-{tag}.png"))
            pg.evaluate("document.querySelector('#newpill').hidden = false")
            pg.set_input_files("#chatimgs input[type=file]", files=[{"name": "a.png", "mimeType": "image/png", "buffer": (ROOT / "web/favicon.png").read_bytes()}])
            time.sleep(1.2)
            g = geom(pg)
            check(f"{tag} working: clear of the pill and the image thumbnail",
                  g["pill"] and g["thumb"] and not any(overlap(g[x], g[y]) for x in ("svg", "btn") for y in ("pill", "thumb")), g)
            # hover
            pg.hover("#robo-btn")
            time.sleep(1.2)
            g = geom(pg)
            says = pg.inner_text(".rb-job")
            check(f"{tag} hover at work: bubble with a line about the work, above the robot",
                  pg.get_attribute("#robo-btn", "aria-expanded") == "true" and says and g["bubble"]["b"] <= g["bot"]["t"] + 4 and g["bubble"]["t"] >= 0, [says, g])
            run = pg.evaluate(RUNNING)
            check(f"{tag} hover at work: it pauses and holds its tool", run and set(run) == {"paused"}, run)
            pg.screenshot(path=str(OUT / f"work-bubble-{tag}.png"))
            pg.keyboard.press("Escape")
            pg.mouse.move(400, 300)
            time.sleep(0.8)
            check(f"{tag} Esc closes and it works on", pg.get_attribute("#robo-btn", "aria-expanded") == "false" and "running" in pg.evaluate(RUNNING), "")
            # flapping
            seen = []
            done()
            time.sleep(0.8)
            seen.append(state(pg)["phase"])
            work()
            time.sleep(1.2)
            seen.append(state(pg)["phase"])
            check(f"{tag} flapping under 1.5 s: stays up", seen == ["work", "work"], seen)
            # the end
            time.sleep(1.5)
            done()
            # the status line can go on saying "working" until the next presence poll (5 s): the robot goes with the line
            pg.wait_for_function("!document.querySelector('#cstatus').textContent.includes('is working')", polling=50)
            t0 = time.time()
            phase(pg, "cheer")
            waited = time.time() - t0
            check(f"{tag} end: a cheer, after the flap time", state(pg)["scene"] == "cheer" and 1.1 <= waited <= 3.8, [waited, state(pg)])
            phase(pg, "rest")
            time.sleep(0.6)
            s, g = state(pg), geom(pg)
            check(f"{tag} back to rest: row low again, nothing left", not s["atwork"] and not s["scenes"] and s["row"] < 40 and "Working" not in s["label"], s)
            check(f"{tag} back to rest: still at the bottom", g["gap"] < 2, g["gap"])
            # reading further up: the position stays
            pg.evaluate("document.querySelector('#msgs').scrollTop = 40")
            time.sleep(0.6)
            before = geom(pg)["scroll"]
            work()
            phase(pg, "work")
            time.sleep(1.2)
            during = geom(pg)["scroll"]
            done()
            phase(pg, "rest")
            time.sleep(0.6)
            after = geom(pg)["scroll"]
            check(f"{tag} scrolled up: the reading position stays", before == during == after, [before, during, after])
            pg.context.close()

        # ---- real builds: weld while part.py runs, then a cheer; a failed build smokes
        pg = page()
        t = build("import time\ntime.sleep(8)\n" + box.format(14))
        scene(pg, "weld", 30000)
        s = state(pg)
        check("building: the running stage welds", s["label"].endswith("Building.") and s["scenes"] == 1, s)
        t.join()
        phase(pg, "cheer", 30000)
        check("build done: cheer", state(pg)["scene"] == "cheer", state(pg))
        phase(pg, "rest")
        t = build("import time\ntime.sleep(5)\nraise ValueError('bad slot')\n")
        scene(pg, "weld", 30000)
        t.join()
        phase(pg, "cheer", 30000)
        check("failed build: smoke and a head shake", state(pg)["scene"] == "fail", state(pg))
        pg.screenshot(path=str(OUT / "work-failed.png"))
        phase(pg, "rest")
        pg.context.close()

        # ---- stages, minimum times, every scene
        pg = page()
        pg.evaluate(FAKE)
        send = lambda w: pg.evaluate(SET, w)
        stage = lambda name: send({"building": True, "stage": name})
        t0 = time.time()
        stage("queued")
        check("queued: waits with a wrench", state(pg)["scene"] == "wait", state(pg))
        stage("running")
        time.sleep(1.5)
        check("a scene stays at least 2.5 s", state(pg)["scene"] == "wait", state(pg))
        scene(pg, "weld")
        check("then the running stage", 2.3 <= time.time() - t0 <= 4.5, time.time() - t0)
        for name, want in (("exporting", "stack"), ("meshing", "stack"), ("checks", "measure"), ("anchoring", "wrench")):
            time.sleep(2.7)
            stage(name)
            check(f"{name}: {want}", state(pg)["scene"] == want, state(pg))
        time.sleep(2.7)
        stage("running")
        stage("exporting")
        stage("checks")
        time.sleep(1)
        first = state(pg)["scene"]
        scene(pg, "measure")
        check("stages that are over by then are skipped", first == "weld", [first, state(pg)])
        t0 = time.time()
        send(None)
        phase(pg, "cheer")
        check("the cheer waits at most 2.5 s", 1.2 <= time.time() - t0 <= 3.8, time.time() - t0)
        phase(pg, "rest")
        send({})
        send(None)
        time.sleep(1)
        check("a blip does not make it jump down at once", state(pg)["phase"] == "work", state(pg))
        phase(pg, "rest")
        stage("running")
        pg.evaluate("window.__w = {slug: 'other', building: true, stage: 'running'}; dispatchEvent(new Event('clad-work'))")
        phase(pg, "cheer")
        check("another project's work does not count", state(pg)["scene"] in ("cheer", "fail"), state(pg))
        phase(pg, "rest")

        names = pg.evaluate("window.CladRobot.scenes")
        bad = []
        for name in names:
            pg.evaluate("n => window.CladRobot.scene(n)", name)
            n = pg.evaluate("[document.querySelectorAll('.rw svg.rw-svg').length, document.querySelectorAll('.rw .rw-fx').length]")
            if n[0] != 1 or n[1] > 12 or not pg.evaluate(RUNNING):
                bad.append([name, n])
        check("every scene draws, moves and has at most 12 particles", len(names) == 11 and not bad, [names, bad])
        props = pg.evaluate("""() => [...new Set([...document.querySelector('#rw-keyframes').sheet.cssRules]
            .flatMap(r => [...r.cssRules].flatMap(k => [...k.style])))]""")
        check("only transform and opacity move", sorted(props) == ["opacity", "transform"], props)

        pg.evaluate("window.CladRobot.scene('weld')")
        fast = pg.evaluate("document.querySelector('.rw .rw-t').getAnimations()[0]?.effect.getTiming().duration || document.querySelector('.rw').getAnimations({subtree: true}).find(a => a.effect.target.classList.contains('rw-t')).effect.getTiming().duration")
        limits(97)
        pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        pg.hover("#robo-btn")
        pg.wait_for_function("document.querySelector('#robo').dataset.mood === 'exhausted'", timeout=30000)
        pg.mouse.move(400, 300)
        time.sleep(0.8)
        slow = pg.evaluate("document.querySelector('.rw').getAnimations({subtree: true}).find(a => a.effect.target.classList.contains('rw-t')).effect.getTiming().duration")
        check("exhausted: works slower", slow > fast * 1.4, [fast, slow])
        limits(10)

        pg.evaluate("Object.defineProperty(document, 'hidden', {get: () => true, configurable: true}); document.dispatchEvent(new Event('visibilitychange'))")
        time.sleep(0.3)
        run = pg.evaluate("document.querySelector('.rw').getAnimations({subtree: true}).map(a => a.playState)")
        check("hidden page: everything paused", run and set(run) <= {"paused", "finished"} and "paused" in run, run)
        pg.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
        time.sleep(0.3)
        check("shown again: moving", "running" in pg.evaluate(RUNNING), "")
        pg.click('[data-tab="comments"]')
        time.sleep(0.5)
        check("Edits tab: nothing runs", pg.evaluate("document.querySelector('.rw').getAnimations({subtree: true}).length") == 0, "")
        pg.context.close()

        # ---- rotation (fake clock)
        pg = page(clock=True)
        pg.evaluate(FAKE)
        pg.evaluate(SET, {})
        order = [state(pg)["scene"]]
        pg.clock.run_for(19000)
        check("rotation: not before 20 s", state(pg)["scene"] == order[0], [order, state(pg)])
        pg.clock.run_for(11500)
        order.append(state(pg)["scene"])
        for _ in range(8):                          # to just after each change, whenever it falls in its 20 to 30 s
            last = order[-1]
            for _ in range(32):
                pg.clock.run_for(1000)
                if state(pg)["scene"] != last:
                    break
            order.append(state(pg)["scene"])
        check("rotation: a new work scene each time, never the same twice in a row",
              set(order) <= set(ROTATE) and len(set(order)) >= 2 and all(a != c for a, c in zip(order, order[1:])), order)
        pg.context.close()

        # ---- touch during work
        pg = page(has_touch=True)
        pg.evaluate(FAKE)
        pg.evaluate(SET, {})
        time.sleep(1)
        pg.tap("#robo-btn")
        time.sleep(1)
        opened = pg.get_attribute("#robo-btn", "aria-expanded")
        pg.tap("#robo-btn")
        time.sleep(1)
        check("tap at work opens, a second tap closes", opened == "true" and pg.get_attribute("#robo-btn", "aria-expanded") == "false", opened)
        pg.context.close()

        # ---- from playing dead straight to work, and back down when the work ends with the Designer away
        for w, h in ((1300, 800), (900, 600)):
            tag = f"{w}x{h}"
            pg = page(w, h, connected=False)
            phase(pg, "dead")
            work()
            phase(pg, "work")
            time.sleep(1.2)
            s, g = state(pg), geom(pg)
            check(f"{tag} dead, then work: straight up to work", s["atwork"] and s["scenes"] == 1 and "not connected" not in s["label"]
                  and not pg.is_visible(".rd") and not pg.is_visible("#cwarn") and s["row"] >= 60 and g["gap"] < 2, [s, g["gap"]])
            time.sleep(1.5)
            done()
            phase(pg, "cheer")
            phase(pg, "dead", 20000)
            s = state(pg)
            check(f"{tag} work ends, Designer away: cheer, then down again", not s["atwork"] and not s["scenes"] and s["row"] <= 60
                  and pg.is_visible(".rd") and pg.is_visible("#cwarn") and s["label"].endswith("The Designer is not connected."), s)
            pg.context.close()

        # ---- reduced motion
        pg = page(reduced_motion="reduce")
        work()
        phase(pg, "work")
        time.sleep(0.5)
        running = pg.evaluate("document.querySelector('#robo').getAnimations({subtree: true}).length")
        g = geom(pg)
        check("reduced motion: raised with hat and tool, nothing moves",
              running == 0 and g["bot"]["t"] < g["status"]["b"] - 60 and pg.is_visible(".rw-hat"), [running, g["bot"], g["status"]])
        pg.screenshot(path=str(OUT / "work-reduced-motion.png"))
        done()
        phase(pg, "rest")
        check("reduced motion: ends at rest", not state(pg)["scenes"], state(pg))
        pg.context.close()

        check("no console errors", not errors, errors[:6])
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
