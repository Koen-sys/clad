"""What runs in the background: the status connection (one thread), the connection test and the test print (one of the
two at a time)."""
import logging
import secrets
import socket
import ssl
import threading
import time

from .. import heavy
from . import ftps, mqtt, net, report, store, tag

log = logging.getLogger("clad.printer")
OFFLINE_S = 90
PUSHALL_S = 300
BACKOFF = (5, 300)
TEST_S = 55
STATUS_S = 15
STEPS = (("reach", "Reach the printer"), ("login", "Log in (status connection)"), ("status", "Receive the printer's status"),
         ("storage", "Open the printer's storage"), ("upload", "Copy a test file and delete it"))
NEW_CERT = ("The printer shows another certificate than before, so the access code was not sent. This happens after some "
            "firmware updates or resets. If you expect it, choose Trust the new certificate.")
WRONG_CODE = "The printer did not accept the access code. Check it on the printer's screen and save it again."
NO_STORAGE = "The printer reports no USB drive or SD card. Put one in the printer and try again."
IDLE_PRINT = {"state": "idle", "percent": None, "file": None, "sent_at": None, "detail": None, "seen": False, "seen_at": None}


class Service:
    def __init__(self, m):
        self.m = m
        self.lock = threading.RLock()
        self.busy = None                    # "test" or "print" while one is running
        self._test_changed = {}
        self.thread = self.stop_event = None
        self.steps, self.passed = [], False
        self.testprint = dict(IDLE_PRINT)
        self._reset_status()

    # ------------------------------------------------------------ the status connection
    def _reset_status(self):
        self.state, self.updated, self.error, self.changed = {}, None, None, {}

    def start(self):
        """(Re)start the status connection, when a printer is saved and its certificate is trusted."""
        self.stop()
        row = store.load(self.m)
        with self.lock:
            self._reset_status()
            if not row or not row["fp_mqtt"] or mqtt.missing():
                return
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self._watch, args=(row, self.stop_event), daemon=True, name="clad-printer")
            self.thread.start()

    def stop(self):
        with self.lock:
            thread, event, self.thread, self.stop_event = self.thread, self.stop_event, None, None
        if event:
            event.set()
            thread.join(2)

    def _set(self, stop, **kw):
        with self.lock:
            if not stop.is_set():
                self.__dict__.update(kw)

    def _watch(self, row, stop):
        delay = BACKOFF[0]
        code = store.access_code(self.m, row)
        if code is None:
            self._set(stop, error="The saved access code cannot be read any more. Enter it again.")
            return

        def on_report(data):
            nonlocal delay
            with self.lock:
                if stop.is_set():
                    return
                self.state = report.merge(self.state, data)
                self.updated, self.error, delay = time.time(), None, BACKOFF[0]
                p = self.testprint
                if p["state"] == "sent" and not p["seen"] and report.is_job(self.state, p["file"]):
                    p.update(seen=True, seen_at=time.time())

        while not stop.is_set():
            link = None
            try:
                link = mqtt.Link(net.resolve(row["host"]), row["serial"], code, row["fp_mqtt"], on_report)
                link.open()
                asked = started = time.monotonic()
                while not (stop.is_set() or link.dropped or link.refused):
                    link.step()
                    now = time.monotonic()
                    if not link.ready and now - started > 15:
                        break
                    if link.ready and now - asked >= PUSHALL_S:
                        link.ask()
                        asked = now
                if link.refused == "code":
                    self._set(stop, error=WRONG_CODE)
                    return                  # no retries until the settings change
                if not stop.is_set():
                    self._set(stop, error="The connection to the printer was lost. Trying again.")
            except net.CertChanged as ex:
                self._set(stop, error=NEW_CERT, changed={**self.changed, "mqtt": ex.fingerprint})
                return
            except net.AddressError as ex:
                self._set(stop, error=str(ex))
            except Exception as ex:
                log.debug("printer connection failed: %s", type(ex).__name__)
                self._set(stop, error="The printer cannot be reached. Trying again.")
            finally:
                if link:
                    link.close()
            if stop.wait(delay):
                return
            delay = min(delay * 2, BACKOFF[1])

    def status(self):
        row = store.load(self.m)
        with self.lock:
            state, updated, error = self.state, self.updated, self.error
        online = bool(row and updated and time.time() - updated < OFFLINE_S)
        if row and not row["fp_mqtt"]:
            error = "Not connected yet: run Test connection in Settings."
        elif row and mqtt.missing():
            error = mqtt.missing()
        out = {"configured": bool(row), "online": online, "error": error, "updated": updated}
        out.update(report.status(state, row["model"] if row else ""))
        return out

    # ------------------------------------------------------------ one job at a time
    def run(self, kind, target, *args, prepare):
        """Start target(*args) in the background. -> False when a job is running already."""
        with self.lock:
            if self.busy:
                return False
            self.busy = kind
            prepare()

        def work():
            try:
                target(*args)
            except Exception:
                log.error("printer job failed", exc_info=True)
            finally:
                self.busy = None
        threading.Thread(target=work, daemon=True, name="clad-printer-job").start()
        return True

    def forget(self):
        """The settings changed: what was tested or sent is about another printer."""
        with self.lock:
            self.steps, self.passed, self.testprint = [], False, dict(IDLE_PRINT)

    # ------------------------------------------------------------ the connection test
    def start_test(self):
        def prepare():
            self.steps = [{"key": k, "label": v, "state": "waiting", "detail": None} for k, v in STEPS]
            self.passed, self.changed = False, {}
        return self.run("test", self._test, prepare=prepare)

    def test_answer(self):
        with self.lock:
            return {"running": self.busy == "test",
                    "passed": self.passed, "steps": [dict(s) for s in self.steps], "cert_changed": bool(self.changed)}

    def _step(self, key, state, detail=None):
        with self.lock:
            for s in self.steps:
                if s["key"] == key:
                    s.update(state=state, detail=detail)

    def _test(self):
        row = store.load(self.m)
        deadline = time.monotonic() + TEST_S
        try:
            self._test_steps(row, deadline)
        except Exception as ex:
            log.error("printer test failed: %s", type(ex).__name__)
            for s in self.steps:
                if s["state"] == "running":
                    self._step(s["key"], "failed", f"Unexpected error ({type(ex).__name__}).")
        with self.lock:
            for s in self.steps:
                if s["state"] in ("waiting", "running"):
                    s["state"] = "skipped"
            self.passed = all(s["state"] == "ok" for s in self.steps)
        self.start()
        with self.lock:                                     # start() forgets the FTPS certificate change
            self.changed = {**self.changed, **self._test_changed}

    def _test_steps(self, row, deadline):
        self._test_changed = {}
        self.stop()                                         # the printer allows only a few connections
        left = lambda limit: max(1, min(limit, deadline - time.monotonic()))
        self._step("reach", "running")
        code = store.access_code(self.m, row)
        missing = mqtt.missing()
        if code is None or missing:
            self._step("reach", "failed", missing or "The saved access code cannot be read any more. Enter it again.")
            return
        try:
            address = net.resolve(row["host"])
        except net.AddressError as ex:
            self._step("reach", "failed", str(ex))
            return
        shut = {}
        for kind in ("mqtt", "ftps"):
            try:
                socket.create_connection((address, net.port(kind)), left(6)).close()
            except OSError as ex:
                shut[kind] = "refused the connection" if isinstance(ex, ConnectionRefusedError) else "did not answer"
        if shut:
            names = {"mqtt": "status", "ftps": "file"}
            self._step("reach", "failed", " ".join(f"Port {net.port(k)} ({names[k]}) {v}." for k, v in shut.items())
                       + " Check the IP address, that the printer is on, and that this server is on the same network "
                         "(a router, guest network or virtual machine can be in between).")
        else:
            self._step("reach", "ok", "Both ports answer.")

        state = {}
        if "mqtt" not in shut:
            self._test_mqtt(row, address, code, state, left)
        if "ftps" not in shut:
            self._test_ftps(row, address, code, state, deadline)

    def _test_mqtt(self, row, address, code, state, left):
        def on_report(data):
            state.update(report.merge(state, data))

        self._step("login", "running")
        link = mqtt.Link(address, row["serial"], code, row["fp_mqtt"], on_report, timeout=left(8))
        try:
            link.open()
            end = time.monotonic() + left(10)
            while not (link.ready or link.refused or link.dropped) and time.monotonic() < end:
                link.step(0.2)
            if link.refused == "code":
                return self._step("login", "failed", WRONG_CODE)
            if not link.ready:
                return self._step("login", "failed", "The printer refused the status connection." if link.refused or link.dropped
                                  else "The printer did not answer the login.")
            store.trust(self.m, row["updated"], fp_mqtt=link.context.seen)
            self._step("login", "ok", "The printer accepted the access code.")
            self._step("status", "running")
            end = time.monotonic() + left(STATUS_S)
            while "gcode_state" not in state and not link.dropped and time.monotonic() < end:
                link.step(0.2)
            if "gcode_state" in state:
                now = time.time()
                with self.lock:
                    self.state, self.updated = dict(state), now
                self._step("status", "ok", "A status report arrived.")
            else:
                self._step("status", "failed", ("The printer closed the connection." if link.dropped else
                                                f"No status report within {STATUS_S} seconds.")
                           + " Check the serial number: the printer only answers to its own.")
        except net.CertChanged as ex:
            self._test_changed["mqtt"] = ex.fingerprint
            self._step("login", "failed", NEW_CERT)
        except (OSError, ssl.SSLError, ValueError) as ex:
            self._step("login", "failed", f"The secure connection failed ({type(ex).__name__}).")
        finally:
            link.close()

    def _test_ftps(self, row, address, code, state, deadline):
        name = f"clad-test-{secrets.token_hex(4)}.txt"
        current, sent = "storage", False
        self._step("storage", "running")
        try:
            with ftps.session(address, row["fp_ftps"], code, max(1, deadline - time.monotonic()), 8) as ftp:
                store.trust(self.m, row["updated"], fp_ftps=ftp.context.seen)
                ftp.names()
                if report.storage(state) is False:
                    return self._step("storage", "failed", NO_STORAGE)
                self._step("storage", "ok", "Logged in and listed the files.")
                current, sent = "upload", True
                self._step("upload", "running")
                ftps.upload(ftp, name, b"Clad connection test\n")
                ftp.delete(name)
                sent = False
                self._step("upload", "ok", "Copied, size checked, deleted.")
        except net.CertChanged as ex:
            self._test_changed["ftps"] = ex.fingerprint
            self._step(current, "failed", NEW_CERT)
        except ftps.ERRORS as ex:
            self._step(current, "failed", self._ftp_failure(current, ex, state))
        finally:
            if sent and not ftps.remove(address, row["fp_ftps"] or self._seen_ftps(row), code, name):
                with self.lock:
                    for s in self.steps:
                        if s["key"] == "upload":
                            s["detail"] = f"{s['detail'] or ''} {name} may be left on the printer: delete it there.".strip()

    def _seen_ftps(self, row):
        new = store.load(self.m)
        return new["fp_ftps"] if new else None

    @staticmethod
    def _ftp_failure(step, ex, state):
        if step in ("storage", "upload") and report.storage(state) is False:
            return NO_STORAGE
        n, what = ftps.code_of(ex), ftps.explain(ex)
        if n == "530":
            return "The printer did not accept the access code for file access."
        if step == "storage":
            return (f"The file connection failed: {what}. Check that a USB drive or SD card is in the printer. "
                    "It is not confirmed that every printer allows this in cloud mode.")
        if n:
            return f"The printer refused the file: {what}. Its storage may be missing, full or read-only."
        return f"Copying the file failed: {what}."

    # ------------------------------------------------------------ the test print
    def start_testprint(self, material, nozzle):
        def prepare():
            self.testprint = {**IDLE_PRINT, "state": "slicing", "percent": 0}
        return self.run("print", self._testprint, material, nozzle, prepare=prepare)

    def testprint_answer(self):
        with self.lock:
            return dict(self.testprint)

    def _print(self, **kw):
        with self.lock:
            self.testprint.update(kw)

    def _testprint(self, material, nozzle):
        row = store.load(self.m)
        scratch = self.m.DATA / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        try:
            with heavy.slot():
                data = tag.make(row["model"], nozzle, material, scratch)
        except Exception as ex:
            log.warning("slicing the test tag failed: %s", ex)
            return self._print(state="failed", percent=None, detail=f"Slicing failed: {str(ex)[:200]}")
        self._print(state="sending")
        code, address, name = store.access_code(self.m, row), None, None
        try:
            if code is None:
                raise ValueError("no code")
            address = net.resolve(row["host"])
            with ftps.session(address, row["fp_ftps"], code, 120, 30) as ftp:
                name = ftps.free_name(ftp.names(), time.strftime("Clad-test-%H%M"), ".gcode.3mf")
                ftps.upload(ftp, name, data, lambda done, total: self._print(percent=round(100 * done / total)))
            self._print(state="sent", percent=100, file=name, sent_at=time.time(), detail=None)
            return
        except net.CertChanged as ex:
            with self.lock:
                self.changed = {**self.changed, "ftps": ex.fingerprint}
            detail = NEW_CERT
        except net.AddressError as ex:
            detail = str(ex)
        except ftps.ERRORS as ex:
            detail = ("The saved access code cannot be read any more. Enter it again." if code is None
                      else "Sending failed. " + self._ftp_failure("upload", ex, self.state))
        if name and not ftps.remove(address, row["fp_ftps"], code, name):
            detail += f" A part of {name} may be left on the printer: delete it there."
        self._print(state="failed", percent=None, detail=detail)
