"""Browser checks for the usage limit robot (contract 25). Needs Playwright; starts its own test server (the project venv) on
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

        def page(w=1300, h=800, **kw):
            ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme="dark", **kw)
            pg = ctx.new_page()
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

        # ---- connected: no warning box, the robot stands on the composer itself
        pg = page()
        load(pg)
        pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": True, "waiting": True, "last_seen": time.time(), "seconds_ago": 0, "activity": None}))
        pg.wait_for_function("document.querySelector('#cwarn').hidden", timeout=15000)
        away(pg)
        g = geom(pg)
        check("connected: ledge is the composer's top edge", abs(g["robo"]["t"] - g["comp"]["t"]) <= 1, g)
        shot(pg, "idle-window-connected", crop=False)
        pg.context.close()

        # ---- not connected: the warning box sits between the status row and the composer
        pg = page(device_scale_factor=3)
        load(pg)
        pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": False, "waiting": False, "last_seen": None, "seconds_ago": None, "activity": None}))
        pg.wait_for_function("!document.querySelector('#cwarn').hidden", timeout=15000)
        away(pg)
        g = geom(pg)
        warn = pg.evaluate("(() => { const b = document.querySelector('#cwarn').getBoundingClientRect(); return [b.top, b.left] })()")
        check("warning shown: robot peeks over it, not over its text", abs(g["robo"]["t"] - warn[0]) <= 1 and g["hands"]["b"] <= warn[0] + 7
              and g["bot"]["t"] >= g["status"]["t"] - 2.5 and g["textRight"] <= g["hands"]["l"], [g, warn])
        head(pg, "idle-warning")
        pg.context.close()

        # ---- unavailable
        usage.unlink()
        pg = page()
        load(pg, shown=False)
        time.sleep(1.5)
        check("no usage file: no robot, status row as before",
              not pg.is_visible("#robo-btn") and not pg.evaluate("document.querySelector('#tab-chat').classList.contains('hasrobot')")
              and geom(pg)["robo"] is None, "")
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
