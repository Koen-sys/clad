"""Headless check of contract 36: the light start page, models from the browser's cache, the paged chat.
usage: tests/pw.sh tests/browser_loading.py            env: CLAD_URL is ignored: it starts its own server on port 8859
The server uses a throwaway data dir under TMPDIR, without loopback trust, so the browser is a logged-in user with a cookie.
Request proofs are read from the server's access log (a cache hit never reaches it)."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8859"
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {"block": H + "part = Box(16, 16, 8, align=MIN)\n", "tube": H + "part = Cylinder(6, 30, align=MIN) - Cylinder(3, 80)\n"}
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


tmp = Path(tempfile.mkdtemp(prefix="clad-loading-ui-"))


def api(path, method="GET", body=None):
    h = {"Content-Type": "application/json", "Authorization": "Bearer " + (tmp / "data/service.token").read_text().strip()}
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=h)
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
           "CLAD_TRUST_LOOPBACK": "0", "CLAD_SIGNUP": "open", "LD_LIBRARY_PATH": f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"}
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", "8859"],
                            cwd=ROOT, env=env, stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(300):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            return proc
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
    proc.kill()
    sys.exit("server did not start:\n" + (tmp / "server.log").read_text()[-2000:])


def logged(pattern):
    """Requests the server has seen whose line matches."""
    return [l for l in (tmp / "server.log").read_text().splitlines() if re.search(pattern, l)]


MESH = r'"GET /api/versions/\d+/mesh(\.bin)?[ ?]'
proc = start_server()
try:
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        ctx = br.new_context(viewport={"width": 1300, "height": 800})
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
        forced = [False]
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and not forced[0] and "status of 401" not in m.text else None)
        ev = pg.evaluate
        assert ctx.request.post(f"{BASE}/api/auth/signup", data={"name": "Uma", "password": "test-server-only-pw"}).ok
        slug = api("/api/projects", "POST", {"name": "Loading A"})["slug"]
        for part, src in PARTS.items():
            api(f"/api/projects/{slug}/parts", "POST", {"name": part})
            api(f"/api/projects/{slug}/versions?part={part}", "POST", {"source": src, "message": "test"})
        api(f"/api/projects/{slug}/assembly", "PUT", [{"part": p_, "name": f"{p_} {n}", "at": [n * 25, 0, 0]} for n, p_ in enumerate([*PARTS, "block"])])
        other = api("/api/projects", "POST", {"name": "Loading B"})["slug"]

        # ---- chat: an open question and a batch from long ago, an answered question, then 130 messages
        M = f"/api/projects/{slug}/messages"
        old_open = api(f"/api/projects/{slug}/ask", "POST", {"question": "Old and unanswered?", "options": ["yes", "no"]})["id"]
        answered = api(f"/api/projects/{slug}/ask", "POST", {"question": "Old and answered?", "options": ["red", "blue"]})["id"]
        api(M, "POST", {"text": "red", "author": "user", "reply_to": answered})
        vid = api(f"/api/projects/{slug}/parts/block")["versions"][-1]["id"]
        cid = api(f"/api/projects/{slug}/comments", "POST", {"version_id": vid, "text": "make it taller", "draft": True})["id"]
        batch = api(f"/api/projects/{slug}/batches/send", "POST", {"comment_ids": [cid]})["message_id"]
        ids = [api(M, "POST", {"text": f"message number {n}", "author": "user" if n % 5 == 0 else "claude", "selections": [{"kind": "part"}] if n % 5 == 0 else []})["id"] for n in range(130)]
        total = len(api(M))

        def shown():
            return ev("[...document.querySelectorAll('#msgs .msg[data-id]')].map(e => +e.dataset.id)")

        # ---- start page
        pg.goto(BASE + "/")
        pg.wait_for_selector(f'#projlist a.card.proj[href="#/{slug}"]')
        check("start page asks for the light list", logged(r'"GET /api/projects\?light=1 ') and not logged(r'"GET /api/projects '))
        pg.click(f'#projlist a.card.proj[href="#/{slug}"]')
        pg.wait_for_function("document.querySelectorAll('#home .tile').length === 2")
        head = pg.inner_text("#home .phead")
        check("start page: facts and part use", "3 placed" in head and "2 parts" in head and "×2" in pg.inner_text("#home .tiles"), head)

        # ---- the library's project picker uses the light list too
        for _ in range(600):
            items = api("/api/library")
            items = items["items"] if isinstance(items, dict) else items
            items = [i for i in items if i.get("rev")]
            if items:
                break
            time.sleep(0.5)
        n = len(logged(r'"GET /api/projects\?light=1 '))
        pg.goto(f"{BASE}/#/library/{items[0]['slug']}")
        pg.click("#latp", timeout=60000)
        pg.wait_for_selector("#atpform select[name=project] option", state="attached")
        names = pg.locator("#atpform select[name=project] option").all_inner_texts()
        check("library picker: both projects, from the light list", sorted(names) == ["Loading A", "Loading B"]
              and len(logged(r'"GET /api/projects\?light=1 ')) > n and not logged(r'"GET /api/projects '), names)
        pg.click("#pcancel")

        # ---- first open: meshes are downloaded; second open: the browser has them
        ASM = "window.CLAD && CLAD.S.view === 'asm' && CLAD.asmRecs.length === 3"
        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function(ASM, timeout=60000)
        first = logged(MESH)
        check("first open: one request per shape, by content", len(first) == 2 and all("k=" in l for l in first), first)

        # ---- the chat shows the newest messages, plus what is still open
        pg.wait_for_function("document.querySelectorAll('#msgs .msg[data-id]').length >= 51")
        got = shown()
        check("newest 50 and the old open question", got == [old_open] + ids[-50:], (len(got), got[:3]))
        check("status says a question is open", pg.locator("#msgs .qcard.open").count() == 1)
        check("chat starts at the bottom", ev("(() => { const b = document.querySelector('#msgs'); return b.scrollHeight - b.scrollTop - b.clientHeight })()") < 5)
        check("receipts on user messages", pg.locator("#msgs .msg.user .rcpt").count() == 10)

        # ---- scrolling up loads older ones, and the view stays put
        def scroll_up():
            before = len(shown())
            probe = ev("""(() => { const b = document.querySelector('#msgs'); b.scrollTop = 150; const top = b.getBoundingClientRect().top;
              const el = [...b.querySelectorAll('.msg[data-id]')].find(e => e.getBoundingClientRect().top >= top && +e.dataset.id > %d);
              return [el.dataset.id, el.getBoundingClientRect().top]; })()""" % old_open)
            pg.wait_for_function(f"document.querySelectorAll('#msgs .msg[data-id]').length > {before}")
            time.sleep(0.6)
            return probe, ev(f"document.querySelector('#msgs .msg[data-id=\"{probe[0]}\"]').getBoundingClientRect().top")

        probe, after = scroll_up()
        check("one more page", shown() == [old_open] + ids[-100:], len(shown()))
        check("view does not jump", abs(after - probe[1]) <= 2, (probe[1], after))
        check("no new-messages pill for older ones", pg.locator("#newpill").is_hidden())
        probe, after = scroll_up()
        everything = [m["id"] for m in api(M)]
        check("all loaded, in order, none twice", shown() == everything and len(everything) == total, (len(shown()), total))
        check("view does not jump at the start of the chat", abs(after - probe[1]) <= 2, (probe[1], after))
        card = pg.locator(f'#msgs .qcard[data-qid="{answered}"]')
        check("old answered question shows its answer", "answered" in card.get_attribute("class") and "Answered: red" in card.inner_text())
        pg.wait_for_selector(f'#msgs .batchcard[data-id="{batch}"] .bc-row', timeout=10000)
        check("old batch card is filled in", "make it taller" in pg.inner_text(f'#msgs .batchcard[data-id="{batch}"]'))
        check("receipts on all user messages", pg.locator("#msgs .msg.user:not(.batchcard) .rcpt").count() == 27, pg.locator("#msgs .msg.user .rcpt").count())
        n = len(logged(r'messages\?limit=50&before='))
        ev("(() => { const b = document.querySelector('#msgs'); b.scrollTop = 100; b.scrollTop = 0; })()")
        time.sleep(1)
        check("nothing more is asked at the top", len(logged(r'messages\?limit=50&before=')) == n and n == 2, n)
        check("no full chat download by the viewer", not [l for l in logged(r'messages\?after=0 ')])

        # ---- leave, new messages, come back; unread badge; answering the old question from a fresh load
        pg.goto(BASE + "/")
        pg.wait_for_selector("#projlist a.card.proj")
        pg.goto(f"{BASE}/#/{other}")
        pg.wait_for_function(f"window.CLAD && CLAD.S.project?.slug === '{other}' && !document.querySelector('#msgs .msg[data-id]')")
        before_back = len(logged(MESH))
        pg.goto(f"{BASE}/#/{slug}/assembly")
        pg.wait_for_function(ASM, timeout=60000)
        check("second open: no mesh request reaches the server", len(logged(MESH)) == before_back == 2, logged(MESH)[2:])
        pg.wait_for_function("document.querySelectorAll('#msgs .msg[data-id]').length >= 51")
        check("back in the project: newest page again", shown() == [old_open] + ids[-50:], len(shown()))
        time.sleep(1)      # live.js follows the project every 400 ms
        pg.wait_for_function("CladLive.ok && CladLive.state")
        pg.click("#tabs [data-tab=comments]")
        api(M, "POST", {"text": "are you there", "author": "claude"})
        pg.wait_for_function("!document.querySelector('#unread').hidden", timeout=10000)      # by the event stream, not the slow poll
        check("unread counts new messages only", pg.inner_text("#unread") == "1", pg.inner_text("#unread"))
        pg.click("#tabs [data-tab=chat]")
        pg.click(f'#msgs .qcard[data-qid="{old_open}"] .qopt >> text=yes')
        pg.wait_for_function(f"document.querySelector('#msgs .qcard[data-qid=\"{old_open}\"].answered')")
        check("old open question can be answered", [m["answer"] for m in api(M) if m["id"] == old_open] == ["yes"])

        # ---- a rebuilt part is fetched again, and shows its new shape
        api(f"/api/projects/{slug}/versions?part=block", "POST", {"source": H + "part = Box(16, 16, 20, align=MIN)\n", "message": "taller"})
        pg.wait_for_function("CLAD.asmRecs.some(r => { r.geo.computeBoundingBox(); return Math.abs(r.geo.boundingBox.max.z - 20) < 0.1 })", timeout=60000)
        check("rebuilt part: new shape, one request", len(logged(MESH)) == before_back + 1, logged(MESH)[2:])

        # ---- without the cookie the cached copy is not used: the server is asked, and refuses
        url = ev("performance.getEntriesByType('resource').map(e => e.name).filter(n => /mesh\\.bin\\?k=/.test(n)).pop()")
        status = f"fetch('{url}').then(r => r.status, () => 0)"
        n = len(logged(MESH))
        check("cached while logged in", ev(status) == 200 and len(logged(MESH)) == n)
        saved, forced[0] = ctx.cookies(), True
        ctx.clear_cookies()
        check("cookie gone: the server is asked and says 401", ev(status) == 401 and len(logged(MESH)) == n + 1)
        ctx.add_cookies(saved)
        check("logging out through the app", ev("fetch('/api/auth/logout', {method: 'POST'}).then(r => r.status)") == 200)
        check("after logout: 401", ev(status) == 401)
        check("no console errors", not errs, errs[:5])
        br.close()
finally:
    proc.terminate()
    proc.wait(timeout=20)
    shutil.rmtree(tmp, ignore_errors=True)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if all(res) else 1)
