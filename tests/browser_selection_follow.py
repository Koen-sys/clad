"""Headless check that the selection (face, edge, vertex, point, part) moves along with its component: while it is dragged, after the
drop, along a mate, with the triad and with undo.
usage: python tests/browser_selection_follow.py [screens dir]     env: CLAD_URL (default: starts its own server on port 8859)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("CLAD_ROOT") or Path(__file__).resolve().parents[1])
BASE = os.environ.get("CLAD_URL", "http://127.0.0.1:8859")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / ".shots")
H = "from build123d import *\nMIN = (Align.CENTER, Align.CENTER, Align.MIN)\n"
PARTS = {"base": H + "part = Box(120, 30, 10, align=MIN)\n", "slide": H + "part = Box(20, 20, 20, align=MIN)\n"}
res, errs = [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" and not ok else ""), flush=True)


def api(path, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=180) as f:
        d = f.read()
        return json.loads(d) if d else None


def start_server():
    if "CLAD_URL" in os.environ:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="clad-selfollow-"))
    env = {**os.environ, "CLAD_DATA": str(tmp / "data"), "CLAD_WORK": str(tmp / "work"), "CLAD_BACKUP_DIR": str(tmp / "bk"),
           "CLAD_LIBRARY_SEED": "0", "LD_LIBRARY_PATH": f"{ROOT / 'syslibs/root/usr/lib/x86_64-linux-gnu'}"}
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port",
                             BASE.rsplit(":", 1)[1]], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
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


def make(mated):
    slug = api("/api/projects", "POST", {"name": f"selfollow-{int(mated)}-{int(time.time())}"})["slug"]
    ids = {}
    for part, src in PARTS.items():
        api(f"/api/projects/{slug}/parts", "POST", {"name": part})
        v = api(f"/api/projects/{slug}/parts/{part}/versions", "POST", {"source": src, "message": "test"})
        if v.get("status") not in (None, "ok"): sys.exit(f"build failed: {json.dumps(v)[:1500]}")
        ids[part] = api(f"/api/projects/{slug}/assembly/instances", "POST", {"part": part, "at": [0, 0, 10 if part == "slide" else 0]})["id"]
    for i in api(f"/api/projects/{slug}")["assembly"]["instances"]:      # the first build places its part by itself
        if i["id"] not in ids.values(): api(f"/api/projects/{slug}/assembly/instances/{i['id']}", "DELETE")
    if mated:
        api(f"/api/projects/{slug}/mates", "POST", {"type": "slider", "a": f"{ids['base']}:frame:0,0,10:1,0,0", "b": f"{ids['slide']}:frame:0,0,0:-1,0,0", "limits": [[-40, 40]]})
    return slug, ids


# distance (mm) between what is drawn for the selection and the component it is on, and how far the component moved
STATE = """id => { CLAD.scene.updateMatrixWorld(); const r = CLAD.asmRecs.find(r => r.inst.id === id), g = r.group.matrixWorld.elements;
  const d = CLAD.overlay.items.map(o => { const m = o.matrixWorld.elements; return Math.hypot(m[12]-g[12], m[13]-g[13], m[14]-g[14]); });
  return { n: d.length, off: Math.max(0, ...d), at: [g[12], g[13], g[14]] }; }"""

OUT.mkdir(parents=True, exist_ok=True)
proc, tmp = start_server()
try:
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for mated in (False, True):
            slug, ids = make(mated); sid = ids["slide"]; tag = "mated" if mated else "free"
            pg = b.new_page(viewport={"width": 1300, "height": 800})
            pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
            pg.goto(f"{BASE}/#/{slug}/assembly")
            pg.wait_for_function("window.CLAD && CLAD.shownMeshes().length === 2", timeout=40000); pg.wait_for_timeout(700)
            pg.evaluate("CLAD.nav.setView('iso', {animate:false})"); pg.wait_for_timeout(300)
            st = lambda: pg.evaluate(STATE, sid)
            px = lambda q: pg.evaluate("p => CLAD.toScreen(...p)", q)
            for kind, local in (("face", [0, 0, 20]), ("edge", [0, -10, 20]), ("vertex", [10, -10, 20]), ("point", [3, 2, 20]), ("part", [0, 0, 20])):
                if kind == "part": pg.evaluate("CLAD.S.mode = 'part'")
                else: pg.click(f"#modes [data-mode={kind}]")
                at = st()["at"]
                x, y = px([at[i] + local[i] for i in range(3)])
                pg.mouse.move(x, y); pg.mouse.click(x, y); pg.wait_for_timeout(250)
                s0 = st()
                sel = pg.evaluate("CLAD.S.selection.map(s => s.kind)")
                check(f"{tag} {kind}: selected and drawn on the component", sel == [kind] and s0["n"] > 0 and s0["off"] < 1e-3, [sel, s0])
                gx, gy = g = px([at[0], at[1], at[2] + 20])
                g1 = px([at[0] + 15, at[1], at[2] + 20])
                pg.mouse.move(gx, gy); pg.mouse.down()
                for k in range(1, 7): pg.mouse.move(gx + (g1[0] - g[0]) * k / 6, gy + (g1[1] - g[1]) * k / 6); pg.wait_for_timeout(40)
                s1 = st(); moved = sum((u - v) ** 2 for u, v in zip(s1["at"], s0["at"])) ** .5
                check(f"{tag} {kind}: follows during the drag", moved > 5 and s1["n"] > 0 and s1["off"] < 1e-3, [moved, s1])
                if kind == "face": pg.screenshot(path=str(OUT / f"selfollow-{tag}-drag.png"))
                pg.mouse.up(); pg.wait_for_timeout(700)
                s2 = st()
                check(f"{tag} {kind}: right after the drop", s2["n"] > 0 and s2["off"] < 1e-3, s2)
                pg.keyboard.press("Control+z"); pg.wait_for_timeout(700)
                s3 = st()
                check(f"{tag} {kind}: right after undo", s3["off"] < 1e-3 and max(abs(u - v) for u, v in zip(s3["at"], s0["at"])) < 0.01, s3)
                pg.evaluate("document.activeElement?.blur()"); pg.keyboard.press("Escape"); pg.wait_for_timeout(200)
                if pg.evaluate("CLAD.S.selection.length"): pg.evaluate("CLAD.S.selection = []; CLAD.paint()")
            pg.close()
        b.close()
finally:
    if proc: proc.terminate(); proc.wait(10)
    if tmp: shutil.rmtree(tmp, ignore_errors=True)
check("no page errors", not errs, errs)
print(f"{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)
