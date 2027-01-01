"""Browser checks for contract 16 (section profile + lasso). Needs Playwright and a test server holding the "Lasso demo"
project: parts "box" (40x30x20, 2.4 mm walls, open top) and "plate", one instance each, box at x = -35 and plate at x = 25.

    python tests/browser_section_lasso.py http://127.0.0.1:8832 [part|asm|input ...]
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8832"
ONLY = sys.argv[2:] or ["part", "asm", "input"]
OUT = str(Path(__file__).resolve().parents[1] / "docs" / "screens")
SLUG = "lasso-demo"
results, errors, unauthorized = [], [], set()


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r) as f:
        raw = f.read()
    return json.loads(raw) if raw else None


with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    pg = b.new_context(viewport={"width": 1500, "height": 850}).new_page()
    pg.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
    pg.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 and r.status != 401 else unauthorized.add(r.url) if r.status == 401 else None)
    ev = pg.evaluate
    wait = lambda s=0.4: time.sleep(s)

    def open_(hash_):
        pg.goto(BASE + "/" + hash_)
        pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length > 0 && !document.querySelector('#proj').hidden", timeout=30000)
        ev("localStorage.setItem('clad.nav','sw'); CLAD.nav.mode='sw'")
        wait(0.6)

    def view(name):
        ev(f"CLAD.nav.setView('{name}', {{animate:false}})")
        wait(0.3)

    def box():
        return pg.locator("#c").bounding_box()

    def screen(pt):
        return ev("p => CLAD.toScreen(...p)", pt)

    def sel():
        return ev("CLAD.S.selection.map(s=>({kind:s.kind,id:s.id,inst:s.inst,point:s.point,local:s.local}))")

    def keys():
        return sorted((s["kind"], s.get("id"), s.get("inst")) for s in sel() if s["kind"] != "section")

    def clear():
        ev("CLAD.S.selection=[]; CLAD.paint()")

    def path(points, shift=False, release=True):
        if shift:
            pg.keyboard.down("Shift")
        pg.mouse.move(*points[0])
        pg.mouse.down()
        for q in points[1:] + points[:1]:
            pg.mouse.move(*q, steps=4)
        if release:
            pg.mouse.up()
        if shift:
            pg.keyboard.up("Shift")
        wait(0.3)

    def rect(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def everything():
        r = box()
        return rect(r["x"] + 8, r["y"] + 8, r["x"] + r["width"] - 8, r["y"] + r["height"] - 40)

    def around(world_points, pad=12):
        s = [screen(q) for q in world_points]
        return rect(min(q[0] for q in s) - pad, min(q[1] for q in s) - pad, max(q[0] for q in s) + pad, max(q[1] for q in s) + pad)

    def corners(lo, hi):
        return [[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]

    def mode(m):
        pg.click(f"#modes [data-mode={m}]")
        pg.mouse.move(5, 5)

    def section(origin=None, normal=(0, 0, 1)):
        if not ev("CLAD.S.section.on"):
            pg.click("#secbtn")
        if origin:
            ev("a => CLAD.section.setFromSel({origin:a[0], normal:a[1]})", [list(origin), list(normal)])
        wait(0.6)

    def section_off():
        if ev("CLAD.S.section.on"):
            pg.click("#secbtn")
        wait(0.3)

    def faces_pickable():
        """every lassoed face carries a point ON the visible surface of that face: clicking there picks it"""
        bad = []
        for s in sel():
            if s["kind"] != "face":
                continue
            x, y = screen(s["point"])
            got = ev("a => { const q = CLAD.pick({clientX:a[0], clientY:a[1]}, 'face'); return q && [q.id, q.inst ?? null]; }", [x, y])
            if got != [s["id"], s.get("inst")]:
                bad.append((s["id"], got))
        return bad

    def gizmo_handle():
        """a screen point on the section plane's arrow"""
        o = ev("CLAD.section._proxy.position.toArray()")
        n = ev("CLAD.section.selection().normal")
        a, c = screen(o), screen([o[i] + n[i] * 5 for i in range(3)])
        dx, dy = c[0] - a[0], c[1] - a[1]
        length = (dx * dx + dy * dy) ** 0.5 or 1
        for d in range(20, 180, 6):
            for sign in (1, -1):
                q = (a[0] + sign * dx / length * d, a[1] + sign * dy / length * d)
                pg.mouse.move(*q)
                wait(0.05)
                if ev("CLAD.section._tc[0].tc.axis !== null && CLAD.section._tc[0].tc.enabled"):
                    return q, (dx / length, dy / length)
        return None, None

    # ------------------------------------------------------------------ Part view
    if "part" in ONLY:
        print("== part view")
        open_(f"#/{SLUG}/part/box")
        check("panel hidden while section is off", not pg.is_visible("#secprofile"))
        check("no slicing while section is off", ev("CLAD.profile.info.slices") == 0)
        section([0, 0, 10])
        check("panel appears with the section", pg.is_visible("#secprofile .spcanvas"))
        check("two loops (outer + cavity)", ev("CLAD.profile.bodies[0].loops.length") == 2)
        txt = pg.inner_text("#secprofile")
        check("size, area, thinnest wall", "40 × 30 mm" in txt and "313 mm²" in txt and "2.4 mm" in txt, txt)
        check("axes X / Y", ev("CLAD.profile.basis.axes.join()") == "X,Y")
        view("iso")
        wait()
        pg.screenshot(path=f"{OUT}/phase2-section-part-iso.png")
        view("top")
        x, y = screen([-18.8, 3, 10])
        pg.mouse.move(x, y)
        wait()
        tip = pg.inner_text("#tip") if pg.is_visible("#tip") else ""
        check("tip shows wall thickness over cut material", tip.startswith("wall 2.4 mm"), tip)
        check("dimension line drawn in 3D", ev("CLAD.profile.current && Math.abs(CLAD.profile.current.t-2.4)<1e-3"))
        pg.screenshot(path=f"{OUT}/phase2-section-part-hover3d.png")
        x, y = screen([0, 0, 10])
        pg.mouse.move(x, y)
        wait()
        check("no thickness over the cavity", ev("CLAD.profile.current") is None)
        view("bottom")
        x, y = screen([-18.8, 3, 10])
        pg.mouse.move(x, y)
        wait()
        check("hidden behind kept geometry: no thickness", ev("CLAD.profile.current") is None)
        # panel hover, zoom, pan, fit
        r = pg.locator("#secprofile .spcanvas").bounding_box()
        q = ev("CLAD.profile.screenOf([0, 13.8])")
        pg.mouse.move(r["x"] + q[0], r["y"] + q[1])
        wait()
        check("panel hover measures the wall", ev("CLAD.profile.current && Math.abs(CLAD.profile.current.t-2.4)<1e-3"), ev("CLAD.profile.current"))
        pg.screenshot(path=f"{OUT}/phase2-section-panel-hover.png")
        s0 = ev("CLAD.profile.view.s")
        pg.mouse.wheel(0, -300)
        wait()
        s1 = ev("CLAD.profile.view.s")
        check("wheel zooms the drawing", s1 > s0 * 1.4, (s0, s1))
        c0 = ev("[CLAD.profile.view.cx, CLAD.profile.view.cy]")
        pg.mouse.down()
        pg.mouse.move(r["x"] + 40, r["y"] + 40, steps=4)
        pg.mouse.up()
        check("drag pans the drawing", ev("[CLAD.profile.view.cx, CLAD.profile.view.cy]") != c0)
        pg.mouse.dblclick(r["x"] + r["width"] / 2, r["y"] + r["height"] / 2)
        wait()
        check("double-click fits", abs(ev("CLAD.profile.view.s") - s0) < 1e-6)
        # drag the plane with the gizmo
        view("iso")
        clear()
        h, d = gizmo_handle()
        check("section arrow found", h)
        if h:
            z0 = ev("CLAD.section.selection().offset")
            n0 = ev("CLAD.profile.info.slices")
            pg.mouse.down()
            for k in range(1, 9):
                pg.mouse.move(h[0] + d[0] * k * 5, h[1] + d[1] * k * 5)
                wait(0.08)
            live = ev("CLAD.profile.info.slices") - n0
            pg.mouse.up()
            wait()
            z1 = ev("CLAD.section.selection().offset")
            check("plane drag moves the plane, no lasso, no selection", abs(z1 - z0) > 0.5 and not keys() and not ev("CLAD.lasso.active"), (z0, z1, keys()))
            check("slice previews live while dragging", live >= 3, live)
        n0 = ev("CLAD.profile.info.slices")
        wait(1.0)
        check("cached: no re-slice while nothing changes", ev("CLAD.profile.info.slices") == n0)
        section([0, 0, 50])
        check("plane misses the part", "The plane does not cut the part" in pg.inner_text("#secprofile") and not pg.is_visible("#secprofile .spcanvas"))
        section([0, 0, 20])
        check("plane on the top face shows the rim", ev("CLAD.profile.bodies[0] && CLAD.profile.bodies[0].loops.length") == 2)
        section([0, 0, 10], (0.3, 0, 0.954))
        check("tilted plane", ev("CLAD.profile.basis.aligned") is False and ev("CLAD.profile.bodies[0].loops.length") == 2)
        section([0, 0, 10], (1, 0, 0))
        check("X plane: axes Y / Z", ev("CLAD.profile.basis.axes.join()") == "Y,Z" and "30 × 20 mm" in pg.inner_text("#secprofile"), pg.inner_text("#secprofile"))
        pg.screenshot(path=f"{OUT}/phase2-section-part-x.png")
        section_off()
        check("section off removes panel and outline", not pg.is_visible("#secprofile") and ev("CLAD.profile.group.children.length") == 0)

        open_(f"#/{SLUG}/part/plate")
        section([0, 0, 4])
        txt = pg.inner_text("#secprofile")
        check("plate: thinnest bridge 2.5 mm (fillets give nothing thinner)", "2.5 mm" in txt, txt)
        view("iso")
        pg.screenshot(path=f"{OUT}/phase2-section-plate.png")
        section_off()

        # ---------------------------------------------------------- lasso in Part view
        print("== lasso, part view")
        open_(f"#/{SLUG}/part/box")
        view("top")
        outer_bottom = [[x, y, 0] for x in (-20, 20) for y in (-15, 15)]
        mode("vertex")
        path(everything())
        got = sel()
        pts = [s["point"] for s in got]
        check("vertex: the 12 visible corners, none of the hidden outer bottom", len(got) == 12 and not [q for q in pts if q in outer_bottom], (len(got), pts))
        mode("edge")
        path(everything())
        check("edge: 16 visible edges", len(sel()) == 16 and all(s["kind"] == "edge" for s in sel()), keys())
        mode("face")
        path(everything())
        nf = len(sel())
        check("face: visible faces only (rim, floor, 4 inner walls)", nf == 6, keys())
        check("face points lie on the visible face", not faces_pickable(), faces_pickable())
        pg.screenshot(path=f"{OUT}/phase2-lasso-part-faces.png")
        # containment: a box around the floor only; the rim is not entirely inside
        clear()
        path(around([[-17.6, -15, 2.4], [17.6, 15, 2.4]], 6))
        floor = keys()
        check("only faces entirely inside", 0 < len(floor) < nf, floor)
        # concave lasso: a notch cutting into the floor takes it out
        clear()
        a = around([[-17.6, -15, 2.4], [17.6, 15, 2.4]], 6)
        mid = screen([0, 0, 2.4])
        path([a[0], (mid[0] - 10, a[0][1]), (mid[0], mid[1]), (mid[0] + 10, a[0][1]), a[1], a[2], a[3]])
        check("a notch into a face excludes it", len(keys()) < len(floor), keys())
        # Shift adds; click replaces; empty lasso
        mode("vertex")
        clear()
        a, c = screen([-20, 15, 20]), screen([20, 15, 20])
        path(rect(a[0] - 8, a[1] - 8, a[0] + 8, a[1] + 8))
        one = keys()
        path(rect(c[0] - 8, c[1] - 8, c[0] + 8, c[1] + 8), shift=True)
        check("Shift adds", len(one) == 1 and len(keys()) == 2 and set(one) < set(keys()), keys())
        r = box()
        empty = rect(r["x"] + 30, r["y"] + 30, r["x"] + 90, r["y"] + 90)
        path(empty, shift=True)
        check("empty Shift lasso keeps", len(keys()) == 2)
        path(empty)
        check("empty lasso clears", not keys(), keys())
        # Esc, plain click, L
        pg.mouse.click(a[0], a[1])
        wait()
        check("click still selects", keys() == one, keys())
        path(everything(), release=False)
        check("lasso outline visible while dragging", pg.is_visible("#lasso path"))
        pg.screenshot(path=f"{OUT}/phase2-lasso-drawing.png")
        pg.keyboard.press("Escape")
        pg.mouse.up()
        wait()
        check("Esc cancels a running lasso and keeps the selection", keys() == one and not pg.is_visible("#lasso path"), keys())
        pg.keyboard.press("l")
        check("L arms with a crosshair", ev("CLAD.lasso.armed && document.querySelector('#c').style.cursor === 'crosshair'"))
        pg.keyboard.press("Escape")
        check("Esc disarms and keeps the selection", not ev("CLAD.lasso.armed") and keys() == one, keys())
        mode("point")
        clear()
        path(everything())
        check("Point mode has no lasso", not keys())
        mode("part")
        path(everything())
        check("Part view, part mode: the part", [s["kind"] for s in sel()] == ["part"], keys())
        # section cut: the cut away geometry is not selected
        section([0, 0, 10])
        mode("vertex")
        clear()
        ev("CLAD.S.selection=[CLAD.section.selection()]")
        path(everything())
        zs = [s["point"][2] for s in sel() if s["kind"] == "vertex"]
        check("section: floor corners only (nothing above the plane, nothing behind the cap), section entry kept",
              sorted(zs) == [2.4] * 4 and any(s["kind"] == "section" for s in sel()), zs)
        mode("face")
        path(everything())
        check("section: faces picked on the kept side", keys() and not faces_pickable(), (keys(), faces_pickable()))
        pg.screenshot(path=f"{OUT}/phase2-lasso-section.png")
        section_off()

    # ------------------------------------------------------------------ Assembly view
    if "asm" in ONLY:
        print("== assembly")
        open_(f"#/{SLUG}/assembly")
        inst = {i["part"]: i for i in api(f"/api/projects/{SLUG}")["assembly"]["instances"]}
        bx, pl = inst["box"], inst["plate"]
        section([0, 0, 4])
        check("two bodies sliced", ev("CLAD.profile.bodies.length") == 2)
        view("iso")
        txt = pg.inner_text("#secprofile")
        check("assembly panel stats", "105 × 30 mm" in txt and "2.4 mm" in txt, txt)
        pg.screenshot(path=f"{OUT}/phase2-section-asm.png")
        view("top")
        pg.mouse.move(*screen([-35 - 18.8, 3, 4]))
        wait()
        tip = pg.inner_text("#tip") if pg.is_visible("#tip") else ""
        check("assembly tip shows wall", tip.startswith("wall 2.4 mm"), tip)
        pg.click(f"#partslist [data-grp]")
        wait()
        pg.click(f"#partslist [data-eye='{pl['id']}']")
        wait(1.2)
        check("hidden instance leaves the profile", ev("CLAD.profile.bodies.length") == 1)
        pg.click(f"#partslist [data-eye='{pl['id']}']")
        wait(1.2)
        check("shown again", ev("CLAD.profile.bodies.length") == 2)
        section_off()
        view("top")
        both = everything()
        mode("part")
        clear()
        path(both)
        check("part mode: both instances", keys() == sorted([("part", None, bx["id"]), ("part", None, pl["id"])]), keys())
        clear()
        boxpts = corners(bx["bbox"]["min"], bx["bbox"]["max"])
        path(around(boxpts))
        check("part mode: only the enclosed instance", keys() == [("part", None, bx["id"])], keys())
        mode("face")
        clear()
        path(both)
        insts = {s["inst"] for s in sel()}
        check("faces belong to one instance", len(insts) == 1 and keys(), keys())
        check("assembly face points lie on the visible face", not faces_pickable(), faces_pickable())
        check("assembly shape has point and local", all(s["point"] and s["local"] for s in sel()))
        first = insts.copy()
        other = pl if bx["id"] in first else bx
        mine = bx if bx["id"] in first else pl
        clear()
        path(around(corners(mine["bbox"]["min"], mine["bbox"]["max"])))
        n1 = len(keys())
        path(both, shift=True)
        check("Shift stays on the selected instance", {s["inst"] for s in sel()} == {mine["id"]} and len(keys()) >= n1, keys())
        pg.screenshot(path=f"{OUT}/phase2-lasso-asm-faces.png")
        # drag on an instance moves it, it does not lasso
        clear()
        at0 = api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"]
        a = screen([-35 - 18.8, 0, 20])
        pg.mouse.move(*a)
        pg.mouse.down()
        pg.mouse.move(a[0] + 10, a[1] + 40, steps=6)
        check("drag on an instance: no lasso", not ev("CLAD.lasso.active"))
        pg.mouse.up()
        wait(1.0)
        at1 = api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"]
        check("instance drag still moves it", at1 != at0, (at0, at1))
        pg.keyboard.press("Control+z")
        wait(1.2)
        check("undo restores it", api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"] == at0)
        clear()
        pg.keyboard.press("l")
        r = box()
        path([(a[0], a[1]), (r["x"] + 8, a[1]), (r["x"] + 8, r["y"] + 8), (r["x"] + r["width"] - 8, r["y"] + 8),
              (r["x"] + r["width"] - 8, r["y"] + r["height"] - 40), (r["x"] + 8, r["y"] + r["height"] - 40)])
        wait(0.5)
        check("L lasso may start on a part and does not move it", keys() and api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"] == at0, keys())
        check("L arms one drag only", not ev("CLAD.lasso.armed"))
        # trackpad
        ev("CLAD.nav.mode='trackpad'")
        clear()
        r = box()
        start = (r["x"] + 40, r["y"] + 40)
        q0 = ev("CLAD.camera.position.toArray()")
        pg.mouse.move(*start)
        pg.mouse.down()
        pg.mouse.move(start[0] + 60, start[1] + 30, steps=5)
        pg.mouse.up()
        wait()
        check("trackpad: left-drag rotates", ev("CLAD.camera.position.toArray()") != q0 and not keys())
        view("top")
        q0 = ev("CLAD.camera.position.toArray()")
        pg.keyboard.press("l")
        path(everything())
        check("trackpad: L lassos without rotating", keys() and ev("CLAD.camera.position.toArray()") == q0, keys())
        ev("CLAD.nav.mode='sw'")

    # ------------------------------------------------------------------ comments, edit tray, measure, snip
    if "input" in ONLY:
        print("== comments, tray, measure, snip, gizmos")
        open_(f"#/{SLUG}/part/box")
        view("top")
        for c in api(f"/api/projects/{SLUG}/comments?all=1&status=draft"):
            api(f"/api/comments/{c['id']}", "DELETE")
        pg.click("[data-tab=comments]")
        mode("edge")
        path(everything())
        n = len(keys())
        check("long selection folded in the chips row", pg.locator("#selchips .chip:not(.chipmore)").count() == 8 and f"+{n - 8} more" in pg.inner_text("#selchips"), pg.inner_text("#selchips")[-60:])
        pg.screenshot(path=f"{OUT}/phase2-lasso-chips.png")
        pg.click("#selchips .chipmore")
        check("chips unfold", pg.locator("#selchips .chip:not(.chipmore)").count() == n)
        mode("face")
        clear()
        path(around([[-17.6, -15, 2.4], [17.6, 15, 2.4]], 6))
        nf = len(keys())
        pg.fill("#ctext", "lasso comment test")
        pg.click("#cpost")
        wait(1.5)
        drafts = api(f"/api/projects/{SLUG}/comments?all=1&status=draft")
        check("comment created from a lasso", len(drafts) == 1 and len(drafts[0]["selections"]) == nf and drafts[0]["match"] == "exact", drafts)
        cid = drafts[0]["id"]
        ev(f"CladEditTray.open({cid})")
        wait(0.6)
        view("top")
        have = pg.locator("#edtray .et-sel .chip").count()
        mode("vertex")
        path(everything())
        more = pg.locator("#edtray .et-sel .chip").count()
        check("edit tray: lasso adds", more == have + 12, (have, more))
        path(everything())
        r = box()
        path(rect(r["x"] + 30, r["y"] + 30, r["x"] + 90, r["y"] + 90))
        check("edit tray: lasso never removes", pg.locator("#edtray .et-sel .chip").count() == more)
        check("composer selection untouched while adding to the tray", not keys(), keys())
        pg.screenshot(path=f"{OUT}/phase2-lasso-tray.png")
        pg.click("#edtray .et-save")
        wait(1.5)
        saved = api(f"/api/projects/{SLUG}/comments?all=1&status=draft")[0]["selections"]
        check("tray save keeps the lassoed picks", len(saved) == more, len(saved))
        ev("CladEditTray.close()")
        api(f"/api/comments/{cid}", "DELETE")
        # edit tray in the assembly: faces and parts from any instance
        open_(f"#/{SLUG}/assembly")
        view("top")
        ids = {i["part"]: i["id"] for i in api(f"/api/projects/{SLUG}")["assembly"]["instances"]}
        pg.click("[data-tab=comments]")
        mode("part")
        clear()
        boxi = next(i for i in api(f"/api/projects/{SLUG}")["assembly"]["instances"] if i["part"] == "box")
        path(around(corners(boxi["bbox"]["min"], boxi["bbox"]["max"])))
        pg.fill("#ctext", "lasso assembly tray test")
        pg.click("#cpost")
        wait(1.5)
        cid = [c for c in api(f"/api/projects/{SLUG}/comments?all=1&status=draft") if c["text"] == "lasso assembly tray test"][0]["id"]
        ev(f"CladEditTray.open({cid})")
        wait(0.8)
        view("top")
        mode("face")
        path(everything())
        chips = pg.locator("#edtray .et-sel .chip").all_inner_texts()
        names = {i["part"]: i["name"] for i in api(f"/api/projects/{SLUG}/assembly")["instances"]}
        check("assembly tray: adds faces from every instance", all(any(c.startswith(f"{names[n]}: ") for c in chips) for n in ("box", "plate")), chips)
        mode("part")
        path(everything())
        chips = pg.locator("#edtray .et-sel .chip").all_inner_texts()
        check("assembly tray: part mode adds the other part", len([c for c in chips if c.startswith("Part:")]) == 2, chips)
        ev("CladEditTray.close()")
        api(f"/api/comments/{cid}", "DELETE")
        open_(f"#/{SLUG}/part/box")
        view("top")
        # measure
        mode("face")
        clear()
        pg.keyboard.press("m")
        path(everything())
        check("no lasso while measuring", not keys() and ev("CLAD.S.measure") is not None)
        if not ev("CLAD.S.measure"):
            pg.keyboard.press("m")
        pg.mouse.click(*screen([-20, 15, 20]))
        wait()
        pg.mouse.click(*screen([20, 15, 20]))
        pg.wait_for_function("!document.querySelector('#measpanel').textContent.includes('Measuring')", timeout=30000)
        txt = pg.inner_text("#measpanel") if pg.is_visible("#measpanel") else ""
        check("measure still works", "40" in txt, txt)
        pg.keyboard.press("m")
        # snip
        clear()
        pg.click("#snipbtn")
        wait()
        r = box()
        pg.mouse.move(r["x"] + 100, r["y"] + 80)
        pg.mouse.down()
        pg.mouse.move(r["x"] + 420, r["y"] + 330, steps=5)
        check("no lasso during snip", not ev("CLAD.lasso.active") and pg.is_visible(".snip-ov .sn-box"))
        pg.mouse.up()
        pg.keyboard.press("Enter")
        wait(1.0)
        check("snip still works", ev("!!(window.CladSnip && CladSnip.last && CladSnip.last.width)") and not keys())
        # help + hint
        pg.click(".navhelp-btn")
        check("help mentions the lasso", "Lasso" in pg.inner_text(".navhelp"))
        pg.screenshot(path=f"{OUT}/phase2-help.png")
        pg.click(".navhelp-btn")
        # assembly triad drag
        open_(f"#/{SLUG}/assembly")
        view("top")
        iid = api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["id"]
        pg.mouse.click(*screen([-35 - 18.8, 0, 20]))
        wait()
        pg.keyboard.press("t")
        wait(0.8)
        clear()
        o = ev("CLAD.asmMove._proxy.position.toArray()")
        a, x = screen(o), screen([o[0] + 5, o[1], o[2]])
        found = None
        for d in range(25, 160, 6):
            pg.mouse.move(a[0] + d, a[1])
            wait(0.05)
            if ev("CLAD.asmMove._tcs[0].tc.axis") == "X":
                found = (a[0] + d, a[1])
                break
        check("triad arrow found", found)
        if found:
            at0 = api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"]
            pg.mouse.down()
            pg.mouse.move(found[0] - 50, found[1], steps=6)
            check("triad drag: no lasso", not ev("CLAD.lasso.active"))
            pg.mouse.up()
            wait(1.0)
            at1 = api(f"/api/projects/{SLUG}")["assembly"]["instances"][0]["at"]
            check("triad drag still moves", at1 != at0, (at0, at1))
            pg.keyboard.press("Control+z")
            wait(1.2)

    check("no console errors", not errors, errors[:6])
    b.close()

print("401 responses (test client has no login cookie):", sorted(unauthorized))
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
