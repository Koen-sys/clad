"""Gzip for text responses (contract 36).

Static UI files are compressed once per file change and get an ETag of their own per encoding (static_response).
Other responses are compressed by GzipText, only when they declare a Content-Length: a response without one is a stream
(the event stream, MCP) and passes through untouched. Login and OAuth answers are never compressed.
"""
import gzip

import anyio.to_thread
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse

TYPES = {"text/html", "text/css", "text/javascript", "application/javascript", "application/json", "image/svg+xml", "text/plain"}
NEVER = ("/api/auth/", "/api/me/", "/api/printer", "/oauth", "/.well-known/", "/mcp")      # anything that deals in secrets, MCP
MIN_SIZE, MAX_SIZE = 500, 16 * 1024 * 1024
_static: dict = {}                              # path -> ((mtime_ns, size), gzipped bytes)


def _accepts(headers):
    for item in headers.get("accept-encoding", "").split(","):
        name, _, q = item.partition(";")
        if name.strip().lower() == "gzip":
            return q.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
    return False


def _type(headers):
    return headers.get("content-type", "").partition(";")[0].strip().lower()


def static_response(path, stat_result, scope, status_code=200, not_modified=None):
    """A UI file: identity (FileResponse: ETag, Range) or gzipped, each with its own ETag."""
    plain = FileResponse(path, status_code=status_code, stat_result=stat_result)
    req = Headers(scope=scope)
    if _type(plain.headers) not in TYPES or not MIN_SIZE <= stat_result.st_size <= MAX_SIZE:
        resp = plain
    else:
        plain.headers["vary"] = "Accept-Encoding"
        resp = plain
        if _accepts(req) and "range" not in req and status_code == 200:
            stamp = (stat_result.st_mtime_ns, stat_result.st_size)
            hit = _static.get(str(path))
            if not hit or hit[0] != stamp:
                with open(path, "rb") as f:
                    hit = _static[str(path)] = (stamp, gzip.compress(f.read(), 9, mtime=0))
            headers = {k: plain.headers[k] for k in ("content-type", "last-modified", "vary")}
            headers.update({"etag": plain.headers["etag"][:-1] + '-gz"', "content-encoding": "gzip"})
            resp = Response(hit[1], status_code, headers)
    if not_modified and not_modified(resp.headers, req):
        resp = NotModifiedResponse(resp.headers)        # keeps etag, vary, cache-control
    return resp


class GzipText:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "HEAD" or scope["path"].startswith(NEVER):
            return await self.app(scope, receive, send)
        accepts = _accepts(Headers(scope=scope))
        start, parts = None, []

        async def wrapped(message):
            nonlocal start
            if message["type"] == "http.response.start":
                h = Headers(raw=message.get("headers", []))
                size = h.get("content-length")
                if (message["status"] in (200, 201) and _type(h) in TYPES and size is not None and MIN_SIZE <= int(size) <= MAX_SIZE
                        and "content-encoding" not in h and "accept-encoding" not in h.get("vary", "").lower()):
                    MutableHeaders(scope=message).add_vary_header("Accept-Encoding")
                    if accepts:
                        start = message              # held until the whole body is in
                        return
                return await send(message)
            if start is None:
                return await send(message)
            if message["type"] != "http.response.body":      # pathsend: leave the file alone
                held, start = start, None
                await send(held)
                return await send(message)
            parts.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = await anyio.to_thread.run_sync(gzip.compress, b"".join(parts), 6)
            h = MutableHeaders(scope=start)
            h["content-encoding"], h["content-length"] = "gzip", str(len(body))
            if "etag" in h and not h["etag"].startswith("W/"):
                h["etag"] = "W/" + h["etag"]
            del h["accept-ranges"]
            await send(start)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapped)
