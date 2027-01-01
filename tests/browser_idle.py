"""Headless check that the simulation and generative design windows draw only when something changed, and then at once
(contract 28, section 4). The safety redraw is switched off for the "shows at once" checks: what is on the canvas must
already equal a fresh render.
usage: python tests/browser_idle.py [gen-project study-id]     env: CLAD_URL (default http://127.0.0.1:8861), CLAD_DATA, CLAD_WORK
Builds its own small project with a static and a modal study (needs CalculiX) and deletes it at the end. With a generative
design study that has a result (tests/browser_gen.py leaves one) that window is checked too."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8861")
assert not BASE.endswith(":8801"), "never run this against the live app"
assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
ENV = {**os.environ, "CLAD_URL": BASE}
NAME = f"idle-ui-{int(time.time())}"
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""), flush=True)


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=300).stdout


def make_project():
    clad("new", NAME)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "bar.py").write_text("from build123d import *\npart = Box(60, 12, 6, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
    clad("build", NAME, str(tmp / "bar.py"), "-m", "test")
    shutil.rmtree(tmp)
    clad("sim", "new", NAME, "--name", "bend", "--type", "static", "--fix", "face:0", "--force", "face:1 20N -z", "--mesh", "coarse")
    clad("sim", "run", NAME, "bend", "--wait")
    clad("sim", "new", NAME, "--name", "ring", "--type", "modal", "--fix", "face:0", "--modes", "3", "--mesh", "coarse")
    clad("sim", "run", NAME, "ring", "--wait")
    return {s["name"]: s["id"] for s in json.loads(__import__("urllib.request").request.urlopen(f"{BASE}/api/projects/{NAME}/sims").read())}


FRESH = """([key]) => { const w = window[key.split(".")[1]], c = w.renderer.domElement, shown = c.toDataURL();
  w.renderer.render(w.scene, w.camera); return shown === c.toDataURL(); }"""


def idle(w, what, seconds=5):
    strict(w, False); w.mouse.move(1, 1); time.sleep(2.0)
    a = w.evaluate("CLAD_FRAMES.drawn"); time.sleep(seconds); n = w.evaluate("CLAD_FRAMES.drawn") - a
    skipped = w.evaluate("CLAD_FRAMES.skipped")
    check(f"{what}: idle draws at most about once a second", n <= seconds + 1 and skipped > 0, f"{n} draws in {seconds} s")


def strict(w, on=True):
    w.evaluate(f"CLAD_FRAMES.safetyMs = {1e12 if on else 1000}")


def shows(w, key, what, action):
    """the action changes the picture, and the canvas is current shortly after it, without the safety redraw"""
    before = w.evaluate(f"{key}.renderer.domElement.toDataURL()")
    action(); time.sleep(0.8)
    current = w.evaluate(FRESH, [key])
    changed = before != w.evaluate(f"{key}.renderer.domElement.toDataURL()")
    check(f"{what}: shows at once", current and changed, "" if current and changed else f"current={current} changed={changed}")
    time.sleep(0.3)


with sync_playwright() as p:
    studies = make_project()
    b = p.chromium.launch(channel=os.environ.get("CLAD_CHANNEL") or None, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1300, "height": 800})

    def window_(url, ready):
        w = ctx.new_page()
        w.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        w.goto(url)
        w.wait_for_function(ready, timeout=60000); time.sleep(2.0)
        return w

    K = "window.__sim"
    w = window_(f"{BASE}/sim.html#/{NAME}/{studies['bend']}", "window.__sim && window.__sim.S.R && window.__sim.S.mode === 'results'")
    check("late loaded result is on screen", w.evaluate(FRESH, [K]))
    idle(w, "sim results")
    strict(w)
    shows(w, K, "view change (animated)", lambda: w.evaluate(f"{K}.nav.setView('iso')"))
    a = w.inner_html("#smarks")
    shows(w, K, "view change", lambda: w.evaluate(f"{K}.nav.setView('front')"))
    check("the min/max markers follow", w.inner_html("#smarks") != a)
    shows(w, K, "result field", lambda: w.select_option("#sfield", "disp"))
    shows(w, K, "deformation slider", lambda: w.evaluate("(()=>{const e=document.querySelector('#sscale');e.value=100;e.dispatchEvent(new Event('input'))})()"))
    shows(w, K, "outline toggle", lambda: w.click("#sghost"))
    shows(w, K, "window resize", lambda: w.set_viewport_size({"width": 1100, "height": 700}))
    shows(w, K, "setup mode", lambda: w.click("#smodes [data-mode=setup]"))
    idle(w, "sim setup")
    strict(w)
    w.evaluate(f"{K}.nav.setView('iso')"); time.sleep(0.8)
    face = w.evaluate(f"{K}.pixelOfFace(5)") or w.evaluate(f"{K}.pixelOfFace(3)")
    w.mouse.move(1, 1); time.sleep(0.5)
    shows(w, K, "hover highlight", lambda: w.mouse.move(*face))
    shows(w, K, "hover leaves", lambda: w.mouse.move(1, 1))
    # a see-through double sided surface (as the contact highlight and the design regions) must not keep the loop busy
    w.evaluate(f"""(()=>{{ const m = {K}.S.bodies[0].mesh.material.clone(); m.transparent = true; m.opacity = 0.4; m.side = 2; m.depthWrite = false;
      {K}.S.bodies[0].mesh.material = m; }})()""")
    idle(w, "sim setup with a see-through double sided surface")
    w.close()

    w = window_(f"{BASE}/sim.html#/{NAME}/{studies['ring']}", "window.__sim && window.__sim.S.R && window.__sim.S.R.modal")
    strict(w)
    a, img = w.evaluate("CLAD_FRAMES.drawn"), w.evaluate(f"{K}.renderer.domElement.toDataURL()"); time.sleep(2.0)
    n = w.evaluate("CLAD_FRAMES.drawn") - a
    check("the mode shape animation runs", n > 20 and img != w.evaluate(f"{K}.renderer.domElement.toDataURL()"), f"{n} draws in 2 s")
    w.click("#splay"); time.sleep(0.5)
    idle(w, "sim animation paused")
    strict(w)
    shows(w, K, "another mode while paused", lambda: w.click("#r-card .mrow >> nth=1"))
    a = w.evaluate("CLAD_FRAMES.drawn"); w.click("#splay"); time.sleep(1.5)
    check("play starts it again", w.evaluate("CLAD_FRAMES.drawn") - a > 15)
    w.close()

    if len(sys.argv) > 2:
        K = "window.__gen"
        w = window_(f"{BASE}/gen.html#/{sys.argv[1]}/{sys.argv[2]}", "window.__gen && window.__gen.S.design && window.__gen.S.mode === 'result' && window.__gen.S.R")
        check("gen: late loaded result is on screen", w.evaluate(FRESH, [K]))
        idle(w, "gen result")
        strict(w)
        a = w.inner_html("#smarks")
        shows(w, K, "gen view change", lambda: w.evaluate(f"{K}.nav.setView('front')"))
        check("gen: the min/max markers follow", bool(a) and w.inner_html("#smarks") != a)
        shows(w, K, "gen result field", lambda: w.select_option("#sfield", "disp"))
        shows(w, K, "gen setup mode", lambda: w.click("#smodes [data-mode=setup]"))
        idle(w, "gen setup")
        strict(w)
        shows(w, K, "gen view change in setup", lambda: w.evaluate(f"{K}.nav.setView('top')"))
        shows(w, K, "gen window resize", lambda: w.set_viewport_size({"width": 1100, "height": 700}))
        w.close()
    b.close()

clad("delete", NAME, "--yes")
check("no page errors", not errs, errs[:5] if errs else "")
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
