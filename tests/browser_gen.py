"""Browser flow of generative design (contract 19, section 11 "Browser"): create from Part view, pick faces with real clicks, two load
cases, run with live preview, result, STL download, reopen. Needs a running test server with a project built from examples/bracket.py.

  CLAD_URL=http://127.0.0.1:8835 CLAD_DATA=<test data dir> tests/pw.sh tests/browser_gen.py [project-slug]    (see tests/pw.sh)

The project must be fresh (one part, no study): the last step adds a second part and verifies it.

Screenshots go to docs/screens/gen-*.png. Never point it at the live server."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import struct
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
ROOT = Path(__file__).resolve().parent.parent


OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def clad(*args):
    return subprocess.run([str(ROOT / "bin" / "clad"), *args], env={**os.environ, "CLAD_URL": BASE}, check=True, capture_output=True, text=True).stdout
SLUG = sys.argv[1] if len(sys.argv) > 1 else "gen-demo"
OUT = Path(__file__).resolve().parent.parent / "docs" / "screens"
OUT.mkdir(parents=True, exist_ok=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)


errs = []


def watch(page, who):
    page.on("pageerror", lambda e: errs.append(f"{who} PAGEERR {e}"))
    page.on("console", lambda m: errs.append(f"{who} {m.text}") if m.type == "error" else None)
    page.add_init_script(OK_DIALOGS)


with sync_playwright() as p:
    b = p.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 900}, accept_downloads=True)
    pg = ctx.new_page()
    watch(pg, "APP")
    pg.goto(f"{BASE}/#/{SLUG}")
    pg.wait_for_selector("#gensec-part .simnew", timeout=30000)
    check("Generative design section in Part view", "Generative design" in pg.inner_text("#gensec-part h3").title()
          or "GENERATIVE" in pg.inner_text("#gensec-part h3").upper())
    time.sleep(3.5)
    check("it sits under Simulations", pg.evaluate("document.querySelector('#simsec-part')?.nextElementSibling?.id") == "gensec-part")
    pg.screenshot(path=str(OUT / "gen-partview.png"))
    with ctx.expect_page() as pi:
        pg.click("#gensec-part .simnew")
    w = pi.value
    watch(w, "GEN")
    w.set_viewport_size({"width": 1500, "height": 900})
    w.wait_for_function("window.__gen && window.__gen.S.design && window.__gen.S.study", timeout=40000)
    time.sleep(1)
    sid = int(w.url.split("/")[-1])
    check("window opened", sid > 0, w.url)
    check("Run disabled while the study has problems", w.is_disabled("#runbtn") and w.locator("#r-card li").count() >= 2, w.inner_text("#r-card"))

    def saved():
        w.wait_for_function("!window.__gen.S.dirty && !window.__gen.S.saving", timeout=20000)

    def active_faces():
        return w.evaluate("(()=>{const S=window.__gen.S, c=S.cfg; const all=[...c.regions,...c.supports,...c.cases.flatMap(x=>x.loads)];"
                          "return all.find(x=>x.id===S.active)?.face_ids||null})()")

    def pick(fid):                       # a real click on the canvas
        for view in ("iso", "top", "left", "right", "front", "back", "bottom"):
            w.evaluate(f"window.__gen.nav.setView('{view}')")
            time.sleep(0.7)
            pt = w.evaluate("f=>window.__gen.pixelOfFace(f)", fid)
            if pt:
                w.mouse.click(pt[0], pt[1])
                time.sleep(0.25)
                if fid in (active_faces() or []):
                    return True
        return False

    w.select_option("[data-s=quality]", "draft")
    w.fill("[data-s=fraction]", "40")
    w.click("#addsup")
    check("pick the wall hole", pick(5))
    check("pick the wall face", pick(7))
    w.click("#casebox [data-load=force]")
    w.fill("#loadlist [data-f=magnitude]", "60")
    w.select_option("#loadlist [data-f=dirmode]", "vector")
    check("pick the shelf face", pick(6))
    w.click("#casetabs [data-add]")
    w.click("#casebox [data-load=force]")
    w.fill("#loadlist [data-f=magnitude]", "20")
    w.select_option("#loadlist [data-f=dirmode]", "vector")
    for i, v in enumerate(("0", "1", "0")):
        w.fill(f"#loadlist [data-f=vec{i}]", v)
    check("pick the end face for case 2", pick(8))
    w.click("#addkeep")
    w.fill("#regionlist [data-f=thickness]", "2")
    check("pick a screw hole to keep", pick(10))
    check("pick the other screw hole", pick(11))
    w.click("#addkeepout")
    w.fill("#regionlist .bitem.on [data-f=clearance]", "1")
    check("pick a hole for the keep-out", pick(10))
    check("pick the second hole for the keep-out", pick(11))
    saved()
    time.sleep(0.5)
    cfg = api(f"/api/gens/{sid}")["config"]
    check("autosaved: faces and values on the server",
          cfg["supports"][0]["face_ids"] == [5, 7] and [c["loads"][0]["face_ids"] for c in cfg["cases"]] == [[6], [8]]
          and cfg["cases"][1]["loads"][0]["dir"]["vec"] == [0, 1, 0] and cfg["settings"]["quality"] == "draft"
          and abs(cfg["settings"]["target"]["fraction"] - 0.4) < 1e-9 and [r["kind"] for r in cfg["regions"]] == ["keep", "keepout"],
          json.dumps(cfg))
    check("regions are drawn", w.evaluate("window.__gen.regionGroup.children.length") >= 4)

    # torque, mass and own weight: glyphs, then remove the two extra loads again
    w.click("#casebox [data-load=torque]")
    check("pick a face for the torque", pick(8))
    w.click("#casebox [data-load=mass]")
    check("pick a face for the mass", pick(6))
    for i, v in enumerate(("30", "0", "25")):
        w.fill(f"#loadlist .bitem.on [data-f=point{i}]", v)
    w.check("#casebox [data-own]")
    saved()
    time.sleep(0.5)
    cfg = api(f"/api/gens/{sid}")["config"]
    check("torque, mass and own weight stored", [l["kind"] for l in cfg["cases"][1]["loads"]] == ["force", "torque", "mass", "weight"]
          and cfg["cases"][1]["loads"][2]["point"] == [30, 0, 25], json.dumps(cfg["cases"][1]))
    w.evaluate("window.__gen.nav.setView('iso'); window.__gen.nav.fit()")
    time.sleep(1.2)
    w.screenshot(path=str(OUT / "gen-setup-loads.png"))
    for _ in range(2):
        w.locator("#loadlist .bitem", has=w.locator(".sw.torque, .sw.mass")).first.locator("[data-act=del]").click()
    w.uncheck("#casebox [data-own]")
    w.click("#casetabs [data-i='0']")
    w.click("#loadlist .bitem .hd")
    saved()
    time.sleep(0.8)
    w.screenshot(path=str(OUT / "gen-setup.png"))
    w.keyboard.press("Escape")

    w.wait_for_function("!document.querySelector('#runbtn').disabled", timeout=20000)
    check("Run enabled when ready", True, w.inner_text("#r-card"))
    w.click("#runbtn")
    w.wait_for_function("window.__gen.S.mode==='live'", timeout=20000)
    check("live view with Cancel", w.is_visible("#cancelbtn") and not w.is_visible("#runbtn"))
    try:
        w.wait_for_function("window.__gen.shapeGroup.children.length && window.__gen.S.live?.progress?.iteration>=12", timeout=240000)
        check("live preview mesh during the run", True)
        time.sleep(0.5)
        w.screenshot(path=str(OUT / "gen-live.png"))
        check("progress card: stage, iteration, curve", "Iteration" in w.inner_text("#r-card") and w.locator("#r-card .curve").count() == 1,
              w.inner_text("#r-card"))
        w.close()                                       # reopen mid-run
        w = ctx.new_page()
        watch(w, "REOPEN")
        w.set_viewport_size({"width": 1500, "height": 900})
        w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
        w.wait_for_function("window.__gen && window.__gen.S.design", timeout=40000)
        state = api(f"/api/gens/{sid}/runs/1")["status"]
        if state not in ("done", "failed", "cancelled"):
            w.wait_for_function("window.__gen.S.mode==='live' && window.__gen.shapeGroup.children.length", timeout=30000)
            check("reopened mid-run: live again with a preview", True)
        else:
            print("SKIP reopen mid-run: the run had already finished")
    except Exception as e:
        check("live preview", False, f"{e} {api(f'/api/gens/{sid}/runs/1')}")
    w.wait_for_function("window.__gen.S.mode==='result' && window.__gen.S.view", timeout=420000)
    run = api(f"/api/gens/{sid}/runs/1")
    check("run finished", run["status"] == "done", f"{run['status']} {run['error']}")
    time.sleep(1.5)
    w.screenshot(path=str(OUT / "gen-result.png"))
    if run["status"] == "done":
        s = run["summary"]
        print("     summary:", {k: s.get(k) for k in ("mass_g", "saving_pct", "safety_factor", "method", "approximate", "cells", "timings")},
              "laps", len(s.get("laps", [])))
        card = w.inner_text("#r-card")
        check("result card: mass, safety factor per case, method, Download STL",
              "lighter" in card and "Load case 1" in card and "Load case 2" in card and "Download STL" in card
              and ("approximate" in card) == bool(s["approximate"]), card)
        check("check line matches the method", ("CalculiX" in card and "approximate" not in card) if s["method"] == "ccx"
              else ("Voxel FEA" in card and "approximate" in card), f"{s['method']} {card}")
        check("legend and min/max markers", w.is_visible("#slegend") and w.locator("#smarks div").count() == 2)
        w.select_option("#sfield", "disp")
        w.select_option("#scase", "1")
        time.sleep(0.8)
        w.evaluate("(()=>{const e=document.querySelector('#sscale');e.value=60;e.dispatchEvent(new Event('input'))})()")
        time.sleep(0.8)
        check("deform slider moves the shape", w.inner_text("#sscalev").startswith("x"), w.inner_text("#sscalev"))
        w.screenshot(path=str(OUT / "gen-result-disp.png"))
        hit = w.evaluate("window.__gen.pixelOfShape()")
        w.mouse.click(hit[0], hit[1])
        time.sleep(0.4)
        check("probe shows values", w.is_visible("#sprobe") and "MPa" in w.inner_text("#sprobe"))
        w.click("#sghost")
        time.sleep(0.3)
        check("outline toggle", w.evaluate("window.__gen.ghostGroup.visible") is False)
        w.click("#sghost")
        with w.expect_download() as dl:
            w.click("a.dlbtn")
        path = Path(dl.value.path())
        data = path.read_bytes()
        tris = struct.unpack("<I", data[80:84])[0]
        check("STL download", dl.value.suggested_filename.endswith(".stl") and len(data) == 84 + 50 * tris and tris > 100,
              f"{dl.value.suggested_filename} {len(data)} {tris}")
        print(f"     {tris} triangles")
    w.click("#smodes [data-mode=setup]")
    time.sleep(0.5)
    check("back to setup", w.evaluate("window.__gen.S.mode") == "setup" and w.is_visible("#runbtn"))
    w.close()
    w = ctx.new_page()
    watch(w, "REOPEN2")
    w.set_viewport_size({"width": 1500, "height": 900})
    w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
    w.wait_for_function("window.__gen && window.__gen.S.design && window.__gen.S.mode==='result' && window.__gen.S.R", timeout=60000)
    check("reopen shows the last result", True)

    pg.bring_to_front()
    pg.evaluate("dispatchEvent(new Event('focus'))")
    time.sleep(2)
    row = pg.inner_text("#gensec-part .simlist")
    check("Part view lists the study with status and safety factor", "run 1 done" in row and "SF" in row, row)

    # verify: a re-modelled part (a slot through the shelf) checked with the same supports and loads, started outside the window
    w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
    w.wait_for_function("window.__gen && window.__gen.S.R", timeout=60000)
    clad("part", "new", SLUG, "Remodel")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "part.py"
        f.write_text((ROOT / "examples" / "bracket.py").read_text() + "\npart = part - Pos(24, 0, 2) * Box(12, 10, 10)\n")
        clad("build", SLUG, str(f), "--part", "remodel", "-m", "slot")
    for width in (1280, 1500, 1600):
        w.set_viewport_size({"width": width, "height": 900})
        time.sleep(0.4)
        check(f"result toolbar on one line at {width} px", w.evaluate("document.querySelector('#stoolbar').offsetHeight") < 60)
    w.set_viewport_size({"width": 1280, "height": 850})
    v = api(f"/api/gens/{sid}/verify", "POST", {"part": "remodel"})
    w.evaluate("dispatchEvent(new Event('focus'))")
    w.wait_for_selector("#smodes [data-mode=live]:not([hidden])", timeout=20000)
    w.click("#smodes [data-mode=live]")
    text = w.inner_text("#r-card")
    state = api(f"/api/gens/{sid}/runs/{v['n']}")["status"]
    if state not in ("done", "failed", "cancelled"):
        check("live card of a verify run: checking, no iterations", ("Checking" in text or "Queued" in text) and "Iteration" not in text, text)
        check("live toolbar on one line at 1280 px", w.evaluate("document.querySelector('#stoolbar').offsetHeight") < 60)
        w.click("#smodes [data-mode=result]")
        w.wait_for_function("window.__gen.S.mode==='result'", timeout=30000)
        time.sleep(0.5)
        check("result view during a live run: toolbar on one line at 1280 px", w.evaluate("document.querySelector('#stoolbar').offsetHeight") < 60)
    else:
        print("SKIP live verify checks: the run had already finished")
    t0 = time.time()
    while api(f"/api/gens/{sid}/runs/{v['n']}")["status"] not in ("done", "failed", "cancelled") and time.time() - t0 < 300:
        time.sleep(1)
    run = api(f"/api/gens/{sid}/runs/{v['n']}")
    check("verify run finished", run["status"] == "done", f"{run['status']} {run['error']}")
    w.close()
    w = ctx.new_page()
    watch(w, "REOPEN3")
    w.set_viewport_size({"width": 1500, "height": 900})
    w.goto(f"{BASE}/gen.html#/{SLUG}/{sid}")
    w.wait_for_function("window.__gen && window.__gen.S.mode==='result' && window.__gen.S.R", timeout=60000)
    check("reopening shows the design result, not the verify run", w.evaluate("window.__gen.S.run") == 1, w.inner_text("#r-card"))
    row = w.inner_text(f"#runlist .runitem[data-n='{v['n']}']")
    check("run list names the verified part", "verify" in row and "Remodel" in row, row)
    w.click(f"#runlist .runitem[data-n='{v['n']}']")
    w.wait_for_function(f"window.__gen.S.run==={v['n']} && window.__gen.S.R", timeout=60000)
    time.sleep(1.2)
    s, card = run["summary"] or {}, w.inner_text("#r-card")
    print("     verify:", {k: s.get(k) for k in ("mass_g", "safety_factor", "method", "design_run", "timings")})
    check("verify card compares with the generated shape", "VERIFY RUN" in card.upper() and "Against the generated shape".upper() in card.upper()
          and "Generated, run #1" in card and ("different methods" in card) == (s["design_run"]["method"] != s["method"])
          and "Iterations" not in card, card)
    w.screenshot(path=str(OUT / "gen-verify.png"))

    n = len(errs)
    w.goto(f"{BASE}/gen.html#/{SLUG}/99999")
    w.wait_for_selector("#sbanner:not([hidden])", timeout=20000)
    check("unknown study: clear message, Run disabled", "does not exist" in w.inner_text("#sbanner") and w.is_disabled("#runbtn"))
    del errs[n:]                                        # the expected 404 in the console
    b.close()

real = [e for e in errs if "favicon" not in e and not (e.startswith("APP ") and "401" in e)]     # the app asks who is logged in
check("no page errors", not real, "\n".join(real[:10]))
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
