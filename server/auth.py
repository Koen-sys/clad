"""Accounts, sessions, service access and project authorization (one central ASGI middleware).

Principals: a logged-in user (session cookie), or the *service* (Authorization: Bearer <data/service.token>, or a
loopback client without a session cookie unless CLAD_TRUST_LOOPBACK=0). The service acts as admin.
"""
import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import time
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.responses import JSONResponse

from . import keys

log = logging.getLogger("clad.auth")

COOKIE = "clad_session"
SESSION_DAYS = 30
MODELS = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-haiku-5-5": "Haiku 5.5"}
DEFAULT_MODEL = "claude-opus-5-5"
MIN_PASSWORD = 8
FAIL_LIMIT, FAIL_WINDOW = 10, 15 * 60
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1

_db = None
_data = None
_service_token = None
CURRENT = contextvars.ContextVar("clad_principal", default=None)
router = APIRouter()

TABLES = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL DEFAULT '',
  pw_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
  model TEXT NOT NULL DEFAULT 'claude-opus-5-5', api_key_enc TEXT, api_key_hint TEXT, default_assistant TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created REAL NOT NULL, expires REAL NOT NULL, user_agent TEXT);
CREATE TABLE IF NOT EXISTS designer_runs(
  id INTEGER PRIMARY KEY, user_id INTEGER, project_id INTEGER, model TEXT, iterations INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'ok', created REAL NOT NULL);
"""


# ------------------------------------------------------------------ setup and migration
def _cols(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


def migrate(db_path, data, work, backup_dir):
    """Idempotent. Backs up data and work first when the accounts tables don't exist yet and there is data."""
    con = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        has_users = con.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone()
        has_projects = con.execute("SELECT 1 FROM sqlite_master WHERE name='projects'").fetchone()
        if not has_users and has_projects and con.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
            dest = backup_dir / f"backup-pre-accounts-{time.strftime('%Y%m%d-%H%M%S')}"
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(data, dest / "data")
            if work.exists():
                shutil.copytree(work, dest / "work", symlinks=True)
            print(f"clad: backed up data and work to {dest}", file=sys.stderr)
        con.executescript(TABLES)
        con.execute("BEGIN IMMEDIATE")
        pc = _cols(con, "projects")
        if "owner_id" not in pc:
            con.execute("ALTER TABLE projects ADD COLUMN owner_id INTEGER REFERENCES users(id)")
        if "assistant" not in pc:
            con.execute("ALTER TABLE projects ADD COLUMN assistant TEXT NOT NULL DEFAULT 'builtin'")
            con.execute("UPDATE projects SET assistant='resident'")      # everything that existed was made by the resident Claude
        if "name_auto" not in pc:
            con.execute("ALTER TABLE projects ADD COLUMN name_auto INTEGER NOT NULL DEFAULT 0")
        if "default_assistant" not in _cols(con, "users"):      # contract 7: single nullable column, no backup needed
            con.execute("ALTER TABLE users ADD COLUMN default_assistant TEXT")
        if "images" not in _cols(con, "messages"):
            con.execute("ALTER TABLE messages ADD COLUMN images TEXT")
        con.execute("CREATE INDEX IF NOT EXISTS ix_projects_owner ON projects(owner_id)")
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        con.execute("COMMIT")
    finally:
        con.close()


def init(db, db_path, data, work, backup_dir):
    global _db, _data, _service_token
    _db, _data = db, data
    migrate(db_path, data, work, backup_dir)
    keys.init(data)
    f = data / "service.token"
    if not f.exists():
        try:
            keys.write_secret_file(f, secrets.token_urlsafe(32))
        except FileExistsError:
            pass
    os.chmod(f, 0o600)
    _service_token = f.read_text().strip()


# ------------------------------------------------------------------ passwords
def hash_password(pw: str) -> str:
    import base64
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    b = lambda x: base64.b64encode(x).decode()
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b(salt)}${b(h)}"


def verify_password(pw: str, stored: str) -> bool:
    import base64
    try:
        scheme, n, r, p, salt, h = stored.split("$")
        if scheme != "scrypt":
            return False
        want = base64.b64decode(h)
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(want))
        return hmac.compare_digest(got, want)
    except Exception:
        return False


_DUMMY = None


def _dummy_verify(pw):
    """Spend the same time for an unknown email as for a wrong password."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password("dummy-password")
    verify_password(pw, _DUMMY)


# ------------------------------------------------------------------ sessions
def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(con, user_id, user_agent=""):
    token = secrets.token_urlsafe(32)
    now = time.time()
    con.execute("INSERT INTO sessions(token_hash, user_id, created, expires, user_agent) VALUES(?,?,?,?,?)",
                (_sha(token), user_id, now, now + SESSION_DAYS * 86400, (user_agent or "")[:200]))
    return token


def set_cookie(resp, token):
    resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", path="/",
                    secure=os.environ.get("CLAD_SECURE_COOKIES") == "1")


ASSISTANTS = ("resident", "builtin", "own")


def effective_assistant(is_admin, stored):
    """Resident mode runs on the VM owner's subscription: admins only. `own` (the user's own Claude over MCP) is for
    everyone. Otherwise builtin for users, resident for admins."""
    if stored == "own":
        return "own"
    if not is_admin:
        return "builtin"
    return "builtin" if stored == "builtin" else "resident"


def user_json(u):
    return {"id": u["id"], "email": u["email"], "name": u["name"], "is_admin": bool(u["is_admin"]),
            "model": u["model"], "has_api_key": bool(u["api_key_enc"]), "api_key_hint": u["api_key_hint"],
            "default_assistant": effective_assistant(bool(u["is_admin"]), u["default_assistant"]),
            "can_use_resident": bool(u["is_admin"])}


def check_assistant(value, principal):
    """Validate an `assistant` value from a request (400 unknown, 403 resident for a non-admin)."""
    if value not in ASSISTANTS:
        raise HTTPException(400, "assistant must be 'resident', 'builtin' or 'own'")
    if value == "resident" and not principal["is_admin"]:
        raise HTTPException(403, "The resident Claude is only available to admins")
    return value


def _principal_from_cookie(token):
    """-> (principal, extended) or (None, False). Slides the expiry."""
    with _db() as con:
        row = con.execute("""SELECT u.*, s.expires AS s_expires FROM sessions s JOIN users u ON u.id=s.user_id
                             WHERE s.token_hash=?""", (_sha(token),)).fetchone()
        now = time.time()
        if not row or row["s_expires"] < now:
            return None, False
        extended = False
        if row["s_expires"] - now < (SESSION_DAYS - 0.5) * 86400:
            con.execute("UPDATE sessions SET expires=? WHERE token_hash=?", (now + SESSION_DAYS * 86400, _sha(token)))
            extended = True
        return {"id": row["id"], "is_admin": bool(row["is_admin"]), "service": False, "user": user_json(row)}, extended


SERVICE = {"id": None, "is_admin": True, "service": True, "user": None}


def _cookie_of(headers):
    for k, v in headers:
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                name, _, val = part.strip().partition("=")
                if name == COOKIE:
                    return val
    return None


def _hdr(headers, name):
    for k, v in headers:
        if k == name:
            return v.decode("latin-1")
    return None


def identify(scope):
    """-> (principal or None, extended)"""
    headers = scope.get("headers", [])
    cookie = _cookie_of(headers)
    if cookie:
        return _principal_from_cookie(cookie)
    authz = _hdr(headers, b"authorization") or ""
    from . import oauth
    if any(p in authz for p in oauth.TOKEN_PREFIXES):
        return None, False                  # MCP tokens never work on /api, loopback included
    if authz[:7].lower() == "bearer " and _service_token and hmac.compare_digest(authz[7:].strip(), _service_token):
        return SERVICE, False
    client = scope.get("client")
    if client and client[0] in ("127.0.0.1", "::1") and os.environ.get("CLAD_TRUST_LOOPBACK", "1") != "0":
        return SERVICE, False
    return None, False


def current():
    return CURRENT.get()


def current_user_id():
    p = CURRENT.get()
    return None if not p or p["service"] else p["id"]


# ------------------------------------------------------------------ project authorization
def _can(p, owner_id):
    return bool(p) and (p["is_admin"] or (owner_id is not None and owner_id == p["id"]))


def visible_projects(rows):
    p = CURRENT.get()
    return [r for r in rows if _can(p, r["owner_id"])] if p else []


_REQUESTED = contextvars.ContextVar("clad_requested_assistant", default=None)


def request_assistant(value):
    """Set (for the current request context) the assistant a project created next should get; returns a reset token."""
    return _REQUESTED.set(value)


def reset_assistant(token):
    _REQUESTED.reset(token)


def on_project_created(con, pid):
    """Called by new_project right after the INSERT: owner and assistant by who is asking.
    A logged-in user gets the requested assistant, else their effective default (admins: resident unless set to builtin)."""
    uid = current_user_id()
    if uid is None:
        con.execute("UPDATE projects SET owner_id=NULL, assistant=? WHERE id=?", (_REQUESTED.get() or "resident", pid))
    else:
        u = con.execute("SELECT is_admin, default_assistant FROM users WHERE id=?", (uid,)).fetchone()
        is_admin = bool(u and u["is_admin"])
        want = _REQUESTED.get() or effective_assistant(is_admin, u["default_assistant"] if u else None)
        if want == "resident" and not is_admin:
            want = "builtin"
        con.execute("UPDATE projects SET owner_id=?, assistant=? WHERE id=?", (uid, want, pid))


def scrub_presence(pres):
    p = CURRENT.get()
    if p and not p["is_admin"]:
        return {**pres, "activity": None, "activity_project": None}
    return pres


def _project_owner(con, ref):
    row = con.execute("SELECT owner_id FROM projects WHERE id=? OR slug=?",
                      (int(ref) if str(ref).isdigit() else -1, str(ref))).fetchone()
    return (True, row[0]) if row else (False, None)


def authorize(principal, method, path):
    """-> None if allowed, else an HTTP status (401/403/404). Pure function of the path, so every route
    under /api/projects/{ref}/..., /api/versions/{id}/..., /api/comments/{id}/..., /api/messages/{id}/... is covered."""
    if principal is None:
        return 401
    seg = [s for s in path.split("/") if s]            # ['api', 'projects', ref, ...]
    if len(seg) < 2:
        return None
    area = seg[1]
    admin_only = principal["is_admin"]
    with _db() as con:
        if area == "projects":
            if len(seg) == 2:
                return None                              # list (filtered) / create
            ref = seg[2]
            if len(seg) == 3 and method == "POST" and ref in ("generate", "import"):
                return None
            exists, owner = _project_owner(con, ref)
            if not exists:
                return None                              # the route answers 404 itself
            if not _can(principal, owner):
                return 404
            rest = seg[3:]
            if method not in ("GET", "HEAD") and not principal["service"] and (
                    (rest[:1] == ["mates"] and rest[1:] != ["drive"]) or rest[-1:] == ["ground"] or rest[-1:] == ["flex"]):
                return 403                               # mates and springs are set by the agent only; users only drive mates
            return None
        if area in ("versions", "comments", "messages") and len(seg) >= 3:
            if not seg[2].isdigit():
                if area == "comments" and seg[2] == "seen":
                    return None if admin_only else 404
                return 404
            table = {"versions": "versions", "comments": "comments", "messages": "messages"}[area]
            row = con.execute(f"SELECT p.owner_id FROM {table} t JOIN projects p ON p.id=t.project_id WHERE t.id=?",
                              (int(seg[2]),)).fetchone()
            if not row:
                return None
            return None if _can(principal, row[0]) else 404
        if area == "sims" and len(seg) >= 3:           # contract 11: /api/sims/{id}/... belongs to the study's project owner
            if not seg[2].isdigit():
                return 404
            row = con.execute("SELECT p.owner_id FROM sim_studies t JOIN projects p ON p.id=t.project_id WHERE t.id=?",
                              (int(seg[2]),)).fetchone()
            if not row:
                return None
            return None if _can(principal, row[0]) else 404
        if area == "gens" and len(seg) >= 3:           # contract 19: /api/gens/{id}/... belongs to the study's project owner
            if not seg[2].isdigit():
                return 404
            row = con.execute("SELECT p.owner_id FROM gen_studies t JOIN projects p ON p.id=t.project_id WHERE t.id=?",
                              (int(seg[2]),)).fetchone()
            if not row:
                return None
            return None if _can(principal, row[0]) else 404
        if area == "library":                          # contract 13: global; service/agent requests are read-only
            if principal["service"] and method not in ("GET", "HEAD") and not path.endswith("/measure"):
                return 403
            return None
        if area == "wait" or (area == "presence" and method != "GET"):
            return None if admin_only else 403
    return None


# ------------------------------------------------------------------ middleware
def _json(status, detail):
    return JSONResponse({"detail": detail}, status_code=status)


class AuthMiddleware:
    PUBLIC = ("/healthz",)

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        if not path.startswith("/api/") or path in self.PUBLIC:
            return await self.app(scope, receive, send)
        headers = scope.get("headers", [])
        if method not in ("GET", "HEAD", "OPTIONS"):        # CSRF: a cross-site Origin never changes anything
            origin, host = _hdr(headers, b"origin"), _hdr(headers, b"host")
            if origin and host and urlparse(origin).netloc != host:
                return await _json(403, "cross-origin request refused")(scope, receive, send)
        principal, extended = await asyncio.to_thread(identify, scope)
        is_auth_route = path.startswith("/api/auth/")
        if not is_auth_route:
            status = await asyncio.to_thread(authorize, principal, method, path)
            if status:
                msg = {401: "login required", 403: "not allowed", 404: "not found"}[status]
                return await _json(status, msg)(scope, receive, send)
        token = CURRENT.set(principal)
        scope["clad_principal"] = principal
        started = {}

        async def send2(message):
            if message["type"] == "http.response.start":
                started["status"] = message["status"]
                if extended:
                    cookie = _cookie_of(headers)
                    c = (f"{COOKIE}={cookie}; Max-Age={SESSION_DAYS * 86400}; Path=/; HttpOnly; SameSite=lax"
                         + ("; Secure" if os.environ.get("CLAD_SECURE_COOKIES") == "1" else ""))
                    message = {**message, "headers": list(message.get("headers", [])) + [(b"set-cookie", c.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send2)
        finally:
            CURRENT.reset(token)
        if started.get("status") == 201 and method == "POST":
            m = re.match(r"^/api/projects/([^/]+)(?:/parts/[^/]+)?/(comments|messages|batches/send)$", path)
            if m:
                try:
                    from . import designer
                    designer.notify(m.group(1))
                except Exception:
                    log.exception("designer notify failed")


# ------------------------------------------------------------------ rate limiting
_FAILS: dict = {}


def _fail_count(key):
    now = time.time()
    lst = [t for t in _FAILS.get(key, []) if now - t < FAIL_WINDOW]
    if lst:
        _FAILS[key] = lst
    else:
        _FAILS.pop(key, None)
    return len(lst)


def _record_fail(key):
    _FAILS.setdefault(key, []).append(time.time())
    if len(_FAILS) > 20000:
        for k in list(_FAILS)[:5000]:
            _fail_count(k)


def reset_rate_limits():
    _FAILS.clear()


# ------------------------------------------------------------------ routes
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s.]{2,}$")


class SignupIn(BaseModel):
    email: str
    name: str = ""
    password: str


class LoginIn(BaseModel):
    email: str
    password: str


def signup_open(con):
    mode = os.environ.get("CLAD_SIGNUP", "open").lower()
    return mode != "closed" or con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0   # closed still lets the very first admin in


@router.get("/api/auth/config")
def auth_config():
    with _db() as con:
        return {"signup": signup_open(con)}


def _client_ip(request):
    return request.client.host if request.client else "?"


@router.post("/api/auth/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address")
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(400, f"The password needs at least {MIN_PASSWORD} characters")
    if len(body.password) > 500:
        raise HTTPException(400, "The password is too long")
    name = (body.name or "").strip()[:80] or email.split("@")[0]
    ip = _client_ip(request)
    if _fail_count(("signup", ip)) >= 30:
        raise HTTPException(429, "Too many sign-ups from this address, try again later")
    _record_fail(("signup", ip))
    pw = hash_password(body.password)
    with _db() as con:
        con.execute("BEGIN IMMEDIATE")
        if not signup_open(con):
            raise HTTPException(403, "Sign-ups are closed on this server")
        first = con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        try:
            cur = con.execute("INSERT INTO users(email, name, pw_hash, is_admin, created, model) VALUES(?,?,?,?,?,?)",
                              (email, name, pw, 1 if first else 0, time.time(), DEFAULT_MODEL))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "An account with this email already exists")
        uid = cur.lastrowid
        if first:                                           # the first account is the admin and inherits the old projects
            con.execute("UPDATE projects SET owner_id=? WHERE owner_id IS NULL", (uid,))
        token = create_session(con, uid, request.headers.get("user-agent", ""))
        user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        out = user_json(user)
    set_cookie(response, token)
    return out


@router.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    email = body.email.strip().lower()
    ip = _client_ip(request)
    if _fail_count(("email", email)) >= FAIL_LIMIT or _fail_count(("ip", ip)) >= FAIL_LIMIT:
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    with _db() as con:
        u = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        ok = verify_password(body.password, u["pw_hash"]) if u else (_dummy_verify(body.password) or False)
        if not ok:
            _record_fail(("email", email))
            _record_fail(("ip", ip))
            raise HTTPException(401, "Wrong email or password")
        token = create_session(con, u["id"], request.headers.get("user-agent", ""))
    set_cookie(response, token)
    return user_json(u)


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    cookie = request.cookies.get(COOKIE)
    if cookie:
        with _db() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (_sha(cookie),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


def require_user(request: Request):
    p = request.scope.get("clad_principal")
    if not p or p["service"]:
        raise HTTPException(401, "login required")
    return p


@router.get("/api/auth/me")
def me(request: Request):
    return require_user(request)["user"]


class SettingsIn(BaseModel):
    api_key: str | None = None
    model: str | None = None
    name: str | None = None
    default_assistant: str | None = None


class PasswordIn(BaseModel):
    old: str
    new: str


def _fresh_user(con, uid):
    return user_json(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())


@router.put("/api/me/settings")
def put_settings(body: SettingsIn, request: Request):
    p = require_user(request)
    if body.model is not None and body.model not in MODELS:
        raise HTTPException(400, "Unknown model")
    if body.default_assistant is not None:
        check_assistant(body.default_assistant, p)
    enc = hint = None
    if body.api_key is not None:
        key = body.api_key.strip()
        try:
            keys.validate(key)
        except keys.KeyRejected as ex:
            raise HTTPException(400, str(ex))
        enc, hint = keys.encrypt(key), keys.hint(key)
    with _db() as con:
        if body.name is not None:
            con.execute("UPDATE users SET name=? WHERE id=?", ((body.name.strip()[:80] or "User"), p["id"]))
        if body.model is not None:
            con.execute("UPDATE users SET model=? WHERE id=?", (body.model, p["id"]))
        if body.default_assistant is not None:
            con.execute("UPDATE users SET default_assistant=? WHERE id=?", (body.default_assistant, p["id"]))
        if enc:
            con.execute("UPDATE users SET api_key_enc=?, api_key_hint=? WHERE id=?", (enc, hint, p["id"]))
        out = _fresh_user(con, p["id"])
    if enc:
        try:
            from . import designer
            designer.resume(p["id"])           # messages that were waiting for a key
        except Exception:
            log.exception("designer resume failed")
    return out


@router.delete("/api/me/api_key")
def delete_key(request: Request):
    p = require_user(request)
    with _db() as con:
        con.execute("UPDATE users SET api_key_enc=NULL, api_key_hint=NULL WHERE id=?", (p["id"],))
        return _fresh_user(con, p["id"])


@router.post("/api/me/password")
def change_password(body: PasswordIn, request: Request):
    p = require_user(request)
    if len(body.new) < MIN_PASSWORD:
        raise HTTPException(400, f"The new password needs at least {MIN_PASSWORD} characters")
    ip = _client_ip(request)
    if _fail_count(("pw", p["id"])) >= FAIL_LIMIT:
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    with _db() as con:
        u = con.execute("SELECT * FROM users WHERE id=?", (p["id"],)).fetchone()
        if not verify_password(body.old, u["pw_hash"]):
            _record_fail(("pw", p["id"]))
            raise HTTPException(400, "The current password is wrong")
        con.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(body.new), p["id"]))
        cookie = request.cookies.get(COOKIE)
        con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (p["id"], _sha(cookie or "")))
        from . import oauth
        oauth.revoke_user(con, p["id"])          # connected apps must sign in again
    return {"ok": True}


@router.get("/api/me/usage")
def usage(request: Request):
    p = require_user(request)
    with _db() as con:
        r = con.execute("""SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0),
                           COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(cache_write_tokens),0)
                           FROM designer_runs WHERE user_id=? AND created>?""",
                        (p["id"], time.time() - 30 * 86400)).fetchone()
    return {"days": 30, "runs": r[0], "input_tokens": r[1], "output_tokens": r[2],
            "cache_read_tokens": r[3], "cache_write_tokens": r[4]}
