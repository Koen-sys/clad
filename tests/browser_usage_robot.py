"""Browser checks for the usage limit robot (contract 25), playing dead (contract 31), and the chat's status line and
long messages. The Designer's presence is faked per page (`pg.designer["on"]`). Needs Playwright; starts its own test server (the project venv) on
127.0.0.1:8857 with temporary data and its own usage JSON file.

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_usage_robot.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8857"
OUT = ROOT / ".shots"
results, errors = [], []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None):
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as f:
        return json.loads(f.read())


tmp = Path(tempfile.mkdtemp(prefix="clad-robot-"))
usage = tmp / "usage.json"


def write(five, week, age=0, reset=4 * 3600 + 12 * 60 + 30):
    now = time.time()
    tmpf = tmp / "usage.tmp"
    tmpf.write_text(json.dumps({"updated": now - age, "windows": {"five_hour": {"used_percentage": five, "resets_at": now + reset},
                    "seven_day": {"used_percentage": week, "resets_at": now + 5 * 86400 + 7300}}, "source": {"session_id": "secret"}}))
    tmpf.replace(usage)


env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
       "CLAD_HOST": "127.0.0.1", "CLAD_PORT": "8857", "CLAD_LIBRARY_SEED": "0", "CLAD_SIGNUP": "open",
       "CLAD_USAGE_FILE": str(usage), "TMPDIR": str(tmp)}
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    env["LD_LIBRARY_PATH"] = str(libs)        # the server's libraries, not the browser's
write(10, 19)
server = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "server.serve"], cwd=ROOT, env=env,
                          stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)

# rectangles: the part of the robot that can be seen is its drawing cut off by the stage, plus the hands
GEOM = """() => { const r = s => { const e = document.querySelector(s); if (!e || !e.getClientRects().length) return null;
    const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height}; };
  const cs = document.querySelector('#cstatus'), rg = document.createRange(); rg.selectNodeContents(cs);
  const t = rg.getBoundingClientRect(), s = cs.getBoundingClientRect(), pr = parseFloat(getComputedStyle(cs).paddingRight);
  return {robo: r('#robo'), bot: r('.rb-bot'), stage: r('.rb-stage'), hands: r('.rb-hands'), btn: r('#robo-btn'), bubble: r('#robo-bubble'),
    status: r('#cstatus'), textRight: Math.min(t.right, s.right - pr), msgs: r('#msgs'), send: r('#msend'), tab: r('#tab-chat'),
    pill: r('#newpill'), thumb: r('#chatimgs .thumb'), comp: r('#chatcomp'), w: innerWidth, h: innerHeight,
    ell: getComputedStyle(cs).textOverflow, cut: cs.scrollWidth > cs.clientWidth} }"""


# every value of the robot's data-dead, and whether the warning box was ever shown, from the start of the page
SEEN = """window.__dead = []; window.__warned = false;
new MutationObserver(ms => ms.forEach(m => { if (m.target.id === 'robo' && m.attributeName === 'data-dead') { const v = m.target.dataset.dead; if (v || window.__dead.length) window.__dead.push(v); }
  if (m.target.id === 'cwarn' && !m.target.hidden) window.__warned = true; }))
  .observe(document, {subtree: true, attributes: true, attributeFilter: ['data-dead', 'hidden']});"""
DEAD = """() => { const r = s => { const e = document.querySelector(s); if (!e || !e.getClientRects().length) return null;
    const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height}; };
  const cs = document.querySelector('#cstatus'), rg = document.createRange(); rg.selectNodeContents(cs);
  const seen = s => getComputedStyle(document.querySelector(s)).visibility !== 'hidden';
  return {rd: r('.rd'), body: r('.rd-body'), status: r('#cstatus'), warn: r('#cwarn'), msgs: r('#msgs'), send: r('#msend'),
    pill: r('#newpill'), thumb: r('#chatimgs .thumb'), bubble: r('#robo-bubble'), textRight: rg.getBoundingClientRect().right,
    text: cs.textContent, dot: getComputedStyle(cs, '::before').content, standing: seen('.rb-bot') || seen('.rb-hands'),
    lit: ['.rd-light', '.rd-awake', '.rd .charge', '.rd-peek'].map(s => getComputedStyle(document.querySelector(s)).opacity),
    gap: (m => m.scrollHeight - m.scrollTop - m.clientHeight)(document.querySelector('#msgs'))} }"""


def overlap(a, b):
    return bool(a and b) and a["l"] < b["r"] and b["l"] < a["r"] and a["t"] < b["b"] and b["t"] < a["b"]


def inside(a, g):
    t = g["tab"]
    return a["l"] >= t["l"] and a["r"] <= t["r"] and a["t"] >= t["t"] and a["b"] <= g["h"]


try:
    for _ in range(200):
        try:
            api("/api/projects")
            break
        except OSError:
            time.sleep(0.2)
    OUT.mkdir(exist_ok=True)
    api("/api/projects", {"name": "Robot Demo"})
    api("/api/projects/robot-demo/versions", {"source": "from build123d import *\npart = Box(40, 30, 12)\n", "message": "first"})
    part = api("/api/projects/robot-demo")["parts"][0]["slug"]
    api("/api/projects/robot-demo/messages", {"text": "Make the box a bit wider please."})
    api("/api/projects/robot-demo/messages", {"text": "Done: it is 40 mm wide now.", "author": "claude"})
    url = f"{BASE}/#/robot-demo/part/{part}"

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        calls = []

        def page(w=1300, h=800, connected=True, **kw):
            ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme="dark", **kw)
            pg = ctx.new_page()
            pg.designer = st = {"on": connected}
            pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": st["on"], "waiting": st["on"], "activity": None,
                                                                 "last_seen": None, "seconds_ago": None}))
            pg.add_init_script(SEEN)
            pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
            pg.on("request", lambda r: calls.append(r.url) if "/api/claude/limits" in r.url else None)
            return pg

        def load(pg, shown=True):
            pg.goto(url)
            pg.reload()
            pg.wait_for_function("window.CLAD?.S?.project && !document.querySelector('#proj').hidden", timeout=30000)
            if shown:
                pg.wait_for_selector("#robo-btn", state="visible", timeout=8000)
            time.sleep(0.8)

        geom = lambda pg: pg.evaluate(GEOM)
        expanded = lambda pg: pg.get_attribute("#robo-btn", "aria-expanded") == "true"
        text = lambda pg: pg.inner_text("#robo-bubble")
        dead = lambda pg: pg.evaluate(DEAD)
        phase = lambda pg, name: pg.wait_for_function(f"window.CladRobot.now.phase === '{name}'", timeout=15000)
        status = lambda pg: pg.text_content("#cstatus")

        def away(pg):
            pg.mouse.move(400, 300)
            time.sleep(0.9)

        def shot(pg, name, crop=True):
            g = geom(pg)
            clip = {"x": g["tab"]["r"] - 280, "y": g["status"]["t"] - 262, "width": 280, "height": 320} if crop else None
            if clip:
                clip["height"] = min(clip["height"], g["h"] - clip["y"])
            pg.screenshot(path=str(OUT / f"robot-{name}.png"), **({"clip": clip} if clip else {}))

        def head(pg, name):                       # the idle robot, close up
            g = geom(pg)
            pg.screenshot(path=str(OUT / f"robot-{name}.png"),
                          clip={"x": g["btn"]["l"] - 8, "y": g["status"]["t"] - 8, "width": g["btn"]["w"] + 16, "height": g["status"]["h"] + 22})

        def pose(pg, ms):                         # freeze the jump at a moment, for a screenshot
            pg.evaluate("ms => document.querySelector('#robo').getAnimations({subtree: true}).forEach(a => { a.pause(); a.currentTime = ms; })", ms)

        # ---- idle
        for w, h in ((1300, 800), (900, 600)):
            pg = page(w, h)
            load(pg)
            away(pg)
            g = geom(pg)
            tag = f"{w}x{h}"
            top = g["bot"]["t"]
            check(f"{tag} listening: empty status line, no dot, the row stays for the robot",
                  status(pg) == "" and pg.evaluate("getComputedStyle(document.querySelector('#cstatus'), '::before').content") == "none"
                  and 33 <= g["status"]["h"] <= 36, [status(pg), g["status"]])
            check(f"{tag} idle: only the head shows, inside the status row", top >= g["status"]["t"] - 2.5 and g["bot"]["b"] - g["stage"]["b"] > 35, g)
            check(f"{tag} idle: no messages covered", top >= g["msgs"]["b"] - 1, g)
            check(f"{tag} idle: status text ends before the robot", g["textRight"] <= g["hands"]["l"] and g["ell"] == "ellipsis", g)
            check(f"{tag} idle: clear of Send", not overlap(g["hands"], g["send"]) and not overlap(g["btn"], g["send"]), g)
            check(f"{tag} idle: closed, bubble invisible", not expanded(pg) and not pg.is_visible("#robo-bubble"), "")
            shot(pg, f"idle-window-{tag}", crop=False)
            pg.evaluate("document.querySelector('#cstatus').textContent = 'Claude is working: ' + 'measuring the very long rail '.repeat(4)")
            g = geom(pg)
            check(f"{tag} long status is cut with an ellipsis before the robot", g["cut"] and g["textRight"] <= g["hands"]["l"] and g["status"]["h"] < 40, g)
            pg.evaluate("document.querySelector('#newpill').hidden = false")
            pg.set_input_files("#chatimgs input[type=file]", files=[{"name": "a.png", "mimeType": "image/png", "buffer": (ROOT / "web/favicon.png").read_bytes()}])
            time.sleep(1.2)
            g = geom(pg)
            check(f"{tag} clear of the New messages pill and image thumbnails",
                  g["pill"] and g["thumb"] and not any(overlap(g[x], g[y]) for x in ("btn", "hands") for y in ("pill", "thumb")), g)
            # ---- hover
            pg.hover("#robo-btn")
            time.sleep(1.1)
            g = geom(pg)
            check(f"{tag} hover: jumps up and opens", expanded(pg) and pg.is_visible("#robo-bubble") and g["bot"]["b"] <= g["stage"]["b"] + 1, g)
            check(f"{tag} hover: bubble inside the window", inside(g["bubble"], g), g)
            check(f"{tag} hover: bubble above the robot, Send stays free", g["bubble"]["b"] <= g["bot"]["t"] + 3 and not overlap(g["bubble"], g["send"]), g)
            shot(pg, f"open-window-{tag}", crop=False)
            bx = g["bubble"]
            pg.mouse.move((bx["l"] + bx["r"]) / 2 + 60, bx["b"] + 20, steps=6)
            pg.mouse.move((bx["l"] + bx["r"]) / 2, (bx["t"] + bx["b"]) / 2, steps=6)
            time.sleep(0.8)
            check(f"{tag} hover: stays open while the pointer is on the bubble", expanded(pg), "")
            pg.mouse.move(400, 300)
            time.sleep(0.1)
            check(f"{tag} leaving: grace period", expanded(pg), "")
            time.sleep(0.8)
            check(f"{tag} leaving: closes", not expanded(pg) and not pg.is_visible("#robo-bubble"), "")
            pg.context.close()

        # ---- content, keyboard, Esc
        pg = page(device_scale_factor=3)
        load(pg)
        away(pg)
        head(pg, "idle-cheerful")
        pg.hover("#robo-btn")
        time.sleep(1.2)
        t = text(pg)
        check("bubble: labels, used and countdowns", "5-hour limit" in t and "10% used" in t and "Weekly limit" in t and "19% used" in t
              and "resets in 4h 12m" in t and "resets in 5d 2h ·" in t and "Last seen" not in t and "secret" not in t, t)
        check("aria label has the numbers", pg.get_attribute("#robo-btn", "aria-label") ==
              "Usage limit robot. 5-hour limit: 10% used, Weekly limit: 19% used." and
              pg.get_attribute("#robo-btn", "aria-describedby") == "robo-bubble", pg.get_attribute("#robo-btn", "aria-label"))
        away(pg)
        pg.focus("#mtext")
        pg.keyboard.press("Shift+Tab")
        time.sleep(1)
        check("keyboard focus opens", expanded(pg) and pg.evaluate("document.activeElement.id") == "robo-btn", "")
        pg.keyboard.press("Escape")
        time.sleep(0.5)
        check("Esc closes, focus stays", not expanded(pg) and pg.evaluate("document.activeElement.id") == "robo-btn", "")
        pg.keyboard.press("Enter")
        time.sleep(0.4)
        check("Enter opens again", expanded(pg), "")
        pg.keyboard.press("Tab")
        time.sleep(0.5)
        check("focus leaving closes", not expanded(pg), "")
        # mid-jump frames
        away(pg)
        pg.hover("#robo-btn")
        pose(pg, 265)
        shot(pg, "midjump")
        pose(pg, 488)
        shot(pg, "landing")
        away(pg)
        pg.click('[data-tab="comments"]')
        time.sleep(1.2)
        n = len(calls)
        check("other tab: robot not shown", not pg.is_visible("#robo-btn"), "")
        pg.click('[data-tab="chat"]')
        time.sleep(1.2)
        check("back on the chat tab: shown, no extra poll within a minute", pg.is_visible("#robo-btn") and len(calls) == n, calls)
        pg.context.close()

        # ---- moods
        for mood, five, week, colour in (("cheerful", 10, 19, "--ok"), ("focused", 64, 41, "--info"),
                                         ("worried", 71, 86, "--warn"), ("exhausted", 97, 62, "--err")):
            write(five, week)
            pg = page(device_scale_factor=3)
            load(pg)
            away(pg)
            got = pg.evaluate("c => { const r = document.querySelector('#robo'), s = getComputedStyle(r); return [r.dataset.mood, s.getPropertyValue('--mood').trim() === s.getPropertyValue(c).trim()] }", colour)
            check(f"{mood}: mood by the highest window, colour already on the idle head", got == [mood, True], got)
            head(pg, f"idle-{mood}")
            pg.hover("#robo-btn")
            time.sleep(2.2)
            check(f"{mood}: open shows both numbers", f"{five}% used" in text(pg) and f"{week}% used" in text(pg), text(pg))
            shot(pg, f"open-{mood}")
            away(pg)
            pg.designer["on"] = False
            phase(pg, "dead")
            d = dead(pg)
            check(f"{mood}: plays dead with every light out", not d["standing"] and set(d["lit"]) == {"0"}, d)
            pg.context.close()

        # ---- stale and reset
        write(10, 19, age=25 * 60 + 5)
        pg = page()
        load(pg)
        pg.hover("#robo-btn")
        time.sleep(1.1)
        check("stale data says when it was seen", "Last seen 25 min ago" in text(pg), text(pg))
        shot(pg, "stale")
        write(100, 40, reset=5)
        load(pg)
        away(pg)
        pg.hover("#robo-btn")
        time.sleep(1)
        check("at the limit", "100% used" in text(pg) and "Limit reached" in text(pg) and "resets in under 1m" in text(pg), text(pg))
        time.sleep(5)
        check("window resets while watching", "0% used" in text(pg) and "has reset" in text(pg) and "100%" not in text(pg)
              and pg.get_attribute("#robo", "data-mood") == "cheerful", text(pg))
        pg.context.close()

        # ---- touch
        write(10, 19)
        pg = page(has_touch=True)
        load(pg)
        pg.tap("#robo-btn")
        time.sleep(1.1)
        check("tap opens", expanded(pg) and pg.is_visible("#robo-bubble"), "")
        pg.tap("#robo-bubble")
        time.sleep(0.6)
        check("tap on the bubble keeps it open", expanded(pg), "")
        pg.tap("#msgs")
        time.sleep(0.6)
        check("tap outside closes", not expanded(pg), "")
        pg.tap("#robo-btn")
        time.sleep(0.8)
        pg.tap("#robo-btn")
        time.sleep(0.8)
        check("second tap closes", not expanded(pg), "")
        pg.context.close()

        # ---- reduced motion
        pg = page(reduced_motion="reduce")
        load(pg)
        away(pg)
        pg.hover("#robo-btn")
        time.sleep(0.15)
        g = geom(pg)
        running = pg.evaluate("document.querySelector('#robo').getAnimations({subtree: true}).length")
        check("reduced motion: raised with the bubble at once, no animations",
              running == 0 and g["bot"]["b"] <= g["stage"]["b"] + 1 and pg.is_visible("#robo-bubble"), [running, g["bot"]])
        pg.context.close()

        # ---- connected: no warning box, the robot stands on the composer itself; never dead, not even for a moment
        pg = page()
        load(pg)
        away(pg)
        g = geom(pg)
        check("connected: ledge is the composer's top edge", abs(g["robo"]["t"] - g["comp"]["t"]) <= 1, g)
        seen = pg.evaluate("[window.__dead, window.__warned]")
        check("connected on load: never dead, the warning never shown", seen == [[], False], seen)
        pg.evaluate("""() => { const f = window.fetch; window.fetch = (u, o) => String(u).includes('/api/presence')
            ? Promise.resolve(new Response('{"connected":true,"waiting":false}', {headers: {'Content-Type': 'application/json'}})) : f(u, o); }""")
        time.sleep(5.5)
        check("connected (not waiting): empty status line", status(pg) == "" and pg.get_attribute("#pill", "title") == "Designer connected",
              [status(pg), pg.get_attribute("#pill", "title")])
        shot(pg, "idle-window-connected", crop=False)
        pg.context.close()

        # ---- not connected: the robot plays dead on the warning box
        for w, h in ((1300, 800), (900, 600)):
            tag = f"{w}x{h}"
            pg = page(w, h, connected=False, device_scale_factor=3)
            load(pg)
            phase(pg, "dead")
            away(pg)
            d = dead(pg)
            check(f"{tag} away on load: lies there at once, no fall", pg.evaluate("window.__dead") == ["dead"], pg.evaluate("window.__dead"))
            check(f"{tag} dead: empty status line and no dot, the warning says it",
                  d["text"] == "" and d["dot"] == "none" and d["warn"] and "isn't connected" in pg.inner_text("#cwarn"), d)
            check(f"{tag} dead: whole body on the ledge, the peeking robot gone, lights out",
                  not d["standing"] and set(d["lit"]) == {"0"} and d["body"]["t"] >= d["rd"]["t"] - .5 and d["body"]["l"] >= d["rd"]["l"] - .5
                  and d["body"]["r"] <= d["rd"]["r"] + .5 and abs(d["rd"]["b"] - d["warn"]["t"]) <= 1, d)
            check(f"{tag} dead: row at most 60 px, nothing over the messages, warning or Send, chat at the bottom",
                  34 < d["status"]["h"] <= 60 and d["rd"]["t"] >= d["msgs"]["b"] - 1 and d["rd"]["t"] >= d["status"]["t"] - 1
                  and not overlap(d["rd"], d["warn"]) and not overlap(d["rd"], d["send"]) and d["gap"] < 2, d)
            pg.locator("#right").screenshot(path=str(OUT / f"dead-window-{tag}.png"))
            g = geom(pg)
            pg.screenshot(path=str(OUT / f"dead-close-{tag}.png"),
                          clip={"x": d["rd"]["l"] - 14, "y": d["rd"]["t"] - 12, "width": d["rd"]["w"] + 26, "height": d["rd"]["h"] + 40})
            pg.evaluate("document.querySelector('#newpill').hidden = false")
            pg.set_input_files("#chatimgs input[type=file]", files=[{"name": "a.png", "mimeType": "image/png", "buffer": (ROOT / "web/favicon.png").read_bytes()}])
            time.sleep(1.2)
            pg.evaluate("document.querySelector('#cstatus').textContent = 'The Designer asked a question'")
            d = dead(pg)
            check(f"{tag} dead: clear of the pill, the thumbnail and a status text",
                  d["pill"] and d["thumb"] and not any(overlap(d["rd"], d[y]) for y in ("pill", "thumb")) and d["textRight"] <= d["body"]["l"], d)
            pg.hover("#robo-btn")
            time.sleep(1)
            d, t = dead(pg), text(pg)
            line = pg.inner_text(".rb-line")
            check(f"{tag} dead hover: opens and stays down, with its own line and the numbers",
                  expanded(pg) and pg.evaluate("window.CladRobot.now.phase") == "dead" and not d["standing"]
                  and any(x in line for x in ("Shh", "Playing dead", "poke", "No Designer")) and "10% used" in t and "19% used" in t, [line, t])
            check(f"{tag} dead hover: bubble above the robot and inside the window",
                  d["bubble"]["b"] <= d["body"]["t"] + 4 and d["bubble"]["t"] >= 0 and d["bubble"]["r"] <= w, d)
            check(f"{tag} dead: aria label says so", pg.get_attribute("#robo-btn", "aria-label").endswith("The Designer is not connected."),
                  pg.get_attribute("#robo-btn", "aria-label"))
            pg.locator("#right").screenshot(path=str(OUT / f"dead-bubble-{tag}.png"))
            bx = d["bubble"]
            pg.mouse.move((d["body"]["l"] + d["body"]["r"]) / 2, d["body"]["t"] + 6, steps=4)
            pg.mouse.move((bx["l"] + bx["r"]) / 2, bx["b"] - 20, steps=12)
            time.sleep(0.8)
            check(f"{tag} dead hover: the pointer gets onto the bubble", expanded(pg), "")
            away(pg)
            check(f"{tag} dead: bubble closes again", not expanded(pg), "")
            # peek: one eye, now and then
            peek = pg.evaluate("""() => { const e = ['.rd-peek', '.rd-shut'].map(s => document.querySelector(s)), a = e.map(x => x.getAnimations()[0]);
                if (a.some(x => !x)) return null; a.forEach(x => { x.pause(); x.currentTime = 3000 + 9200; });
                return [a[0].effect.getTiming().duration, ...e.map(x => getComputedStyle(x).opacity)]; }""")
            check(f"{tag} dead: peeks with one eye every 10 s", peek == [10000, "1", "0"], peek)
            pg.screenshot(path=str(OUT / f"dead-peek-{tag}.png"),
                          clip={"x": d["rd"]["l"] - 14, "y": d["rd"]["t"] - 12, "width": d["rd"]["w"] + 26, "height": d["rd"]["h"] + 40})
            # revive and fall again
            pg.designer["on"] = True
            phase(pg, "rest")
            time.sleep(1)
            g = geom(pg)
            check(f"{tag} reconnected: springs back up, row low again",
                  g["status"]["h"] < 40 and not pg.is_visible(".rd") and pg.is_visible("#robo-btn") and g["bot"]["t"] >= g["status"]["t"] - 2.5
                  and not pg.evaluate("document.querySelector('#robo').classList.contains('revive')"), g)
            pg.evaluate("window.__dead = []")
            pg.designer["on"] = False
            phase(pg, "fall")
            pg.evaluate("""() => { window.__a = document.querySelector('#robo').getAnimations({subtree: true}); __a.forEach(a => { a.pause(); a.currentTime = 700; }); }""")
            time.sleep(0.3)
            pg.locator("#right").screenshot(path=str(OUT / f"dead-midfall-{tag}.png"))
            d = dead(pg)
            check(f"{tag} mid-fall: kept under the messages", d["rd"]["t"] >= d["msgs"]["b"] - 1, d)
            pg.evaluate("window.__a.forEach(a => a.play())")
            phase(pg, "dead")
            check(f"{tag} goes away while watching: falls, then lies", pg.evaluate("window.__dead") == ["fall", "dead"], pg.evaluate("window.__dead"))
            pg.context.close()

        # ---- another project while away: it just lies there; chat unavailable: not dead, and the text goes again
        api("/api/projects", {"name": "Second Demo"})
        pg = page(connected=False)
        load(pg)
        phase(pg, "dead")
        pg.evaluate("window.__dead = []; location.hash = '#/second-demo'")
        pg.wait_for_function("window.CLAD.S.project?.slug === 'second-demo' && window.__dead.includes('dead')", timeout=15000)
        time.sleep(1.5)
        seen = pg.evaluate("window.__dead")
        check("project switch while away: lies there without a fall", "fall" not in seen and seen[-1] == "dead", seen)
        n = len(errors)
        pg.route("**/messages?after=*", lambda r: r.fulfill(status=500, body="no"))
        pg.wait_for_function("document.querySelector('#cstatus').textContent === 'Chat is unavailable right now'", timeout=40000)
        time.sleep(1.5)
        check("chat unavailable: not dead, no warning box",
              pg.evaluate("window.CladRobot.now.phase") == "rest" and not pg.is_visible("#cwarn") and not pg.is_visible(".rd"), "")
        pg.unroute("**/messages?after=*")
        pg.wait_for_function("document.querySelector('#cstatus').textContent === ''", timeout=40000)
        phase(pg, "dead")
        check("chat back: the line is empty again and it lies down", status(pg) == "" and pg.is_visible("#cwarn"), status(pg))
        del errors[n:]
        pg.context.close()

        # ---- reduced motion: lies there, or stands, without any movement
        pg = page(reduced_motion="reduce")
        load(pg)
        pg.evaluate("window.__dead = []")
        pg.designer["on"] = False
        phase(pg, "dead")
        time.sleep(0.5)
        n = pg.evaluate("document.querySelector('#robo').getAnimations({subtree: true}).length")
        check("reduced motion: dead at once, nothing moves", n == 0 and pg.evaluate("window.__dead") == ["dead"] and pg.is_visible(".rd"),
              [n, pg.evaluate("window.__dead")])
        pg.context.close()

        # ---- long messages: shown in full, and the chat still follows
        long = "A long answer from the Designer. " * 40 + "\n\n" + "x" * 300 + "\nThe last line."
        api("/api/projects/robot-demo/messages", {"text": long, "author": "claude"})
        for w, h in ((1300, 800), (900, 600)):
            tag = f"{w}x{h}"
            pg = page(w, h, device_scale_factor=2)
            load(pg)
            m = pg.evaluate("""() => { const box = document.querySelector('#msgs'), t = [...box.querySelectorAll('.msg .mt')].pop();
                return {full: t.scrollHeight <= t.clientHeight + 1, h: t.clientHeight, more: box.querySelectorAll('.more, .clamp').length,
                  wide: box.scrollWidth - box.clientWidth, tw: t.scrollWidth - t.clientWidth, gap: box.scrollHeight - box.scrollTop - box.clientHeight}; }""")
            check(f"{tag} long message: all of it, no button, no sideways scrolling, at the bottom",
                  m["full"] and m["h"] > 300 and not m["more"] and m["wide"] <= 0 and m["tw"] <= 0 and m["gap"] < 2, m)
            if w == 1300:
                box = pg.evaluate("[...document.querySelectorAll('#msgs .msg')].pop().offsetHeight")
                pg.set_viewport_size({"width": w, "height": int(box) + 420})
                time.sleep(1)
                pg.locator("#right").screenshot(path=str(OUT / "long-message.png"))
                pg.set_viewport_size({"width": w, "height": h})
                time.sleep(1)
            pg.evaluate("[...document.querySelectorAll('#msgs .msg .mt')].pop().append('\\nmore'.repeat(12))")
            time.sleep(1.2)
            gap = pg.evaluate("(m => m.scrollHeight - m.scrollTop - m.clientHeight)(document.querySelector('#msgs'))")
            check(f"{tag} long message: follows one that grows", gap < 2, gap)
            pg.evaluate("document.querySelector('#msgs').scrollTop = 0")
            time.sleep(0.8)
            api("/api/projects/robot-demo/messages", {"text": long, "author": "claude"})
            pg.wait_for_selector("#newpill", state="visible", timeout=30000)
            top = pg.evaluate("document.querySelector('#msgs').scrollTop")
            check(f"{tag} scrolled up: stays there, the New messages pill shows", top == 0, top)
            pg.context.close()

        # ---- unavailable
        usage.unlink()
        pg = page()
        load(pg, shown=False)
        time.sleep(1.5)
        check("no usage file: no robot, status row as before",
              not pg.is_visible("#robo-btn") and not pg.evaluate("document.querySelector('#tab-chat').classList.contains('hasrobot')")
              and geom(pg)["robo"] is None, "")
        row = lambda: pg.evaluate("document.querySelector('#cstatus').getBoundingClientRect().height")
        check("without the robot, connected: the empty row takes no space", row() == 0, row())
        pg.context.close()
        pg = page(connected=False)
        load(pg, shown=False)
        pg.wait_for_selector("#cwarn", state="visible")
        check("without the robot, not connected: no row, the warning box says it", row() == 0 and status(pg) == "", [row(), status(pg)])
        pg.context.close()

        # ---- not a host project, and a user who is no admin: hidden, no polling
        write(10, 19)
        api("/api/auth/signup", {"email": "admin@example.com", "name": "Ada", "password": "correct horse"})
        pg = page()
        pg.goto(BASE)
        pg.evaluate("""async () => { const post = (u, b) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
            await post('/api/auth/signup', {email: 'bob@example.com', name: 'Bob', password: 'another pass 1'});
            await post('/api/projects', {name: 'Bobs'}); }""")
        calls.clear()
        pg.goto(f"{BASE}/#/bobs")
        pg.reload()
        pg.wait_for_function("window.CLAD?.S?.project && window.CladAccount.user", timeout=30000)
        time.sleep(2.5)
        check("non-admin: hidden, not polled", not pg.is_visible("#robo-btn") and not calls, calls)
        pg.context.close()

        pg = page()
        pg.goto(BASE)
        pg.evaluate("""() => fetch('/api/auth/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({email: 'admin@example.com', password: 'correct horse'})})""")
        calls.clear()
        pg.goto(f"{BASE}/#/bobs")
        pg.reload()
        pg.wait_for_function("window.CLAD?.S?.project && window.CladAccount.user", timeout=30000)
        time.sleep(2.5)
        check("admin on another user's project: hidden, not polled", not pg.is_visible("#robo-btn") and not calls, calls)
        pg.goto(f"{BASE}/#/robot-demo")
        pg.wait_for_selector("#robo-btn", state="visible", timeout=10000)
        check("admin on a host project: shown", pg.evaluate("window.CLAD.S.project.host") is True, "")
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
