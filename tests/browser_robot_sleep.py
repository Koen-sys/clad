"""Browser checks for the robot asleep (contract 37). Needs Playwright; starts its own test server (the project venv) on
127.0.0.1:8871 with temporary data and its own usage JSON file. The limits are polled once a minute: Playwright's clock skips
that minute. Each case can run on its own; screenshots go to CLAD_SHOTS (default .shots/).

    CLAD_PW_PYTHON=... CLAD_BROWSERS=... tests/pw.sh tests/browser_robot_sleep.py [case ...]
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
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
PORT = os.environ.get("CLAD_TEST_PORT", "8871")
BASE = f"http://127.0.0.1:{PORT}"
OUT = Path(os.environ.get("CLAD_SHOTS") or ROOT / ".shots")
results, errors, cases = [], [], {}


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def case(f):
    cases[f.__name__] = f
    return f


def api(path, body=None):
    req = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "X-Clad-Agent": "claude"})
    with urllib.request.urlopen(req, timeout=120) as f:
        return json.loads(f.read())


tmp = Path(tempfile.mkdtemp(prefix="clad-sleep-"))
usage = tmp / "usage.json"
H4, D5 = 4 * 3600 + 12 * 60 + 30, 5 * 86400 + 7300


def write(five, week, r5=H4, r7=D5):
    now = time.time()
    part = tmp / "usage.tmp"
    part.write_text(json.dumps({"updated": now, "windows": {"five_hour": {"used_percentage": five, "resets_at": now + r5},
                    "seven_day": {"used_percentage": week, "resets_at": now + r7}}}))
    part.replace(usage)


# every value of data-sleep and data-dead from the start of the page, and the timeouts robotsleep.js has pending
INIT = """window.__sleep = []; window.__dead = []; window.__timers = new Set();
new MutationObserver(ms => ms.forEach(m => { if (m.target.id !== 'robo') return;
  const [log, v] = m.attributeName === 'data-sleep' ? [__sleep, m.target.dataset.sleep] : [__dead, m.target.dataset.dead];
  if (log[log.length - 1] !== v && (v || log.length)) log.push(v); }))
  .observe(document, {subtree: true, attributes: true, attributeFilter: ['data-sleep', 'data-dead']});
addEventListener('load', () => {
  const set = window.setTimeout, clear = window.clearTimeout;
  window.setTimeout = (f, ms, ...a) => { const mine = new Error().stack.includes('robotsleep.js');
    const id = set((...b) => { __timers.delete(id); f(...b); }, ms, ...a); if (mine) __timers.add(id); return id; };
  window.clearTimeout = id => { __timers.delete(id); clear(id); };
});"""
GEOM = """() => { const r = s => { const e = document.querySelector(s); if (!e || !e.getClientRects().length) return null;
    const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height}; };
  const cs = document.querySelector('#cstatus'), rg = document.createRange(); rg.selectNodeContents(cs);
  const m = document.querySelector('#msgs'), seen = s => getComputedStyle(document.querySelector(s)).visibility !== 'hidden';
  return {rs: r('.rs'), status: r('#cstatus'), msgs: r('#msgs'), send: r('#msend'), comp: r('#chatcomp'), warn: r('#cwarn'), pill: r('#newpill'),
    thumb: r('#chatimgs .thumb'), btn: r('#robo-btn'), bubble: r('#robo-bubble'), textRight: Math.min(rg.getBoundingClientRect().right, cs.getBoundingClientRect().right - parseFloat(getComputedStyle(cs).paddingRight)),
    standing: seen('.rb-bot') || seen('.rb-hands'), gap: m.scrollHeight - m.scrollTop - m.clientHeight, w: innerWidth} }"""
RUNNING = "document.querySelector('#robo').getAnimations({subtree: true}).filter(a => a.playState === 'running').length"


def overlap(a, b):
    return bool(a and b) and a["l"] < b["r"] and b["l"] < a["r"] and a["t"] < b["b"] and b["t"] < a["b"]


def page(w=1300, h=800, clock=False, connected=True, scheme="dark", **kw):
    ctx = B.new_context(viewport={"width": w, "height": h}, color_scheme=scheme, **kw)
    pg = ctx.new_page()
    pg.set_default_timeout(30000)
    pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": connected, "waiting": connected, "activity": None,
                                                          "last_seen": None, "seconds_ago": None}))
    pg.limit_calls = []
    pg.on("request", lambda r: pg.limit_calls.append(r.url) if "/api/claude/limits" in r.url else None)
    pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 4" not in m.text else None)
    pg.add_init_script(INIT)
    if clock:
        pg.clock.install()
    load(pg)
    return pg


def load(pg):
    pg.goto(URL)
    pg.reload()
    pg.wait_for_function("window.CladLive && window.CladLive.ok && window.CladRobot && !document.querySelector('#proj').hidden")
    pg.wait_for_selector("#robo-btn", state="visible")
    time.sleep(1.2)


def phase(pg, name, t=15000):
    pg.wait_for_function(f"window.CladRobot.now.phase === '{name}'", timeout=t)


def now(pg):
    return pg.evaluate("window.CladRobot.now.phase")


def seen(pg):
    return pg.evaluate("window.__sleep")


def label(pg):
    return pg.get_attribute("#robo-btn", "aria-label")


def poll(pg):                                  # the next poll is due: skip the minute
    pg.clock.fast_forward(61000)


def away(pg):
    pg.mouse.move(400, 300)
    time.sleep(0.9)


def hover(pg):
    pg.hover("#robo-btn")
    time.sleep(1.1)
    return pg.inner_text("#robo-bubble")


def shot(pg, name, pad=(150, 8)):              # close up of the bed, at 3x
    g = pg.evaluate(GEOM)
    r = g["rs"] or g["btn"]
    pg.screenshot(path=str(OUT / f"{name}.png"), clip={"x": r["r"] - 250, "y": r["t"] - pad[1] - 14, "width": 258, "height": r["h"] + 60})


def pose(pg, ms):                              # freeze the drawing's animations at a moment
    pg.evaluate("ms => document.querySelector('.rs').getAnimations({subtree: true}).forEach(a => { a.pause(); a.currentTime = ms; })", ms)


# ------------------------------------------------------------------------------------------------
@case
def five_hour():
    write(100, 40)
    pg = page(device_scale_factor=3)
    away(pg)
    g = pg.evaluate(GEOM)
    check("5-hour full: lies in bed asleep at once, no going to bed", now(pg) == "asleep" and seen(pg) == ["asleep"], seen(pg))
    check("5-hour full: the peeking robot is gone, the bed is there", not g["standing"] and g["rs"], g)
    check("5-hour full: aria label", label(pg).endswith("Sleeping until the limit resets."), label(pg))
    check("5-hour full: no timer pending, only the sleep loop runs", pg.evaluate("__timers.size") == 0 and pg.evaluate(RUNNING) >= 4,
          [pg.evaluate("__timers.size"), pg.evaluate(RUNNING)])
    pose(pg, 2000)
    shot(pg, "asleep-dark")
    pg.locator("#right").screenshot(path=str(OUT / "asleep-window-dark.png"))
    pg.context.close()
    pg = page(device_scale_factor=3, scheme="light")
    away(pg)
    pose(pg, 2000)
    shot(pg, "asleep-light")
    pg.context.close()
    pg = page(device_scale_factor=1)
    away(pg)
    pose(pg, 2000)
    shot(pg, "asleep-real-size")
    pg.context.close()


@case
def weekly_and_stale():
    write(10, 100)
    pg = page()
    t = hover(pg)
    check("weekly full: asleep, wakes at the weekly reset", now(pg) == "asleep" and "Back in 5d 2h." in t and "100% used" in t, t)
    pg.context.close()
    write(99.6, 10)
    pg = page()
    check("shown as 100% (rounded): asleep", now(pg) == "asleep", now(pg))
    write(99.4, 10)
    load(pg)
    check("99%: awake", now(pg) == "rest" and not pg.is_visible(".rs") and pg.evaluate("document.querySelector('.rs').childElementCount") == 0, now(pg))
    pg.context.close()


@case
def bubble():
    write(100, 40)
    pg = page(device_scale_factor=3)
    t = hover(pg)
    line = pg.inner_text(".rb-line")
    lines = ["Out of sparks", "Shh. Recharging", "Dreaming of fresh", "Snore.exe", "Nap first"]
    g = pg.evaluate(GEOM)
    check("bubble: a sleepy line and when it wakes", any(line.startswith(x) for x in lines) and line.endswith("Back in 4h 12m."), line)
    check("bubble: the numbers, above the bed, inside the window",
          "100% used" in t and "40% used" in t and g["bubble"]["b"] <= g["rs"]["t"] + 8 and g["bubble"]["t"] >= 0 and g["bubble"]["r"] <= g["w"], [g, t])
    eyes = pg.evaluate("['.rs-peek', '.rs-open'].map(s => getComputedStyle(document.querySelector(s)).opacity)")
    check("bubble: it stays in bed and opens one eye", now(pg) == "asleep" and not g["standing"] and eyes == ["1", "0"], eyes)
    pose(pg, 2000)
    pg.locator("#right").screenshot(path=str(OUT / "bubble-open.png"))
    b = g["bubble"]
    pg.mouse.move((g["btn"]["l"] + g["btn"]["r"]) / 2, g["btn"]["t"] + 6, steps=4)
    pg.mouse.move((b["l"] + b["r"]) / 2, b["b"] - 20, steps=12)
    time.sleep(0.8)
    check("bubble: the pointer gets onto it", pg.get_attribute("#robo-btn", "aria-expanded") == "true", "")
    away(pg)
    check("bubble: closes again", pg.get_attribute("#robo-btn", "aria-expanded") == "false", "")
    pg.context.close()
    pg = page(has_touch=True)
    pg.tap("#robo-btn")
    time.sleep(1)
    check("tap opens the bubble, still asleep", pg.is_visible("#robo-bubble") and now(pg) == "asleep", now(pg))
    pg.context.close()


@case
def to_bed_and_wake():
    write(60, 40)
    pg = page(clock=True, device_scale_factor=3)
    away(pg)
    check("below the limit: awake", now(pg) == "rest", now(pg))
    write(100, 40)
    poll(pg)
    phase(pg, "tobed")
    check("limit hit while watching: goes to bed", pg.evaluate("__timers.size") == 1, pg.evaluate("__timers.size"))
    for name, ms in (("rising", 500), ("yawn", 1050), ("climb", 1700), ("blanket", 2200), ("dimming", 2500)):
        pose(pg, ms)
        shot(pg, f"tobed-{name}")
    pg.evaluate("document.querySelector('.rs').getAnimations({subtree: true}).forEach(a => a.play())")
    phase(pg, "asleep")
    time.sleep(0.3)
    check("then asleep", seen(pg) == ["tobed", "asleep"] and pg.evaluate("__timers.size") == 0, seen(pg))
    write(3, 40)
    poll(pg)
    phase(pg, "wake")
    for name, ms in (("eyes", 100), ("stretch", 700), ("leaving", 1200)):
        pose(pg, ms)
        shot(pg, f"wake-{name}")
    pg.evaluate("document.querySelector('.rs').getAnimations({subtree: true}).forEach(a => a.play())")
    phase(pg, "rest")
    time.sleep(0.5)
    g = pg.evaluate(GEOM)
    check("a later poll below the limit: wakes, the bed goes, the peeking robot is back",
          seen(pg) == ["tobed", "asleep", "wake", ""] and g["standing"] and not g["rs"] and g["status"]["h"] < 40
          and pg.evaluate("__timers.size") == 0 and "Sleeping" not in label(pg), [seen(pg), g])
    pg.context.close()


@case
def reset_passes():
    write(100, 40, r5=9)
    pg = page()
    away(pg)
    check("near the reset: asleep", now(pg) == "asleep", now(pg))
    n = len(pg.limit_calls)
    phase(pg, "wake")
    phase(pg, "rest")
    check("the reset time passes: it wakes, without a request", seen(pg) == ["asleep", "wake", ""] and len(pg.limit_calls) == n, [seen(pg), pg.limit_calls])
    pg.context.close()


@case
def both_full():
    write(100, 100, r5=8, r7=20)
    pg = page()
    t = hover(pg)
    check("both full: asleep until the later reset", "Back in under 1m." in t and now(pg) == "asleep", t)
    time.sleep(8)
    t = pg.inner_text("#robo-bubble")
    check("the earlier reset passes: still asleep", now(pg) == "asleep" and "0% used" in t and seen(pg) == ["asleep"], [t, seen(pg)])
    phase(pg, "rest", 20000)
    check("the later reset passes: awake", seen(pg) == ["asleep", "wake", ""], seen(pg))
    pg.context.close()
    write(100, 100, r5=3 * 3600 + 30, r7=2 * 3600)
    pg = page()
    t = hover(pg)
    check("Back in uses the later of the two", "Back in 3h 0m." in t, t)
    pg.context.close()


@case
def over_dead():
    write(100, 40, r5=12)
    pg = page(connected=False)
    pg.wait_for_selector("#cwarn", state="visible")
    time.sleep(1.5)
    g = pg.evaluate(GEOM)
    check("limit and Designer away: sleeps, does not play dead",
          now(pg) == "asleep" and pg.evaluate("__dead") == [] and not pg.is_visible(".rd") and g["warn"] and g["rs"], pg.evaluate("__dead"))
    check("the warning box is as it was, the bed stands on it", "isn't connected" in pg.inner_text("#cwarn")
          and abs(g["rs"]["b"] - g["warn"]["t"]) <= 1 and not overlap(g["rs"], g["warn"]), g)
    pg.locator("#right").screenshot(path=str(OUT / "asleep-disconnected.png"))
    phase(pg, "dead", 25000)
    check("after waking it plays dead again", seen(pg) == ["asleep", "wake", ""] and pg.is_visible(".rd"), [seen(pg), pg.evaluate("__dead")])
    pg.context.close()


@case
def work_first():
    write(100, 40)
    api("/api/projects/robot-demo/activity", {"text": "Widening the base plate"})
    pg = page()
    phase(pg, "work")
    time.sleep(1)
    check("working at the limit: works, not in bed", not pg.is_visible(".rs") and pg.is_visible(".rw-svg") and "Sleeping" not in label(pg), label(pg))
    pg.evaluate("window.__sleep = []")
    time.sleep(1.5)
    api("/api/projects/robot-demo/activity", {"done": True})
    phase(pg, "cheer")
    phase(pg, "asleep", 20000)
    check("work done: cheer, leave, then to bed", seen(pg) == ["tobed", "asleep"] and not pg.is_visible(".rw-svg"), seen(pg))
    api("/api/projects/robot-demo/activity", {"text": "One more thing"})
    phase(pg, "work")
    time.sleep(1)
    check("work while asleep: up and working", not pg.is_visible(".rs") and pg.evaluate("document.querySelector('.rs').childElementCount") == 0, "")
    api("/api/projects/robot-demo/activity", {"done": True})
    phase(pg, "asleep", 20000)
    pg.context.close()


@case
def already_asleep():
    write(100, 40)
    pg = page()
    load(pg)
    check("reload: asleep already", now(pg) == "asleep" and seen(pg) == ["asleep"], seen(pg))
    pg.evaluate("window.__sleep = []; location.hash = '#/second-demo'")
    pg.wait_for_function("window.CLAD.S.project?.slug === 'second-demo'")
    time.sleep(2)
    check("project switch: asleep already", now(pg) == "asleep" and "tobed" not in seen(pg) and "wake" not in seen(pg), seen(pg))
    pg.context.close()
    write(60, 40)
    pg = page(clock=True)
    pg.click('[data-tab="comments"]')
    time.sleep(1.2)
    write(100, 40)
    pg.click('[data-tab="chat"]')                 # no poll is due yet; then one, at once after coming back
    poll(pg)
    phase(pg, "asleep")
    check("chat tab was hidden: asleep already", "tobed" not in seen(pg), seen(pg))
    pg.click('[data-tab="comments"]')
    time.sleep(1.2)
    pg.clock.fast_forward((H4 + 60) * 1000)       # the reset passes while the chat is not shown
    time.sleep(1.5)
    check("reset while on another tab: up, without waking there", seen(pg)[-1] == "" and "wake" not in seen(pg), seen(pg))
    pg.context.close()


@case
def reduced_motion():
    write(60, 40)
    pg = page(clock=True, reduced_motion="reduce", device_scale_factor=3)
    write(100, 40)
    poll(pg)
    phase(pg, "asleep")
    time.sleep(0.4)
    away(pg)
    n = pg.evaluate("document.querySelector('#robo').getAnimations({subtree: true}).length")
    check("reduced motion: the still sleeping picture, no going to bed", n == 0 and seen(pg) == ["asleep"] and pg.is_visible(".rs"), [n, seen(pg)])
    shot(pg, "reduced-motion")
    write(10, 40)
    poll(pg)
    phase(pg, "rest")
    check("reduced motion: up at once", seen(pg) == ["asleep", ""], seen(pg))
    pg.context.close()


@case
def room():
    write(100, 40)
    for w, h in ((1300, 800), (900, 600), (761, 600), (420, 800)):
        tag = f"{w}x{h}"
        pg = page(w, h)
        if not pg.is_visible("#robo-btn"):
            check(f"{tag} robot shown", False, "")
        away(pg)
        g = pg.evaluate(GEOM)
        check(f"{tag}: row at most 60 px, the bed inside it, nothing over messages, composer or Send, chat at the bottom",
              34 < g["status"]["h"] <= 60.5 and g["rs"]["t"] >= g["msgs"]["b"] - 1 and g["rs"]["t"] >= g["status"]["t"] - 1
              and g["rs"]["b"] <= g["comp"]["t"] + 1 and not overlap(g["rs"], g["send"]) and not overlap(g["btn"], g["send"]) and g["gap"] < 2, g)
        pg.evaluate("document.querySelector('#newpill').hidden = false")
        pg.set_input_files("#chatimgs input[type=file]", files=[{"name": "a.png", "mimeType": "image/png", "buffer": (ROOT / "web/favicon.png").read_bytes()}])
        time.sleep(1.2)
        pg.evaluate("document.querySelector('#cstatus').textContent = 'The Designer asked a question'")
        g = pg.evaluate(GEOM)
        check(f"{tag}: clear of the pill, the thumbnail and a status text",
              g["pill"] and g["thumb"] and not any(overlap(g[x], g[y]) for x in ("rs", "btn") for y in ("pill", "thumb"))
              and g["textRight"] <= g["rs"]["l"] + 6, g)
        hover(pg)
        g = pg.evaluate(GEOM)
        check(f"{tag}: bubble inside the window", g["bubble"]["t"] >= 0 and g["bubble"]["l"] >= 0 and g["bubble"]["r"] <= w, g["bubble"])
        pg.locator("#right").screenshot(path=str(OUT / f"window-{tag}.png"))
        pg.context.close()


@case
def cycles():
    write(10, 40)
    pg = page(clock=True)
    count = lambda: pg.evaluate("[document.querySelectorAll('#robo *').length, document.querySelectorAll('style').length]")
    before = count()
    for i in range(20):
        write(100, 40)
        poll(pg)
        pg.wait_for_function("['tobed', 'asleep'].includes(window.CladRobot.now.phase)")
        if i % 5 == 0:
            phase(pg, "asleep")
        write(10, 40)
        poll(pg)
        phase(pg, "rest")
    time.sleep(0.5)
    check("20 sleep/wake cycles: each one woke, no timers or nodes left",
          seen(pg).count("wake") == 20 and pg.evaluate("__timers.size") == 0 and count() == before
          and pg.evaluate("document.querySelector('.rs').getAnimations({subtree: true}).length") == 0,
          [seen(pg).count("wake"), pg.evaluate("__timers.size"), before, count()])
    pg.context.close()


# ------------------------------------------------------------------------------------------------
env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
       "CLAD_HOST": "127.0.0.1", "CLAD_PORT": PORT, "CLAD_LIBRARY_SEED": "0", "CLAD_USAGE_FILE": str(usage), "TMPDIR": str(tmp)}
libs = ROOT / "syslibs/root/usr/lib/x86_64-linux-gnu"
if libs.exists():
    env["LD_LIBRARY_PATH"] = str(libs)        # the server's libraries, not the browser's
write(10, 19)
server = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "server.serve"], cwd=ROOT, env=env,
                          stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(200):
        try:
            api("/api/projects")
            break
        except OSError:
            time.sleep(0.2)
    if server.poll() is not None:
        sys.exit("the test server did not start (port taken?)")
    OUT.mkdir(parents=True, exist_ok=True)
    api("/api/projects", {"name": "Robot Demo"})
    api("/api/projects", {"name": "Second Demo"})
    api("/api/projects/robot-demo/versions", {"source": "from build123d import *\npart = Box(40, 30, 12)\n", "message": "first"})
    part = api("/api/projects/robot-demo")["parts"][0]["slug"]
    for i in range(14):
        api("/api/projects/robot-demo/messages", {"text": f"Message {i}: please make the box a bit wider."})
    URL = f"{BASE}/#/robot-demo/part/{part}"
    with sync_playwright() as p:
        B = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for name in sys.argv[1:] or cases:
            print(f"-- {name}", flush=True)
            try:
                cases[name]()
            except Exception as e:
                check(f"{name} ran through", False, str(e)[:400])
                for c in B.contexts:
                    c.close()
        check("no console errors", not errors, errors[:6])
        B.close()
finally:
    server.terminate()
    try:
        server.wait(30)
    except subprocess.TimeoutExpired:
        server.kill()
    if not all(results) or not results:
        print((tmp / "server.log").read_text()[-2000:])
    shutil.rmtree(tmp, ignore_errors=True)

print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if results and all(results) else 1)
