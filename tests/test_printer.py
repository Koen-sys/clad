"""Contract 29: the printer's settings, status connection, connection test and test print, against tests/fakeprinter.py."""
import inspect
import io
import json
import logging
import re
import socket
import ssl
import time
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

pytest.importorskip("paho.mqtt.client")

from fakeprinter import CODE, SERIAL, FakePrinter            # noqa: E402
from server.printer import ftps, mqtt, net, report, service as servicemod, store, tag          # noqa: E402
from server.print import profiles                             # noqa: E402

X2D = "Bambu Lab X2D"
ROOT = Path(__file__).resolve().parents[1]
ROUTES = [("GET", "/api/printer"), ("PUT", "/api/printer"), ("DELETE", "/api/printer"), ("POST", "/api/printer/test"),
          ("GET", "/api/printer/test"), ("POST", "/api/printer/trust"), ("POST", "/api/printer/testprint"),
          ("GET", "/api/printer/testprint"), ("GET", "/api/printer/status")]
need_slicer = pytest.mark.skipif(not profiles.slicer_status()[0], reason="Bambu Studio is not installed")


@pytest.fixture()
def fake(monkeypatch, appmod, admin):
    printer = FakePrinter()
    monkeypatch.setenv("CLAD_PRINTER_ALLOW_LOOPBACK", "1")
    monkeypatch.setenv("CLAD_PRINTER_MQTT_PORT", str(printer.mqtt_port))
    monkeypatch.setenv("CLAD_PRINTER_FTPS_PORT", str(printer.ftps_port))
    yield printer
    wait(lambda: not appmod.printer.busy, 90)
    admin.delete("/api/printer")
    printer.close()


def wait(done, seconds=20):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def body(**kw):
    return {"name": "Shop", "model": X2D, "host": "127.0.0.1", "serial": SERIAL, "code": CODE, **kw}


def save(admin, **kw):
    r = admin.put("/api/printer", json=body(**kw))
    assert r.status_code == 200, r.text
    return r.json()


def run_test(admin, path="/api/printer/test"):
    r = admin.post(path)
    assert r.status_code == 202, r.text
    wait(lambda: not admin.get("/api/printer/test").json()["running"], 70)
    return admin.get("/api/printer/test").json()


def steps(result):
    return {s["key"]: s["state"] for s in result["steps"]}


def detail(result, key):
    return next(s["detail"] for s in result["steps"] if s["key"] == key)


def ready(appmod, admin):
    save(admin)
    result = run_test(admin)
    assert result["passed"], result
    wait(lambda: not appmod.printer.busy)
    return result


# ------------------------------------------------------------------ who may
def test_only_admins_with_a_browser_session(appmod, admin, second, service):
    declared = {(m, r.path) for r in appmod.app.routes if getattr(r, "path", "").startswith("/api/printer")
                for m in r.methods if m != "HEAD"}
    assert declared == set(ROUTES)                       # a new route must be listed (and so checked) here
    token = (appmod.DATA / "service.token").read_text().strip()
    nobody = TestClient(appmod.app)
    for method, path in ROUTES:
        kw = {"json": body()} if method in ("PUT", "POST") else {}
        assert nobody.request(method, path, **kw).status_code == 401, path
        assert second.request(method, path, **kw).status_code == 403, path
        assert service.request(method, path, **kw).status_code == 403, path                     # loopback
        assert nobody.request(method, path, headers={"Authorization": f"Bearer {token}"}, **kw).status_code == 403, path
        from server import oauth
        for prefix in oauth.TOKEN_PREFIXES:
            for client in (nobody, service):
                r = client.request(method, path, headers={"Authorization": f"Bearer {prefix}abc"}, **kw)
                assert r.status_code == 403, (path, prefix, r.status_code)
    assert store.load(appmod) is None
    assert admin.get("/api/printer").json()["configured"] is False


# ------------------------------------------------------------------ settings
def test_validation_and_secrecy(appmod, admin, fake, caplog):
    caplog.set_level(logging.DEBUG)
    answers = []
    for bad in ({"host": "http://printer"}, {"host": "192.0.2.1:8883"}, {"host": "192.0.2.1/x"}, {"host": "a b"},
                {"host": "fe80::1%eth0"}, {"host": ""}, {"serial": "abc"}, {"serial": "01p00a000000000"},
                {"serial": "0" * 33}, {"code": "12 4"}, {"code": "123"}, {"model": "Prusa"}, {"code": ""},
                {"code": 12345678}, {"name": ["x", CODE]}):
        r = admin.put("/api/printer", json=body(**bad))
        assert r.status_code == 400, (bad, r.text)
        answers.append(r.text)
    for raw in (b"[\"" + CODE.encode() + b"\"]", CODE.encode() + b"{", b"x" * 9000):
        r = admin.put("/api/printer", content=raw)
        assert r.status_code in (400, 413)
        answers.append(r.text)
    out = save(admin)
    assert out == {"configured": True, "name": "Shop", "model": X2D, "host": "127.0.0.1", "serial": SERIAL,
                   "has_code": True, "trusted": False}
    row = store.load(appmod)
    assert CODE not in row["code_enc"] and store.access_code(appmod, row) == CODE
    assert (appmod.DATA / "secret.key").stat().st_mode & 0o777 == 0o600
    for f in appmod.DATA.glob("clad.db*"):
        assert CODE.encode() not in f.read_bytes()
    for path in ("/api/printer", "/api/printer/status", "/api/printer/test", "/api/printer/testprint"):
        answers.append(admin.get(path).text)
    assert save(admin, code="", name="New name")["name"] == "New name"           # same printer: the code is kept
    for change in ({"host": "127.0.0.2"}, {"serial": "01P00A000000001"}):
        r = admin.put("/api/printer", json=body(code="", **change))
        assert r.status_code == 400 and "again" in r.text
    assert store.load(appmod)["host"] == "127.0.0.1"
    result = run_test(admin)
    answers.append(json.dumps(result))
    assert not any(CODE in a for a in answers) and CODE not in caplog.text


@pytest.mark.parametrize("host", ["127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1", "localhost", "2130706433",
                                  "169.254.169.254", "fe80::1", "224.0.0.1", "ff02::1", "0.0.0.0", "::", "0.1.2.3",
                                  "255.255.255.255"])
def test_addresses_refused(monkeypatch, host):
    monkeypatch.delenv("CLAD_PRINTER_ALLOW_LOOPBACK", raising=False)
    with pytest.raises(net.AddressError):
        net.resolve(host)


def test_addresses_after_resolving(monkeypatch):
    def answer(*addresses):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (x, 0)) for x in addresses])
    monkeypatch.setenv("CLAD_PRINTER_ALLOW_LOOPBACK", "1")          # lifts the loopback rule only
    assert net.resolve("127.0.0.1") == "127.0.0.1"
    answer("169.254.1.1")
    with pytest.raises(net.AddressError):
        net.resolve("printer.example")
    monkeypatch.delenv("CLAD_PRINTER_ALLOW_LOOPBACK")
    answer("127.0.0.1")
    with pytest.raises(net.AddressError):
        net.resolve("printer.example")
    answer("fe80::2", "192.0.2.7")
    assert net.resolve("printer.example") == "192.0.2.7"            # the checked address is the one used
    assert net.valid_host("printer.local") and net.valid_host("2001:db8::1")


# ------------------------------------------------------------------ the test
def test_success(appmod, admin, fake):
    result = ready(appmod, admin)
    assert steps(result) == dict.fromkeys(("reach", "login", "status", "storage", "upload"), "ok")
    row = store.load(appmod)
    assert re.fullmatch("[0-9a-f]{64}", row["fp_mqtt"]) and re.fullmatch("[0-9a-f]{64}", row["fp_ftps"])
    assert admin.get("/api/printer").json()["trusted"] is True
    assert fake.files == {}                                                     # the test file is gone again
    deleted = [c for c in fake.commands if c.startswith("DELE")]
    assert len(deleted) == 1 and re.fullmatch(r"DELE clad-test-[0-9a-f]{8}\.txt", deleted[0])
    assert fake.data_reused and all(fake.data_reused)
    assert all(re.fullmatch("clad-[0-9a-f]{12}", c) for c in fake.client_ids)
    wait(lambda: admin.get("/api/printer/status").json()["online"])
    s = admin.get("/api/printer/status").json()
    assert s["state"] == "idle" and s["configured"] and s["error"] is None
    assert [n["name"] for n in s["nozzles"]] == ["Right", "Left"] and s["nozzles"][0]["temp"] == 27
    assert s["bed"] == {"temp": 24, "target": 0} and s["chamber"] == 25
    assert [(f["slot"], f["type"], f["remain"]) for f in s["filaments"]] == [
        ("A1", "PLA", 80), ("A2", "PETG", None), ("A3", None, None), ("A4", None, None), ("External right", "TPU", None)]
    # the only thing ever published
    assert fake.published and set(fake.published) == {(f"device/{SERIAL}/request", mqtt.PUSHALL)}
    assert json.loads(mqtt.PUSHALL) == {"pushing": {"sequence_id": "0", "command": "pushall"}}


def test_tls_1_2_file_server(appmod, admin, fake):
    fake.ftps_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ready(appmod, admin)
    assert fake.data_reused and all(fake.data_reused)


def test_one_publish_function_without_a_payload():
    code = {f.name: f.read_text() for f in (ROOT / "server/printer").glob("*.py")}
    assert sum(t.count(".publish(") for t in code.values()) == 1 and ".publish(" in code["mqtt.py"]
    assert list(inspect.signature(mqtt.request_status).parameters) == ["client", "serial"]


def test_wrong_code_stops_retrying(appmod, admin, fake, monkeypatch):
    monkeypatch.setattr(servicemod, "BACKOFF", (0.1, 0.2))
    save(admin, code="99999999")
    result = run_test(admin)
    assert steps(result) == {"reach": "ok", "login": "failed", "status": "skipped", "storage": "failed", "upload": "skipped"}
    assert "access code" in detail(result, "login") and "access code" in detail(result, "storage")
    assert "99999999" not in json.dumps(result) and store.load(appmod)["fp_mqtt"] is None
    # trusted before, then the code is changed on the printer
    save(admin)
    ready(appmod, admin)
    wait(lambda: fake.subscribers and admin.get("/api/printer/status").json()["online"])
    fake.code = "87654321"
    before = len(fake.passwords)
    fake.drop_status()
    wait(lambda: not appmod.printer.thread.is_alive())
    assert len(fake.passwords) == before + 1
    s = admin.get("/api/printer/status").json()
    assert "access code" in s["error"]


def test_no_report(appmod, admin, fake, monkeypatch):
    monkeypatch.setattr(servicemod, "STATUS_S", 1)
    fake.report = False
    save(admin)
    result = run_test(admin)
    assert steps(result)["login"] == "ok" and steps(result)["status"] == "failed" and steps(result)["upload"] == "ok"
    assert "serial number" in detail(result, "status") and not result["passed"]
    s = admin.get("/api/printer/status").json()
    assert s["online"] is False and s["state"] == "unknown" and s["percent"] is None and s["nozzles"] == []


@pytest.mark.parametrize("switch,step,words", [("upload_refused", "upload", "550"),
                                               ("storage_missing", "storage", "no USB drive or SD card"),
                                               ("drops_halfway", "upload", "failed")])
def test_storage_failures(appmod, admin, fake, switch, step, words):
    setattr(fake, switch, True)
    fake.files["keep.gcode.3mf"] = b"x"
    save(admin)
    result = run_test(admin)
    assert steps(result)[step] == "failed" and words in detail(result, step), result
    assert steps(result)["login"] == "ok" and not result["passed"]
    assert "may be left" not in detail(result, step)
    assert list(fake.files) == ["keep.gcode.3mf"]                 # a cut-off file is deleted, nothing else
    assert all("clad-test-" in c for c in fake.commands if c.startswith("DELE"))


def test_port_closed(appmod, admin, fake, monkeypatch):
    free = socket.create_server(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    monkeypatch.setenv("CLAD_PRINTER_MQTT_PORT", str(port))
    save(admin)
    result = run_test(admin)
    assert steps(result) == {"reach": "failed", "login": "skipped", "status": "skipped", "storage": "ok", "upload": "ok"}
    assert str(port) in detail(result, "reach") and "router" in detail(result, "reach")


def test_new_certificate_stops_before_the_code(appmod, admin, fake, monkeypatch):
    ready(appmod, admin)
    old = store.load(appmod)["fp_mqtt"]
    wait(lambda: fake.subscribers)
    fake.new_cert()
    before = len(fake.passwords)
    fake.drop_status()
    monkeypatch.setattr(servicemod, "BACKOFF", (0.1, 0.2))
    appmod.printer.start()
    wait(lambda: admin.get("/api/printer/status").json()["cert_changed"])
    assert "certificate" in admin.get("/api/printer/status").json()["error"]
    result = run_test(admin)
    assert result["cert_changed"] and "certificate" in detail(result, "login") and "certificate" in detail(result, "storage")
    assert len(fake.passwords) == before and store.load(appmod)["fp_mqtt"] == old
    result = run_test(admin, "/api/printer/trust")
    assert result["passed"] and not result["cert_changed"], result
    assert store.load(appmod)["fp_mqtt"] != old
    assert admin.post("/api/printer/trust").status_code == 409
    save(admin, code=CODE, host="127.0.0.2")                      # another address: the fingerprints go
    assert store.load(appmod)["fp_mqtt"] is None and store.load(appmod)["fp_ftps"] is None


def test_delete_forgets_and_stops(appmod, admin, fake):
    ready(appmod, admin)
    thread = appmod.printer.thread
    assert admin.delete("/api/printer").json()["configured"] is False
    assert not thread.is_alive() and store.load(appmod) is None
    s = admin.get("/api/printer/status").json()
    assert not s["configured"] and s["state"] == "unknown" and s["updated"] is None
    assert admin.post("/api/printer/test").status_code == 409


def test_shutdown_is_quick(appmod, admin, fake):
    ready(appmod, admin)
    t = time.monotonic()
    appmod.printer.stop()
    assert time.monotonic() - t < 2
    assert appmod.printer.stop in appmod.app.router.on_shutdown and appmod.printer.start in appmod.app.router.on_startup


# ------------------------------------------------------------------ the status
def test_wild_reports(appmod, admin, fake):
    ready(appmod, admin)
    wait(lambda: admin.get("/api/printer/status").json()["online"])
    for raw in (b"not json", b"[1]", b'{"print": 5}', b"[" * 100000, b'{"print": {"gcode_state": "' + b"x" * (2 << 20) + b'"}}'):
        fake.push(raw=raw)
    time.sleep(0.5)
    wait(lambda: appmod.printer.thread.is_alive() and admin.get("/api/printer/status").json()["online"], 30)
    fake.push({"gcode_state": {"a": 1}, "mc_percent": "NaN", "layer_num": 1e999, "device": "no", "ams": [1], "hms": "x",
               "gcode_file": "\ud800", "subtask_name": "\ud800", "nozzle_temper": True, "bed_temper": None, "print_error": -5, "vir_slot": 3, "vt_tray": []})
    fake.push({"gcode_state": "RUNNING", "mc_percent": 40, "mc_remaining_time": 3, "subtask_name": "part",
               "hms": [{"attr": 50331904, "code": 65543}, {"attr": "x"}], "print_error": 50348044})
    wait(lambda: admin.get("/api/printer/status").json()["state"] == "printing", 30)
    s = admin.get("/api/printer/status").json()
    assert (s["percent"], s["remaining_s"], s["job"]) == (40, 180, "part")
    assert [e["code"] for e in s["errors"]] == ["HMS_0300_0100_0001_0007", "0300_400C"]
    appmod.printer.updated -= 91
    s = admin.get("/api/printer/status").json()
    assert s["online"] is False and s["percent"] == 40 and s["updated"]          # the last values stay, with their time


def test_partial_reports_and_single_nozzle():
    state = report.merge({}, {"gcode_state": "RUNNING", "nozzle_temper": 219.6, "nozzle_target_temper": "220",
                              "bed_temper": 55, "chamber_temper": 30, "secret": "x",
                              "ams": {"tray_now": "1", "ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA"},
                                                                                  {"id": "1", "tray_type": "ABS"}]}]}})
    state = report.merge(state, {"mc_percent": 12, "ams": {"ams": [{"id": "0", "tray": [{"id": "1", "remain": 50}]}]}})
    s = report.status(state, "Bambu Lab P1S")
    assert "secret" not in state and s["percent"] == 12 and s["state"] == "printing"
    assert s["nozzles"] == [{"temp": 219.6, "target": 220, "name": None}]
    assert s["bed"] == {"temp": 55, "target": None} and s["chamber"] == 30 and s["layers"] is None
    assert [(f["type"], f["active"], f["remain"]) for f in s["filaments"]] == [("PLA", False, None), ("ABS", True, 50)]
    assert report.status(state, X2D)["nozzles"] == []               # the top-level value belongs to either nozzle
    packed = report.status({"device": {"bed": {"info": {"temp": 60 << 16 | 58}}, "extruder": {"state": 0x12, "info": [
        {"id": 0, "temp": 25}, {"id": 1, "temp": 220 << 16 | 219, "snow": 1}]}},
        "ams": {"ams": [{"id": "0", "tray": [{"id": "1", "tray_type": "PLA"}]}]}}, X2D)
    assert packed["bed"] == {"temp": 58, "target": 60} and packed["nozzles"][1] == {"temp": 219, "target": 220, "name": "Left"}
    assert packed["filaments"][0]["active"] is True
    assert [report.storage(x) for x in ({}, {"sdcard": False}, {"sdcard": True}, {"sdcard": "NO_SDCARD"}, {"home_flag": 0},
                                        {"home_flag": 0x100})] == [None, False, True, False, False, True]


def test_which_job():
    name = "Clad-test-1234.gcode.3mf"
    for fields in ({"subtask_name": "Clad-test-1234"}, {"gcode_file": "/x/Clad-test-1234.gcode.3mf"},
                   {"subtask_name": "clad-test-1234_plate_1"}):
        assert report.is_job({"gcode_state": "RUNNING", **fields}, name), fields
        assert not report.is_job({"gcode_state": "FINISH", **fields}, name)
    assert not report.is_job({"gcode_state": "RUNNING", "subtask_name": "Clad-test-1234-2"}, name)


# ------------------------------------------------------------------ the test print
def send(admin, **kw):
    r = admin.post("/api/printer/testprint", json={"material": "Bambu PLA Basic", "nozzle": "0.4", **kw})
    assert r.status_code == 202, r.text
    wait(lambda: admin.get("/api/printer/testprint").json()["state"] in ("sent", "failed"), 200)
    return admin.get("/api/printer/testprint").json()


@need_slicer
def test_testprint_never_overwrites_and_is_seen(appmod, admin, fake, monkeypatch):
    monkeypatch.setattr(tag, "make", lambda *a: b"G" * 200000)
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "Clad-test-1234" if fmt.startswith("Clad") else "x")
    save(admin)
    r = admin.post("/api/printer/testprint", json={"material": "Bambu PLA Basic"})
    assert r.status_code == 409 and "Test connection" in r.text
    ready(appmod, admin)
    assert admin.post("/api/printer/testprint", json={"material": "Cheese", "nozzle": "0.4"}).status_code == 400
    fake.files.update({"clad-test-1234.GCODE.3mf": b"old", "mine.3mf": b"m"})
    assert send(admin)["file"] == "Clad-test-1234-2.gcode.3mf"
    out = send(admin)
    assert out["file"] == "Clad-test-1234-3.gcode.3mf" and out["percent"] == 100 and out["sent_at"] and not out["seen"]
    assert fake.files["clad-test-1234.GCODE.3mf"] == b"old" and len(fake.files[out["file"]]) == 200000
    assert not any(c.startswith("DELE Clad") for c in fake.commands)
    wait(lambda: admin.get("/api/printer/status").json()["online"])
    fake.push({"gcode_state": "RUNNING", "subtask_name": "Something else"})
    time.sleep(0.4)
    assert admin.get("/api/printer/testprint").json()["seen"] is False
    fake.push({"gcode_state": "PREPARE", "subtask_name": "Clad-test-1234-3"})
    wait(lambda: admin.get("/api/printer/testprint").json()["seen"])
    assert admin.get("/api/printer/testprint").json()["seen_at"] >= out["sent_at"]


@need_slicer
@pytest.mark.parametrize("switch,words", [("upload_refused", "550"), ("drops_halfway", "failed")])
def test_testprint_failure(appmod, admin, fake, monkeypatch, switch, words):
    monkeypatch.setattr(tag, "make", lambda *a: b"G" * 500000)
    ready(appmod, admin)
    fake.files["mine.3mf"] = b"m"
    setattr(fake, switch, True)
    out = send(admin)
    assert out["state"] == "failed" and words in out["detail"] and out["file"] is None, out
    assert list(fake.files) == ["mine.3mf"] and "may be left" not in out["detail"]


@need_slicer
def test_the_tag_is_a_real_sliced_file(tmp_path):
    data = tag.make(X2D, "0.4", "Bambu PLA Basic", tmp_path)
    assert list(tmp_path.iterdir()) == []
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    assert {"Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5", "Metadata/slice_info.config", "Metadata/plate_1.png",
            "Metadata/plate_1_small.png", "3D/3dmodel.model", "Metadata/project_settings.config"} <= names
    assert not any(n.startswith("3D/Objects") for n in names)
    gcode = z.read("Metadata/plate_1.gcode")
    import hashlib
    assert z.read("Metadata/plate_1.gcode.md5").decode().lower() == hashlib.md5(gcode).hexdigest()
    assert b"; max_z_height: 2.00" in gcode and b"; total layer number: 10" in gcode and b"\nG1 " in gcode
    info = z.read("Metadata/slice_info.config").decode()
    assert 'key="printer_model_id" value="N6"' in info and 'type="PLA"' in info and 'support_used" value="false"' in info
    assert 'key="first_layer_time" value="-' not in info
    box = json.loads(z.read("Metadata/plate_1.json"))["bbox_all"]
    assert [round(box[2] - box[0], 2), round(box[3] - box[1], 2)] == [20, 20]


def test_slicer_the_server_may_not_enter(appmod, admin, monkeypatch, tmp_path):
    """Docker (contract 47): the slicer belongs to root and the AppImage's folders were 0700, so these answered 500."""
    (tmp_path / "app" / "bin").mkdir(parents=True)
    (tmp_path / "VERSION").write_text("x")
    monkeypatch.setenv("CLAD_SLICER", str(tmp_path))
    (tmp_path / "app").chmod(0)
    try:
        r = admin.get("/api/print-status")
        assert r.status_code == 200 and not r.json()["ok"] and "cannot be read" in r.json()["message"], r.text
        assert admin.get("/api/printer").status_code == 200 and admin.get("/api/printer/status").status_code == 200
        assert admin.put("/api/printer", json=body()).status_code == 503
        assert admin.get("/api/print-materials?printer=x").status_code == 503
    finally:
        (tmp_path / "app").chmod(0o755)
    assert 'chmod -R a+rX "$TARGET/app"' in (ROOT / "tools/install_slicer.sh").read_text()
