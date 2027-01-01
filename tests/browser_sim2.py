import tmproot  # noqa: F401  (temp files are removed on exit)
import json, sys, time, urllib.request
from playwright.sync_api import sync_playwright
BASE = "http://127.0.0.1:8826"; OUT = "/home/adminusr/clad/docs/screens"
scheme = sys.argv[1] if len(sys.argv) > 1 else "dark"
D = json.load(open("/tmp/claude-1000/s/686898635786/scratchpad/demo.json")); SLUG = D["slug"]
OK_DIALOGS = "new MutationObserver(() => document.querySelector('dialog.cdlg [data-ok]')?.click()).observe(document, {childList: true, subtree: true})"      # answers Clad's own questions with OK


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r))
res = []
def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""))
errs = []
with sync_playwright() as p:
    b = p.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1500, "height": 850}, color_scheme=scheme)
    ctx.add_init_script(OK_DIALOGS)
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append("PAGEERR " + str(e)))
    pg.goto(BASE + f"/#/{SLUG}"); pg.wait_for_selector("#simsec-asm .simnew", timeout=30000)
    check("Simulate assembly button", "assembly" in pg.inner_text("#simsec-asm .simnew").lower(), pg.inner_text("#simsec-asm .simnew"))
    with ctx.expect_page() as pi:
        pg.click("#simsec-asm .simnew")
    sw = pi.value
    sw.on("console", lambda m: errs.append("SIM " + m.text) if m.type == "error" else None)
    sw.on("pageerror", lambda e: errs.append("SIMPAGEERR " + str(e)))
    sw.set_viewport_size({"width": 1500, "height": 850})
    sw.wait_for_function("window.__sim && window.__sim.S.bodies.length===3", timeout=40000); time.sleep(1.5)
    sid = int(sw.url.split("/")[-1]); check("sim window opened with 3 bodies", sid > 0, sw.url)
    check("body list shows the instances", sw.locator("#bodybox .brow").count() == 3, sw.inner_text("#bodybox")[:200])
    check("contacts section lists 3 contacts", sw.locator("#contactbox .crow").count() == 3, sw.inner_text("#contactbox")[:200])
    sw.hover("#contactbox .crow >> nth=1"); time.sleep(0.4)
    check("hover highlights the contact faces", sw.evaluate("window.__sim.scene.children.some(c=>c.isGroup&&c.children.length===2&&c.children[0].material&&c.children[0].material.color&&c.children[0].material.color.getHex()===0x06b6d4)"))
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-asm-setup.png")
    sw.mouse.move(700, 100)
    def pick(body, fid):
        for view in ("iso", "left", "right", "top", "front", "back"):
            sw.evaluate(f"window.__sim.nav.setView('{view}')"); time.sleep(0.9)
            pt = sw.evaluate("([f,b])=>window.__sim.pixelOfFace(f,b)", [fid, body])
            if pt:
                n0 = sw.evaluate("window.__sim.S.cfg.bcs.reduce((a,x)=>a+x.face_ids.length,0)")
                sw.mouse.click(pt[0], pt[1]); time.sleep(0.25)
                if sw.evaluate("window.__sim.S.cfg.bcs.reduce((a,x)=>a+x.face_ids.length,0)") != n0: return True
        return False
    sw.click("#addfix"); time.sleep(0.2)
    check("picked the fixture face on the plate", pick(0, D["wall"]))
    sw.click("#addforce"); time.sleep(0.2)
    sw.fill("[data-f=magnitude]", "30")
    check("picked the load face on the arm", pick(2, D["side"]))
    bcs = sw.evaluate("window.__sim.S.cfg.bcs.map(b=>[b.kind,b.body,b.face_ids])"); check("bcs are on the right bodies", bcs[0][1] == "b1" and bcs[1][1] == "b3", str(bcs))
    sw.evaluate("window.__sim.nav.setView('iso')"); time.sleep(1.5)
    check("autosaved", "Saved" in sw.inner_text("#savestate"), sw.inner_text("#savestate"))
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-asm-setup-bcs.png")
    sw.click("#runbtn")
    sw.wait_for_function("window.__sim.S.mode==='results' && window.__sim.S.R", timeout=120000); time.sleep(1.5)
    check("results after run", True)
    S = "window.__sim.S"
    check("ghost is an outline, parts are not drawn over the colour map", sw.evaluate(f"{S}.bodies.every(b=>!b.group.visible)") and sw.evaluate("window.__sim.scene.children.filter(c=>c.isLineSegments&&c.material.transparent).length===1"))
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-asm-results.png")
    check("per-body table", sw.locator("#r-card .btab tr[data-i]").count() == 3, sw.inner_text("#r-card")[:300])
    check("weakest body marked + safety factor", sw.is_visible("#r-card .sf") and sw.locator("#r-card .btab tr.weak").count() == 1)
    check("hotspot list", sw.locator("#r-card .hs").count() == 3)
    sw.click("#r-card .eye >> nth=0"); time.sleep(0.5)
    check("hide a body", sw.evaluate(f"{S}.hidden.size") == 1)
    sw.click("#r-card .eye >> nth=0"); time.sleep(0.2)
    sw.evaluate("(()=>{const e=document.querySelector('#sexplode');e.value=70;e.dispatchEvent(new Event('input'))})()"); time.sleep(0.8)
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-asm-explode.png")
    sw.evaluate("(()=>{const e=document.querySelector('#sexplode');e.value=0;e.dispatchEvent(new Event('input'))})()")
    sw.select_option("#sfield", "disp"); time.sleep(0.5)
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-asm-results-disp.png")
    # delete a run from the list: run again first (a changed load), then delete the older one
    n_runs = len(api(f"/api/sims/{sid}/runs"))
    sw.click("[data-mode=setup]"); time.sleep(0.3)
    sw.click("#runbtn"); sw.wait_for_function("window.__sim.S.study.runs.length>=2 && window.__sim.S.study.runs[0].status==='done'", timeout=120000); time.sleep(1.2)
    check("2nd run reused the mesh", api(f"/api/sims/{sid}/runs")[0]["timings"].get("mesh_cached") is True)
    sw.click("#runlist .runitem >> nth=1 >> .del"); time.sleep(1.2)
    check("run deleted from the list", len(api(f"/api/sims/{sid}/runs")) == 1 and sw.locator("#runlist .runitem").count() == 1)
    # modal: switch the type, 4 modes
    sw.click("#stype [data-type=modal]"); time.sleep(0.3)
    check("modal settings visible, loads dimmed", sw.is_visible("#s-modal") and sw.is_visible("#loadnote"))
    sw.fill("#mmodes", "4"); time.sleep(1.2)
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-modal-setup.png")
    sw.click("#runbtn")
    sw.wait_for_function("window.__sim.S.study.runs[0].type==='modal' && window.__sim.S.study.runs[0].status==='done' && window.__sim.S.R && window.__sim.S.R.modal", timeout=120000); time.sleep(1.5)
    check("mode list", sw.locator("#r-card .mrow").count() == 4, sw.inner_text("#r-card")[:200])
    sw.click("#r-card .mrow >> nth=1"); time.sleep(0.6)
    check("mode 2 selected", sw.evaluate(f"{S}.modeIdx") == 1)
    P = "(()=>{const m=window.__sim.scene.children.find(c=>c.isMesh&&c.material.vertexColors&&c.geometry.attributes.position.count===window.__sim.S.R.V);return Array.from(m.geometry.attributes.position.array.slice(0,300)).join(',')})()"
    a = sw.evaluate(P); time.sleep(0.45); c = sw.evaluate(P)
    check("mode shape animates", a != c)
    sw.screenshot(path=f"{OUT}/sim2-{scheme}-modal-results.png")
    sw.click("#splay"); time.sleep(0.3); a = sw.evaluate(P); time.sleep(0.4); c2 = sw.evaluate(P)
    check("pause stops the animation", a == c2)
    sw.click("#splay")
    s = api(f"/api/sims/{sid}"); check("modal study saved", s["type"] == "modal" and s["runs"][0]["modes"] == 4, str(s["runs"][0]))
    b.close()
print("errors:", [e for e in errs if "401" not in e][:8])
print(sum(res), "/", len(res), "passed")
