"""Headless check of the vibration UI (contract 20) against a running test server.
usage: python tests/browser_vibration.py [screens dir]     env: CLAD_URL (default http://127.0.0.1:8842), CLAD_DATA, CLAD_WORK
Builds its own small project (base, arm, head), and deletes it at the end. With a project "desktop-cnc" present it also looks at a
60-body study there (the study is added and removed again; parts and assembly are not touched)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8842")
OUT = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "docs" / "screens")
ENV = {**os.environ, "CLAD_URL": BASE, "CLAD_DATA": os.environ.get("CLAD_DATA", str(ROOT / "data")), "CLAD_WORK": os.environ.get("CLAD_WORK", str(ROOT / "work"))}
NAME = f"vib-ui-{int(time.time())}"
res, errs = [], []


OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=120) as f:
        d = f.read()
        return json.loads(d) if d else None


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env=ENV, check=True, capture_output=True, text=True, timeout=200).stdout


PARTS = {"base": "Box(80, 50, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))",
         "arm": "Box(8, 24, 70, align=(Align.CENTER, Align.CENTER, Align.MIN))",
         "head": "Box(40, 24, 8, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Pos(12, 0, 0) * Cylinder(5, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))"}
tmp = Path(tempfile.mkdtemp())


def build(part, expr):
    f = tmp / f"{part}.py"; f.write_text(f"from build123d import *\npart = {expr}\n")
    clad("build", NAME, str(f), "--part", part, "-m", "test")


def make_project():
    clad("new", NAME)
    for p, expr in PARTS.items():
        clad("part", "new", NAME, p); build(p, expr)
    for p, at in (("base", "0,0,0"), ("arm", "-20,0,8"), ("head", "-4,0,78")):
        clad("asm", NAME, "add", p, f"--at={at}")
    ids = {i["name"]: i["id"] for i in api(f"/api/projects/{NAME}/assembly")["instances"]}
    bodies = [{"id": f"b{k + 1}", "part": p, "version": "latest", "instance": ids[p], "material": {"key": "PLA"}} for k, p in enumerate(PARTS)]
    return api(f"/api/projects/{NAME}/sims", "POST", {"name": "shake", "type": "static", "config": {"bodies": bodies, "bcs": [], "mesh": {"level": "coarse", "size": 5}}})["id"]


S = "window.__sim.S"
P = """(()=>{const S=window.__sim.S;const m=window.__sim.scene.children.find(c=>c.isMesh&&c.material.vertexColors&&c.geometry.attributes.position.count===S.R.V);
return Array.from(m.geometry.attributes.position.array.filter((_,i)=>i%97===0)).join(',')})()"""


def saved(pg):
    time.sleep(1.0)
    pg.wait_for_function(f"!{S}.dirty && !{S}.saving", timeout=40000); time.sleep(0.4)


def pick(pg, body, fid):
    for view in ("iso", "right", "top", "front", "left", "back", "bottom"):
        pg.evaluate(f"window.__sim.nav.setView('{view}')"); time.sleep(0.8)
        pt = pg.evaluate("([f,b])=>window.__sim.pixelOfFace(f,b)", [fid, body])
        if pt:
            pg.mouse.click(*pt); time.sleep(0.3); return True
    return False


def shot(pg, name):
    pg.mouse.move(2, 2); time.sleep(0.4); pg.screenshot(path=f"{OUT}/vib-{name}.png")


def scroll(pg, sel):
    pg.eval_on_selector(sel, "e=>e.scrollIntoView({block:'start'})"); time.sleep(0.3)


def run(pg):
    n = len(api(f"/api/sims/{SID}/runs"))
    pg.click("#runbtn")
    pg.wait_for_function(f"{S}.study.runs.length>{n} && ['done','failed'].includes({S}.study.runs[0].status)", timeout=150000)
    pg.wait_for_function(f"{S}.study.runs[0].status!=='done' || ({S}.mode==='results' && {S}.R && {S}.R.n==={S}.study.runs[0].n)", timeout=60000)
    time.sleep(1.2)


def vib():
    return api(f"/api/sims/{SID}")["vib"]


def main(pg):
    pg.goto(f"{BASE}/sim.html#/{NAME}/{SID}"); pg.wait_for_function(f"window.__sim && {S}.bodies.length===3", timeout=60000); time.sleep(1)
    # ---- static stays as it was
    hidden = ["#s-mass", "#s-speeds", "#s-watch", "#s-conn", "#s-vdamp", "#addunb", "#addtorque", "#basebox", "#vchart", "#s-rounds"]
    check("static: no vibration controls", not any(pg.is_visible(x) for x in hidden) and pg.is_visible("#addpress") and pg.is_visible("#gravbox"))
    pg.click("#addfix"); ok = pick(pg, 0, 4); pg.click("#addforce"); ok2 = pick(pg, 2, 5)
    check("static: faces picked by clicking", ok and ok2 and pg.evaluate(f"{S}.cfg.bcs.map(b=>b.face_ids.length).join()") == "1,1")
    pg.fill("[data-f=magnitude]", "5"); saved(pg); run(pg)
    check("static: results as before", pg.is_visible("#r-card .sf") and not pg.is_visible("#vchart") and pg.locator("#r-card .btab tr[data-i]").count() == 3
          and pg.inner_text("#sfield option[value=vm]") == "von Mises" and pg.locator("#smarks div").count() == 2)
    shot(pg, "static-unchanged")
    pg.click("#stype [data-type=modal]"); time.sleep(0.5)
    check("modal: no vibration controls", pg.is_visible("#s-modal") and not any(pg.is_visible(x) for x in hidden))
    saved(pg)
    # ---- vibration setup, by hand
    pg.click("#smodes [data-mode=setup]"); pg.click("#stype [data-type=vibration]"); saved(pg)
    check("vibration: sections shown, pressure and gravity hidden", all(pg.is_visible(x) for x in ("#s-mass", "#s-speeds", "#s-watch", "#s-conn", "#s-vdamp", "#addunb"))
          and not pg.is_visible("#addpress") and not pg.is_visible("#gravbox") and not pg.is_visible("#s-modal"))
    check("vibration: readiness problems listed", "point to watch" in pg.inner_text("#r-card").lower(), pg.inner_text("#r-card")[:200])
    check("vibration: setup problems are not repeated under the contacts", "point to watch" not in pg.inner_text("#contactbox"))
    shot(pg, "setup-empty")
    pg.click("#loadlist .x"); saved(pg)
    pg.click("#addunb"); ok = pick(pg, 2, 6); pg.fill("#loadlist [data-f=magnitude]", "20")
    pg.click("#addmass"); ok2 = pick(pg, 2, 2); pg.fill("#masslist [data-f=magnitude]", "0.05"); saved(pg)
    bcs = {b["kind"]: b for b in api(f"/api/sims/{SID}")["bcs"]}
    check("unbalance and added mass saved", ok and ok2 and bcs["unbalance"]["magnitude"] == 20 and bcs["unbalance"]["face_ids"] == [6] and bcs["mass"]["magnitude"] == 0.05, str(bcs)[:300])
    pg.click("[data-add=speed]"); saved(pg)
    pg.fill("[data-k='speeds.0.max_rpm']", "9000"); pg.press("[data-k='speeds.0.max_rpm']", "Tab"); saved(pg)
    pg.click("[data-add=speed]"); saved(pg)
    pg.fill("[data-k='speeds.1.min_rpm']", "18000"); pg.press("[data-k='speeds.1.min_rpm']", "Tab"); saved(pg)
    check("running speeds saved", [(s["min_rpm"], s["max_rpm"]) for s in vib()["speeds"]] == [(6000, 9000), (18000, 18000)], str(vib()["speeds"]))
    for k, (body, fid, name) in enumerate(((2, 5, "tool"), (0, 5, "bed"))):
        pg.click("[data-add=out]"); pick(pg, body, fid); saved(pg)
        pg.fill(f"[data-k='outputs.{k}.name']", name); pg.press(f"[data-k='outputs.{k}.name']", "Tab"); saved(pg)
    pg.click("[data-add=rel]"); saved(pg)
    v = vib()
    check("watched points and pair saved", [(o["name"], o["face_ids"]) for o in v["outputs"]] == [("tool", [5]), ("bed", [5])] and v["relative"][0]["name"] == "tool vs bed", str(v)[:300])
    check("automatic values show what is used", "automatic: 30" in pg.get_attribute("[data-k=fmin]", "placeholder") and "automatic" in pg.inner_text("#s-vdamp"))
    pg.check("[data-k=baseon]"); saved(pg)
    check("shaking base saved", vib()["base"]["value"] == 0.5 and vib()["base"]["unit"] == "g")
    scroll(pg, "#s-load"); shot(pg, "setup-loads")
    pg.uncheck("[data-k=baseon]"); saved(pg)
    pg.click("#fixlist .hd"); pg.select_option("#fixlist [data-f=soft]", "flex"); saved(pg)
    check("flexible fixture saved", next(b for b in api(f"/api/sims/{SID}")["bcs"] if b["kind"] == "fixed").get("stiffness") == 500)
    pg.select_option("#fixlist [data-f=soft]", "rigid"); saved(pg)
    pg.click("[data-add=link]"); pick(pg, 0, 5); saved(pg)
    pg.click("[data-pick$=':b']"); pick(pg, 2, 4); pg.fill("[data-k='links.0.axial']", "200"); pg.press("[data-k='links.0.axial']", "Tab"); saved(pg)
    ln = vib()["links"]
    check("link saved with both sides and stiffness", ln and ln[0]["axial"] == 200 and ln[0]["a"]["face_ids"] == [5] and ln[0]["b"]["face_ids"] == [4], str(ln)[:300])
    check("link header shows the stiffness at once", "200 N/mm" in pg.inner_text("#s-conn .bitem .hd"), pg.inner_text("#s-conn .bitem .hd"))
    saved(pg); t = pg.inner_text("#s-conn")
    check("stiffness without a source is shown as a guess", "Known or guessed?" in t and "200 N/mm: no source given: a guess" in t, t)
    pg.evaluate("window.__sim.nav.setView('iso')"); scroll(pg, "#s-conn"); shot(pg, "setup-link")
    scroll(pg, "#s-speeds"); shot(pg, "setup-speeds-points")
    pg.click("[data-del='link:0']"); saved(pg)
    check("link removed", vib()["links"] == [])
    check("ready to run", "Everything is set" in pg.inner_text("#r-card"), pg.inner_text("#r-card")[:300])
    ids = {i["name"]: i["id"] for i in api(f"/api/projects/{NAME}/assembly")["instances"]}
    clad("mate", NAME, "slider", f"{ids['arm']}:face:5", f"{ids['head']}:face:4")
    pg.reload(); pg.wait_for_function(f"window.__sim && {S}.bodies.length===3", timeout=60000); time.sleep(3)
    pg.click("#smodes [data-mode=setup]"); time.sleep(0.5)
    check("locked axis: warned before the run", "counts as locked" in pg.inner_text("#r-card .flag") and pg.locator("#s-conn [data-mate]").input_value() == "locked")
    check("locked axis: warned once above the rounds", pg.locator("#s-rounds .flag").count() == 1 and "counts as locked" in pg.inner_text("#s-rounds .flag"))
    scroll(pg, "#s-conn"); shot(pg, "warning-before-run")
    # ---- results
    run(pg)
    s = api(f"/api/sims/{SID}/runs/{pg.evaluate(S + '.run')}")["summary"]
    check("run done, chart shown", s and s["type"] == "vibration" and pg.is_visible("#vplot svg") and pg.locator("#vplot path.curve").count() == 3, str(pg.inner_text("#r-card"))[:300])
    card = pg.inner_text("#r-card")
    check("card: speed value, distance to resonance, stress, weak spots, estimates", "at running speed" in card and any(w in card for w in ("Close", "Fine", "At resonance"))
          and "safety factor" in card and "what a small change would do" in card.lower() and "stiffen" not in card.lower() and "lighten" not in card.lower() and "estimated values" in card.lower(), card[:600])
    check("card: regime sentence, direction line, effects in plain words", pg.locator("#r-card .vregime").count() == 1 and "resonance" in pg.inner_text("#r-card .vregime")
          and "moves" in pg.inner_text("#r-card .vdir") and any(w in card for w in ("stiffer", "heavier")) and "shaking" in card, card[:900])
    check("chart: bands, peaks, legend", pg.locator("#vplot .band").count() == 2 and pg.locator("#vplot .peak").count() >= 3 and pg.locator("#vlegend .leg").count() == 3)
    seen = pg.evaluate("(()=>{const f=document.querySelector('#r-card .vwarn .flag'),v=document.querySelector('#r-card .vbig').getBoundingClientRect(),r=f&&f.getBoundingClientRect();return r?[r.top-v.bottom,r.bottom,innerHeight]:null})()")
    check("locked axis: warned right under the figures, in view", seen and 0 < seen[0] < 90 and seen[1] < seen[2] and "counts as locked" in pg.inner_text("#r-card .vwarn"), str(seen))
    check("runs list shows the vibration value", "vibration" in pg.inner_text("#runlist") and ("µm" in pg.inner_text("#runlist") or "mm" in pg.inner_text("#runlist")))
    pg.evaluate("window.__sim.nav.setView('iso')"); time.sleep(1.2)
    a = pg.evaluate(P); time.sleep(0.45); check("shape animates", a != pg.evaluate(P))
    pg.click("#splay"); time.sleep(0.3); a = pg.evaluate(P); time.sleep(0.4); check("pause stops it", a == pg.evaluate(P))
    shot(pg, "results")
    pg.locator("#vframes [data-fr]").nth(2).click(); time.sleep(0.4)
    check("frame chip shows another shape", pg.evaluate(f"{S}.R.vib.frame") == 2 and pg.evaluate(P) != a)
    pg.click("#r-card .vrow >> nth=1"); time.sleep(0.3)
    check("a running speed row shows its frequency", abs(pg.evaluate(f"{S}.R.vib.frames[{S}.R.vib.frame].freq") - 300) < 1)
    i = pg.evaluate(f"{S}.R.vib.frames.findIndex(f=>f.kind==='peak')"); f = pg.evaluate(f"{S}.R.vib.frames[{i}].freq")
    pg.locator(f"#vplot .peak[data-peak='{int(f) if f == int(f) else f}']").first.click(force=True); time.sleep(0.3)
    check("a peak marker shows its shape", pg.evaluate(f"{S}.R.vib.frame") == i)
    pg.focus("#vplot"); pg.keyboard.press("ArrowRight"); pg.keyboard.press("Shift+ArrowRight"); time.sleep(0.2)
    check("keyboard reading", pg.is_visible("#vtip") and "Hz" in pg.inner_text("#vtip") and "tool vs bed" in pg.inner_text("#vtip"))
    pg.screenshot(path=f"{OUT}/vib-chart-readout.png")
    want = float(pg.inner_text("#vtip b").split()[0]); pg.keyboard.press("Enter"); time.sleep(0.3)
    got = pg.evaluate(f"{S}.R.vib.frames[{S}.R.vib.frame].freq"); all_f = pg.evaluate(f"{S}.R.vib.frames.map(f=>f.freq)")
    check("Enter shows the nearest stored shape", got == min(all_f, key=lambda x: abs(x - want)), f"{want} {got}")
    pg.locator("#vlegend .leg").nth(1).click(); check("legend hides a line", pg.locator("#vplot path.curve").count() == 2); pg.locator("#vlegend .leg").nth(1).click()
    pg.select_option("#sfield", "vm"); time.sleep(0.4)
    check("colour by peak stress", "MPa" in pg.inner_text("#slegend")); pg.select_option("#sfield", "disp")
    pg.click("#r-card [data-spot='fx.0']"); time.sleep(0.4)
    check("a predicted effect marks its faces", pg.evaluate(f"{S}.hilite.length") > 0)
    scroll(pg, "#r-card h4:nth-of-type(4)"); shot(pg, "results-weak-spot")
    pg.click("#r-card [data-spot='fx.0']"); check("second click removes the mark", pg.evaluate(f"{S}.hilite.length") == 0)
    pg.eval_on_selector("#sright", "e=>e.scrollTop=1e6"); shot(pg, "results-estimates")
    pg.set_viewport_size({"width": 900, "height": 800}); time.sleep(1)
    box = pg.evaluate("(()=>{const r=e=>document.querySelector(e).getBoundingClientRect();return [r('#sright').width,r('#vplot').height,r('#sviewport').height,document.documentElement.scrollWidth]})()")
    check("900 px: card, chart and view all visible", box[0] > 300 and box[1] > 80 and box[2] > 180 and box[3] <= 900, str(box))
    check("900 px: run rows and colour legend stay inside", pg.evaluate("[...document.querySelectorAll('.runitem')].every(e=>e.scrollWidth<=e.clientWidth+1) && document.querySelector('#slegend').getBoundingClientRect().bottom<=document.querySelector('#sviewport').getBoundingClientRect().bottom"))
    pg.eval_on_selector("#sright", "e=>e.scrollTop=0"); shot(pg, "narrow-results")
    pg.click("#smodes [data-mode=setup]"); shot(pg, "narrow-setup")
    pg.set_viewport_size({"width": 1500, "height": 900}); time.sleep(0.5)
    # ---- no running speeds, one point only, long names
    pg.click("[data-del='speed:1']"); saved(pg); pg.click("[data-del='speed:0']"); saved(pg)
    long = "tool tip of the spindle collet, far end"
    pg.click("[data-del='out:1']"); saved(pg)
    pg.click("#s-watch .bitem .hd"); pg.fill("[data-k='outputs.0.name']", long); pg.press("[data-k='outputs.0.name']", "Tab"); saved(pg)
    check("removing a point removes its pair", len(vib()["outputs"]) == 1 and vib()["relative"] == [] and pg.is_disabled("[data-add=rel]"))
    run(pg)
    card = pg.inner_text("#r-card")
    check("no speeds: highest peak shown instead", "no running speed" in card and pg.locator("#r-card .vrow").count() == 0 and pg.locator("#vplot .band").count() == 0, card[:300])
    check("one point: one line", pg.locator("#vplot path.curve").count() == 1)
    check("long name does not widen the panels", pg.evaluate("[...document.querySelectorAll('#sright,#stree')].every(e=>e.scrollWidth<=e.clientWidth+1)"))
    shot(pg, "results-no-speeds")
    # ---- improvement goal (saved for real), rounds table (server answer faked), run states
    pg.click("#smodes [data-mode=setup]"); scroll(pg, "#s-rounds")
    check("no goal yet: says so", "No improvement goal" in pg.inner_text("#s-rounds"))
    pg.click("[data-goal=edit]"); pg.click("[data-goal=save]"); time.sleep(0.3)
    check("goal needs a part that may change", vib()["goal"] is None and "part" in pg.inner_text("#toast"))
    pg.select_option("[data-g=metric]", "peak"); pg.fill("[data-g=target]", "15"); pg.press("[data-g=target]", "Tab")
    pg.check("[data-gpart=arm]"); pg.fill("[data-g=mass_pct]", "8"); pg.press("[data-g=mass_pct]", "Tab")
    scroll(pg, "#s-rounds"); shot(pg, "goal-edit")
    pg.click("[data-goal=save]"); saved(pg)
    g = vib()["goal"]
    check("goal saved", g and g["metric"] == "peak" and g["target"] == 15 and g["parts"] == ["arm"] and g["limits"]["mass_pct"] == 8 and g["limits"]["sf_min"] == 2 and g["max_rounds"] == 8, str(g))
    t = pg.inner_text("#s-rounds")
    check("goal shown in plain words", "Highest peak" in t and "15 µm" in t and "arm" in t and "mass +8%" in t and "same outer size" in t, t)
    n = pg.evaluate(f"{S}.study.runs[0].n")
    m = lambda o, kg: {"objective": o, "unit": "um", "mass_kg": kg}
    rounds = {"goal": g, "warnings": ["mate 1 slider counts as locked, which is stiffer than a real axis: real vibration may be worse than shown. Give it a stiffness."], "status": "improved", "user_ok": [{"text": "go to 9 rounds", "what": "max_rounds 8 -> 9"}],
        "design_rounds": {"used": 3, "max": 9, "left": 6}, "setup_changes": ["damping 0.02 -> 0.05"], "baseline": 1, "best": 2, "rounds": [
        {"n": 1, "note": "start", "verdict": "baseline", "violated": [], "metrics": m(41, 1.2), "versions": {}, "run": n - 1},
        {"n": 2, "note": "gantry ribs 4 -> 8 mm, and a much longer note that has to wrap over more than one line", "verdict": "improved", "violated": [], "user_ok": "yes, up to 15 percent heavier is fine", "metrics": m(22, 1.28), "versions": {}, "run": n},
        {"n": 3, "note": "solid gantry", "verdict": "rejected: mass 1.57 kg, +31% (limit +8%)", "violated": ["mass 1.57 kg, +31% (limit +8%)"], "metrics": m(18, 1.57), "versions": {}, "run": None},
        {"n": 4, "note": "thinner arm", "verdict": "guess-dependent: only better if the guessed stiffness is right", "violated": [], "metrics": m(35, 1.2), "versions": {}, "run": None,
         "guess": {"gain": 14.6, "ok": False, "target_ok": False, "worst": [-29.3, "all guessed values", 0.6, 62, 48, True], "ask": "5000 N/mm of support 'feet'", "solved": 2, "why": ""}}]}
    pg.route(f"**/api/sims/{SID}/rounds", lambda r: r.fulfill(json=rounds))
    pg.reload(); pg.wait_for_selector("#s-rounds table", timeout=60000); time.sleep(2)
    t = pg.inner_text("#s-rounds")
    check("design rounds and setup changes", "3 of 9 used" in t and "Setup changed since the start: damping 0.02 -> 0.05" in t, t)
    check("rounds table: values, change, best, verdict", "-46%" in t and "(best)" in t and "41 µm" in t, t)
    check("rejected round, its broken limit, the user's ok and the warning", "Rejected" in t and "Broke a limit: mass 1.57 kg, +31% (limit +8%)" in t and "up to 15 percent heavier" in t
          and "go to 9 rounds" in t and t.index("counts as locked") < t.index("Verdict") and pg.locator("#s-rounds tbody.rej").count() == 2, t)
    check("guess-dependent round: why, and the value that settles it", "Only better if the guessed stiffness is right: 14.6% better becomes 29.3% worse with all guessed values 40% lower (calculated)" in t
          and "Matters most: 5000 N/mm of support 'feet'. A datasheet or measured value can settle it" in t, t)
    pg.click("#s-rounds tbody[data-run] >> nth=0"); pg.wait_for_function(f"{S}.R && {S}.R.n==={n - 1}", timeout=40000)
    check("a round opens its run", True)
    scroll(pg, "#s-rounds"); shot(pg, "rounds")
    pg.unroute(f"**/api/sims/{SID}/rounds")

    def fake(status, error=None):
        def h(route):
            if route.request.method != "GET":
                return route.continue_()
            d = route.fetch().json()
            d["runs"][0].update(status=status, error=error)
            route.fulfill(json=d)
        pg.unroute(f"**/api/sims/{SID}"); pg.route(f"**/api/sims/{SID}", h); pg.reload(); time.sleep(4)
    fake("solving")
    pg.click("#smodes [data-mode=setup]")
    check("running state", "running" in pg.inner_text("#r-card").lower() and pg.is_visible("#cancelbtn")); shot(pg, "running")
    fake("failed", "CalculiX stopped: the stiffness matrix is singular (a body can move freely). Add a fixture or give the joint a stiffness.")
    pg.click(f"#runlist .runitem >> nth=0"); time.sleep(0.5); pg.click("#smodes [data-mode=setup]")
    check("failed run is explained", "failed" in pg.inner_text("#r-card") and "singular" in pg.inner_text("#r-card")); shot(pg, "failed")
    pg.unroute(f"**/api/sims/{SID}")
    # ---- geometry changed: anchors lost
    build("head", "Box(30, 18, 12, align=(Align.CENTER, Align.CENTER, Align.MIN))")
    pg.reload(); pg.wait_for_function(f"window.__sim && {S}.bodies.length===3", timeout=60000); time.sleep(3)
    pg.click("#smodes [data-mode=setup]"); pg.evaluate("window.__sim.nav.setView('iso')"); scroll(pg, "#s-load"); time.sleep(1)
    badges = pg.locator("#stree .badge.weak, #stree .badge.lost").count()
    check("changed geometry is flagged on loads and points", badges >= 1 and "pick" in pg.inner_text("#r-card").lower(), f"{badges} {pg.inner_text('#r-card')[:300]}")
    shot(pg, "lost-faces")


def big(pg):
    """60 bodies and a slider mate of the user's example project: setup only, nothing is solved."""
    try:
        inst = api("/api/projects/desktop-cnc/assembly")["instances"]
        mates = api("/api/projects/desktop-cnc/mates"); mates = mates.get("mates", mates) if isinstance(mates, dict) else mates
    except Exception:
        return print("SKIP 60 bodies: no desktop-cnc project")
    by = {i["id"]: i for i in inst}
    first = [x for mt in mates if mt["type"] == "slider" for x in (mt["a"]["instance"], mt["b"]["instance"])]
    ids = list(dict.fromkeys(first + [i for i in by]))[:60]
    bodies = [{"id": f"b{k + 1}", "part": by[i]["part"], "version": "latest", "instance": i, "material": {"key": "PLA"}} for k, i in enumerate(ids)]
    sid = api("/api/projects/desktop-cnc/sims", "POST", {"name": "UI check: a vibration study with a very long name, 60 bodies", "type": "vibration", "config": {"bodies": bodies, "bcs": []}})["id"]
    try:
        pg.goto("about:blank"); pg.goto(f"{BASE}/sim.html#/desktop-cnc/{sid}")
        pg.wait_for_function(f"window.__sim && {S}.bodies.length===60", timeout=240000); time.sleep(2)
        check("60 bodies: setup renders, panels do not scroll sideways", pg.evaluate("[...document.querySelectorAll('#sright,#stree')].every(e=>e.scrollWidth<=e.clientWidth+1)"))
        sel = pg.locator("#s-conn [data-mate]")
        check("moving mates are listed, locked by default", sel.count() >= 1 and sel.first.input_value() == "locked", str(sel.count()))
        mid = sel.first.get_attribute("data-mate")
        sel.first.select_option("spring"); time.sleep(0.5)
        pg.fill(f"[data-k='joints.{mid}.drive']", "8000"); pg.press(f"[data-k='joints.{mid}.drive']", "Tab")
        pg.wait_for_function(f"!{S}.dirty && !{S}.saving", timeout=240000); time.sleep(3)
        st = api(f"/api/sims/{sid}")
        check("joint stiffness saved as a spring joint", st["mates_cfg"].get(mid) == "spring" and st["vib"]["joints"].get(mid, {}).get("drive") == 8000, str((st["mates_cfg"], st["vib"]["joints"])))
        scroll(pg, "#s-conn"); shot(pg, "60-bodies-joints")
    finally:
        api(f"/api/sims/{sid}", "DELETE")


SID = make_project()
try:
    with sync_playwright() as p:
        b = p.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = b.new_page(viewport={"width": 1500, "height": 900})
        pg.on("pageerror", lambda e: errs.append("PAGEERR " + str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        pg.add_init_script(OK_DIALOGS)
        try:
            main(pg); big(pg)
        except Exception:
            pg.screenshot(path=str(tmp / "crash.png")); print("crash screenshot:", tmp / "crash.png")
            raise
        finally:
            b.close()
finally:
    try:
        clad("delete", NAME, "--yes")
    except Exception as ex:
        print("could not delete the test project", ex)
shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, str(errs[:5]))
print(sum(res), "/", len(res), "passed")
sys.exit(0 if all(res) else 1)
