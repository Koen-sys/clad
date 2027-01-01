"""Headless check of the theme rules that broke once: class names that caught other elements (panel headings, Tools menu),
library cards that were cut off, a checkbox drawn as a bar, text contrast (at least 4.5:1) and the focus ring on links.
usage: python tests/browser_theme.py [screens dir]     env: CLAD_URL (default: starts its own server on port 8879)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8879")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots")
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if not ok and extra != "" else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None
    try:
        urllib.request.urlopen(BASE + "/healthz", timeout=1); sys.exit(BASE + " is already in use")      # never test someone else's server
    except OSError:
        pass
    tmp = Path(tempfile.mkdtemp(prefix="clad-theme-"))
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
           "CLAD_LIBRARY_SEED": "0", "LD_LIBRARY_PATH": f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"}
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port",
                             BASE.rsplit(":", 1)[1]], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(150):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            return proc
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
    proc.kill()
    sys.exit("server did not start:\n" + (tmp / "server.log").read_text()[-2000:])


def make():
    slug = api("/api/projects", "POST", {"name": f"theme-{int(time.time())}"})["slug"]
    api(f"/api/projects/{slug}/parts", "POST", {"name": "block"})
    v = api(f"/api/projects/{slug}/parts/block/versions", "POST",
            {"source": "from build123d import *\npart = Box(20, 20, 10)\n", "message": "test"})
    if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
    if not api(f"/api/projects/{slug}")["assembly"]["instances"]:
        api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": "block"})
    return slug


# lowest contrast between the text of the matched elements and what is behind it
CONTRAST = r"""sel => { const rgb = s => { let m = s.match(/rgba?\(([^)]+)\)/); if (m) { const a = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); return [a[0], a[1], a[2], a[3] ?? 1]; }
    m = s.match(/color\(srgb ([^)]+)\)/); const a = m[1].split(/[ \/]+/).filter(Boolean).map(Number); return [a[0] * 255, a[1] * 255, a[2] * 255, a[3] ?? 1]; };
  const over = (f, b) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])).concat(1);
  const lum = c => { const f = v => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; return .2126 * f(c[0]) + .7152 * f(c[1]) + .0722 * f(c[2]); };
  return Math.min(...[...document.querySelectorAll(sel)].map(e => { const chain = []; for (let n = e; n; n = n.parentElement) chain.unshift(rgb(getComputedStyle(n).backgroundColor));
    const bg = chain.reduce((b, c) => c[3] ? over(c, b) : b, [11, 13, 16, 1]), a = lum(over(rgb(getComputedStyle(e).color), bg)), b = lum(bg);
    return (Math.max(a, b) + .05) / (Math.min(a, b) + .05); })); }"""
STYLE = "(sel, keys) => { const s = getComputedStyle(document.querySelector(sel)); return keys.map(k => s[k]); }"

OUT.mkdir(parents=True, exist_ok=True)
proc = start_server()
try:
    slug = make()
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1300, "height": 800})
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        style = lambda sel, *keys: pg.evaluate(f"a => ({STYLE})(...a)", [sel, list(keys)])

        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length === 1", timeout=40000); pg.wait_for_selector("#toolsbtn")
        pad, cur = style("#checksec h3", "paddingLeft", "cursor")
        check("a panel heading is not a group row", pad == "0px" and cur != "pointer", (pad, cur))
        pg.click("#toolsbtn")
        h, bg = style("#toolsmenu .tmh", "height", "backgroundColor")
        cut = pg.evaluate("[...document.querySelectorAll('#toolsmenu .tmh')].some(e => e.scrollWidth > e.clientWidth)")
        check("Tools menu headings are plain text", bg == "rgba(0, 0, 0, 0)" and not cut and float(h[:-2]) < 40, (h, bg, cut))
        pg.screenshot(path=str(OUT / "theme-tools.png")); pg.keyboard.press("Escape")

        pg.evaluate("""() => document.querySelector('#msgs').insertAdjacentHTML('beforeend',
            '<div class="msg claude"><span class="mt">x</span><span class="tm">12:00</span><span class="mute">2 steps</span></div>')""")
        c = pg.evaluate(CONTRAST, "#msgs .msg .tm, #msgs .msg .mute")
        check("muted text in a chat message is readable", c >= 4.5, round(c, 2))
        pg.evaluate("() => { import('/dialog.js').then(m => m.ask('Delete?', {ok: 'Delete', danger: true})); }")
        pg.wait_for_selector("dialog.cdlg button.danger")
        c = pg.evaluate(CONTRAST, "dialog.cdlg button.danger")
        check("the Delete button of a question is readable", c >= 4.5, round(c, 2))
        pg.keyboard.press("Escape")
        pg.evaluate("document.querySelector('#crumb a').focus({focusVisible: true})")
        ring = style("#crumb a", "outlineStyle", "outlineColor")
        check("a focused link has the theme's ring", ring[0] == "solid", ring)

        pg.goto(f"{BASE}/#/"); pg.wait_for_selector("#projlist .card.proj")
        pg.evaluate("""() => document.querySelector('#projlist .card.proj').classList.add('on') ||
            document.querySelector('#projlist .card.proj').insertAdjacentHTML('beforeend', '<span class="ebadge">2</span>')""")
        c = pg.evaluate(CONTRAST, "#projlist .card.on .ebadge")
        check("the open-edits count is readable", c >= 4.5, round(c, 2))

        pg.goto(f"{BASE}/#/library"); pg.wait_for_selector("#lib .libcards")
        pg.wait_for_timeout(800)
        pg.evaluate("""() => { document.querySelector('#lib .libcards').innerHTML = ('<a class="card libcard"><div class="lth"></div>' +
            '<div class="lbd"><b>Bearing</b><div class="lmeta">Bearings</div><div class="lsize">22 mm</div></div></a>').repeat(60); }""")
        cut = pg.evaluate("[...document.querySelectorAll('.libcard')].filter(e => e.scrollHeight > e.clientHeight + 1).length")
        check("no library card is cut off when there are many", cut == 0, cut)
        pg.screenshot(path=str(OUT / "theme-library.png"))

        pg.goto(f"{BASE}/sim.html#/{slug}/999999"); pg.wait_for_selector("#stree"); pg.wait_for_timeout(1500)
        pg.evaluate("""() => document.querySelector('#s-study').insertAdjacentHTML('beforeend',
            '<div class="fld"><span>One fused mesh</span><input type="checkbox" id="themechk"></div>')""")
        w = style("#themechk", "width")[0]
        check("a checkbox in a study form keeps its size", w == "16px", w)
        b.close()
finally:
    if proc:
        proc.terminate(); proc.wait()
check("no page errors", not errs, errs[:3])
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
