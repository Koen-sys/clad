"""Headless check of the library's Export / Import buttons (contract 51). Starts two servers of its own.
usage: tests/pw.sh tests/browser_library_transfer.py [screens dir]     env: CLAD_PYTHON = the project's Python (with the server)"""
import tmproot  # noqa: F401  (temp files are removed on exit)
import base64, json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request, zipfile
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PY = os.environ.get("CLAD_PYTHON", str(ROOT / ".venv/bin/python"))
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "screens")
TMP = Path(tempfile.mkdtemp(prefix="clad-libui-"))
res, errs, procs = [], [], []


def check(name, ok, extra=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if not ok and extra != "" else ""), flush=True)


def server(name, seed=()):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    env = {**os.environ, "CLAD_DATA": str(TMP / name / "data"), "CLAD_WORK": str(TMP / name / "work"),
           "CLAD_BACKUP_DIR": str(TMP / name / "bk"), "CLAD_SIGNUP": "open", "CLAD_LIBRARY_SEED": "0"}
    env.pop("LD_LIBRARY_PATH", None)
    libs = Path(os.environ.get("CLAD_SYSLIBS", ROOT / "syslibs")) / "root/usr/lib/x86_64-linux-gnu"
    if libs.exists():
        env["LD_LIBRARY_PATH"] = str(libs)
    if seed:
        subprocess.run([PY, "-c", f"from server import app, library; library.seed_missing({list(seed)!r})"], cwd=ROOT, env=env,
                       check=True, capture_output=True, timeout=300)
    log = open(TMP / f"{name}.log", "w")
    procs.append(subprocess.Popen([PY, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(port)],
                                  cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
    url = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(url + "/healthz", timeout=1); return url
        except OSError:
            time.sleep(0.2)
    raise SystemExit("server did not start")


def page(browser, url):
    ctx = browser.new_context(viewport={"width": 1400, "height": 800}, accept_downloads=True)
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append("pageerror " + str(e)))
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" and "status of 401" not in m.text else None)
    pg.on("dialog", lambda d: (errs.append("dialog " + d.message), d.dismiss()))
    r = ctx.request.post(url + "/api/auth/signup", data={"name": "Ada", "password": "correct horse"})
    assert r.ok, r.text()
    return ctx, pg


def slugs(path):
    with zipfile.ZipFile(path) as z:
        return sorted(i["slug"] for i in json.loads(z.read("data.json"))["items"])


def download(pg, click, name):
    with pg.expect_download() as d:
        click()
    d.value.save_as(TMP / name)
    return d.value.suggested_filename, slugs(TMP / name)


try:
    src_url = server("source", ["nema-17", "bearing-608", "bearing-625", "lm8uu"])
    dst_url = server("target")
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        ctx, pg = page(b, src_url)
        top = ctx.request.post(src_url + "/api/library/folders", data={"name": "Guides"}).json()["id"]
        sub = ctx.request.post(src_url + "/api/library/folders", data={"name": "Linear", "parent_id": top}).json()["id"]
        ctx.request.post(src_url + "/api/library/move", data={"slugs": ["lm8uu"], "folder_id": sub})
        pg.goto(src_url + "/#/library")
        expect(pg.locator(".libcard")).to_have_count(4)
        name, got = download(pg, lambda: pg.click("#libexport"), "all.cladlib")
        check("header Export: whole library", got == ["bearing-608", "bearing-625", "lm8uu", "nema-17"], got)
        check("file name", "-library-" in name and name.endswith(".cladlib"), name)
        row = pg.locator(f'.trow[data-f="{top}"]')
        row.click(button="right")
        name, got = download(pg, lambda: pg.locator(".libmenu button", has_text="Export folder").click(), "folder.cladlib")
        check("folder menu: Export folder", got == ["lm8uu"], got)
        pg.click("#libselbtn")
        for s in ("nema-17", "bearing-625"):
            pg.click(f'.libcard[data-slug="{s}"]')
        expect(pg.locator('[data-bulk="export"]')).to_have_text("Export 2")
        pg.screenshot(path=str(OUT / "library-export-select.png"))
        name, got = download(pg, lambda: pg.click('[data-bulk="export"]'), "two.cladlib")
        check("select mode: Export N", got == ["bearing-625", "nema-17"], got)
        ctx.close()

        ctx, pg = page(b, dst_url)
        pg.goto(dst_url + "/#/library")
        expect(pg.locator("#libimport")).to_be_visible()
        pg.set_input_files("#libfile", str(TMP / "all.cladlib"))
        expect(pg.locator("#toast")).to_have_text("Imported 4, updated 0, skipped 0", timeout=60000)
        expect(pg.locator(".libcard")).to_have_count(4)
        check("header Import: toast and cards", True)
        check("folders recreated", pg.locator("#libtree .tname", has_text="Linear").count() == 1)
        pg.wait_for_function("[...document.querySelectorAll('.libcard img')].every(i => i.complete && i.naturalWidth)", timeout=30000)
        pg.screenshot(path=str(OUT / "library-after-import.png"))
        data = base64.b64encode((TMP / "all.cladlib").read_bytes()).decode()
        drag = """([data, type]) => { const dt = new DataTransfer();
            dt.items.add(new File([Uint8Array.from(atob(data), c => c.charCodeAt(0))], 'x.cladlib'));
            document.querySelector('#libgrid').dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt })); }"""
        pg.evaluate(drag, [data, "dragenter"])
        check("drop overlay text", pg.locator("#dropov").inner_text().strip() == "Drop library file")
        pg.evaluate(drag, [data, "drop"])
        expect(pg.locator("#toast")).to_have_text("Imported 0, updated 0, skipped 4", timeout=60000)
        check("drop a .cladlib on the library page", True)
        pg.goto(dst_url + "/#/library/lm8uu")
        pg.wait_for_selector("#libvp canvas")
        time.sleep(1.5)
        pg.screenshot(path=str(OUT / "library-imported-viewer.png"))
        check("imported component opens in the viewer", "LM8UU" in pg.locator("#lib").inner_text().upper())
        ctx.close()
        b.close()
    check("no page errors", not errs, errs[:5])
finally:
    for pr in procs:
        pr.terminate()
        pr.wait(30)
    shutil.rmtree(TMP, ignore_errors=True)
print(f"{sum(res)}/{len(res)} passed")
sys.exit(0 if res and all(res) else 1)
