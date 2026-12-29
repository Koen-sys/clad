"""Contract 39: the designer's egress proxy: CONNECT to the allowed hosts on 443 only."""
import asyncio
import sys

from conftest import ROOT

sys.path.insert(0, str(ROOT / "designer"))
import proxy  # noqa: E402

ALLOW = proxy.allow_list(proxy.DEFAULT_ALLOW)


def test_parse():
    def p(line):
        return proxy.parse(line.encode() + b"\r\n\r\n", ALLOW)
    for h in ("api.anthropic.com", "claude.ai", "platform.claude.com", "API.Anthropic.com"):
        assert p(f"CONNECT {h}:443 HTTP/1.1") == (h.lower(), None)
    for target in ("example.com:443", "api.anthropic.com:80", "api.anthropic.com", "evil.api.anthropic.com:443",
                   "api.anthropic.com.evil.com:443", "api.anthropic.com.:443", "127.0.0.1:443", "clad:8801", "[::1]:443",
                   "user@api.anthropic.com:443", "statsig.anthropic.com:443"):
        assert p(f"CONNECT {target} HTTP/1.1") == (None, "403 Forbidden"), target
    for method in ("GET http://api.anthropic.com/", "POST http://clad:8801/api", "GET /"):
        assert p(f"{method} HTTP/1.1") == (None, "405 Method Not Allowed")
    assert p("garbage")[1] == "400 Bad Request"


def test_private_addresses_are_refused(monkeypatch):
    async def go():
        loop = asyncio.get_running_loop()
        answers = ["127.0.0.1", "10.0.0.5", "172.30.99.2", "169.254.169.254", "160.79.104.10"]

        async def fake(host, port, **kw):
            return [(2, 1, 6, "", (ip, port)) for ip in answers]
        monkeypatch.setattr(loop, "getaddrinfo", fake)
        return await proxy.resolve("api.anthropic.com")
    assert asyncio.run(go()) == ["160.79.104.10"]


def test_tunnel_and_denials(capsys):
    async def go():
        async def echo(r, w):
            while data := await r.read(100):
                w.write(data.upper())
                await w.drain()
            w.close()
        upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        asked = []

        async def connect(host):
            asked.append(host)
            return await asyncio.open_connection(*upstream.sockets[0].getsockname()[:2])
        server = await asyncio.start_server(proxy.Proxy(ALLOW, connect).handle, "127.0.0.1", 0, limit=proxy.MAX_HEAD)
        addr = server.sockets[0].getsockname()[:2]

        async def send(data):
            r, w = await asyncio.open_connection(*addr)
            w.write(data)
            return r, w
        r, w = await send(b"CONNECT api.anthropic.com:443 HTTP/1.1\r\nHost: x\r\n\r\n")
        assert b"200" in await r.readuntil(b"\r\n\r\n")
        w.write(b"hello")
        assert await r.readexactly(5) == b"HELLO"
        w.close()
        for bad, code in [(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n", b"403"),
                          (b"GET http://example.com/ HTTP/1.1\r\n\r\n", b"405"),
                          (b"CONNECT api.anthropic.com:443 HTTP/1.1\r\nX: " + b"a" * 20000, b"431")]:
            r, w = await send(bad)
            assert code in await asyncio.wait_for(r.read(200), 5), code
            w.close()
        assert asked == ["api.anthropic.com"]           # nothing else was ever dialled
        server.close()
        upstream.close()
    asyncio.run(go())
    assert "denied" in capsys.readouterr().out
