"""Addresses and TLS for the printer. Its certificate comes from Bambu's own CA, so it cannot be verified: the
SHA-256 fingerprint of the first successful connection is pinned instead, and checked right after the handshake,
before anything (the access code) is sent."""
import hashlib
import ipaddress
import os
import re
import socket
import ssl

HOSTNAME = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*")


class AddressError(ValueError):
    pass


class CertChanged(Exception):
    def __init__(self, fingerprint):
        super().__init__("certificate changed")
        self.fingerprint = fingerprint


def port(kind):
    name, default = {"mqtt": ("CLAD_PRINTER_MQTT_PORT", 8883), "ftps": ("CLAD_PRINTER_FTPS_PORT", 990)}[kind]
    return int(os.environ.get(name) or default)


def valid_host(host):
    """An IP address or a plain hostname: no scheme, port, path, spaces or zone."""
    if not host or len(host) > 253:
        return False
    try:
        return "%" not in str(ipaddress.ip_address(host))
    except ValueError:
        return bool(HOSTNAME.fullmatch(host))


def forbidden(address):
    a = ipaddress.ip_address(address.split("%")[0])
    a = getattr(a, "ipv4_mapped", None) or a
    if a.is_loopback:
        return os.environ.get("CLAD_PRINTER_ALLOW_LOOPBACK") != "1"
    return (a.is_link_local or a.is_multicast or a.is_unspecified
            or (a.version == 4 and (int(a) >> 24 == 0 or int(a) == 0xFFFFFFFF)))


def resolve(host):
    """-> the IP address to connect to (always a checked one, IPv4 first). Raises AddressError."""
    if not valid_host(host):
        raise AddressError("Enter an IP address or a plain hostname, without port or path.")
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise AddressError(f"The name {host} cannot be found on this network. Use the IP address.") from None
    found = sorted((i[4][0] for i in infos), key=lambda a: ":" in a)
    good = [a for a in found if not forbidden(a)]
    if not good:
        raise AddressError("This address is not allowed (loopback, link-local, multicast or unspecified).")
    return good[0]


class _Pinned(ssl.SSLSocket):
    def do_handshake(self, *args, **kwargs):
        super().do_handshake(*args, **kwargs)
        ctx = self.context
        ctx.seen = hashlib.sha256(self.getpeercert(binary_form=True) or b"").hexdigest()
        if ctx.pin and ctx.seen != ctx.pin:
            self.close()
            raise CertChanged(ctx.seen)


def tls_context(pin=None):
    """pin None = first use: accept and record (ctx.seen)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.sslsocket_class = _Pinned
    ctx.pin, ctx.seen = pin, None
    return ctx
