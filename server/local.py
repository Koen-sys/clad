"""Local mode (contract 41, CLAD_LOCAL=1): Clad as the server of the desktop app, on this PC only.

One owner account without a usable password, signed in through a one-time link; sign-up off; loopback only. The optional
packs (sim, render, print) are downloaded on first use from CLAD_PACK_URL, checked against a manifest signed with ed25519
(CLAD_PACK_PUBKEY, 64 hex digits) and unpacked into CLAD_PACKS (<runtime>/packs/<name>/). Without CLAD_LOCAL nothing here
is active.
"""
import hashlib
import hmac
import importlib
import ipaddress
import logging
import os
import re
import secrets
import shutil
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("clad.local")

ENABLED = os.environ.get("CLAD_LOCAL", "").strip() == "1"
OWNER_EMAIL = "owner@localhost"
LOGIN_TTL = 60.0
PACKS = ("sim", "render", "print")
PLATFORM = "linux-x86_64"
MANIFEST = "clad-desktop.manifest"
HEADER = "clad-desktop manifest 1"
MAX_PACK = 2 << 30
# action routes that need a pack: (method is not GET/HEAD/DELETE, path) -> pack
GATES = (("sim", re.compile(r"^/api/sims/\d+/(run|improve)$")),
         ("render", re.compile(r"^/api/projects/[^/]+/renders$")),
         ("print", re.compile(r"^/api/projects/[^/]+/(prints(/\d+/(set|review|choose))?|prints/setup)$")))


# ------------------------------------------------------------------ one-time login link
_tokens = {}                       # sha256(token) -> expiry (monotonic)
_tokens_lock = threading.Lock()


def new_login_token():
    token = secrets.token_urlsafe(32)
    with _tokens_lock:
        now = time.monotonic()
        for k in [k for k, exp in _tokens.items() if exp < now]:
            del _tokens[k]
        _tokens[hashlib.sha256(token.encode()).hexdigest()] = now + LOGIN_TTL
    return token


def use_login_token(token):
    """True exactly once for a token made less than LOGIN_TTL seconds ago."""
    with _tokens_lock:
        exp = _tokens.pop(hashlib.sha256((token or "").encode()).hexdigest(), None)
    return exp is not None and time.monotonic() <= exp


def ensure_owner(db):
    """The account the login link signs in: the first admin, else a new one with a password nobody knows."""
    from . import auth
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT id FROM users WHERE is_admin=1 ORDER BY email!=?, id LIMIT 1", (OWNER_EMAIL,)).fetchone()
        if row:
            return row["id"]
        uid = con.execute("INSERT INTO users(email, name, pw_hash, is_admin, created) VALUES(?,?,?,1,?)",
                          (OWNER_EMAIL, "Me", auth.hash_password(secrets.token_urlsafe(32)), time.time())).lastrowid
        con.execute("UPDATE projects SET owner_id=? WHERE owner_id IS NULL", (uid,))
        return uid


def loopback(host):
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def request_allowed(scope):
    """Loopback client and a loopback Host header (no DNS rebinding)."""
    client = scope.get("client")
    if not client or not loopback(client[0]):
        return False
    host = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"host"), "")
    try:
        name = urlparse(f"//{host}").hostname
    except ValueError:
        return False
    return name == "localhost" or loopback(name)


# ------------------------------------------------------------------ packs
class PackError(Exception):
    pass


def runtime_dir():
    return Path(os.environ.get("CLAD_RUNTIME") or Path(__file__).resolve().parents[2])


def packs_dir():
    return Path(os.environ.get("CLAD_PACKS") or runtime_dir() / "packs")


def bundle_version():
    try:
        return (runtime_dir() / "VERSION").read_text().strip()
    except OSError:
        return ""


def installed(name):
    """A pack counts only for the bundle version it was made for."""
    try:
        return (packs_dir() / name / "VERSION").read_text().strip() == bundle_version()
    except OSError:
        return False


def _check_url(url):
    u = urlparse(url)
    if u.scheme == "https" or (u.scheme == "http" and loopback(u.hostname)):
        return url
    raise PackError("the download address is not https")


def _open(url):
    r = urllib.request.urlopen(urllib.request.Request(_check_url(url), headers={"User-Agent": "clad-local"}), timeout=30)
    try:
        _check_url(r.geturl())          # after redirects
    except PackError:
        r.close()
        raise
    return r


def _small(url, limit):
    with _open(url) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise PackError("the manifest is too large")
    return data


def parse_manifest(data, version):
    """{file name: (size, sha256 hex)} of a manifest for exactly this version. The signature was checked before."""
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise PackError("the manifest is not valid") from None
    if lines[:1] != [HEADER] or len(lines) < 2 or not lines[1].startswith("version "):
        raise PackError("the manifest is not valid")
    if lines[1][8:] != version:
        raise PackError(f"the manifest is for another version ({lines[1][8:][:20]}, not {version})")
    files = {}
    for ln in lines[2:]:
        p = ln.split(" ")
        if len(p) == 4 and p[0] == "file" and p[2].isdigit() and re.fullmatch(r"[0-9a-f]{64}", p[3]):
            files[p[1]] = (int(p[2]), p[3])
    return files


def fetch_manifest():
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    base = os.environ.get("CLAD_PACK_URL", "").rstrip("/")
    key = os.environ.get("CLAD_PACK_PUBKEY", "").strip()
    if not base or not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        raise PackError("downloads are not set up")
    data = _small(f"{base}/{MANIFEST}", 16 * 1024)
    sig = _small(f"{base}/{MANIFEST}.sig", 64)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(sig, data)
    except (InvalidSignature, ValueError):
        raise PackError("the download is not signed with the right key: refused") from None
    return base, parse_manifest(data, bundle_version())


def pack_file(files, name):
    """(file name, size, sha256) of a pack in the manifest, or None."""
    for ext in ("tar.zst", "tar.xz"):
        f = f"clad-pack-{name}-{bundle_version()}-{PLATFORM}.{ext}"
        if f in files:
            return (f, *files[f])
    return None


_jobs = {}                         # name -> {"state": downloading|unpacking|failed, "done", "total", "error"}
_jobs_lock = threading.Lock()
_sizes = {}                        # name -> download size from the last good manifest
_sizes_tried = -1e9


def sizes():
    """Download sizes, asked for at most once a minute until known."""
    global _sizes_tried
    if len(_sizes) < len(PACKS) and time.monotonic() - _sizes_tried > 60:
        _sizes_tried = time.monotonic()
        try:
            _, files = fetch_manifest()
            _sizes.update({n: f[1] for n in PACKS if (f := pack_file(files, n))})
        except Exception as ex:
            log.warning("pack manifest: %s", ex)
    return _sizes


def state(name, size=None):
    job = _jobs.get(name) or {}
    have = installed(name)
    return {"pack": name, "installed": have, "size": _sizes.get(name) if size is None else size,
            **({} if have else job)}


def _download(url, dest, size, sha, job):
    h, done = hashlib.sha256(), 0
    with _open(url) as r, open(dest, "xb") as out:
        while chunk := r.read(256 * 1024):
            done += len(chunk)
            if done > size:
                break
            h.update(chunk)
            out.write(chunk)
            job["done"] = done
    if done != size:
        raise PackError("the download is not complete" if done < size else "the download has the wrong size")
    if not hmac.compare_digest(h.hexdigest(), sha):
        raise PackError("the download does not have the hash in the manifest")


def _unpack(archive, into, name):
    """Archive with the one top directory <name>/. Nothing may leave it (tarfile's data filter)."""
    if str(archive).endswith(".zst"):
        import zstandard
        with open(archive, "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as z, \
                tarfile.open(fileobj=z, mode="r|") as t:
            t.extractall(into, filter="data")
    else:
        with tarfile.open(archive, mode="r|xz") as t:
            t.extractall(into, filter="data")
    top = into / name
    if not top.is_dir() or top.is_symlink():
        raise PackError("the pack does not have the expected content")
    return top


def install(name, job=None):
    """Download, check, unpack and activate one pack. Raises PackError/OSError; leaves nothing half done."""
    job = {} if job is None else job
    base, files = fetch_manifest()
    f = pack_file(files, name)
    if not f:
        raise PackError("this pack is not in the release")
    fname, size, sha = f
    if not 0 < size <= MAX_PACK:
        raise PackError("the manifest is not valid")
    _sizes[name] = size
    root = packs_dir()
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < size * 4:
        raise PackError("not enough free disk space")
    tmp = root / f".new-{name}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        job.update(state="downloading", done=0, total=size)
        _download(f"{base}/{fname}", tmp / fname, size, sha, job)
        job.update(state="unpacking")
        top = _unpack(tmp / fname, tmp / "x", name)
        if (top / "VERSION").read_text().strip() != bundle_version():
            raise PackError("the pack is for another version")
        shutil.rmtree(root / name, ignore_errors=True)
        os.rename(top, root / name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    activate(name)


def activate(name):
    """Make a new pack usable without a restart. New processes get its Python packages from the runtime's .pth file."""
    sp = packs_dir() / name / "site-packages"
    if sp.is_dir() and str(sp) not in sys.path:
        sys.path.append(str(sp))
    importlib.invalidate_caches()
    from . import sandbox
    sandbox.stop_warm()                 # the spare was started before


def start_install(name):
    with _jobs_lock:
        if installed(name) or _jobs.get(name, {}).get("state") in ("downloading", "unpacking"):
            return
        job = _jobs[name] = {"state": "downloading", "done": 0, "total": _sizes.get(name)}

    def work():
        try:
            install(name, job)
            _jobs.pop(name, None)
        except Exception as ex:
            log.warning("installing the %s pack failed: %s", name, ex)
            msg = str(ex) if isinstance(ex, PackError) else "the download failed"
            job.update(state="failed", error=msg)

    threading.Thread(target=work, daemon=True, name=f"clad-pack-{name}").start()


def gate(method, path):
    """The pack state when this request needs a pack that is missing, else None."""
    if method in ("GET", "HEAD", "OPTIONS", "DELETE"):
        return None
    for name, rx in GATES:
        if rx.match(path):
            return None if installed(name) else state(name, sizes().get(name))
    return None


def sandbox_problem():
    """Short text when builds cannot run on this computer (they fail closed), else None."""
    from . import sandbox
    s = sandbox.probe()
    if s["mode"] != "strict":
        return None
    if s["landlock_abi"] < 1:
        return "Builds need Linux 5.13 or newer with Landlock."
    if not s["seccomp"]:
        return "Builds need libseccomp2."
    return None


def register(app, m):
    """Routes of local mode; before the static mount."""
    from fastapi import HTTPException, Request
    from fastapi.responses import PlainTextResponse, RedirectResponse

    from . import auth

    uid = ensure_owner(m.db)
    private = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

    @app.get("/login/once")
    def login_once(request: Request, t: str = ""):
        if not request_allowed(request.scope) or not use_login_token(t):
            return PlainTextResponse("This link is no longer valid.", 403, headers=private)
        with m.db() as con:
            token = auth.create_session(con, uid, request.headers.get("user-agent", ""))
        resp = RedirectResponse("/", 303, headers=private)
        auth.set_cookie(resp, token)
        return resp

    def admin(request):
        p = request.scope.get("clad_principal")
        if not p or not p["is_admin"] or p.get("designer"):
            raise HTTPException(403, "not allowed")

    @app.get("/api/local/status")
    def local_status(request: Request):
        return {"sandbox": sandbox_problem()}

    @app.get("/api/local/packs")
    def list_packs(request: Request):
        have = sizes() if not all(installed(n) for n in PACKS) else {}
        return [state(n, have.get(n)) for n in PACKS]

    @app.post("/api/local/packs/{name}", status_code=202)
    def install_pack(name: str, request: Request):
        admin(request)
        if name not in PACKS:
            raise HTTPException(404, "no such pack")
        start_install(name)
        return state(name)
