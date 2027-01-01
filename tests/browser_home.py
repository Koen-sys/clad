"""The start page (contract 27) in a real browser.

    CLAD_DATA=<new dir> CLAD_WORK=<new dir> CLAD_LIBRARY_SEED=0 CLAD_SIGNUP=open \
        <venv>/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8862
    CLAD_BROWSERS=<dir> CLAD_PW_PYTHON=<python> CLAD_URL=http://127.0.0.1:8862 tests/pw.sh tests/browser_home.py

Needs a server with an EMPTY data dir (it starts with the "no projects" page and signs up the first account).
Screenshots go to .shots/ (CLAD_SHOTS)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8862")
OUT = Path(os.environ.get("CLAD_SHOTS", Path(__file__).resolve().parent.parent / ".shots"))
OUT.mkdir(exist_ok=True)
BOX = "from build123d import *\npart = Box({}, {}, {}, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"), flush=True)


def api(path, body=None, method=None):
    """Loopback without a cookie = service access, as the CLI."""
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 method=method or ("POST" if body is not None else "GET"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            return json.loads(raw) if raw and "json" in r.headers.get("content-type", "") else raw
    except urllib.error.HTTPError as e:
        if e.code == 422:          # a build that fails on purpose
            return None
        raise


def build(slug, part, source):
    api(f"/api/projects/{slug}/parts/{part}/versions", {"source": source, "message": "v"})


def new_project(name, parts=()):
    slug = api("/api/projects", {"name": name})["slug"]
    for p, size in parts:
        api(f"/api/projects/{slug}/parts", {"name": p})
        build(slug, p, BOX.format(*size))
    return slug


def part(slug, name):
    return next(x for x in api(f"/api/projects/{slug}")["parts"] if x["slug"] == name)


def watch(pg):
    pg.on("response", lambda r: r.status >= 400 and r.status not in (401, 409) and print(f"     http {r.status} {r.url} (page at {pg.url})"))
    pg.on("pageerror", lambda e: errs.append(f"{e}\n{e.stack}"))
    pg.on("console", lambda m: m.type == "error" and not re.search(r"status of (401|409)", m.text) and errs.append(m.text))


def shot(pg, name):
    time.sleep(0.4)
    pg.screenshot(path=str(OUT / f"home-test-{name}.png"))


def tile(pg, slug, name):
    return pg.locator(f'.tile[data-key="{slug}/{name}"]')


def names(pg):
    return pg.locator("#hmain .tname").all_inner_texts()


def menu(pg, slug, name):
    t = tile(pg, slug, name)
    t.hover()
    t.locator(".tmore").click()
    return pg.locator(".hmenu [data-i]").all_inner_texts()


def repoll(pg, what_js):
    pg.evaluate("CladHome.refresh()")
    pg.wait_for_function(what_js, timeout=15000)


assert not api("/api/projects"), "this test needs a server with an empty data dir"
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    pg = ctx.new_page()
    watch(pg)

    print("== no projects")
    pg.goto(BASE)
    pg.wait_for_selector(".hempty")
    check("empty state says so and names the drag", "No projects yet" in pg.inner_text(".hempty") and ".step" in pg.inner_text(".hempty"))
    check("empty state has New project and Import STEP", pg.locator(".hempty [data-new]").count() == 1 and pg.locator(".hempty [data-import]").count() == 1)
    check("the drag tip is in the Import button's title", "step" in pg.get_attribute("#importbtn", "title").lower())
    pg.click(".hempty [data-new]")
    check("New project opens the dialog", pg.locator(".dlg h2").inner_text() == "New project")
    pg.keyboard.press("Escape")
    shot(pg, "empty")

    # ---------------------------------------------------------- data
    empty = new_project("Empty box")
    single = new_project("Single widget", [("widget", (10, 20, 30))])
    rig = new_project("Rig", [("base", (80, 40, 10)), ("arm", (60, 10, 10)), ("pin", (5, 5, 20)), ("spare", (12, 12, 12))])
    api(f"/api/projects/{rig}/parts", {"name": "broken"})
    build(rig, "broken", "part = nope\n")
    api(f"/api/projects/{rig}/assembly", [{"part": n, "at": a} for n, a in
        (("base", [0, 0, 0]), ("arm", [0, 0, 20]), ("pin", [30, 0, 0]), ("pin", [-30, 0, 0]))], "PUT")
    api(f"/api/projects/{rig}/groups", {"groups": {"Frame": ["base", "arm"], "Drive": ["pin"]}})
    api(f"/api/projects/{rig}/parts/arm/comments", {"version_id": part(rig, "arm")["latest"]["id"], "text": "longer", "selections": []})
    signup = ctx.request.post(f"{BASE}/api/auth/signup", data={"name": "Home", "password": "test-only-password"})
    assert signup.ok, signup.text()
    step = api(f"/api/projects/{rig}/parts/pin/files/part.step")
    lib = ctx.request.post(f"{BASE}/api/library", multipart={"name": "Test ring", "file": {"name": "ring.step", "mimeType": "application/step", "buffer": step}})
    assert lib.ok, lib.text()
    ringslug = lib.json()["slug"]
    added = ctx.request.post(f"{BASE}/api/projects/{rig}/library", data={"slug": ringslug})
    assert added.ok, added.text()
    libpart = next(x for x in api(f"/api/projects/{rig}")["parts"] if x["kind"] == "library")["slug"]
    for i in api(f"/api/projects/{rig}/assembly")["instances"]:          # adding to the assembly also placed the others
        if i["part"] in ("spare", "broken"):
            api(f"/api/projects/{rig}/assembly/instances/{i['id']}", method="DELETE")
    api(f"/api/projects/{rig}/messages", {"text": "newest"})

    print("== layout and projects")
    pg.goto(BASE)
    pg.wait_for_selector(".tile")
    check("top bar: search, status line, the three actions", all(pg.is_visible(s) for s in ("#hq", "#presence", "#newbtn", "#importbtn", "#libhome")))
    rows = pg.locator("#projlist a.card.proj")
    check("projects sorted by last activity", rows.locator(".bd b").all_inner_texts() == ["Rig", "Single widget", "Empty box"], rows.locator(".bd b").all_inner_texts())
    check("the most recent one is selected", pg.locator("#projlist .on b").inner_text() == "Rig")
    check("row: part count, age and open edits", "6 parts · " in rows.nth(0).inner_text() and rows.nth(0).locator(".ebadge").inner_text() == "1", rows.nth(0).inner_text())
    facts = pg.inner_text(".pfacts")
    check("header facts in one muted line", facts == "6 parts · 5 placed · 1 open edit" and pg.locator(".pfacts b").count() == 0, facts)
    opacity = lambda sel: pg.eval_on_selector(sel, "e => getComputedStyle(e).opacity")
    pg.mouse.move(5, 890)
    pg.evaluate("document.activeElement.blur()")
    check("pencil and Add a description wait for hover", opacity(".ptitle .pen") == "0" and opacity(".pdesc .linkbtn") == "0")
    pg.hover(".ptitle h1")
    check("hover shows them", opacity(".ptitle .pen") == "1" and opacity(".pdesc .linkbtn") == "1")
    pg.mouse.move(5, 890)
    pg.focus(".pdesc .linkbtn")
    check("keyboard focus shows them", opacity(".pdesc .linkbtn") == "1" and opacity(".ptitle .pen") == "1")
    peach = pg.evaluate("""[...document.querySelectorAll('#home button, #home a')].filter(e => e.offsetParent &&
        getComputedStyle(e).backgroundColor === 'rgb(244, 162, 124)').map(e => e.textContent)""")
    check("only one filled peach button", peach == ["Open assembly"], peach)
    check("primary button and picture open the assembly", pg.inner_text(".pbtns a") == "Open assembly" and pg.get_attribute(".pbtns a", "href") == f"#/{rig}/assembly"
          and pg.get_attribute(".pimg", "href") == f"#/{rig}/assembly")
    pg.keyboard.press("/")
    check("/ focuses the search", pg.evaluate("document.activeElement.id") == "hq")
    pg.keyboard.press("Escape")

    print("== groups and tiles")
    heads = [re.sub(r"\s+", " ", t).strip() for t in pg.locator(".ghead").all_inner_texts()]
    check("groups as in the parts tree, ungrouped last", heads == ["Drive 1", "Frame 2", "Ungrouped 3"], heads)
    line = lambda n: tile(pg, rig, n).locator(".tline").inner_text().split("\n")
    check("size, and the count only when more than one", line("pin") == ["5 × 5 × 20 mm", "×2"] and line("base") == ["80 × 40 × 10 mm"], (line("pin"), line("base")))
    check("not placed is said quietly", line("spare") == ["12 × 12 × 12 mm", "not placed"]
          and tile(pg, rig, "spare").locator(".tuse").evaluate("e => getComputedStyle(e).color === getComputedStyle(e.parentElement).color"), line("spare"))
    full = {n: tile(pg, rig, n).locator("a.tlink").get_attribute("aria-label") for n in ("base", "spare", "arm", libpart)}
    check("title and label keep the full wording", full["base"] == "base, 80 × 40 × 10 mm, ×1 in assembly" and "not in assembly" in full["spare"]
          and "1 open edit" in full["arm"] and "from the component library" in full[libpart]
          and tile(pg, rig, "base").locator("a.tlink").get_attribute("title") == full["base"], full)
    check("marks: failed, open edits, library icon", "Build failed" in tile(pg, rig, "broken").inner_text() and tile(pg, rig, "arm").locator(".mark.edits").inner_text() == "1"
          and tile(pg, rig, libpart).locator(".mark.lib").inner_text() == "" and tile(pg, rig, libpart).locator(".mark.lib").get_attribute("title") == "From the component library")
    check("no marks on an ordinary part", tile(pg, rig, "base").locator(".mark").count() == 0)
    check("no version labels", not re.search(r"\bv\d+\b", pg.inner_text("#hmain")))
    check("a tile is a real link", tile(pg, rig, "base").locator("a.tlink").get_attribute("href") == f"#/{rig}/part/base")
    # headless Chromium opens no tab on a middle click, so: the page must not swallow it, on the link itself
    pg.evaluate("window.aux = []; document.addEventListener('auxclick', e => aux.push([!!e.target.closest('a.tlink[href]'), e.defaultPrevented]))")
    tile(pg, rig, "base").locator("a.tlink").click(button="middle")
    check("middle click is left to the browser (new tab)", pg.evaluate("aux") == [[True, False]] and pg.evaluate("location.hash") in ("", "#/")
          and pg.locator(".selbar").count() == 0, pg.evaluate("aux"))
    pg.locator('.ghead[data-fold="Frame"]').click()
    check("folding hides the group's tiles", tile(pg, rig, "base").count() == 0 and tile(pg, rig, "pin").count() == 1)
    pg.reload()
    pg.wait_for_selector(".tile")
    check("fold is remembered for the project", tile(pg, rig, "base").count() == 0 and pg.locator('.ghead[data-fold="Frame"]').get_attribute("aria-expanded") == "false")
    pg.locator('.ghead[data-fold="Frame"]').click()
    shot(pg, "1440")

    print("== filter chips")
    chips = [re.sub(r"\s+", " ", t).strip() for t in pg.locator(".fchip").all_inner_texts()]
    check("chips with counts", [c.replace(" ", "") for c in chips] == ["All6", "Notinassembly2", "Openedits1", "Failedbuild1", "Library1"], chips)
    pg.click('.fchip[data-filter="loose"]')
    check("Not in assembly", sorted(names(pg)) == ["broken", "spare"], names(pg))
    check("the filter says it, the tiles do not", pg.locator(".tile .tuse").count() == 0)
    pg.click('.fchip[data-filter="edits"]')
    check("Open edits", names(pg) == ["arm"], names(pg))
    pg.click('.fchip[data-filter="failed"]')
    check("Failed build", names(pg) == ["broken"], names(pg))
    pg.click('.fchip[data-filter="library"]')
    check("Library", len(names(pg)) == 1 and tile(pg, rig, libpart).count() == 1, names(pg))
    pg.click('.fchip[data-filter="edits"]')
    cid = api(f"/api/projects/{rig}/comments?all=1")[0]["id"]
    api(f"/api/comments/{cid}", {"status": "resolved"}, "PATCH")
    repoll(pg, "document.querySelector('#hmain .hempty')")
    check("filter without hits", "No parts match this filter" in pg.inner_text(".hempty"))
    pg.click(".hempty [data-filter=all]")
    check("Show all brings everything back", len(names(pg)) == 6)
    api(f"/api/comments/{cid}", {"status": "open"}, "PATCH")
    repoll(pg, "document.querySelector('.mark.edits')")

    print("== selecting projects")
    pg.click(f'#projlist a[data-key="{single}"]')
    check("click selects, does not open", pg.locator("#projlist .on b").inner_text() == "Single widget" and pg.evaluate("location.hash") in ("", "#/"))
    check("one part: Open part, no chips, no group header", pg.inner_text(".pbtns a") == "Open part" and pg.locator(".fchip").count() == 0 and pg.locator(".ghead").count() == 0)
    pg.reload()
    pg.wait_for_selector(".tile")
    check("last selection is remembered", pg.locator("#projlist .on b").inner_text() == "Single widget")
    pg.click(f'#projlist a[data-key="{empty}"]')
    check("project without parts", "No parts yet" in pg.inner_text(".hempty"))
    shot(pg, "noparts")
    pg.dblclick(f'#projlist a[data-key="{rig}"]')
    pg.wait_for_selector("#proj", state="visible")
    check("double click opens", pg.evaluate("location.hash") == f"#/{rig}")
    pg.click(".brand")
    pg.wait_for_selector(".tile")
    check("back home: the opened project is selected", pg.locator("#projlist .on b").inner_text() == "Rig")
    pg.focus(f'#projlist a[data-key="{rig}"]')
    pg.keyboard.press("ArrowDown")
    check("arrow keys move through the projects", pg.locator("#projlist .on b").inner_text() == "Single widget" and pg.evaluate("document.activeElement.dataset.key") == single)
    pg.keyboard.press("ArrowUp")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#proj", state="visible")
    check("Enter opens", pg.evaluate("location.hash") == f"#/{rig}")
    pg.goto(f"{BASE}/#/")
    pg.wait_for_selector(".tile")
    pg.hover(f'#projlist a[data-key="{rig}"]')
    pg.click(f'#projlist a[data-key="{rig}"] .pmore')
    pg.wait_for_selector(".pmenu button")
    pg.wait_for_timeout(300)
    check("project menu: Delete, no Render", pg.locator(".pmenu button").all_inner_texts() == ["Delete project…"], pg.locator(".pmenu button").all_inner_texts())
    pg.keyboard.press("Escape")
    check("Esc closes it", pg.locator(".pmenu").count() == 0)
    pg.click(f'#projlist a[data-key="{single}"]', button="right")
    check("right-click opens the same menu", pg.locator(".pmenu button").all_inner_texts() == ["Delete project…"])
    pg.keyboard.press("Escape")

    print("== renaming the project")
    pg.click(f'#projlist a[data-key="{rig}"]')
    pg.click('.ptitle [data-edit="name"]')
    pg.fill(".ptitle .hedit", "Rig nope")
    pg.keyboard.press("Escape")
    check("Esc cancels a rename", pg.inner_text(".ptitle h1") == "Rig" and api(f"/api/projects/{rig}")["name"] == "Rig")
    pg.click('.ptitle [data-edit="name"]')
    pg.fill(".ptitle .hedit", "Test rig")
    pg.keyboard.press("Enter")
    pg.wait_for_function("document.querySelector('#projlist .on b').textContent === 'Test rig'")
    check("name saved", api(f"/api/projects/{rig}")["name"] == "Test rig" and pg.inner_text(".ptitle h1") == "Test rig")
    pg.click('.pdesc [data-edit="desc"]')
    pg.fill(".pdesc .hedit", "A rig for tests")
    pg.click(".pfacts")
    pg.wait_for_function("document.querySelector('.pdesc span')?.textContent === 'A rig for tests'")
    check("description saved by clicking elsewhere", api(f"/api/projects/{rig}")["description"] == "A rig for tests")

    print("== part menu")
    check("placed part", menu(pg, rig, "pin") == ["Open", "Show in assembly", "Rename", "Add to assembly", "Download STEP", "Download STL", "Print", "Delete…"],
          pg.locator(".hmenu [data-i]").all_inner_texts())
    shot(pg, "menu")
    pg.keyboard.press("Escape")
    check("Esc closes the menu and returns the focus", pg.locator(".hmenu").count() == 0 and pg.evaluate("document.activeElement.className") == "tmore")
    check("unplaced: no Show in assembly", "Show in assembly" not in menu(pg, rig, "spare"))
    pg.keyboard.press("Escape")
    check("never built: no downloads or print", menu(pg, rig, "broken") == ["Open", "Rename", "Add to assembly", "Delete…"], pg.locator(".hmenu [data-i]").all_inner_texts())
    pg.keyboard.press("Escape")
    tile(pg, rig, "base").click(button="right")
    check("right-click on a tile", pg.locator(".hmenu").count() == 1)
    pg.keyboard.press("ArrowDown")
    check("arrow keys in the menu", pg.evaluate("document.activeElement.textContent") == "Show in assembly")
    with pg.expect_download() as dl:
        pg.locator(".hmenu [data-i]", has_text="Download STEP").click()
    check("Download STEP", dl.value.suggested_filename == "base-v1.step", dl.value.suggested_filename)
    menu(pg, rig, "base")
    with pg.expect_download() as dl:
        pg.locator(".hmenu [data-i]", has_text="Download STL").click()
    check("Download STL", dl.value.suggested_filename == "base-v1.stl")
    menu(pg, rig, "base")
    with ctx.expect_page() as win:
        pg.locator(".hmenu [data-i]", has_text="Print").click()
    check("Print opens the print window", win.value.url == f"{BASE}/print.html#/{rig}/base", win.value.url)
    win.value.close()
    menu(pg, rig, "spare")
    pg.locator(".hmenu [data-i]", has_text="Add to assembly").click()
    pg.wait_for_function(f"document.querySelector('.tile[data-key=\"{rig}/spare\"] .tlink').getAttribute('aria-label').includes('×1 in assembly')")
    check("Add to assembly", part(rig, "spare")["instances"] == 1)
    menu(pg, rig, "pin")
    pg.locator(".hmenu [data-i]", has_text="Rename").click()
    pg.wait_for_selector(".tile .hedit:focus")
    check("rename is inline and focused", pg.evaluate("document.activeElement.classList.contains('hedit') && document.activeElement.value") == "pin")
    pg.keyboard.type("dowel")
    pg.keyboard.press("Enter")
    pg.wait_for_function(f"document.querySelector('.tile[data-key=\"{rig}/pin\"] .tname')?.textContent === 'dowel'")
    check("part renamed", part(rig, "pin")["name"] == "dowel")
    menu(pg, rig, "pin")
    pg.locator(".hmenu [data-i]", has_text="Show in assembly").click()
    pg.wait_for_function("window.CLAD && CLAD.S.selection.length === 2", timeout=60000)
    check("Show in assembly selects its instances", pg.evaluate("location.hash") == f"#/{rig}/assembly"
          and pg.evaluate("CLAD.S.selection.every(s => CLAD.S.project.assembly.instances.find(i => i.id === s.inst).part === 'pin')"))
    check("its category is unfolded in the parts panel", pg.is_visible('#partslist .ggroup:has([data-grp="Drive"]) .gbody .point'))
    pg.goto(f"{BASE}/#/")
    pg.wait_for_selector(".tile")

    print("== polling keeps what the user is doing")
    pg.set_viewport_size({"width": 1100, "height": 560})
    pg.evaluate("document.querySelector('#hmain').scrollTop = 220; document.querySelectorAll('img').forEach(i => i.dataset.x || (i.__same = 1))")
    tile(pg, rig, "spare").locator(".tchk").check()
    tile(pg, rig, "spare").locator(".tmore").focus()
    tile(pg, rig, "spare").locator(".tmore").click()
    before = pg.evaluate("[document.querySelector('#hmain').scrollTop, document.activeElement.textContent]")
    for n, new in enumerate(("base plate", "base block")):
        api(f"/api/projects/{rig}/parts/base", {"name": new}, "PATCH")
        repoll(pg, f"document.querySelector('.tile[data-key=\"{rig}/base\"] .tname').textContent === '{new}'")
        after = pg.evaluate("[document.querySelector('#hmain').scrollTop, document.activeElement.textContent]")
        check(f"poll {n + 1}: menu, focus, scroll, selection stay", pg.locator(".hmenu").count() == 1 and after == before and tile(pg, rig, "spare").locator(".tchk").is_checked(), (before, after))
    check("pictures are not replaced", pg.evaluate("[...document.querySelectorAll('.tile img')].every(i => i.__same)"))
    pg.keyboard.press("Escape")
    menu(pg, rig, "arm")
    pg.locator(".hmenu [data-i]", has_text="Rename").click()
    pg.wait_for_selector(".tile .hedit:focus")
    pg.keyboard.type("half typed")
    for new in ("base one", "base two"):
        api(f"/api/projects/{rig}/parts/base", {"name": new}, "PATCH")
        repoll(pg, f"document.querySelector('.tile[data-key=\"{rig}/base\"] .tname').textContent === '{new}'")
    check("typed text and focus stay over two polls", pg.evaluate("document.activeElement.value") == "half typed" and part(rig, "arm")["name"] == "arm")
    pg.keyboard.press("Escape")
    pg.fill("#hq", "spa")
    for new in ("base three", "base four"):
        api(f"/api/projects/{rig}/parts/base", {"name": new}, "PATCH")
        pg.evaluate("CladHome.refresh()")
        time.sleep(0.6)
    check("search text and results stay over two polls", pg.input_value("#hq") == "spa" and pg.evaluate("document.activeElement.id") == "hq" and names(pg) == ["spare"])
    pg.keyboard.press("Escape")
    hits = []
    pg.on("request", lambda r: r.url.split("?")[0].endswith("/api/projects") and hits.append(1))
    pg.evaluate("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true })")
    pg.wait_for_timeout(1000)
    hits.clear()
    pg.wait_for_timeout(11000)
    check("no polling while the tab is hidden", not hits, len(hits))
    pg.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
    pg.wait_for_timeout(1000)
    check("polls again when it comes back", hits)
    pg.set_viewport_size({"width": 1440, "height": 900})

    print("== search")
    pg.fill("#hq", "widg")
    check("part and project name", names(pg) == ["widget"] and pg.locator("#projlist b").all_inner_texts() == ["Single widget"])
    pg.fill("#hq", "frame")
    check("group name", sorted(names(pg)) == ["arm", "base four"], names(pg))
    pg.fill("#hq", "empty")
    check("project without matching parts is still listed", pg.locator(".hsproj b").all_inner_texts() == ["Empty box"] and not names(pg))
    pg.fill("#hq", "w")
    check("hits grouped by project", pg.locator(".hsproj b").all_inner_texts() == ["Test rig", "Single widget"] or names(pg) == ["widget", "dowel"],
          (pg.locator(".hsproj b").all_inner_texts(), names(pg)))
    pg.keyboard.press("ArrowDown")
    first = pg.evaluate("document.activeElement.className")
    pg.keyboard.press("ArrowRight")
    check("arrow keys walk the results", first == "hsproj" and pg.evaluate("document.activeElement.className") == "tlink", first)
    shot(pg, "search")
    pg.fill("#hq", "zzzz")
    check("no hits", "Nothing matches" in pg.inner_text(".hempty"))
    shot(pg, "nohits")
    pg.focus("#hq")
    pg.keyboard.press("Escape")
    check("Esc clears", pg.input_value("#hq") == "" and pg.locator(".phead").count() == 1)
    pg.fill("#hq", "spare")
    pg.keyboard.press("Enter")
    pg.wait_for_function(f"location.hash === '#/{rig}/part/spare'")
    check("Enter opens the first hit", True)
    pg.goto(f"{BASE}/#/")
    pg.wait_for_selector("#hmain")
    pg.fill("#hq", "")
    pg.dispatch_event("#hq", "input")
    pg.wait_for_selector(".phead")

    print("== several parts")
    pg.click(f'#projlist a[data-key="{rig}"]')
    order = pg.eval_on_selector_all(".tile", "els => els.map(e => e.dataset.key.split('/')[1])")
    tile(pg, rig, order[1]).locator("a.tlink").click(modifiers=["Control"])
    tile(pg, rig, order[3]).locator("a.tlink").click(modifiers=["Shift"])
    check("Ctrl and Shift click select a range", pg.inner_text(".selbar b") == "3 selected" and pg.evaluate("location.hash") == "#/")
    tile(pg, rig, order[3]).locator(".tchk").click()
    check("checkbox takes one out", pg.inner_text(".selbar b") == "2 selected")
    for kind in ("step", "stl"):
        got = []
        handler = lambda d: got.append(d.suggested_filename)
        pg.on("download", handler)
        pg.click(f'[data-bulk="{kind}"]')
        pg.wait_for_timeout(2500)
        pg.remove_listener("download", handler)
        check(f"download {kind} of both", len(got) == 2 and all(n.endswith("." + kind) for n in got), got)
    shot(pg, "selection")
    pg.keyboard.press("Escape")
    check("Esc clears the selection", pg.locator(".selbar").count() == 0)

    print("== delete")
    api(f"/api/projects/{rig}/parts", {"name": "junk"})
    build(rig, "junk", BOX.format(3, 3, 3))
    for i in api(f"/api/projects/{rig}/assembly")["instances"]:          # a new part gets an instance: take it out
        if i["part"] == "junk":
            api(f"/api/projects/{rig}/assembly/instances/{i['id']}", method="DELETE")
    repoll(pg, f"document.querySelector('.tile[data-key=\"{rig}/junk\"] .tuse')?.textContent === 'not placed'")
    menu(pg, rig, "junk")
    pg.locator(".hmenu [data-i]", has_text="Delete").click()
    pg.wait_for_selector(".hdel")
    check("one unplaced part: no typing", pg.locator(".hdel input").count() == 0 and pg.locator(".hdel [data-ok]").is_enabled())
    pg.keyboard.press("Escape")
    check("Esc cancels", pg.locator(".hdel").count() == 0 and part(rig, "junk"))
    menu(pg, rig, "junk")
    pg.locator(".hmenu [data-i]", has_text="Delete").click()
    pg.click(".hdel [data-ok]")
    pg.wait_for_function(f"!document.querySelector('.tile[data-key=\"{rig}/junk\"]')")
    check("deleted", all(x["slug"] != "junk" for x in api(f"/api/projects/{rig}")["parts"]))
    menu(pg, rig, "pin")
    pg.locator(".hmenu [data-i]", has_text="Delete").click()
    text = re.sub(r"\s+", " ", pg.inner_text(".hdel"))
    check("lists what goes", "dowel" in text and "2 placed instances, 1 version and 0 edits" in text and "can't be undone" in text, text)
    check("placed: needs typing", not pg.locator(".hdel [data-ok]").is_enabled())
    pg.fill(".hdel input", "delete")
    check("typed: enabled", pg.locator(".hdel [data-ok]").is_enabled())
    pg.keyboard.press("Escape")
    tile(pg, rig, "arm").locator(".tchk").check()
    tile(pg, rig, "spare").locator(".tchk").check()
    pg.click('[data-bulk="delete"]')
    text = re.sub(r"\s+", " ", pg.inner_text(".hdel"))
    check("several: both listed, totals", "Delete 2 parts?" in text and "arm" in text and "spare" in text and "1 edit " in text, text)
    shot(pg, "delete")
    pg.fill(".hdel input", "delete")
    pg.keyboard.press("Enter")
    pg.wait_for_function("!document.querySelector('.hdel')")
    left = [x["slug"] for x in api(f"/api/projects/{rig}")["parts"]]
    try: pg.wait_for_selector(".selbar", state="detached", timeout=10000)      # the dialog closes before the list is loaded again
    except Exception: pass
    check("both deleted, selection gone", "arm" not in left and "spare" not in left and pg.locator(".selbar").count() == 0, left)

    print("== status line")
    # the test's own service requests count as the server's session, so both states are answered for the page
    def presence(connected, waiting=True, activity=None):
        pg.unroute("**/api/presence")
        pg.route("**/api/presence", lambda r: r.fulfill(json={"connected": connected, "waiting": int(connected and waiting), "activity": activity,
                                                              "last_seen": time.time() if connected else None, "seconds_ago": 0 if connected else None}))

    text = lambda want: pg.wait_for_function(f"document.querySelector('#presence').textContent === {json.dumps(want)}", timeout=20000)
    presence(True, activity="Old news")
    text("Designer connected")              # the real status can read the same: wait for the answered one
    try:
        pg.wait_for_function("document.querySelector('#presence').title === 'Listening for messages'", timeout=20000)
    except Exception:
        pass                                # the check below reports it
    check("connected: short, details in the tooltip", pg.locator("#presence a").count() == 0 and pg.locator("#presence").bounding_box()["height"] < 30
          and pg.get_attribute("#presence", "title") == "Listening for messages")
    presence(True, waiting=False, activity="Widening the base")
    text("Designer connected · Widening the base")
    check("the activity while it works", True)
    presence(False)
    pg.wait_for_selector("#presence a", timeout=20000)
    check("nothing connected: short, with the link", pg.inner_text("#presence") == "Designer not connected · connect your Claude"
          and pg.get_attribute("#presence a", "href") == "#/settings" and "clad wait" in pg.get_attribute("#presence", "title"), pg.inner_text("#presence"))
    pg.unroute("**/api/presence")

    print("== import")
    with pg.expect_file_chooser() as fc:
        pg.click("#importbtn")
    fc.value.set_files(files=[{"name": "dropped.step", "mimeType": "application/step", "buffer": step}])
    pg.wait_for_function("location.hash.startsWith('#/dropped')", timeout=90000)
    check("Import STEP makes a project and opens it", True)
    pg.goto(f"{BASE}/#/")
    pg.wait_for_selector("#projlist a")
    dt = pg.evaluate_handle("b => { const d = new DataTransfer(); d.items.add(new File([new Uint8Array(b)], 'thrown.step')); return d; }", list(step))
    pg.dispatch_event("#hmain", "drop", {"dataTransfer": dt})
    pg.wait_for_function("location.hash.startsWith('#/thrown')", timeout=90000)
    check("dropping a file still works", True)

    print("== deleting a project from its row")
    pg.goto(f"{BASE}/#/")
    pg.wait_for_selector("#projlist a")
    pg.click('#projlist a[data-key="thrown"]', button="right")
    pg.locator(".pmenu button", has_text="Delete").click()
    pg.fill("#delconfirm", "thrown")
    pg.click(".dlg [data-ok]")
    pg.wait_for_function("!document.querySelector('#projlist a[data-key=\"thrown\"]')")
    check("gone from the list", all(x["slug"] != "thrown" for x in api("/api/projects")))

    print("== narrow, by touch")
    phone = b.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    m = phone.new_page()
    watch(m)
    m.goto(BASE)
    m.wait_for_selector("#projlist a.card.proj")
    check("list first", m.is_visible("#projlist") and not m.is_visible("#hmain"))
    check("row menu reachable without hover", m.locator("#projlist .pmore").first.evaluate("e => getComputedStyle(e).opacity") == "1")
    shot(m, "390-list")
    m.tap(f'#projlist a[data-key="{rig}"] .th')
    check("second screen with a back link", m.is_visible("#hmain") and not m.is_visible("#projlist") and m.is_visible(".hback"))
    check("tile menu and checkbox visible without hover", all(m.locator(f".tile {s}").first.evaluate("e => getComputedStyle(e).opacity") == "1" for s in (".tmore", ".tchk")))
    m.locator(".tile .tmore").first.tap()
    sizes = m.evaluate("""[...document.querySelectorAll('.hmenu [data-i], #newbtn, #importbtn, #libhome, #hq, .fchip, .hback, .pbtns a, .tile .tmore')]
        .filter(e => e.offsetParent).filter(e => e.getBoundingClientRect().height < 39.5).map(e => e.textContent || e.id || e.className)""")
    check("touch targets at least 40 px", not sizes, sizes)
    box = m.locator(".hmenu").bounding_box()
    check("menu by touch, on screen", box and box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 844, box)
    m.keyboard.press("Escape")
    check("no sideways scroll", m.evaluate("[document.documentElement, document.querySelector('#hmain')].every(e => e.scrollWidth <= e.clientWidth)"))
    m.locator(".tile .tchk").first.tap()
    shot(m, "390-project")
    m.tap(".hback")
    m.wait_for_selector("#projlist", state="visible")
    check("back link returns to the list", not m.is_visible("#hmain"))
    m.tap(f'#projlist a[data-key="{rig}"] .th')
    m.go_back()
    m.wait_for_selector("#projlist", state="visible")
    check("the browser's back too", not m.is_visible("#hmain"))
    m.fill("#hq", "base")
    check("search shows results", m.is_visible("#hmain") and not m.is_visible("#projlist"))

    print("== full screen")
    for w, h in ((1440, 900), (1920, 1080), (2560, 1440)):
        pg.set_viewport_size({"width": w, "height": h})
        pg.goto(f"{BASE}/#/")
        pg.click(f'#projlist a[data-key="{rig}"]')
        pg.wait_for_selector(".tile")
        g = pg.evaluate("""() => { const r = s => document.querySelector(s).getBoundingClientRect();
            return { left: r('.hside').left, right: r('#hmain').right, gap: r('#hmain').left - r('.hside').right, bottom: r('#hmain').bottom,
              over: [document.documentElement, document.querySelector('#hmain'), document.querySelector('#projlist')].map(e => e.scrollWidth - e.clientWidth),
              cols: getComputedStyle(document.querySelector('.tiles')).gridTemplateColumns.split(' ').length,
              tile: document.querySelector('.tile').getBoundingClientRect().width,
              wells: [...new Set([...document.querySelectorAll('.tpic')].map(e => Math.round(e.getBoundingClientRect().height - e.getBoundingClientRect().width * 3 / 4)))],
              small: [...document.querySelectorAll('#home *')].filter(e => e.offsetParent && [...e.childNodes].some(n => n.nodeType === 3 && n.nodeValue.trim())
                && parseFloat(getComputedStyle(e).fontSize) < 13).map(e => e.className) } }""")
        print(f"     {w}: {g['cols']} columns, tile {g['tile']:.0f} px")
        check(f"{w}: the panes reach both edges and the bottom", g["left"] == 0 and g["right"] == w and g["gap"] == 0 and g["bottom"] == h, g)
        check(f"{w}: no horizontal overflow", g["over"] == [0, 0, 0], g["over"])
        check(f"{w}: every picture well is 4:3", all(abs(d) <= 1 for d in g["wells"]), g["wells"])
        check(f"{w}: nothing below 13 px", not g["small"], g["small"])
        check(f"{w}: column count", g["cols"] == {1440: 5, 1920: 6, 2560: 7}[w], g["cols"])
    pg.set_viewport_size({"width": 1440, "height": 900})

    print("== another user")
    two = b.new_context(viewport={"width": 1440, "height": 900})
    u = two.new_page()
    watch(u)
    assert two.request.post(f"{BASE}/api/auth/signup", data={"name": "Two", "password": "test-only-password"}).ok
    u.goto(BASE)
    u.wait_for_selector(".hempty")
    check("sees none of it", "No projects yet" in u.inner_text(".hempty") and u.locator("#projlist a").count() == 0)
    check("no status line for the server's session", not u.is_visible("#presence"))
    u.evaluate("sessionStorage.setItem('clad_banner', '1'); CladAccount.homeBanner()")
    u.wait_for_selector("#designerbanner")
    check("sign-up banner still shows", "Connect the Designer" in u.inner_text("#designerbanner"))

    check("no console errors", not errs, errs[:6])
    b.close()

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
