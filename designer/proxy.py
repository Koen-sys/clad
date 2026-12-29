#!/usr/bin/env python3
"""Egress proxy of the designer container: HTTP CONNECT to a fixed list of hosts on port 443, nothing else.

Env: PROXY_ALLOW (comma separated host names, exact matches), PROXY_PORT (3128). Denials are logged.
The default list is what Claude Code needs to sign in and work with telemetry and updates off
(https://code.claude.com/docs/en/network-config, "Network access requirements").
"""
import asyncio
import ipaddress
import os
import socket
import time

DEFAULT_ALLOW = "api.anthropic.com,claude.ai,platform.claude.com"
MAX_HEAD = 8192
HEAD_TIMEOUT = 15
CONNECT_TIMEOUT = 20
IDLE_TIMEOUT = 900          # s without a byte either way
MAX_TUNNELS = 64


def allow_list(text):
    return frozenset(h.strip().lower() for h in text.split(",") if h.strip())


def parse(head, allow):
    """The request head -> (host, None) when the tunnel may be opened, else (None, "status reason")."""
    words = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    if len(words) != 3 or not words[2].startswith("HTTP/1."):
        return None, "400 Bad Request"
    if words[0] != "CONNECT":
        return None, "405 Method Not Allowed"
    host, sep, port = words[1].rpartition(":")
    if not sep or port != "443" or host.lower() not in allow:
        return None, "403 Forbidden"
    return host.lower(), None


async def resolve(host):
    """Public addresses only: an allowed name must not lead into the private networks."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [i[4][0] for i in infos if ipaddress.ip_address(i[4][0]).is_global]


async def open_upstream(host):
    for ip in await resolve(host):
        try:
            return await asyncio.wait_for(asyncio.open_connection(ip, 443), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            continue
    raise OSError("no usable address")


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


class Proxy:
    def __init__(self, allow, connect=open_upstream):
        self.allow, self.connect, self.open = allow, connect, 0

    async def handle(self, reader, writer):
        peer = (writer.get_extra_info("peername") or ["?"])[0]
        up = None
        self.open += 1
        try:
            if self.open > MAX_TUNNELS:
                return await self.reply(writer, "503 Service Unavailable")
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
            except asyncio.LimitOverrunError:
                return await self.reply(writer, "431 Request Header Fields Too Large")
            host, error = parse(head, self.allow)
            if error:
                log("denied", peer, repr(head.split(b"\r\n", 1)[0][:200].decode("latin-1")), error)
                return await self.reply(writer, error)
            try:
                up_reader, up = await self.connect(host)
            except (OSError, asyncio.TimeoutError) as e:
                log("cannot connect", host, str(e)[:200])
                return await self.reply(writer, "502 Bad Gateway")
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            last = [time.monotonic()]
            pipes = [asyncio.create_task(self.pipe(reader, up, last)), asyncio.create_task(self.pipe(up_reader, writer, last))]
            try:
                while True:
                    done, _ = await asyncio.wait(pipes, timeout=30, return_when=asyncio.FIRST_COMPLETED)
                    if done or time.monotonic() - last[0] > IDLE_TIMEOUT:
                        break
            finally:
                for t in pipes:
                    t.cancel()
                await asyncio.gather(*pipes, return_exceptions=True)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            self.open -= 1
            for w in (up, writer):
                if w is not None:
                    w.close()

    @staticmethod
    async def pipe(reader, writer, last):
        while data := await reader.read(65536):
            last[0] = time.monotonic()
            writer.write(data)
            await writer.drain()

    @staticmethod
    async def reply(writer, status):
        writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()


async def main():
    allow = allow_list(os.environ.get("PROXY_ALLOW") or DEFAULT_ALLOW)
    port = int(os.environ.get("PROXY_PORT", "3128"))
    server = await asyncio.start_server(Proxy(allow).handle, "0.0.0.0", port, limit=MAX_HEAD)
    log(f"egress proxy on :{port}, allowed: {', '.join(sorted(allow))}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
