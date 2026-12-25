"""/api/printer (contract 29). Admins with a browser session only: server/auth.py refuses everyone else for every path
under /api/printer. register(app, m) with m = the server.app module."""
import asyncio
import json
import re

from fastapi import HTTPException, Request

from ..print import profiles
from . import mqtt, net, store, tag
from .service import Service

SERIAL = re.compile(r"[A-Z0-9]{8,32}")
CODE = re.compile(r"[A-Za-z0-9]{4,32}")
MAX_BODY = 4096
BUSY = "A test or test print is running: wait for it to finish."


async def _body(request):
    """Read by hand: FastAPI's own validation answers repeat the input, and the input holds the access code."""
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values() if v is not None):
        raise HTTPException(400, "expected a JSON object with text fields")
    return {k: v or "" for k, v in data.items()}


def register(app, m):
    with m.db() as con:
        store.migrate(con)
    service = m.printer = Service(m)
    app.router.on_startup.append(service.start)
    app.router.on_shutdown.append(service.stop)

    def machines():
        try:
            return profiles.presets().machines()
        except (OSError, KeyError):
            raise HTTPException(503, profiles.slicer_status()[1] or "The slicer's presets cannot be read.") from None

    def configured():
        row = store.load(m)
        if not row:
            raise HTTPException(409, "no printer is set up")
        return row

    def answer():
        row = store.load(m)
        if not row:
            return {"configured": False, "name": None, "model": None, "host": None, "serial": None, "has_code": False,
                    "trusted": False}
        return {"configured": True, **{k: row[k] for k in ("name", "model", "host", "serial")}, "has_code": True,
                "trusted": bool(row["fp_mqtt"] and row["fp_ftps"])}

    @app.get("/api/printer")
    def get_printer():
        return answer()

    @app.put("/api/printer")
    async def put_printer(request: Request):
        data = await _body(request)
        return await asyncio.to_thread(save, data)

    def save(data):
        name, model, host, serial, code = (data.get(k, "") for k in ("name", "model", "host", "serial", "code"))
        name = " ".join(name.split())[:60]
        if model not in machines():
            raise HTTPException(400, "Choose the printer's model.")
        if not net.valid_host(host):
            raise HTTPException(400, "Enter an IP address or a plain hostname, without port or path.")
        if not SERIAL.fullmatch(serial):
            raise HTTPException(400, "The serial number is 8 to 32 capital letters and digits.")
        if code and not CODE.fullmatch(code):
            raise HTTPException(400, "The access code is 4 to 32 letters and digits.")
        try:
            net.resolve(host)
        except net.AddressError as ex:
            raise HTTPException(400, str(ex)) from None
        with service.lock:
            if service.busy:
                raise HTTPException(409, BUSY)
            row = store.load(m)
            if not code and not (row and row["host"] == host and row["serial"] == serial):
                raise HTTPException(400, "Enter the access code." if not row else
                                    "Enter the access code again: the address or serial number changed.")
            store.save(m, name or model.removeprefix("Bambu Lab "), model, host, serial, code or None)
            service.forget()
        service.start()
        return answer()

    @app.delete("/api/printer")
    def delete_printer():
        with service.lock:
            if service.busy:
                raise HTTPException(409, BUSY)
            store.delete(m)
            service.forget()
        service.start()                     # stops the connection and forgets the status
        return answer()

    @app.post("/api/printer/test", status_code=202)
    def start_test():
        configured()
        if not service.start_test():
            raise HTTPException(409, BUSY)
        return service.test_answer()

    @app.get("/api/printer/test")
    def get_test():
        return service.test_answer()

    @app.post("/api/printer/trust", status_code=202)
    def trust_certificate():
        """Accept the certificate that was seen instead of the pinned one, then test again."""
        row = configured()
        with service.lock:
            if service.busy:
                raise HTTPException(409, BUSY)
            if not service.changed:
                raise HTTPException(409, "there is no new certificate to trust")
            store.trust(m, row["updated"], **{f"fp_{k}": v for k, v in service.changed.items()})
        service.start_test()
        return service.test_answer()

    @app.post("/api/printer/testprint", status_code=202)
    async def start_testprint(request: Request):
        data = await _body(request)
        return await asyncio.to_thread(testprint, data.get("material", ""), data.get("nozzle", "") or "0.4")

    def testprint(material, nozzle):
        row = configured()
        if mqtt.missing():
            raise HTTPException(503, mqtt.missing())
        if not row["fp_ftps"]:
            raise HTTPException(409, "Run Test connection first.")
        ok, message, _ = profiles.slicer_status()
        if not ok:
            raise HTTPException(503, message)
        try:
            tag.choices(row["model"], nozzle, material)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from None
        if not service.start_testprint(material, nozzle):
            raise HTTPException(409, BUSY)
        return service.testprint_answer()

    @app.get("/api/printer/testprint")
    def get_testprint():
        return service.testprint_answer()

    @app.get("/api/printer/status")
    def get_status():
        out = service.status()
        out["cert_changed"] = bool(service.changed)
        return out
