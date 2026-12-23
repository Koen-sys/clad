"""Clad as an OAuth 2.1 authorization server for its own MCP endpoint (MCP authorization spec 2025-11-25).

Public clients only (no secrets): dynamic client registration, authorization code with PKCE S256, rotating refresh
tokens with reuse detection, revocation. Tokens are random strings stored as SHA-256 hashes and bound to the resource
`<origin>/mcp`. An MCP token acts as one user and is worthless on /api/*.

Origins: the metadata URLs must equal the address the client typed, so the origin comes from the request, but only for
CLAD_PUBLIC_URL, CLAD_MCP_ORIGINS and loopback; every other Host is refused (DNS rebinding).
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import auth

router = APIRouter()
_db = None

SCOPE = "clad"
CLAUDE_AI_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
ACCESS_PREFIX, REFRESH_PREFIX, CODE_PREFIX, CLIENT_PREFIX = "clad_at_", "clad_rt_", "clad_ac_", "clad_client_"
TOKEN_PREFIXES = (ACCESS_PREFIX, REFRESH_PREFIX, CODE_PREFIX)
CODE_TTL = 60
PENDING_TTL = 600
REFRESH_TTL = 30 * 86400
MAX_CLIENTS = 5000
MAX_BODY = 16 * 1024


def access_ttl():
    try:
        return max(5, int(os.environ.get("CLAD_MCP_ACCESS_TTL", "3600")))
    except ValueError:
        return 3600


TABLES = """
CREATE TABLE IF NOT EXISTS oauth_clients(
  client_id TEXT PRIMARY KEY, name TEXT NOT NULL, redirect_uris TEXT NOT NULL, created REAL NOT NULL, last_used REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_pending(
  rid_hash TEXT PRIMARY KEY, session_hash TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL, state TEXT, challenge TEXT NOT NULL, resource TEXT NOT NULL,
  expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_grants(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, client_id TEXT NOT NULL,
  client_name TEXT NOT NULL, resource TEXT NOT NULL, created REAL NOT NULL, last_used REAL, revoked REAL);
CREATE TABLE IF NOT EXISTS oauth_codes(
  code_hash TEXT PRIMARY KEY, grant_id INTEGER NOT NULL REFERENCES oauth_grants(id) ON DELETE CASCADE,
  redirect_uri TEXT NOT NULL, challenge TEXT NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS oauth_tokens(
  token_hash TEXT PRIMARY KEY, grant_id INTEGER NOT NULL REFERENCES oauth_grants(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_oauth_tokens_grant ON oauth_tokens(grant_id);
CREATE INDEX IF NOT EXISTS ix_oauth_grants_user ON oauth_grants(user_id);
"""


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _new(prefix):
    return prefix + secrets.token_urlsafe(32)


# ------------------------------------------------------------------ origins
def _hdr(headers, name):
    for k, v in headers:
        if k == name:
            return v.decode("latin-1")
    return None


def _norm_origin(url):
    """'https://Host:443/x' -> ('https', 'host'); None when it is not an http(s) origin."""
    try:
        u = urlsplit(url.strip())
        scheme, host, port = u.scheme.lower(), (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host or u.username is not None:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443}[scheme]:
        host = f"{host}:{port}"
    return scheme, host


def configured_origins():
    raw = [os.environ.get("CLAD_PUBLIC_URL", "")] + os.environ.get("CLAD_MCP_ORIGINS", "").split(",")
    return [o for o in (_norm_origin(x) for x in raw if x.strip()) if o]


_HOST_RE = re.compile(r"^(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9._-]+)(:\d{1,5})?$")


def request_origin(scope):
    """The origin this request was addressed to, or None when that Host is not allowed."""
    host = (_hdr(scope.get("headers", []), b"host") or "").strip().lower()
    m = _HOST_RE.match(host)
    if not m:
        return None
    for scheme, netloc in configured_origins():
        default = ":443" if scheme == "https" else ":80"
        if host == netloc or host == netloc + default:
            return f"{scheme}://{netloc}"
    if m.group(1).strip("[]") in LOOPBACK:
        return f"{scope.get('scheme', 'http')}://{host}"
    return None


def origin_header_ok(scope):
    """A browser's Origin header, when present, must be one of the allowed origins."""
    value = _hdr(scope.get("headers", []), b"origin")
    if value is None:
        return True
    o = _norm_origin(value)
    return bool(o) and (o in configured_origins() or o[1].rsplit(":", 1)[0].strip("[]") in LOOPBACK
                        or o[1].strip("[]") in LOOPBACK)


def resource_of(origin):
    return origin + "/mcp"


def metadata_url(origin):
    return origin + "/.well-known/oauth-protected-resource/mcp"


def _require_origin(request):
    origin = request_origin(request.scope)
    if not origin:
        raise HTTPException(421, "this address is not configured for this Clad server (set CLAD_PUBLIC_URL)")
    if not origin_header_ok(request.scope):
        raise HTTPException(403, "cross-origin request refused")
    return origin


# ------------------------------------------------------------------ rate limit + cleanup
_HITS = {}
_HITS_LOCK = threading.Lock()


def _limit(kind, request, per_window, window):
    key = (kind, request.client.host if request.client else "?")
    now = time.time()
    with _HITS_LOCK:
        hits = [t for t in _HITS.get(key, []) if now - t < window]
        if len(hits) >= per_window:
            _HITS[key] = hits
            raise HTTPException(429, "too many requests, try again later")
        hits.append(now)
        _HITS[key] = hits
        if len(_HITS) > 10000:
            for k in list(_HITS)[:5000]:
                _HITS.pop(k, None)


def reset_rate_limits():
    with _HITS_LOCK:
        _HITS.clear()


_last_cleanup = 0.0


def cleanup(force=False):
    global _last_cleanup
    now = time.time()
    if not force and now - _last_cleanup < 600:
        return
    _last_cleanup = now
    with _db() as con:
        con.execute("DELETE FROM oauth_pending WHERE expires < ?", (now,))
        con.execute("DELETE FROM oauth_codes WHERE expires < ?", (now - 600,))       # kept a while to detect replays
        con.execute("DELETE FROM oauth_tokens WHERE expires < ?", (now,))
        con.execute("DELETE FROM oauth_grants WHERE (revoked IS NOT NULL AND revoked < ?) OR (created < ? AND id NOT IN "
                    "(SELECT grant_id FROM oauth_tokens) AND id NOT IN (SELECT grant_id FROM oauth_codes))",
                    (now - 86400, now - 3600))
        # never-used registrations go after a day, others after 30 days without use and without a live grant
        con.execute("DELETE FROM oauth_clients WHERE client_id NOT IN (SELECT client_id FROM oauth_grants) AND "
                    "((last_used = created AND created < ?) OR last_used < ?)", (now - 86400, now - 30 * 86400))


# ------------------------------------------------------------------ metadata
@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource(request: Request):
    origin = _require_origin(request)
    return {"resource": resource_of(origin), "authorization_servers": [origin], "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"], "resource_name": "Clad"}


@router.get("/.well-known/oauth-authorization-server")
def authorization_server(request: Request):
    origin = _require_origin(request)
    return {"issuer": origin, "authorization_endpoint": origin + "/oauth/authorize",
            "token_endpoint": origin + "/oauth/token", "registration_endpoint": origin + "/oauth/register",
            "revocation_endpoint": origin + "/oauth/revoke", "scopes_supported": [SCOPE],
            "response_types_supported": ["code"], "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"], "revocation_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True}


# ------------------------------------------------------------------ registration
_LOOPBACK_NETLOC = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$")


def loopback_key(uri):
    """A loopback redirect URI without its port (RFC 8252 7.3), or None when it is not an acceptable one."""
    if not isinstance(uri, str) or len(uri) > 500 or any(c <= " " or c in "\\\x7f" or ord(c) > 126 for c in uri):
        return None
    try:
        u = urlsplit(uri)
        port = u.port
    except ValueError:
        return None
    if u.scheme != "http" or "#" in uri or not _LOOPBACK_NETLOC.match(u.netloc.lower()) or port == 0:
        return None
    return (u.hostname, u.path, u.query)


def redirect_allowed(uri):
    return uri == CLAUDE_AI_CALLBACK or loopback_key(uri) is not None


def _matches(uri, registered):
    if uri in registered:
        return redirect_allowed(uri)
    key = loopback_key(uri)
    return key is not None and any(loopback_key(r) == key for r in registered)


def _clean_name(name):
    name = "".join(c for c in str(name or "") if c.isprintable()).strip()
    return name[:80] or "Unnamed app"


def _oauth_error(error, description="", status=400):
    return JSONResponse({"error": error, "error_description": description}, status_code=status,
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


async def _body(request):
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise HTTPException(413, "request too large")
    return body


@router.post("/oauth/register")
async def register_client(request: Request):
    _require_origin(request)
    _limit("register", request, 20, 3600)
    try:
        data = json.loads(await _body(request))
        uris = data["redirect_uris"]
        assert isinstance(uris, list) and 0 < len(uris) <= 5
    except HTTPException:
        raise
    except Exception:
        return _oauth_error("invalid_client_metadata", "send JSON with 1 to 5 redirect_uris")
    if not all(redirect_allowed(u) for u in uris):
        return _oauth_error("invalid_redirect_uri", "only loopback (http://localhost, 127.0.0.1, [::1]) and " + CLAUDE_AI_CALLBACK)
    cleanup()
    cid = CLIENT_PREFIX + secrets.token_urlsafe(18)
    name, now = _clean_name(data.get("client_name")), time.time()
    with _db() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] >= MAX_CLIENTS:
            con.execute("DELETE FROM oauth_clients WHERE client_id IN (SELECT client_id FROM oauth_clients WHERE client_id "
                        "NOT IN (SELECT client_id FROM oauth_grants) ORDER BY last_used LIMIT 100)")
        con.execute("INSERT INTO oauth_clients(client_id, name, redirect_uris, created, last_used) VALUES(?,?,?,?,?)",
                    (cid, name, json.dumps(uris), now, now))
    return JSONResponse({"client_id": cid, "client_id_issued_at": int(now), "client_name": name, "redirect_uris": uris,
                         "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                         "response_types": ["code"], "scope": SCOPE}, status_code=201, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ consent
def _security_headers(redirect_uri=None):
    form = "form-action 'self'"
    if redirect_uri:                      # browsers apply form-action to the redirect that follows the POST
        u = urlsplit(redirect_uri)
        if "[" in u.netloc:
            form = None                   # CSP cannot name an IPv6 host
        else:
            form += f" {u.scheme}://{u.netloc}"
    csp = "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'"
    if form:
        csp += "; " + form
    return {"Content-Security-Policy": csp, "X-Frame-Options": "DENY", "Cache-Control": "no-store", "Pragma": "no-cache",
            "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}


def _page(body, status=200, redirect_uri=None):
    doc = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
           '<title>Connect to Clad</title><link rel="stylesheet" href="/style.css"><link rel="stylesheet" href="/account.css"></head>'
           f'<body><main id="acct"><div class="acct-card auth consent"><div class="acct-brand"><img src="/logo.png" alt="">Clad</div>{body}</div></main></body></html>')
    return HTMLResponse(doc, status_code=status, headers=_security_headers(redirect_uri))


def _error_page(message, status=400):
    return _page(f'<p><b>This sign-in request can\'t be used.</b></p><p class="mute">{html.escape(message)}</p>'
                 '<p class="mute">Start again from the app that sent you here.</p>', status)


def _redirect(uri, params, status=302):
    sep = "&" if urlsplit(uri).query else "?"
    return RedirectResponse(uri + sep + urlencode({k: v for k, v in params.items() if v is not None}), status_code=status,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _session(request):
    """(user principal, session hash) from the session cookie only: never loopback trust, never the service token."""
    cookie = request.cookies.get(auth.COOKIE)
    if not cookie:
        return None, None
    principal, _ = auth._principal_from_cookie(cookie)
    return principal, _sha(cookie) if principal else None


@router.get("/oauth/authorize")
def authorize_page(request: Request):
    origin = request_origin(request.scope)
    if not origin:
        return _error_page("This address is not configured for this Clad server.", 421)
    pairs = parse_qsl(request.url.query, keep_blank_values=True)
    q = dict(pairs)
    if len(q) != len(pairs):
        return _error_page("A parameter was sent twice.")
    with _db() as con:
        client = con.execute("SELECT * FROM oauth_clients WHERE client_id=?", (q.get("client_id", ""),)).fetchone()
    if not client:
        return _error_page("Unknown app (its registration may have expired). Clear the sign-in in the app and connect again.")
    redirect_uri = q.get("redirect_uri", "")
    if not _matches(redirect_uri, json.loads(client["redirect_uris"])):
        return _error_page("The return address is not the one this app registered.")
    state = q.get("state")

    def fail(error, description):
        return _redirect(redirect_uri, {"error": error, "error_description": description, "state": state, "iss": origin})

    if q.get("response_type") != "code":
        return fail("unsupported_response_type", "only code")
    if q.get("code_challenge_method") != "S256" or not re.match(r"^[A-Za-z0-9_-]{43}$", q.get("code_challenge", "")):
        return fail("invalid_request", "PKCE with S256 is required")
    if q.get("resource") != resource_of(origin):
        return fail("invalid_target", "resource must be " + resource_of(origin))
    if set(q.get("scope", "").split()) - {SCOPE, "offline_access"}:
        return fail("invalid_scope", "only " + SCOPE)
    principal, session_hash = _session(request)
    if not principal:
        nxt = "/oauth/authorize?" + request.url.query
        return RedirectResponse("/?next=" + quote(nxt, safe="") + "#/login", status_code=302,
                                headers={"Cache-Control": "no-store"})
    rid, now = secrets.token_urlsafe(32), time.time()
    with _db() as con:
        con.execute("UPDATE oauth_clients SET last_used=? WHERE client_id=?", (now, client["client_id"]))
        con.execute("DELETE FROM oauth_pending WHERE user_id=? AND rid_hash NOT IN (SELECT rid_hash FROM oauth_pending "
                    "WHERE user_id=? ORDER BY expires DESC LIMIT 20)", (principal["id"], principal["id"]))
        con.execute("INSERT INTO oauth_pending(rid_hash, session_hash, user_id, client_id, redirect_uri, state, challenge, "
                    "resource, expires) VALUES(?,?,?,?,?,?,?,?,?)",
                    (_sha(rid), session_hash, principal["id"], client["client_id"], redirect_uri, state,
                     q["code_challenge"], q["resource"], now + PENDING_TTL))
    e = html.escape
    where = ("claude.ai (the website)" if redirect_uri == CLAUDE_AI_CALLBACK
             else "a program running on the computer this browser is on")
    body = f"""<p><b class="consent-name">{e(client['name'])}</b> wants to connect to your Clad account.</p>
<p class="mute">The name is what the app says about itself; Clad can't verify it. Continue only if you just started this sign-in yourself.</p>
<p class="mute">Signed in as {e(principal['user']['email'])}.</p>
<p>It will be able to:</p>
<ul><li>read and change your projects: parts, assemblies and simulations, and create projects</li>
<li>read your messages and comments, including their pictures</li>
<li>post chat messages, replies and questions as Claude</li></ul>
<p class="mute">It cannot delete projects, resolve your comments, change the library, or see your password or keys. You can disconnect it in Settings.</p>
<p>After you choose, you return to <code class="consent-uri">{e(redirect_uri)}</code>, {where}.</p>
<form method="post" action="/oauth/authorize" class="acct-row consent-row">
<input type="hidden" name="request" value="{e(rid)}">
<button name="decision" value="deny">Deny</button><button class="primary" name="decision" value="allow">Allow</button></form>"""
    return _page(body, redirect_uri=redirect_uri)


@router.post("/oauth/authorize")
async def authorize_decide(request: Request):
    origin = request_origin(request.scope)
    if not origin:
        return _error_page("This address is not configured for this Clad server.", 421)
    sent = request.headers.get("origin")
    if sent is not None and _norm_origin(sent) != _norm_origin(origin):
        return _error_page("Cross-site request refused.", 403)
    form = dict(parse_qsl((await _body(request)).decode("latin-1")))
    principal, session_hash = _session(request)
    rid, decision, now = form.get("request", ""), form.get("decision"), time.time()
    if not principal or not rid or decision not in ("allow", "deny"):
        return _error_page("Missing or expired confirmation. Nothing was connected.", 403)
    with _db() as con:
        con.execute("BEGIN IMMEDIATE")
        p = con.execute("SELECT * FROM oauth_pending WHERE rid_hash=? AND session_hash=? AND user_id=? AND expires>?",
                        (_sha(rid), session_hash, principal["id"], now)).fetchone()
        if not p or resource_of(origin) != p["resource"]:
            return _error_page("Missing or expired confirmation. Nothing was connected.", 403)
        con.execute("DELETE FROM oauth_pending WHERE rid_hash=?", (p["rid_hash"],))
        if decision == "deny":
            return _redirect(p["redirect_uri"], {"error": "access_denied", "state": p["state"], "iss": origin}, 303)
        client = con.execute("SELECT name FROM oauth_clients WHERE client_id=?", (p["client_id"],)).fetchone()
        if not client:
            return _error_page("The app's registration is gone. Start again.")
        cur = con.execute("INSERT INTO oauth_grants(user_id, client_id, client_name, resource, created) VALUES(?,?,?,?,?)",
                          (principal["id"], p["client_id"], client["name"], p["resource"], now))
        code = _new(CODE_PREFIX)
        con.execute("INSERT INTO oauth_codes(code_hash, grant_id, redirect_uri, challenge, expires) VALUES(?,?,?,?,?)",
                    (_sha(code), cur.lastrowid, p["redirect_uri"], p["challenge"], now + CODE_TTL))
    return _redirect(p["redirect_uri"], {"code": code, "state": p["state"], "iss": origin}, 303)


# ------------------------------------------------------------------ tokens
def revoke_grant(con, grant_id):
    con.execute("DELETE FROM oauth_tokens WHERE grant_id=?", (grant_id,))
    con.execute("UPDATE oauth_grants SET revoked=? WHERE id=? AND revoked IS NULL", (time.time(), grant_id))


def revoke_user(con, user_id):
    for r in con.execute("SELECT id FROM oauth_grants WHERE user_id=? AND revoked IS NULL", (user_id,)).fetchall():
        revoke_grant(con, r["id"])
    con.execute("DELETE FROM oauth_pending WHERE user_id=?", (user_id,))


def _issue(con, grant_id, now):
    access, refresh = _new(ACCESS_PREFIX), _new(REFRESH_PREFIX)
    for token, kind, ttl in ((access, "access", access_ttl()), (refresh, "refresh", REFRESH_TTL)):
        con.execute("INSERT INTO oauth_tokens(token_hash, grant_id, kind, expires, created) VALUES(?,?,?,?,?)",
                    (_sha(token), grant_id, kind, now + ttl, now))
    return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": access_ttl(),
                         "refresh_token": refresh, "scope": SCOPE}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _form(raw):
    pairs = parse_qsl(raw.decode("latin-1"), keep_blank_values=True)
    form = dict(pairs)
    return form if len(form) == len(pairs) else None


def _s256(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@router.post("/oauth/token")
async def token(request: Request):
    origin = _require_origin(request)
    _limit("token", request, 60, 60)
    form = _form(await _body(request))
    if form is None:
        return _oauth_error("invalid_request", "a parameter was sent twice")
    cleanup()
    client_id = form.get("client_id", "")
    with _db() as con:
        if not con.execute("SELECT 1 FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone():
            return _oauth_error("invalid_client", "unknown client", 401)
    kind = form.get("grant_type")
    if kind == "authorization_code":
        return _from_code(form, client_id, origin)
    if kind == "refresh_token":
        return _from_refresh(form, client_id, origin)
    return _oauth_error("unsupported_grant_type")


def _from_code(form, client_id, origin):
    now = time.time()
    with _db() as con:
        con.execute("BEGIN IMMEDIATE")
        r = con.execute("SELECT c.*, g.client_id, g.resource, g.revoked FROM oauth_codes c JOIN oauth_grants g ON g.id=c.grant_id "
                        "WHERE c.code_hash=?", (_sha(form.get("code", "")),)).fetchone()
        if not r:
            return _oauth_error("invalid_grant", "unknown code")
        if r["used"]:
            revoke_grant(con, r["grant_id"])              # a replayed code: everything it gave is withdrawn
            return _oauth_error("invalid_grant", "code already used")
        if r["client_id"] != client_id:
            return _oauth_error("invalid_grant", "code was issued to another client")
        con.execute("UPDATE oauth_codes SET used=1 WHERE code_hash=?", (r["code_hash"],))
        error = None
        verifier = form.get("code_verifier", "")
        if r["revoked"] is not None or r["expires"] < now:
            error = ("invalid_grant", "code expired")
        elif form.get("redirect_uri") != r["redirect_uri"]:
            error = ("invalid_grant", "redirect_uri does not match")
        elif form.get("resource") != r["resource"] or r["resource"] != resource_of(origin):
            error = ("invalid_target", "resource does not match")
        elif not re.match(r"^[A-Za-z0-9\-._~]{43,128}$", verifier) or not hmac.compare_digest(_s256(verifier), r["challenge"]):
            error = ("invalid_grant", "code_verifier does not match")
        if error:
            revoke_grant(con, r["grant_id"])
            return _oauth_error(*error)
        return _issue(con, r["grant_id"], now)


def _from_refresh(form, client_id, origin):
    now = time.time()
    with _db() as con:
        con.execute("BEGIN IMMEDIATE")
        r = con.execute("SELECT t.*, g.client_id, g.resource, g.revoked FROM oauth_tokens t JOIN oauth_grants g ON g.id=t.grant_id "
                        "WHERE t.token_hash=? AND t.kind='refresh'", (_sha(form.get("refresh_token", "")),)).fetchone()
        if not r or r["client_id"] != client_id or r["revoked"] is not None:
            return _oauth_error("invalid_grant", "unknown refresh token")
        if r["used"]:
            revoke_grant(con, r["grant_id"])              # rotation reuse: someone has a copy
            return _oauth_error("invalid_grant", "refresh token already used")
        if r["expires"] < now:
            return _oauth_error("invalid_grant", "refresh token expired")
        if r["resource"] != resource_of(origin) or form.get("resource", r["resource"]) != r["resource"]:
            return _oauth_error("invalid_target", "resource does not match")
        if set(form.get("scope", "").split()) - {SCOPE, "offline_access"}:
            return _oauth_error("invalid_scope")
        con.execute("UPDATE oauth_tokens SET used=1 WHERE token_hash=?", (r["token_hash"],))
        return _issue(con, r["grant_id"], now)


@router.post("/oauth/revoke")
async def revoke(request: Request):
    _require_origin(request)
    _limit("revoke", request, 60, 60)
    form = _form(await _body(request)) or {}
    with _db() as con:
        r = con.execute("SELECT t.token_hash, t.kind, t.grant_id FROM oauth_tokens t JOIN oauth_grants g ON g.id=t.grant_id "
                        "WHERE t.token_hash=? AND g.client_id=?", (_sha(form.get("token", "")), form.get("client_id", ""))).fetchone()
        if r and r["kind"] == "refresh":
            revoke_grant(con, r["grant_id"])
        elif r:
            con.execute("DELETE FROM oauth_tokens WHERE token_hash=?", (r["token_hash"],))
    return Response(status_code=200, headers={"Cache-Control": "no-store"})


def verify_access(token, resource):
    """-> {"uid", "grant"} for a live access token issued for exactly this resource, else None."""
    if not token.startswith(ACCESS_PREFIX):
        return None
    now = time.time()
    with _db() as con:
        r = con.execute("SELECT g.id, g.user_id, g.resource, g.last_used FROM oauth_tokens t JOIN oauth_grants g ON g.id=t.grant_id "
                        "WHERE t.token_hash=? AND t.kind='access' AND t.expires>? AND g.revoked IS NULL",
                        (_sha(token), now)).fetchone()
        if not r or r["resource"] != resource:
            return None
        if not r["last_used"] or now - r["last_used"] > 30:
            con.execute("UPDATE oauth_grants SET last_used=? WHERE id=?", (now, r["id"]))
    return {"uid": r["user_id"], "grant": r["id"]}


# ------------------------------------------------------------------ settings: connected apps
def connected_apps(con, user_id):
    rows = con.execute("SELECT g.id, g.client_name, g.created, g.last_used, g.resource FROM oauth_grants g WHERE g.user_id=? "
                       "AND g.revoked IS NULL AND EXISTS(SELECT 1 FROM oauth_tokens t WHERE t.grant_id=g.id AND t.expires>?) "
                       "ORDER BY g.created DESC", (user_id, time.time())).fetchall()
    return [{"id": r["id"], "name": r["client_name"], "created": r["created"], "last_used": r["last_used"]} for r in rows]


@router.get("/api/me/mcp")
def mcp_settings(request: Request):
    p = auth.require_user(request)
    origin = request_origin(request.scope)
    with _db() as con:
        apps = connected_apps(con, p["id"])
    return {"url": resource_of(origin) if origin else None,
            "secure": bool(origin) and (origin.startswith("https://") or urlsplit(origin).hostname in LOOPBACK),
            "apps": apps}


@router.delete("/api/me/mcp/{grant_id}")
def disconnect(grant_id: int, request: Request):
    p = auth.require_user(request)
    with _db() as con:
        if not con.execute("SELECT 1 FROM oauth_grants WHERE id=? AND user_id=? AND revoked IS NULL", (grant_id, p["id"])).fetchone():
            raise HTTPException(404, "not found")
        revoke_grant(con, grant_id)
    return {"ok": True}


def register(app, appmod):
    global _db
    _db = appmod.db
    with appmod.db() as con:
        con.executescript(TABLES)
    app.include_router(router)
