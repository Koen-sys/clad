"""Edge cases of the generative window (contract 19): result without a check, failed and cancelled runs, lost anchors, library parts,
several parts, login required, a 200k-triangle shape. Run after tests/browser_gen.py on the same test server (it rebuilds the part).

  CLAD_URL=http://127.0.0.1:8835 CLAD_DATA=<test data dir> tests/pw.sh tests/browser_gen_edges.py [project-slug]"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8835")
assert not BASE.endswith(":8801"), "never run this against the live app"
assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
SLUG = sys.argv[1] if len(sys.argv) > 1 else "gen-demo"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screens"


OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env={**os.environ, "CLAD_URL": BASE}, check=True,
                          capture_output=True, text=True).stdout


results, errs = [], []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)


def wait_run(sid, n, states=("done", "failed", "cancelled"), timeout=400):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = next((x for x in api(f"/api/gens/{sid}/runs") if x["n"] == n), {"status": "not started"})
        if r["status"] in states:
            return r
        time.sleep(1)
    raise TimeoutError(f"run {n}: {r['status']}")


sid = api(f"/api/projects/{SLUG}/gens")[-1]["id"]
api(f"/api/gens/{sid}", "PATCH", {"settings": {"target": {"mode": "fraction", "fraction": 0.4}}})      # an aborted earlier run may have left 5 %
base_cfg = api(f"/api/gens/{sid}")["config"]

with sync_playwright() as p:
    b = p.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 900})

    def open_window(context=ctx):
        w = context.new_page()
        w.on("pageerror", lambda e: errs.append(f"PAGEERR {e}"))
        w.add_init_script(OK_DIALOGS)
        w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
        return w

    # a finished run without a stress check still shows its shape
    w = ctx.new_page()
    w.on("pageerror", lambda e: errs.append(f"PAGEERR {e}"))
    w.route("**/runs/*/results", lambda r: r.fulfill(status=404, content_type="application/json", body='{"detail":"results are gone"}'))
    w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
    w.wait_for_function("window.__gen && window.__gen.S.design", timeout=60000)
    w.click("#smodes [data-mode=result]")            # opens the last finished run when a later one failed or was cancelled
    w.wait_for_function("window.__gen.S.mode==='result' && window.__gen.shapeGroup.children.length", timeout=60000)
    time.sleep(1)
    check("no check result: the STL shape is shown, no legend", not w.is_visible("#slegend") and "No stress check" in w.inner_text("#r-card")
          and w.is_visible("a.dlbtn"), w.inner_text("#r-card"))
    w.screenshot(path=str(OUT / "gen-no-check.png"))
    w.close()

    # a failed run: everything solid needs more than the volume target
    api(f"/api/gens/{sid}", "PATCH", {"settings": {"target": {"mode": "fraction", "fraction": 0.05}}})
    w = open_window()
    w.wait_for_function("window.__gen && window.__gen.S.design", timeout=40000)
    w.click("#smodes [data-mode=setup]")
    w.wait_for_function("!document.querySelector('#runbtn').disabled", timeout=20000)
    old = api(f"/api/gens/{sid}/runs")
    n = (old[0]["n"] if old else 0) + 1
    w.click("#runbtn")
    wait_run(sid, n, timeout=120)
    w.wait_for_function(f"document.querySelector('#r-card h3').textContent.includes('#{n}') && document.querySelector('#r-card .errbox')", timeout=30000)
    run = api(f"/api/gens/{sid}/runs")[0]
    check("failed run: error and log shown", run["status"] == "failed" and run["error"] in w.inner_text("#r-card") and w.is_visible("#r-log"),
          f"{run} / {w.inner_text('#r-card')}")
    print("     error:", run["error"])
    w.screenshot(path=str(OUT / "gen-failed.png"))

    # cancel a running run
    api(f"/api/gens/{sid}", "PATCH", {"settings": base_cfg["settings"]})
    w.evaluate("dispatchEvent(new Event('focus'))")
    w.click("#smodes [data-mode=setup]")
    time.sleep(1)
    w.click("#runbtn")
    w.wait_for_function("window.__gen.S.mode==='live' && window.__gen.S.live?.progress?.iteration>=3 && window.__gen.shapeGroup.children.length",
                        timeout=120000)
    w.click("#cancelbtn")
    w.wait_for_function("window.__gen.S.mode==='result' && window.__gen.S.view?.run.status==='cancelled'", timeout=60000)
    time.sleep(0.8)
    check("cancelled run: said so, last shape shown unchecked, no STL", "cancelled" in w.inner_text("#r-card").lower()
          and w.locator("a.dlbtn").count() == 0 and w.evaluate("window.__gen.shapeGroup.children.length") == 1, w.inner_text("#r-card"))
    w.screenshot(path=str(OUT / "gen-cancelled.png"))
    n = w.locator("#runlist .runitem").count()
    w.locator("#runlist .runitem .del").first.click()
    w.wait_for_function(f"document.querySelectorAll('#runlist .runitem').length==={n - 1}", timeout=20000)
    check("delete a run from the list", len(api(f"/api/gens/{sid}/runs")) == n - 1)

    # a 200k-triangle result: typed arrays only, timing of the parts that run per interaction
    t = w.evaluate("""(()=>{const g=window.__gen, S=g.S, N=317, V=N*N, T=2*(N-1)*(N-1);
        const pos=new Float32Array(V*3), disp=new Float32Array(V*3), vm=new Float32Array(V), um=new Float32Array(V), idx=new Uint32Array(T*3);
        for(let j=0;j<N;j++) for(let i=0;i<N;i++){const v=j*N+i; pos[v*3]=i*50/N; pos[v*3+1]=j*30/N-15; pos[v*3+2]=10+5*Math.sin(i/20)*Math.cos(j/20);
          vm[v]=i; um[v]=j; disp[v*3+2]=j/N;}
        let o=0; for(let j=0;j<N-1;j++) for(let i=0;i<N-1;i++){const a=j*N+i; idx.set([a,a+1,a+N+1,a,a+N+1,a+N],o); o+=6;}
        const c={pos,disp,vm,um,idx,V,T,range:{vm:[0,N-1],um:[0,V-1]}};
        g.setMode('setup'); S.view={run:{n:0,status:'done',summary:{cases:[{name:'big'}]}},note:''};
        S.R={n:0,summary:{cases:[{name:'big'}]},cases:new Map([[0,c]])}; S.resCase=0; S.view.run.summary=null; S.view.run.status='cancelled';
        g.setMode('result');
        let t0=performance.now(); g.buildResult(); const build=performance.now()-t0;
        t0=performance.now(); for(let k=0;k<10;k++) g.applyResult(); const apply=(performance.now()-t0)/10;
        g.renderer.render(g.scene,g.camera); const gl=g.renderer.getContext(), px=new Uint8Array(4);
        t0=performance.now(); for(let k=0;k<5;k++){g.renderer.render(g.scene,g.camera); gl.readPixels(0,0,1,1,gl.RGBA,gl.UNSIGNED_BYTE,px);} const frame=(performance.now()-t0)/5;
        return {T, build:Math.round(build), apply:Math.round(apply), frame:Math.round(frame), calls:g.renderer.info.render.calls}})()""")
    print("     200k:", t)
    check("200k triangles: one mesh, deform/recolour under 200 ms", t["T"] >= 190000 and t["apply"] < 200, str(t))
    w.close()

    # a target no shape can reach: the note about the full design space sits right under the safety factor
    api(f"/api/gens/{sid}", "PATCH", {"settings": {**base_cfg["settings"], "safety_factor": 40}})
    old = api(f"/api/gens/{sid}/runs")
    nr = (old[0]["n"] if old else 0) + 1
    api(f"/api/gens/{sid}/run", "POST")
    run = wait_run(sid, nr)
    s = run["status"] == "done" and api(f"/api/gens/{sid}/runs/{nr}")["summary"]
    print("     unreachable target:", s and {k: s.get(k) for k in ("safety_factor", "full_design_safety_factor", "method")},
          s and [(x["volume_fraction"], x["safety_factor"], x.get("method")) for x in s["laps"]])
    w = open_window()
    w.wait_for_function("window.__gen && window.__gen.S.R", timeout=60000)
    time.sleep(1)
    order = w.evaluate("""(()=>{const c=document.querySelector('#r-card'), e=c.querySelector('.flag.weak');
        return e && {prev: e.previousElementSibling.textContent, next: e.nextElementSibling.tagName, count: c.textContent.split('Even the full design space').length-1}})()""")
    check("full design too weak: said once, directly under the safety factor",
          bool(order) and "not met" in order["prev"] and order["next"] == "TABLE" and order["count"] == 1, f"{order} {s and s.get('full_design_note')}")
    w.screenshot(path=str(OUT / "gen-too-weak.png"))
    w.close()

    # cavities and laps checked with different methods (the run's summary is altered in the browser)
    def altered(route):
        data = route.fetch().json()
        summ = data["summary"]
        summ["cavities"] = {"count": 2, "volume_mm3": 3.5}
        summ["laps"] = [{**summ["laps"][0], "lap": 1, "method": "voxel"}, {**summ["laps"][0], "lap": 2, "method": "ccx"}]
        route.fulfill(json=data)

    w = ctx.new_page()
    w.on("pageerror", lambda e: errs.append(f"PAGEERR {e}"))
    w.route(f"**/api/gens/{sid}/runs/{nr}", altered)
    w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
    w.wait_for_function("window.__gen && window.__gen.S.R", timeout=60000)
    w.wait_for_timeout(800)
    card = w.inner_text("#r-card")
    check("closed cavities: one line; laps name their method when they differ",
          card.count("closed cavit") == 1 and "2 closed cavities" in card and w.locator("#r-card .lapm").count() == 2, card)
    w.close()
    api(f"/api/gens/{sid}", "PATCH", {"settings": base_cfg["settings"]})

    # lost anchors after a rebuild: no wall hole any more
    src = (ROOT / "examples" / "bracket.py").read_text()
    changed = src.replace("            Circle(hole_d / 2)\n    extrude(amount=thickness, mode=Mode.SUBTRACT)\n", "            Circle(hole_d / 2)\n")
    assert changed != src
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "part.py"
        f.write_text(changed)
        clad("build", SLUG, str(f), "--part", SLUG, "-m", "no wall hole")
    w = open_window()
    w.wait_for_function("window.__gen && window.__gen.S.design", timeout=40000)
    w.click("#smodes [data-mode=setup]")
    w.click("#suplist .hd")
    time.sleep(1)
    st = api(f"/api/gens/{sid}")
    flag = st["config"]["supports"][0]["status"]
    check("changed geometry: support flagged 'pick again', Run disabled", flag in ("weak", "lost") and "Pick again" in w.inner_text("#suplist")
          and w.is_disabled("#runbtn") and w.locator("#suplist .badge").count() == 1, f"{flag} {w.inner_text('#suplist')}")
    w.screenshot(path=str(OUT / "gen-pick-again.png"))
    w.close()
    clad("build", SLUG, str(ROOT / "examples" / "bracket.py"), "--part", SLUG, "-m", "bracket again")

    # a region taken from another part, a pressure load, a mass target, print direction, duplicate
    if not any(x["slug"] == "spacer" for x in api(f"/api/projects/{SLUG}/parts")):
        clad("part", "new", SLUG, "Spacer")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "part.py"
        f.write_text("from build123d import *\npart = Pos(25, 0, 14) * Box(8, 8, 8)\n")
        clad("build", SLUG, str(f), "--part", "spacer", "-m", "block")
    w = open_window()
    w.wait_for_function("window.__gen && window.__gen.S.design", timeout=40000)
    w.click("#smodes [data-mode=setup]")
    drawn = w.evaluate("window.__gen.regionGroup.children.length")
    w.click("#addkeepout")
    w.select_option("#regionlist .bitem.on [data-f=source]", "part")
    w.select_option("#regionlist .bitem.on [data-f=part]", "spacer")
    w.wait_for_function(f"window.__gen.regionGroup.children.length > {drawn}", timeout=20000)
    w.click("#casebox [data-load=pressure]")
    w.select_option("[data-s=mode]", "mass")
    w.select_option("[data-s=print_dir]", "+Z")
    w.wait_for_function("!window.__gen.S.dirty && !window.__gen.S.saving", timeout=20000)
    cfg = api(f"/api/gens/{sid}")["config"]
    region = cfg["regions"][-1]
    check("keep-out from another part, pressure, mass target and print direction are stored",
          region["source"] == "part" and region["part"] == "spacer" and cfg["cases"][0]["loads"][-1]["kind"] == "pressure"
          and cfg["settings"]["target"]["mode"] == "mass" and cfg["settings"]["target"]["mass_g"] > 0
          and cfg["settings"]["print_dir"] == "+Z", json.dumps(cfg))
    w.evaluate("window.__gen.nav.setView('iso'); window.__gen.nav.fit()")
    time.sleep(1.2)
    w.screenshot(path=str(OUT / "gen-region-part.png"))
    w.locator("#regionlist .bitem").last.locator("[data-act=del]").click()
    w.locator("#loadlist .bitem", has=w.locator(".sw.pressure")).locator("[data-act=del]").click()
    w.select_option("[data-s=mode]", "fraction")
    w.select_option("[data-s=print_dir]", "")
    w.wait_for_function("!window.__gen.S.dirty && !window.__gen.S.saving", timeout=20000)
    n = len(api(f"/api/projects/{SLUG}/gens"))
    w.click("#sdup")
    w.wait_for_function(f"window.__gen && window.__gen.S.sid !== {sid} && window.__gen.S.design", timeout=40000)
    check("duplicate opens the copy", len(api(f"/api/projects/{SLUG}/gens")) == n + 1)
    w.click("#sdel")
    w.wait_for_timeout(1500)
    check("delete a study", len(api(f"/api/projects/{SLUG}/gens")) == n)
    w.close()

    # login required: a session cookie that is not valid
    other = b.new_context(viewport={"width": 1500, "height": 900})
    other.add_cookies([{"name": "clad_session", "value": "not-a-session", "url": BASE}])
    w = open_window(other)
    w.wait_for_selector("#login-ov:not([hidden])", timeout=20000)
    check("login required: overlay with a link", w.is_visible("#loginlink"))
    other.close()

    # several parts, and no section for library parts
    if not any(x["slug"] == "spacer" for x in api(f"/api/projects/{SLUG}/parts")):
        clad("part", "new", SLUG, "Spacer")
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(f"PAGEERR {e}"))
    pg.goto(f"{BASE}/#/{SLUG}/part/{SLUG}")
    pg.wait_for_selector("#gensec-part .simrow", timeout=30000)
    check("several parts: the design part lists its study", pg.locator("#gensec-part .simrow").count() >= 1)
    pg.goto(f"{BASE}/#/{SLUG}/part/spacer")
    time.sleep(3)
    check("another part: its own empty list", pg.locator("#gensec-part .simrow").count() == 0, pg.inner_text("#lp-part"))

    def as_library(route):
        data = route.fetch().json()
        for x in data:
            x["kind"] = "library"
        route.fulfill(json=data)

    pg.route(f"**/api/projects/{SLUG}/parts", as_library)
    pg.evaluate("dispatchEvent(new Event('focus'))")
    pg.wait_for_timeout(2500)            # not time.sleep: the route handler above runs inside Playwright calls
    check("library part: no Generative design section", pg.locator("#gensec-part").count() == 0)
    b.close()

check("no page errors", not errs, "\n".join(errs[:10]))
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
