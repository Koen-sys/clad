"""Headless check of contract 35: the viewer gives geometry back on leaving, and keeps it within a project.
usage: python tests/browser_memory.py            env: CLAD_URL (default: starts its own server on port 8858)
Builds two small projects and deletes them at the end. The server it starts uses a throwaway data dir under TMPDIR."""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8858")
assert not BASE.endswith(":8801"), "never run this against the live app"
STAMP = int(time.time())
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS_A = {"block": H + "part = Box(16, 16, 8, align=MIN)\n", "tube": H + "part = Cylinder(6, 30, align=MIN) - Cylinder(3, 80)\n"}
PARTS_B = {"peg": H + "part = Cylinder(5, 12, align=MIN)\n", "tab": H + "part = Box(10, 20, 4, align=MIN) - Cylinder(2, 10)\n"}
MESH = re.compile(r"/api/versions/\d+/mesh(\.bin)?(\?|$)")
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-memory-ui-"))
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"), "CLAD_LIBRARY_SEED": "0"}
    env["LD_LIBRARY_PATH"] = f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"      # not the browser's libraries
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", BASE.rsplit(":", 1)[1]],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(150):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            return proc, tmp
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
    proc.kill()
    sys.exit("server did not start:\n" + (tmp / "server.log").read_text()[-2000:])


def make_project(name, parts):
    slug = api("/api/projects", "POST", {"name": f"{name}-{STAMP}"})["slug"]
    for part, src in parts.items():
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        api(f"/api/projects/{slug}/versions?part={part}", "POST", {"source": src, "message": "test"})
    api(f"/api/projects/{slug}/assembly", "PUT", [{"part": p, "name": f"{p} {n}", "at": [n * 25, 0, 0]}
                                                  for n, p in enumerate([*parts, next(iter(parts))])])      # the first part twice
    return slug


def version_of(slug, part):
    return api(f"/api/projects/{slug}/parts/{part}")["versions"][-1]["id"]


proc, tmp = start_server()
made = []
try:
    for name, parts in (("memory-a", PARTS_A), ("memory-b", PARTS_B)):
        made.append(make_project(name, parts))
    a, b = made
    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        pg = br.new_page(viewport={"width": 1300, "height": 800})
        forced = [False]      # while a failure is forced, its console errors are expected
        pg.on("pageerror", lambda e: None if forced[0] else errs.append("pageerror " + str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and not forced[0] and "status of 401" not in m.text else None)
        fetched = []
        pg.on("request", lambda r: fetched.append(r.url) if MESH.search(r.url) else None)
        ev = pg.evaluate

        def settle():
            pg.wait_for_timeout(700)      # not time.sleep: routed requests are handled meanwhile

        def go(hash_):
            ev("h => { location.hash = h; }", "#/" + hash_)

        def until(expr, what, timeout=30000):
            try:
                pg.wait_for_function(expr, timeout=timeout)
                return True
            except Exception:
                check(what, False, "timed out")
                return False

        def asm(slug):
            go(slug + "/assembly")
            until(f"CLAD.S.view === 'asm' && CLAD.S.project?.slug === '{slug}' && CLAD.asmRecs.length === 3", f"assembly of {slug} shows")
            settle()

        def part(slug, name, faces):
            go(f"{slug}/part/{name}")
            until(f"CLAD.S.view === 'part' && CLAD.S.mesh?.faces.length === {faces}", f"part {name} shows")
            settle()

        def home():
            go("")
            until("CLAD.S.view === 'home' && !document.querySelector('#home').hidden", "start page shows")
            settle()

        def state():
            return ev("""() => ({ recs: CLAD.asmRecs.length, mesh: !!CLAD.S.mesh, geometries: CLAD.renderer.info.memory.geometries,
              drawn: CLAD.world.children.length, overlay: CLAD.overlay.items.length })""")

        def empty(s, base):
            return s["recs"] == 0 and not s["mesh"] and s["drawn"] == 0 and s["overlay"] == 0 and s["geometries"] <= base

        pg.goto(BASE + "/")
        until("window.CLAD && CLAD.S.view === 'home'", "start page shows")
        settle()
        base = state()["geometries"]

        print("== within a project")
        asm(a)
        check("first visit downloads one mesh per shape", len(fetched) == 2, fetched)
        check("the mesh arrays are used, not copied",
              ev("CLAD.asmRecs.every(r => r.geo.attributes.position.array === r.mesh.positions && r.geo.index.array === r.mesh.indices)"))
        part(a, "block", 6)
        fetched.clear()
        asm(a)
        check("assembly -> part -> assembly downloads no mesh again", not fetched, fetched)

        print("== a new version frees the old shape")
        before = state()["geometries"]
        old = version_of(a, "block")
        api(f"/api/projects/{a}/versions?part=block", "POST", {"source": H + "part = Box(16, 16, 12, align=MIN)\n", "message": "taller"})
        new = version_of(a, "block")
        until(f"CLAD.asmRecs.some(r => r.vid === {new}) && !CLAD.asmRecs.some(r => r.vid === {old})", "the new version arrives")
        settle()
        check("no geometry of the old version stays on the GPU", state()["geometries"] == before, (before, state()["geometries"]))

        print("== leaving a project")
        home()
        check("the start page holds nothing of the assembly", empty(state(), base), state())
        fetched.clear()
        asm(a)
        check("coming back loads the meshes again (the cache was emptied)", len(fetched) == 2, fetched)
        part(a, "tube", 4)
        home()
        check("the start page holds nothing of the part view", empty(state(), base), state())
        asm(a)
        fetched.clear()
        asm(b)
        asm(a)
        check("another project drops the old one's meshes", len(fetched) == 4, fetched)
        home()

        print("== leaving while loading")
        held = []
        a_ids = {version_of(a, n) for n in PARTS_A}
        hold = lambda url: bool(MESH.search(url)) and int(url.split("/versions/")[1].split("/")[0]) in a_ids
        pg.route(hold, lambda route: held.append(route))

        def release():
            for r in held:
                r.continue_()
            held.clear()
            pg.wait_for_timeout(1500)

        def requested(n):
            for _ in range(100):
                if len(held) >= n:
                    return
                pg.wait_for_timeout(100)
            check("the held requests were made", False, len(held))

        go(a + "/assembly"); requested(2)
        home(); release()
        check("assembly load that finishes on the start page leaves nothing", empty(state(), base), state())
        go(a + "/assembly"); requested(2)
        check("...and was not put into the cache", len(held) == 2, len(held))
        asm(b); release()
        names = ev("CLAD.asmRecs.map(r => r.inst.name)")
        check("assembly load that finishes late does not draw into the next project",
              len(names) == 3 and all(n.split()[0] in PARTS_B for n in names), names)
        home()
        go(a + "/part/block"); requested(1)
        part(b, "peg", 3); release()
        got = ev("({ slug: CLAD.S.project.slug, faces: CLAD.S.mesh?.faces.length, drawn: CLAD.world.children[0]?.geometry.index.count })")
        check("part load that finishes late does not draw into the next project", got["slug"] == b and got["faces"] == 3
              and got["drawn"] == ev("CLAD.S.mesh.indices.length"), got)
        go(a + "/part/block"); requested(1)
        home(); release()
        check("part load that finishes on the start page leaves nothing", empty(state(), base), state())
        pg.unroute(hold)

        print("== a failed load")
        forced[0] = True
        pg.route(MESH, lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail": "forced"}'))
        go(a + "/assembly")
        pg.wait_for_timeout(2000)
        check("forced failure: nothing shown", state()["recs"] == 0, state())
        pg.unroute(MESH)
        settle()
        forced[0] = False
        go(a + "/part/tube")      # within the project: nothing is released on the way
        until("CLAD.S.view === 'part' && CLAD.S.mesh?.faces.length === 4", "part shows")
        fetched.clear()
        asm(a)
        check("a failed load is tried again", state()["recs"] == 3 and len(fetched) == 2, (state(), fetched))

        print("== the JSON fallback")
        home()
        forced[0] = True      # loadMesh warns and takes the JSON route
        binary = re.compile(r"/mesh\.bin")
        pg.route(binary, lambda route: route.fulfill(status=404, body=""))
        asm(a)
        forced[0] = False
        check("JSON meshes become typed arrays, shared with the geometry", ev("""CLAD.asmRecs.every(r => r.mesh.positions instanceof Float32Array
              && r.mesh.indices instanceof Uint32Array && r.geo.attributes.position.array === r.mesh.positions)"""))
        pg.unroute(binary)

        check("no console errors", not errs, errs[:6])
        br.close()
finally:
    for slug in made:
        try:
            api(f"/api/projects/{slug}", "DELETE")
        except Exception:
            pass
    if proc:
        proc.terminate(); proc.wait(15)
        shutil.rmtree(tmp, ignore_errors=True)

print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if res and all(res) else 1)
