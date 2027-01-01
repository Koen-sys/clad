"""Browser flow of the print window (contract 23): the material question, the prepared print beds, quality choice, download,
and every state the window can be in.

  tests/pw.sh tests/browser_print.py                       # the window against a mock API (no server, no slicer needed)
  CLAD_URL=http://127.0.0.1:8851 CLAD_DATA=<test data dir> tests/pw.sh tests/browser_print.py
                                                           # the same window against a real test server with a slicer

The mock answers with server/print/sample_*.json and serves web/ itself. The real run builds its own project "print-ui-test"
(deleted and made again on every run). Screenshots go to .shots/ (PRINT_SHOTS to change). Never point it at the live server.
"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import copy
import json
import mimetypes
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WEB, SAMPLES = ROOT / "web", ROOT / "server" / "print"
OUT = Path(os.environ.get("PRINT_SHOTS") or ROOT / ".shots")
OUT.mkdir(parents=True, exist_ok=True)
REAL = os.environ.get("CLAD_URL", "").rstrip("/")
assert not REAL.endswith(":8801"), "never run this against the live app"
DESKTOP, PHONE = {"width": 1440, "height": 900}, {"width": 390, "height": 844}
EVIL = '<img src=x onerror="window.pwned=1">'


def sample(name):
    return json.loads((SAMPLES / f"sample_{name}.json").read_text())


def box_stl(*boxes):
    """Binary STL of axis-aligned boxes (x0, y0, z0, x1, y1, z1)."""
    tris = []
    for x0, y0, z0, x1, y1, z1 in boxes:
        p = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
        for a, b, c, d in ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)):
            tris += [(p[a], p[b], p[c]), (p[a], p[c], p[d])]
    out = bytearray(80) + struct.pack("<I", len(tris))
    for t in tris:
        out += struct.pack("<12fH", 0, 0, 0, *[v for q in t for v in q], 0)
    return bytes(out)


MESHES = {"bracket": box_stl((-55, -30, 0, 55, 30, 8), (-55, 18, 8, 55, 30, 35), (-55, -30, 8, -40, 18, 20)),
          "spacer": box_stl((-10, -10, 0, 10, 10, 8)),
          "clip": box_stl((-22.5, -15, 0, 22.5, -7, 18), (-22.5, 7, 0, 22.5, 15, 18), (-22.5, -7, 0, 22.5, 7, 4))}


# ---------------------------------------------------------------- the mock server
class Mock:
    def __init__(self):
        self.reset()

    def reset(self):
        self.status, self.setup = sample("status"), sample("setup")
        for r in self.setup["parts"]:
            r["material"] = None                               # a project nobody has answered for yet
        self.materials = sample("materials")
        self.job, self.polls, self.log = None, 0, []
        self.fail = None                                       # reason: the next prepared print fails
        self.hold = False                                      # keep slicing
        self.partial = False                                   # keep slicing, with the first results there
        self.review, self.changed, self.post_error = True, False, None

    def new_job(self, body):
        job = sample("job")
        job.update(id=(self.job or {}).get("id", 6) + 1, status="queued", review="none", file=None,
                   progress={"done": 0, "total": 5, "text": "Waiting for its turn"}, printer=body["printer"], nozzle=body["nozzle"],
                   part=body.get("part"))
        self.full = sample("job")
        self.job, self.polls = job, 0
        return self.view(False)

    def view(self, advance=True):
        j = self.job
        if j["status"] in ("queued", "slicing"):
            if advance:
                self.polls += 1
            if self.fail:
                j.update(status="failed", error=self.fail, plates=[], totals=None, options=[], warnings=[])
            elif self.partial and self.polls and j["status"] == "slicing" and j.get("plates"):
                pass
            elif self.partial and self.polls:
                first = copy.deepcopy(self.full)
                j.update(status="slicing", bed=first["bed"], materials=first["materials"], plates=first["plates"], totals=first["totals"],
                         chosen="0.12", options=[o for o in first["options"] if o["key"] in ("0.12", "standard")], warnings=[],
                         progress={"done": 4, "total": 10, "text": "Slicing (4 of 10) - first results below"})
            elif self.polls >= 2 and not self.hold:
                keep = {k: j[k] for k in ("id", "printer", "nozzle", "part", "chosen")}
                j.clear()
                j.update(copy.deepcopy(self.full), **keep, status="ready", review="waiting" if self.review else "none",
                         review_note=None, file={"name": "print-ui.zip", "zip": True})
                self.polls = 0
                self.apply_choice()
            elif self.polls:
                j.update(status="slicing", progress={"done": 2, "total": 5, "text": "Trying 0.12 mm layers"}, plates=[], totals=None,
                         options=[], warnings=[])
        elif j["status"] == "ready" and j["review"] == "waiting" and advance:
            self.polls += 1
            if self.polls >= 2:
                j.update(review="done", review_note="Flat parts, seam at the back: nothing to change. " + EVIL)
        out = copy.deepcopy(j)
        out["parts_changed"] = self.changed
        return out

    def apply_choice(self):
        j = self.job
        o = next((o for o in j["options"] if o["key"] == j["chosen"]), None)
        if o:
            j["totals"].update(time_s=o["time_s"], filament_g=o["filament_g"])


def handler(mock):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, data, ctype="application/json", code=200):
            if not isinstance(data, (bytes, bytearray)):
                data = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n)) if n else None

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            tail = path.split("/")[4:] if path.startswith("/api/projects/") else None
            if path == "/api/print-status":
                return self.send(mock.status)
            if path == "/api/print-materials":
                return self.send(mock.materials)
            if tail == []:
                return self.send({"slug": "demo", "name": "Desktop CNC " + EVIL,
                                  "parts": [{"slug": r["part"], "name": r["name"]} for r in mock.setup["parts"]]})
            if tail == ["prints", "setup"]:
                part = dict(q.split("=") for q in urlsplit(self.path).query.split("&") if q).get("part")
                return self.send({"parts": [r for r in mock.setup["parts"] if not part or r["part"] == part]})
            if tail and tail[0] == "prints" and len(tail) == 2:
                if mock.job and str(mock.job["id"]) == tail[1]:
                    return self.send(mock.view())
                return self.send({"detail": "no such print"}, code=404)
            if tail and tail[0] == "prints" and tail[2:3] == ["mesh"]:
                return self.send(MESHES.get(tail[3], MESHES["spacer"]), "model/stl")
            if tail and tail[0] == "prints" and tail[2:] == ["file"]:
                mock.log.append(("file", tail[1]))
                return self.send(b"PK\x05\x06" + bytes(18), "application/zip")
            f = WEB / (path.lstrip("/") or "index.html")
            if f.is_file() and WEB in f.resolve().parents:
                return self.send(f.read_bytes(), "text/javascript" if f.suffix == ".js" else mimetypes.guess_type(f.name)[0] or "text/plain")
            return self.send({"detail": "not found"}, code=404)

        def do_PUT(self):
            body = self.body()
            mock.log.append(("put", self.path))
            mock.log.append(("setup", body))
            by = {p["part"]: p for p in body["parts"]}
            for r in mock.setup["parts"]:
                r.update({k: v for k, v in by.get(r["part"], {}).items() if k != "part"})
            self.send({"parts": mock.setup["parts"]})

        def do_POST(self):
            path, body = urlsplit(self.path).path, self.body()
            tail = path.split("/")[4:]
            if tail == ["prints"]:
                mock.log.append(("prints", body))
                if mock.post_error:
                    return self.send({"detail": mock.post_error}, code=400)
                return self.send(mock.new_job(body))
            if tail[-1] == "choose":
                mock.log.append(("choose", body))
                mock.job["chosen"] = body["option"]
                mock.apply_choice()
                return self.send(mock.view(False))
            if tail[-1] == "cancel":
                mock.log.append(("cancel", tail[1]))
                mock.job.update(status="cancelled", plates=[], totals=None, options=[])
                return self.send({"cancelled": True})
            self.send({"detail": "not found"}, code=404)
    return H


# ---------------------------------------------------------------- checks
def check_layout(page, name):
    wide = page.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect();
        return r.width && !e.closest('#plates,#toast') && (r.right > innerWidth + 1 || r.left < -1); }).map(e => e.tagName + '.' + e.className).slice(0, 5)""")
    assert not wide, f"{name}: sticks out of the window: {wide}"


def shot(page, name):
    check_layout(page, name)
    page.wait_for_timeout(250)
    page.screenshot(path=str(OUT / f"{name}.png"))


def drawn(page):
    """The bed has been drawn and shows more than the empty background."""
    page.wait_for_function("+document.querySelector('#bedc').dataset.drawn > 0 && +document.querySelector('#bedc').dataset.objects > 0")


def mock_run(browser):
    mock = Mock()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(mock))
    srv.handle_error = lambda *a: None                  # a page that navigates away drops its connections
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    for label, size in (("desktop", DESKTOP), ("phone", PHONE)):
        mock.reset()
        ctx = browser.new_context(viewport=size, accept_downloads=True, has_touch=label == "phone")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: errors.append("dialog: " + d.message))
        flow(page, mock, base, label)
        assert not page.evaluate("window.pwned"), "a name from the server ran as HTML"
        assert not errors, errors
        ctx.close()
        print(f"ok  mock flow {label}")
    ctx = browser.new_context(viewport=DESKTOP)
    states(ctx.new_page(), mock, base)
    ctx.close()
    ctx = browser.new_context(viewport=DESKTOP)
    entry(ctx.new_page(), base)
    ctx.close()
    srv.shutdown()


def flow(page, mock, base, label):
    page.goto(f"{base}/print.html#/demo")
    prepare, material = page.locator("#prepare"), page.locator("#material")
    expect(page.locator("#ask h1")).to_have_text("What is it made of?")
    expect(prepare).to_be_disabled()
    expect(material).to_be_disabled()                                   # no printer yet
    expect(material).to_have_value("")
    assert page.locator("#download").count() == 0
    page.select_option("#printer", "Bambu Lab X1 Carbon")
    expect(material).to_be_enabled()
    expect(material).to_have_value("")                                  # nothing preselected the first time
    expect(prepare).to_be_disabled()
    shot(page, f"{label}-1-empty")
    page.select_option("#material", "Bambu PLA Basic")
    expect(prepare).to_be_enabled()
    page.click("#more")
    clip = page.locator('.mrow[data-part="clip"]')
    clip.locator("select").select_option("Bambu PETG HF")
    page.locator('.mrow[data-part="spacer"] [data-d="1"]').click()
    expect(page.locator('.mrow[data-part="spacer"] input[type=number]')).to_have_value("3")
    expect(page.locator("#parts details")).not_to_have_attribute("open", "")
    expect(page.locator("#summary")).to_contain_text("3 parts, 5 pieces")
    shot(page, f"{label}-2-parts")
    page.locator("#parts summary").click()
    expect(page.locator('.mrow[data-part="ref-screen"]')).to_contain_text("bought part")
    mock.hold = True
    prepare.click()
    expect(page.locator("#progress")).to_be_visible()
    expect(page.locator("#ptext")).to_have_text("Trying 0.12 mm layers", timeout=5000)
    assert page.locator("#download").count() == 0
    shot(page, f"{label}-3-slicing")
    put = next(b for k, b in mock.log if k == "setup")
    got = {p["part"]: (p["material"], p["qty"], p["include"]) for p in put["parts"]}
    assert got == {"bracket": ("Bambu PLA Basic", 1, True), "spacer": ("Bambu PLA Basic", 3, True), "clip": ("Bambu PETG HF", 1, True),
                   "ref-screen": (None, 1, False)}, got
    assert next(b for k, b in mock.log if k == "prints") == {"printer": "Bambu Lab X1 Carbon", "nozzle": "0.4", "materials_confirmed": True}
    mock.hold = False
    expect(page.locator("#download")).to_be_visible(timeout=8000)
    drawn(page)
    expect(page.locator(".big")).to_contain_text("6 h 3 min")
    expect(page.locator(".big")).to_contain_text("181")
    expect(page.locator("#plates [role=tab]")).to_have_count(2)
    expect(page.locator(".opt[aria-checked=true]")).to_contain_text("Recommended")
    expect(page.locator("#rscroll")).to_contain_text("The Designer is checking the settings")
    shot(page, f"{label}-4-result")
    expect(page.locator("#rscroll")).to_contain_text("The Designer checked the settings", timeout=15000)
    page.locator('#plates [data-plate="1"]').click()
    expect(page.locator(".lies")).to_contain_text("Cable clip")
    page.wait_for_function("document.querySelector('#bedc').dataset.objects === '1'")
    shot(page, f"{label}-5-plate2")
    page.locator('#plates [data-plate="0"]').click()
    page.wait_for_function("document.querySelector('#bedc').dataset.objects === '3'")
    page.locator('.lies [data-obj="bracket"]').click()
    expect(page.locator("#card")).to_contain_text("large back face")
    if label == "phone":
        page.locator("#stage").scroll_into_view_if_needed()
    shot(page, f"{label}-6-part")
    page.locator('.opt[data-option="0.16"]').click()
    expect(page.locator(".big")).to_contain_text("4 h 47 min")
    expect(page.locator('.opt[data-option="0.16"]')).to_have_attribute("aria-checked", "true")
    if label == "phone":
        page.locator("#rscroll h3").last.scroll_into_view_if_needed()
        shot(page, f"{label}-7-lower")
    with page.expect_download() as d:
        page.locator("#download").click()
    assert d.value.suggested_filename == "print-ui.zip"
    page.reload()                                                        # a reload stays on the result
    expect(page.locator("#download")).to_be_visible()
    page.locator('[data-act="back"]').click()                            # changing goes back with the answers kept
    expect(page.locator("#material")).to_have_value("Bambu PLA Basic")
    expect(page.locator('.mrow[data-part="clip"] select')).to_have_value("Bambu PETG HF")
    expect(page.locator('.mrow[data-part="spacer"] input[type=number]')).to_have_value("3")
    expect(page.locator("#download")).to_have_count(0)


def states(page, mock, base):
    def open_page(path):                       # from a blank page: the window reloads itself on a change of the hash only
        page.goto("about:blank")
        page.goto(f"{base}/print.html#/{path}")

    def fresh(**kw):
        mock.reset()
        for r in mock.setup["parts"]:
            r["material"] = "Bambu PLA Basic" if r["include"] else None
        for k, v in kw.items():
            setattr(mock, k, v)
        open_page("demo")
        page.evaluate("sessionStorage.clear(); localStorage.setItem('clad-print-printer', JSON.stringify({model:'Bambu Lab X1 Carbon',nozzle:'0.4'}))")
        page.reload()

    # a later visit: the saved answer is shown and still has to be confirmed
    fresh()
    expect(page.locator("#material")).to_have_value("Bambu PLA Basic")
    expect(page.locator("#prepare")).to_be_enabled()
    assert not any(k == "prints" for k, _ in mock.log)

    # first results while the rest is still being sliced
    fresh(partial=True, review=False)
    page.click("#prepare")
    expect(page.locator("#rscroll")).to_contain_text("Still working", timeout=8000)
    drawn(page)
    expect(page.locator(".big")).to_contain_text("6 h 3 min")
    expect(page.locator("#rfoot button")).to_be_disabled()
    expect(page.locator("#rfoot")).to_contain_text("Slicing (4 of 10). You can download when it is done.")
    assert page.locator("#download").count() == 0 and "below" not in page.locator("#progress").inner_text()
    expect(page.locator(".opt")).to_have_count(2)
    for o in page.locator(".opt").all():
        expect(o).to_be_disabled()
    shot(page, "state-partial")
    page.set_viewport_size(PHONE)
    shot(page, "state-partial-phone")
    page.set_viewport_size(DESKTOP)
    # many plates: the list scrolls by itself and stays where it was while the progress moves on
    one = mock.job["plates"][0]
    mock.job["plates"] = [dict(copy.deepcopy(one), n=i + 1) for i in range(17)]
    expect(page.locator(".platelist tr")).to_have_count(17, timeout=5000)
    page.evaluate("document.querySelector('.platelist').scrollTop = 120; document.querySelector('#plates').scrollLeft = 300")
    mock.job["progress"]["text"] = "Slicing (5 of 10)"
    expect(page.locator("#ptext")).to_have_text("Slicing (5 of 10)", timeout=5000)
    assert page.evaluate("[document.querySelector('.platelist').scrollTop, document.querySelector('#plates').scrollLeft]") == [120, 300]
    assert page.evaluate("document.querySelector('.platelist').clientHeight") < 200
    shot(page, "state-many-plates")
    mock.partial = False
    expect(page.locator("#download")).to_be_visible(timeout=8000)
    assert "Still working" not in page.locator("#rscroll").inner_text()

    # failed, then Retry
    fresh(fail="The slicer stopped: not enough memory. " + EVIL)
    page.click("#prepare")
    expect(page.locator("#rscroll [role=alert]")).to_contain_text("not enough memory", timeout=8000)
    assert page.locator("#download").count() == 0
    shot(page, "state-failed")
    mock.fail = None
    page.locator('#rfoot [data-act="retry"]').click()
    expect(page.locator("#download")).to_be_visible(timeout=8000)

    # the parts changed afterwards
    mock.changed = True
    page.evaluate("dispatchEvent(new Event('focus'))")
    expect(page.locator("#rscroll")).to_contain_text("The parts have changed")
    expect(page.locator('#rfoot [data-act="back"]')).to_have_text("Prepare again")
    expect(page.locator(".opt").first).to_be_disabled()
    shot(page, "state-changed")

    # a part that does not fit
    fresh(review=False)
    page.click("#prepare")
    expect(page.locator("#download")).to_be_visible(timeout=8000)
    mock.job["problems"] = [{"part": "bracket", "text": "Screen bracket is 300 mm long: larger than the bed in every position."}]
    mock.job["warnings"] = ["Turn on the enclosure fan."]
    page.evaluate("dispatchEvent(new Event('focus'))")
    expect(page.locator("#rscroll")).to_contain_text("larger than the bed")
    expect(page.locator("#download")).to_be_visible()
    assert "checking the settings" not in page.locator("#rscroll").inner_text()
    shot(page, "state-too-big")

    # a change by the review is being sliced; it fails and the old result stays
    fresh()
    page.click("#prepare")
    expect(page.locator("#download")).to_be_visible(timeout=8000)
    mock.job["revising"] = True
    page.evaluate("dispatchEvent(new Event('focus'))")
    expect(page.locator("#rscroll")).to_contain_text("The Designer is trying a change")
    expect(page.locator(".opt").first).to_be_disabled()
    expect(page.locator("#download")).to_be_visible()
    mock.job.update(revising=False, error="Arrange failed.")
    expect(page.locator("#rscroll")).to_contain_text("without it. Arrange failed.", timeout=5000)
    expect(page.locator(".opt").first).to_be_enabled()

    # a part that has no shape yet cannot be chosen
    fresh()
    mock.setup["parts"].append({"part": "lid", "name": "Lid", "group": None, "qty": 1, "instances": 0, "include": False,
                                "why_excluded": "no shape yet", "material": None, "size": None})
    page.reload()
    page.click("#more")
    page.locator("#parts summary").click()
    expect(page.locator('.mrow[data-part="lid"] .inc')).to_be_disabled()

    # cancel while slicing
    fresh(hold=True)
    page.click("#prepare")
    page.click("#cancel")
    expect(page.locator("#rscroll")).to_contain_text("Stopped")
    expect(page.locator('#rfoot [data-act="retry"]')).to_be_visible()
    shot(page, "state-cancelled")

    # the server says no
    fresh(post_error="Every part needs a material.")
    page.click("#prepare")
    expect(page.locator("#askerr")).to_have_text("Every part needs a material.")

    # no slicer
    mock.reset()
    mock.status.update(ok=False, message="Bambu Studio is not installed: run tools/install_slicer.sh.")
    open_page("demo")
    expect(page.locator("#slicerbox")).to_contain_text("install_slicer.sh")
    expect(page.locator("#prepare")).to_be_disabled()
    shot(page, "state-no-slicer")

    # nothing to print
    mock.reset()
    mock.setup = {"parts": []}
    page.reload()
    expect(page.locator("#emptybox")).to_contain_text("nothing to print")
    expect(page.locator("#prepare")).to_be_hidden()
    shot(page, "state-nothing")

    # one part: quantity editable, no list of the others
    fresh()
    open_page("demo/ref-screen")
    expect(page.locator("#single input[type=number]")).to_have_value("1")
    expect(page.locator("#more")).to_be_hidden()
    page.locator('#single [data-d="1"]').click()
    page.select_option("#material", "Generic PLA")
    shot(page, "state-one-part")
    page.click("#prepare")
    expect(page.locator("#download")).to_be_visible(timeout=8000)
    assert [b for k, b in mock.log if k == "prints"][-1]["part"] == "ref-screen"
    assert [b for k, b in mock.log if k == "put"][-1] == "/api/projects/demo/prints/setup?part=ref-screen"
    assert [b for k, b in mock.log if k == "setup"][-1]["parts"] == [{"part": "ref-screen", "include": True, "qty": 2, "material": "Generic PLA"}]
    print("ok  mock states")


def entry(page, base):
    """The link the app writes opens the window (printentry.js)."""
    page.goto(f"{base}/print.css")
    page.set_content('<div class="dl"><a data-print href="/print.html#/demo">Print</a></div>')
    page.add_script_tag(url=f"{base}/printentry.js", type="module")
    page.wait_for_timeout(200)
    with page.expect_popup() as pop:
        page.click("a[data-print]")
    expect(pop.value.locator("#ask h1")).to_be_visible()
    assert pop.value.evaluate("window.name") == "clad-print-demo"
    print("ok  entry link")


# ---------------------------------------------------------------- against a real test server
def real_run(browser):
    assert os.environ.get("CLAD_DATA"), "set CLAD_DATA to the test server's data dir (bin/clad must not reach the live app)"
    slug = "print-ui-test"

    def api(path, method="GET", body=None):
        r = urllib.request.Request(REAL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    def clad(*args):
        return subprocess.run([str(ROOT / "bin" / "clad"), *args], env={**os.environ, "CLAD_URL": REAL}, check=True,
                              capture_output=True, text=True).stdout

    if any(p["slug"] == slug for p in api("/api/projects")):
        api(f"/api/projects/{slug}", "DELETE")
    clad("new", "Print UI test")
    head = "from build123d import *\nB = (Align.CENTER, Align.CENTER, Align.MIN)\n"
    codes = {"bracket": "part = Box(60, 40, 5, align=B) + Pos(0, 17, 5) * Box(60, 6, 25, align=B)\n",
             "spacer": "part = Cylinder(8, 8, align=B) - Cylinder(3, 8, align=B)\n",
             "clip": "part = Box(30, 16, 10, align=B) - Pos(0, 0, 4) * Box(30, 8, 6, align=B)\n",
             "ref-screen": "part = Box(90, 60, 6, align=B)\n"}
    tmp_build = tempfile.mkdtemp()
    for name, code in codes.items():
        f = Path(tmp_build) / f"{name}.py"
        f.write_text(head + code)
        clad("part", "new", slug, name)
        clad("build", slug, str(f), "--part", name, "-m", "first")
    api(f"/api/projects/{slug}/assembly", "PUT", [{"part": "bracket", "at": [0, 0, 0]}, {"part": "spacer", "at": [-18, 0, 5]},
                                                  {"part": "spacer", "at": [18, 0, 5]}, {"part": "clip", "at": [0, 0, 20]},
                                                  {"part": "ref-screen", "at": [0, -60, 0]}])
    clad("group", slug, "Frame", "bracket", "spacer")

    status = api("/api/print-status")
    assert status["ok"], status["message"]
    for label, size in (("real-desktop", DESKTOP), ("real-phone", PHONE)):
        ctx = browser.new_context(viewport=size, accept_downloads=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        if label == "real-desktop":
            page.goto(f"{REAL}/#/{slug}")                                # the button in the app opens the window
            link = page.locator("#asmexport a[data-print]")
            expect(link).to_have_text("Print")
            assert page.locator("#asmexport a").all_inner_texts() == ["Print", "STEP", "STL"]
            shot(page, "real-app-export-row")
            with page.expect_popup() as pop:
                link.click()
            page = pop.value
            page.set_viewport_size(size)
            page.on("pageerror", lambda e: errors.append(str(e)))
        else:
            page.goto(f"{REAL}/print.html#/{slug}")
        model = next(p["model"] for p in status["printers"] if p["model"].endswith("X1 Carbon"))
        page.select_option("#printer", model)
        expect(page.locator("#material")).to_be_enabled(timeout=20000)
        ids = page.locator("#material option").evaluate_all("o => o.map(x => x.value)")
        pla, petg = ("Bambu PLA Basic" if "Bambu PLA Basic" in ids else "Generic PLA"), ("Bambu PETG HF" if "Bambu PETG HF" in ids else "Generic PETG")
        page.select_option("#material", pla)
        if not page.locator("#parts").is_visible():
            page.click("#more")
        page.locator('.mrow[data-part="clip"] select').select_option(petg)
        shot(page, f"{label}-1-ask")
        t0 = time.time()
        page.click("#prepare")
        page.wait_for_timeout(1200)
        shot(page, f"{label}-2-slicing")
        expect(page.locator("#download")).to_be_visible(timeout=240000)
        print(f"    prepared in {time.time() - t0:.0f} s")
        drawn(page)
        expect(page.locator("#plates [role=tab]")).to_have_count(2)
        shot(page, f"{label}-3-result")
        job = api(f"/api/projects/{slug}/prints/{page.evaluate(f'sessionStorage.getItem(`clad-print-job:{slug}/`)')}")
        print("    ", job["summary"], "| options", [o["key"] for o in job["options"]], "| problems", job["problems"], "| warnings", job["warnings"])
        page.locator('#plates [data-plate="1"]').click()
        shot(page, f"{label}-4-plate2")
        if label == "real-desktop":
            other = next(o for o in job["options"] if o["key"] != job["chosen"])
            page.locator(f'.opt[data-option="{other["key"]}"]').click()
            expect(page.locator(f'.opt[data-option="{other["key"]}"]')).to_have_attribute("aria-checked", "true", timeout=20000)
            expect(page.locator("#download")).to_be_visible(timeout=240000)
            shot(page, f"{label}-5-other-quality")
            with page.expect_download() as d:
                page.locator("#download").click()
            f = Path(d.value.path())
            assert f.read_bytes()[:2] == b"PK" and f.stat().st_size > 1000
            print(f"     downloaded {d.value.suggested_filename}, {f.stat().st_size} bytes")
            app = ctx.new_page()                                         # the part view's downloads
            app.goto(f"{REAL}/#/{slug}/part/spacer")
            expect(app.locator("#downloads a[data-print]")).to_have_attribute("href", f"/print.html#/{slug}/spacer", timeout=20000)
            assert app.locator("#downloads a").all_inner_texts() == ["Print", "STL", "STEP"] or \
                   app.locator("#downloads a").all_inner_texts() == ["Print", "STEP", "STL"]
            app.close()

            page.goto("about:blank")                                     # one part
            page.goto(f"{REAL}/print.html#/{slug}/spacer")
            expect(page.locator("#single input[type=number]")).to_have_value("1")
            expect(page.locator("#material")).to_have_value(pla, timeout=20000)
            shot(page, f"{label}-6-one-part")
            page.click("#prepare")
            page.click("#cancel")                                        # stop, then prepare again
            expect(page.locator("#rscroll")).to_contain_text("Stopped", timeout=30000)
            page.locator('#rfoot [data-act="retry"]').click()
            expect(page.locator("#download")).to_be_visible(timeout=240000)
            drawn(page)
            shot(page, f"{label}-7-one-part-result")
            with page.expect_download() as d:
                page.locator("#download").click()
            assert d.value.suggested_filename.endswith(".3mf"), d.value.suggested_filename
            f = Path(tmp_build) / "spacer.py"
            f.write_text(head + "part = Cylinder(9, 8, align=B) - Cylinder(3, 8, align=B)\n")
            clad("build", slug, str(f), "--part", "spacer", "-m", "wider")
            page.evaluate("dispatchEvent(new Event('focus'))")
            expect(page.locator("#rscroll")).to_contain_text("The parts have changed", timeout=10000)
            shot(page, f"{label}-8-changed")
            shutil.rmtree(tmp_build)
        assert not errors, errors
        ctx.close()
        print(f"ok  {label}", flush=True)


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        real_run(browser) if REAL else mock_run(browser)
        browser.close()
    print("screenshots in", OUT)


if __name__ == "__main__":
    main()
