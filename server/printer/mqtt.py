"""MQTT over TLS to the printer: subscribe to its reports, and ask for one. NOTHING else is ever sent: Clad does not
control the printer. paho is imported lazily, so Clad starts without it."""
import json
import secrets

from . import net

MAX_MESSAGE = 1 << 20
PUSHALL = json.dumps({"pushing": {"sequence_id": "0", "command": "pushall"}})


def missing():
    try:
        import paho.mqtt.client  # noqa: F401
    except ImportError:
        return "The paho-mqtt package is not installed on the server (see requirements.txt)."
    return None


def request_status(client, serial):
    """The only publish in Clad. It takes no payload on purpose."""
    client.publish(f"device/{serial}/request", PUSHALL, qos=0)


class Link:
    """One connection. step() drives the network; refused/ready/dropped tell what happened.
    refused: None, "code" (wrong access code) or "other"."""

    def __init__(self, address, serial, code, pin, on_report, timeout=8):
        import paho.mqtt.client as paho

        class Capped(paho.Client):
            def _packet_read(self):                     # never buffer a huge message
                rc = super()._packet_read()
                return paho.MQTT_ERR_PROTOCOL if self._in_packet["remaining_length"] > MAX_MESSAGE else rc

        self.refused, self.ready, self.dropped = None, False, False
        self.serial, self.on_report = serial, on_report
        self.context = net.tls_context(pin)
        c = self.client = Capped(paho.CallbackAPIVersion.VERSION2, client_id="clad-" + secrets.token_hex(6))
        c.suppress_exceptions = True
        c.username_pw_set("bblp", code)
        c.tls_set_context(self.context)
        c.connect_timeout = timeout
        c.on_connect, c.on_subscribe, c.on_message, c.on_disconnect = self._connect, self._subscribe, self._message, self._disconnect
        self.address = address

    def open(self):
        """TCP and TLS (the pin is checked here, before the code leaves). Raises OSError / net.CertChanged."""
        self.client.connect(self.address, net.port("mqtt"), keepalive=30)

    def step(self, wait=0.5):
        import paho.mqtt.client as paho
        if self.client.loop(wait) != paho.MQTT_ERR_SUCCESS:
            self.dropped = True

    def ask(self):
        request_status(self.client, self.serial)

    def close(self):
        try:
            self.client.disconnect()
            sock = self.client.socket()
            if sock:
                sock.close()
        except (OSError, ValueError):
            pass

    def _connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            name = str(reason).lower()
            self.refused = "code" if "not authorized" in name or "user name or password" in name else "other"
        else:
            client.subscribe(f"device/{self.serial}/report", qos=0)

    def _subscribe(self, client, userdata, mid, reasons, properties):
        if any(r.is_failure for r in reasons):
            self.refused = "other"
        else:
            self.ready = True
            self.ask()

    def _message(self, client, userdata, msg):
        if len(msg.payload) > MAX_MESSAGE:
            return
        try:
            data = json.loads(msg.payload)
            report = data.get("print") if isinstance(data, dict) else None
            if isinstance(report, dict) and report.get("command", "push_status") == "push_status":
                self.on_report(report)
        except Exception:                               # a wild printer never takes the thread down
            pass

    def _disconnect(self, client, userdata, flags, reason, properties):
        self.dropped = True
