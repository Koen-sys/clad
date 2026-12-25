"""A fake printer on 127.0.0.1 for the tests: a minimal MQTT 3.1.1 broker over TLS and an implicit FTPS server that
REQUIRES the data connection to resume the control connection's TLS session. Certificates are made when it starts.

Switches (attributes): code (the access code it accepts), report (answer pushall with a status), upload_refused,
storage_missing, drops_halfway, job (fields merged into the report). new_cert() changes both certificates.

As a program (for the browser test) it prints {"mqtt": port, "ftps": port} and then takes one JSON object per line on
stdin: {"set": {...}} | {"push": {...}} | {"new_cert": true} | {"get": true}; each is answered with one JSON line."""
import datetime
import json
import os
import socket
import ssl
import sys
import tempfile
import threading

SERIAL = "01P00A000000000"
CODE = "12345678"

REPORT = {
    "command": "push_status", "gcode_state": "IDLE", "gcode_file": "", "subtask_name": "", "mc_percent": 0,
    "mc_remaining_time": 0, "layer_num": 0, "total_layer_num": 0, "sdcard": True, "print_error": 0, "hms": [],
    "nozzle_temper": 99, "nozzle_target_temper": 99,
    "device": {"extruder": {"state": 0x02, "info": [{"id": 0, "temp": 27, "snow": 0xFFFF}, {"id": 1, "temp": 26, "snow": 0xFFFF}]},
               "bed": {"info": {"temp": 24}}, "ctc": {"info": {"temp": 25}}},
    "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
        {"id": "0", "tray_type": "PLA", "tray_color": "00AE42FF", "remain": 80},
        {"id": "1", "tray_type": "PETG", "tray_color": "FF6A13FF", "remain": -1}, {"id": "2"}, {"id": "3"}]}]},
    "vir_slot": [{"id": "255", "tray_type": "TPU", "tray_color": "101010FF"}, {"id": "254", "tray_type": ""}],
}


def _certificate(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "fake printer")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2)).sign(key, hashes.SHA256()))
    fd, path = tempfile.mkstemp(suffix=".pem", dir=directory)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return path


def _length(n):
    out = bytearray()
    while True:
        n, b = divmod(n, 128)
        out.append(b | (128 if n else 0))
        if not n:
            return bytes(out)


def _packet(head, body):
    return bytes([head]) + _length(len(body)) + body


def _utf(data, i):
    n = int.from_bytes(data[i:i + 2], "big")
    return data[i + 2:i + 2 + n], i + 2 + n


class FakePrinter:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="fakeprinter-")
        self.code, self.serial = CODE, SERIAL
        self.report, self.upload_refused, self.storage_missing, self.drops_halfway = True, False, False, False
        self.job, self.files = {}, {}
        self.published, self.passwords, self.client_ids, self.commands = [], [], [], []
        self.data_reused = []
        self.subscribers, self.lock = [], threading.Lock()
        self.new_cert()
        self.closed = False
        self._listeners = []
        self.mqtt_port = self._serve(self._mqtt)
        self.ftps_port = self._serve(self._ftps)

    def new_cert(self):
        for name in ("mqtt_ctx", "ftps_ctx"):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(_certificate(self.dir))
            setattr(self, name, ctx)

    def _serve(self, handler):
        server = socket.create_server(("127.0.0.1", 0))
        self._listeners.append(server)

        def accept():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                threading.Thread(target=self._client, args=(handler, conn), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        return server.getsockname()[1]

    def _client(self, handler, conn):
        try:
            conn.settimeout(20)
            handler(conn)
        except (OSError, ValueError, IndexError):
            pass
        finally:
            conn.close()

    def close(self):
        for s in self._listeners:
            s.close()

    # ------------------------------------------------------------ MQTT
    def full_report(self):
        return {**REPORT, "sdcard": not self.storage_missing, **self.job}

    def push(self, fields=None, raw=None):
        """Send a report to every subscriber. fields: merged into what pushall answers from now on."""
        if fields:
            self.job.update(fields)
        payload = raw if raw is not None else json.dumps({"print": {"command": "push_status", **(fields or self.full_report())}}).encode()
        topic = f"device/{self.serial}/report".encode()
        packet = _packet(0x30, len(topic).to_bytes(2, "big") + topic + payload)
        with self.lock:
            for tls in list(self.subscribers):
                try:
                    tls.sendall(packet)
                except OSError:
                    self.subscribers.remove(tls)

    def drop_status(self):
        with self.lock:
            for tls in self.subscribers:
                try:
                    socket.socket.shutdown(tls, socket.SHUT_RDWR)
                except OSError:
                    pass
            self.subscribers.clear()

    def _mqtt(self, conn):
        try:
            self._broker(conn)
        finally:
            with self.lock:
                self.subscribers = [t for t in self.subscribers if t.fileno() >= 0]

    def _broker(self, conn):
        with self.mqtt_ctx.wrap_socket(conn, server_side=True) as tls:
            tls.settimeout(120)
            buf = b""

            def exact(n):
                nonlocal buf
                while len(buf) < n:
                    got = tls.recv(4096)
                    if not got:
                        raise OSError("closed")
                    buf += got
                out, buf = buf[:n], buf[n:]
                return out

            authed = False
            while True:
                head = exact(1)[0]
                size, mult = 0, 1
                while True:
                    b = exact(1)[0]
                    size += (b & 127) * mult
                    mult *= 128
                    if not b & 128:
                        break
                body = exact(size)
                kind = head >> 4
                if kind == 1:                                   # CONNECT
                    _, i = _utf(body, 0)
                    flags, i = body[i + 1], i + 4
                    client_id, i = _utf(body, i)
                    user, i = _utf(body, i) if flags & 0x80 else (b"", i)
                    password, i = _utf(body, i) if flags & 0x40 else (b"", i)
                    self.client_ids.append(client_id.decode())
                    self.passwords.append(password.decode())
                    authed = user == b"bblp" and password.decode() == self.code
                    tls.sendall(_packet(0x20, bytes([0, 0 if authed else 5])))
                    if not authed:
                        return
                elif not authed:
                    return
                elif kind == 8:                                 # SUBSCRIBE
                    topic, _ = _utf(body, 2)
                    ok = topic.decode() == f"device/{self.serial}/report"
                    tls.sendall(_packet(0x90, body[:2] + bytes([0 if ok else 0x80])))
                    if ok:
                        with self.lock:
                            self.subscribers.append(tls)
                elif kind == 3:                                 # PUBLISH
                    topic, i = _utf(body, 0)
                    self.published.append((topic.decode(), body[i:].decode()))
                    if self.report and topic.decode() == f"device/{self.serial}/request" and b"pushall" in body:
                        self.push(None)
                elif kind == 12:
                    tls.sendall(b"\xd0\x00")
                elif kind == 14:
                    return

    # ------------------------------------------------------------ implicit FTPS
    def _ftps(self, conn):
        with self.ftps_ctx.wrap_socket(conn, server_side=True) as tls:
            ctx = tls.context
            lines = tls.makefile("rb")
            say = lambda text: tls.sendall((text + "\r\n").encode())
            say("220 fake printer")
            user, authed, protected, passive = "", False, False, None
            while True:
                line = lines.readline(4096).decode().rstrip("\r\n")
                if not line:
                    return
                command, _, arg = line.partition(" ")
                command = command.upper()
                self.commands.append(command if command == "PASS" else line)
                if command == "USER":
                    user = arg
                    say("331 password please")
                elif command == "PASS":
                    self.passwords.append(arg)
                    authed = user == "bblp" and arg == self.code
                    say("230 ok" if authed else f"530 login incorrect for {arg}")
                elif command == "QUIT":
                    say("221 bye")
                    return
                elif not authed:
                    say("530 log in first")
                elif command == "PBSZ":
                    say("200 ok")
                elif command == "PROT":
                    protected = arg == "P"
                    say("200 ok")
                elif command == "TYPE":
                    say("200 ok")
                elif command == "PASV":
                    passive = socket.create_server(("127.0.0.1", 0))
                    passive.settimeout(10)
                    p = passive.getsockname()[1]
                    say(f"227 Entering Passive Mode (10,255,255,1,{p >> 8},{p & 255})")      # a wrong address on purpose
                elif command == "SIZE":
                    say(f"213 {len(self.files[arg])}" if arg in self.files else "550 no such file")
                elif command == "DELE":
                    say("250 deleted" if self.files.pop(arg, None) is not None else "550 no such file")
                elif command in ("NLST", "STOR") and passive:
                    server, passive = passive, None
                    if (command == "STOR" and self.upload_refused) or self.storage_missing:
                        server.close()
                        say("550 failed")
                        continue
                    raw, _ = server.accept()
                    server.close()
                    say("150 go on")
                    data = ctx.wrap_socket(raw, server_side=True)
                    self.data_reused.append(data.session_reused)
                    if not (protected and data.session_reused):
                        data.close()
                        say("522 session reuse required")
                        continue
                    if command == "NLST":
                        data.sendall("".join(n + "\r\n" for n in self.files).encode())
                        try:
                            data.unwrap()
                        except OSError:
                            pass
                        data.close()
                    else:
                        got = b""
                        try:
                            while chunk := data.recv(65536):
                                got += chunk
                                if self.drops_halfway:
                                    self.files[arg] = got[: max(1, len(got) // 2)]
                                    data.close()
                                    socket.socket.shutdown(tls, socket.SHUT_RDWR)
                                    return
                        except ssl.SSLEOFError:
                            pass
                        self.files[arg] = got
                        data.close()
                    say("226 done")
                else:
                    say("502 no")


if __name__ == "__main__":
    printer = FakePrinter()
    print(json.dumps({"mqtt": printer.mqtt_port, "ftps": printer.ftps_port}), flush=True)
    for text in sys.stdin:
        msg = json.loads(text)
        for key, value in msg.get("set", {}).items():
            setattr(printer, key, value)
        if "push" in msg:
            printer.push(msg["push"])
        if msg.get("new_cert"):
            printer.new_cert()
            printer.drop_status()
        print(json.dumps({"files": {k: len(v) for k, v in printer.files.items()}, "published": printer.published}), flush=True)
