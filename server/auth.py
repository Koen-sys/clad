"""Accounts, sessions, service access and project authorization (one central ASGI middleware).

Principals: a logged-in user (session cookie), or the *service* (Authorization: Bearer <data/service.token>, or a
loopback client without a session cookie unless CLAD_TRUST_LOOPBACK=0). The service acts as admin.

Every project is answered by one assistant, the Designer: the project owner's own Claude over MCP (server/mcp_server.py),
and for *host projects* (no owner, or an admin's) also the Claude Code session on this server (`clad wait`, service access).
"""
import asyncio
import contextvars
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import time
import unicodedata
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.responses import JSONResponse

from . import designeraccess, local

log = logging.getLogger("clad.auth")

# Secrets from the environment must never reach a subprocess: drop what older installs may still set.
for _name in ("CLAD_SECRET_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
    os.environ.pop(_name, None)

COOKIE = "clad_session"
SESSION_DAYS = 30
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
  pw_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created REAL NOT NULL, expires REAL NOT NULL, user_agent TEXT);
"""

# columns of the removed assistant choice and API key (contract 26); dropping them also erases stored keys
DROPPED = {"projects": ("assistant",), "users": ("default_assistant", "model", "api_key_enc", "api_key_hint")}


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
        if "name_auto" not in pc:
            con.execute("ALTER TABLE projects ADD COLUMN name_auto INTEGER NOT NULL DEFAULT 0")
        if "images" not in _cols(con, "messages"):
            con.execute("ALTER TABLE messages ADD COLUMN images TEXT")
        con.execute("CREATE INDEX IF NOT EXISTS ix_projects_owner ON projects(owner_id)")
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        if "name_key" not in _cols(con, "users"):
            con.execute("ALTER TABLE users ADD COLUMN name_key TEXT")
        _unique_names(con)
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_name ON users(name_key)")
        con.execute("COMMIT")
        _drop_columns(con)
    finally:
        con.close()


def name_key(name):
    """What makes two names the same: case and Unicode form don't count."""
    return unicodedata.normalize("NFKC", name).casefold()


def free_name(con, name, uid=None):
    """name, or name-2, name-3 ... when another account has it."""
    out, n = name, 1
    while con.execute("SELECT 1 FROM users WHERE name_key=? AND id IS NOT ?", (name_key(out), uid)).fetchone():
        n += 1
        out = f"{name}-{n}"
    return out


def _unique_names(con):
    """Names are what one logs in with: give every account a key, and a clash (oldest keeps the name) a suffix, once."""
    clashed = []
    for uid, name in con.execute("SELECT id, name FROM users WHERE name_key IS NULL ORDER BY id").fetchall():
        if name.strip() and free_name(con, name, uid) == name:         # names without a clash stay, also "Sam-2"
            con.execute("UPDATE users SET name_key=? WHERE id=?", (name_key(name), uid))
        else:
            clashed.append((uid, name))
    for uid, name in clashed:
        new = free_name(con, name.strip() or "User", uid)
        if new != name:
            print(f"clad: account {uid} is now named {new!r} (was {name!r}): names must be unique", file=sys.stderr, flush=True)
        con.execute("UPDATE users SET name=?, name_key=? WHERE id=?", (new, name_key(new), uid))


def add_user(con, name, pw_hash, admin, email=None):
    """The email column is from older versions (they log in with it too); new accounts get a filler that is not an address."""
    return con.execute("INSERT INTO users(email, name, name_key, pw_hash, is_admin, created) VALUES(?,?,?,?,?,?)",
                       (email or f"-{secrets.token_hex(12)}", name, name_key(name), pw_hash, 1 if admin else 0,
                        time.time())).lastrowid


def _drop_columns(con):
    """Idempotent. secure_delete and VACUUM so that no stored API key survives in free space of the database file."""
    todo = [(t, c) for t, cols in DROPPED.items() for c in cols if c in _cols(con, t)]
    if not todo:
        return
    con.execute("PRAGMA secure_delete=ON")
    con.execute("BEGIN IMMEDIATE")
    for table, col in todo:
        con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    con.execute("COMMIT")
    try:
        con.execute("VACUUM")                 # also what earlier key changes left behind
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        log.warning("could not compact the database after dropping the API key columns", exc_info=True)


def init(db, db_path, data, work, backup_dir):
    global _db, _data, _service_token
    _db, _data = db, data
    migrate(db_path, data, work, backup_dir)
    f = data / "service.token"
    if not f.exists():
        try:
            write_secret_file(f, secrets.token_urlsafe(32))
        except FileExistsError:
            pass
    os.chmod(f, 0o600)
    _service_token = f.read_text().strip()
    designeraccess.init(data)


def write_secret_file(path, data: str):
    """Create a file readable only by the owner (0600) without a window where it is world-readable."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)


# ------------------------------------------------------------------ host projects
def host_sql(alias="p"):
    """SQL condition on a projects row: the Claude Code session on this server may handle it (no owner, or an admin's).
    It runs on the host owner's subscription, so everything it is given must pass this or is_host()."""
    return f"({alias}.owner_id IS NULL OR {alias}.owner_id IN (SELECT id FROM users WHERE is_admin=1))"


def is_host(con, project):
    """The same condition for a projects row (anything with `owner_id`)."""
    owner = project["owner_id"]
    return owner is None or con.execute("SELECT 1 FROM users WHERE id=? AND is_admin=1", (owner,)).fetchone() is not None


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
    """Spend the same time for an unknown name as for a wrong password."""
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


def user_json(u):
    return {"id": u["id"], "name": u["name"], "is_admin": bool(u["is_admin"])}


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
    if p and p.get("designer"):                 # contract 39: host projects only
        with _db() as con:
            return [r for r in rows if is_host(con, r)]
    return [r for r in rows if _can(p, r["owner_id"])] if p else []


def on_project_created(con, pid):
    """Called by new_project right after the INSERT: the owner is who is asking (nobody for the service)."""
    con.execute("UPDATE projects SET owner_id=? WHERE id=?", (current_user_id(), pid))


def scrub_presence(pres):
    p = CURRENT.get()
    if p and not p["is_admin"]:
        return {**pres, "activity": None, "activity_project": None, "busy": False}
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
            if rest[:1] == ["guides"] and method not in ("GET", "HEAD", "DELETE") and not principal["service"]:
                return 403                               # guides are written by the Designer; users may delete one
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
        if area == "printer" and (principal["service"] or not principal["is_admin"]):
            return 403                                 # contract 29: admins with a browser session only
        if area == "library":                          # contract 13: global; service/agent requests are read-only
            if principal["service"] and method not in ("GET", "HEAD") and not path.endswith("/measure"):
                return 403
            return None
        if area == "wait" or (area == "presence" and method != "GET"):    # both mark the host session as connected
            return None if principal["service"] else 403
    return None


# ------------------------------------------------------------------ middleware
def _json(status, detail):
    return JSONResponse({"detail": detail}, status_code=status)


class AuthMiddleware:
    PUBLIC = ("/healthz",)

    def __init__(self, app):
        self.app = app

    async def _designer(self, token, scope, receive, send):
        """The Claude Code container (contract 39): its token only, default deny, every path."""
        if not token:
            return await _json(403, "not allowed")(scope, receive, send)

        def check():
            with _db() as con:
                return designeraccess.check(con, is_host, scope["method"], scope["path"], scope.get("query_string", b""))

        status = await asyncio.to_thread(check)
        if status:
            msg = "not allowed" if status == 403 else "not found"
            return await _json(status, msg)(scope, receive, send)
        reset = CURRENT.set(designeraccess.PRINCIPAL)
        scope["clad_principal"] = designeraccess.PRINCIPAL
        try:
            await self.app(scope, receive, send)
        finally:
            CURRENT.reset(reset)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        headers = scope.get("headers", [])
        if local.ENABLED and not local.request_allowed(scope):
            return await _json(403, "this Clad is only for this computer")(scope, receive, send)
        token = designeraccess.is_token(_hdr(headers, b"authorization") or "")
        if path not in self.PUBLIC and (token or designeraccess.from_designer_net(scope.get("client"))):
            return await self._designer(token, scope, receive, send)
        if not path.startswith("/api/") or path in self.PUBLIC:
            return await self.app(scope, receive, send)
        if method not in ("GET", "HEAD", "OPTIONS"):        # CSRF: a cross-site Origin never changes anything
            origin, host = _hdr(headers, b"origin"), _hdr(headers, b"host")
            if origin and host and urlparse(origin).netloc != host:
                return await _json(403, "cross-origin request refused")(scope, receive, send)
        principal, extended = await asyncio.to_thread(identify, scope)
        is_auth_route = path.startswith("/api/auth/")
        if principal is None and (path == "/api/printer" or path.startswith("/api/printer/")):
            from . import oauth                             # an MCP token is refused for good (403), not asked to log in
            if any(p in (_hdr(headers, b"authorization") or "") for p in oauth.TOKEN_PREFIXES):
                return await _json(403, "not allowed")(scope, receive, send)
        if not is_auth_route:
            status = await asyncio.to_thread(authorize, principal, method, path)
            if status:
                msg = {401: "login required", 403: "not allowed", 404: "not found"}[status]
                return await _json(status, msg)(scope, receive, send)
        if local.ENABLED and principal is not None and (
                missing := await asyncio.to_thread(local.gate, method, path)):
            return await JSONResponse({"detail": "Not installed", **missing}, status_code=409)(scope, receive, send)
        token = CURRENT.set(principal)
        scope["clad_principal"] = principal
        async def send2(message):
            if message["type"] == "http.response.start":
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
NAME_RE = re.compile(r"(?:[^\W_]|[ _.-]){3,40}")        # letters and digits of any language, space - _ .
BAD_NAME = "The name is 3 to 40 letters, digits, spaces or - _ ."
TAKEN = "This name is taken"


def clean_name(name):
    name = " ".join(unicodedata.normalize("NFC", name).split())
    if not NAME_RE.fullmatch(name):
        raise HTTPException(400, BAD_NAME)
    return name


class SignupIn(BaseModel):
    name: str
    password: str


class LoginIn(BaseModel):
    name: str          # accounts made before names were unique may give their email address here
    password: str


def signup_open(con):
    if local.ENABLED:
        return False                        # local mode: the one owner account is made at start
    mode = os.environ.get("CLAD_SIGNUP", "open").lower()
    return mode != "closed" or con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0   # closed still lets the very first admin in


@router.get("/api/auth/config")
def auth_config():
    with _db() as con:
        return {"signup": signup_open(con), **({"local": True} if local.ENABLED else {})}


def _client_ip(request):
    return request.client.host if request.client else "?"


@router.post("/api/auth/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response):
    name = clean_name(body.name)
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(400, f"The password needs at least {MIN_PASSWORD} characters")
    if len(body.password) > 500:
        raise HTTPException(400, "The password is too long")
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
            uid = add_user(con, name, pw, first)
        except sqlite3.IntegrityError:
            raise HTTPException(409, TAKEN)
        if first:                                           # the first account is the admin and inherits the old projects
            con.execute("UPDATE projects SET owner_id=? WHERE owner_id IS NULL", (uid,))
        token = create_session(con, uid, request.headers.get("user-agent", ""))
        user = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        out = user_json(user)
    set_cookie(response, token)
    return out


@router.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    who = body.name.strip()
    key = name_key(" ".join(who.split()))
    ip = _client_ip(request)
    if _fail_count(("name", key)) >= FAIL_LIMIT or _fail_count(("ip", ip)) >= FAIL_LIMIT:
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    with _db() as con:
        rows = con.execute("SELECT * FROM users WHERE name_key=?", (key,)).fetchall()
        if "@" in who:                                       # the email of an older account
            rows += con.execute("SELECT * FROM users WHERE email=?", (who,)).fetchall()
        u = next((r for r in rows if verify_password(body.password, r["pw_hash"])), None)
        if not u:
            if not rows:
                _dummy_verify(body.password)
            _record_fail(("name", key))
            _record_fail(("ip", ip))
            raise HTTPException(401, "Wrong name or password")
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
    response.headers["Clear-Site-Data"] = '"cache"'      # drops kept view meshes (honoured over https and on localhost)
    return {"ok": True}


def require_user(request: Request):
    p = request.scope.get("clad_principal")
    if not p or p["service"]:
        raise HTTPException(401, "login required")
    return p


@router.get("/api/auth/me")
def me(request: Request):
    return require_user(request)["user"]


class SettingsIn(BaseModel):          # unknown fields from older clients are ignored
    name: str | None = None


class PasswordIn(BaseModel):
    old: str
    new: str


def _fresh_user(con, uid):
    return user_json(con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())


@router.put("/api/me/settings")
def put_settings(body: SettingsIn, request: Request):
    p = require_user(request)
    with _db() as con:
        if body.name is not None and body.name != p["user"]["name"]:      # an older, shorter name may stay as it is
            name = clean_name(body.name)
            try:
                con.execute("UPDATE users SET name=?, name_key=? WHERE id=?", (name, name_key(name), p["id"]))
            except sqlite3.IntegrityError:
                raise HTTPException(409, TAKEN)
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
