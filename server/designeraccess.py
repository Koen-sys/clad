"""The Docker designer's access (contract 39): a scoped token for the Claude Code container, default deny.

The token (CLAD_DESIGNER_TOKEN_FILE, default <data>/designer.token) acts like the service **only** on the routes below and
**only** for host projects. Everything else answers 403, another user's project (or anything in it) 404.

CLAD_DESIGNER_NET (CIDR list) names the networks the designer container sits on: from there *only* this token is accepted,
on every path but /healthz, so the container cannot use the public routes (sign-up, OAuth, the web app) either.
"""
import hmac
import ipaddress
import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import parse_qs

log = logging.getLogger("clad.designeraccess")

PRINCIPAL = {"id": None, "is_admin": False, "service": True, "designer": True, "user": None}

_token = None
_nets = ()

_S = r"[^/]+"           # one path segment
_P = rf"/api/projects/(?P<ref>{_S})"
_PART = rf"/parts/{_S}"
_INST = rf"/assembly/instances/{_S}"

# (methods, path pattern). A named group says whose project is meant; a path without one is global.
ALLOW = [
    # global, read
    ("GET", r"/api/projects"),
    ("GET POST", r"/api/presence"),
    ("GET", r"/api/wait"),
    ("GET", r"/api/(sim|gen|print|render)-status"),
    ("GET", r"/api/(sim|print)-materials"),
    ("POST", r"/api/comments/seen"),
    # component library: read only
    ("GET", r"/api/library"),
    ("GET", r"/api/library/folders"),
    ("GET", rf"/api/library/(?!export$){_S}(/(summary|mesh|thumbnail|step))?"),      # export (contract 51) is not for it
    ("POST", rf"/api/library/{_S}/measure"),
    # a project: chat, comments, activity
    ("GET", _P),
    ("GET POST", _P + r"/messages"),
    ("POST", _P + r"/messages/read"),
    ("POST", _P + r"/ask"),
    ("GET POST", _P + r"/activity"),
    ("POST", _P + r"/designer-status"),                          # its live status and token counts
    ("GET", _P + rf"/uploads/{_S}"),
    ("GET", _P + rf"/batches(/{_S})?"),
    ("GET", _P + rf"({_PART})?/comments"),
    # parts, versions, builds, measuring, import
    ("GET POST", _P + r"/parts"),
    ("GET", _P + _PART),
    ("POST", _P + r"/groups"),
    ("GET POST", _P + rf"({_PART})?/versions"),
    ("GET", _P + rf"({_PART})?/versions/{_S}/diff"),
    ("GET", _P + rf"({_PART})?/(mesh|thumbnail|last_failed)"),
    ("GET", _P + rf"({_PART})?/files/{_S}"),
    ("POST", _P + rf"({_PART})?/measure"),
    ("POST", _P + r"/import"),
    ("POST", _P + r"/library"),                                  # put a component into the project
    # assembly, mates, springs
    ("GET PUT", _P + r"/assembly"),
    ("GET", _P + r"/assembly/(check|export\.step|export\.3mf|export\.stl)"),
    ("POST", _P + r"/assembly/(instances|measure)"),
    ("PATCH DELETE", _P + _INST),
    ("PATCH", _P + _INST + r"/flex"),
    ("PUT", _P + _INST + r"/ground"),
    ("GET POST", _P + r"/mates"),
    ("GET", _P + r"/mates/free"),
    ("POST", _P + r"/mates/solve"),
    ("PATCH DELETE", _P + rf"/mates/{_S}"),
    # assembly guides
    ("GET POST", _P + r"/guides"),
    ("GET PATCH DELETE", _P + rf"/guides/{_S}"),
    ("GET", _P + rf"/guides/{_S}/check"),
    # renders
    ("GET POST", _P + r"/renders"),
    ("GET", _P + r"/renders/(estimate|motion)"),
    ("GET", _P + rf"/renders/{_S}(/(file|poster))?"),
    ("POST", _P + rf"/renders/{_S}/cancel"),
    ("GET PUT", _P + r"/render-materials"),
    # print jobs and their review
    ("GET POST", _P + r"/prints"),
    ("GET PUT", _P + r"/prints/setup"),
    ("GET", _P + rf"/prints/{_S}(/(file|brief|mesh/{_S}))?"),
    ("POST", _P + rf"/prints/{_S}/(set|review|cancel)"),
    # simulations and generative design
    ("GET", _P + r"/(sims|gens)"),
    ("POST", _P + r"/(sims|gens)/setup"),
    ("GET PATCH", r"/api/sims/(?P<sims>[^/]+)"),
    ("GET", rf"/api/sims/(?P<sims>[^/]+)/(rounds|brief|runs|runs/{_S}(/(results|modes|vib|vib\.bin|surface))?)"),
    ("POST", rf"/api/sims/(?P<sims>[^/]+)/(improve|run|runs/{_S}/cancel)"),
    ("GET PATCH", r"/api/gens/(?P<gens>[^/]+)"),
    ("GET", rf"/api/gens/(?P<gens>[^/]+)/(brief|runs|runs/{_S}(/(preview|stl|results|sections|case/{_S}))?)"),
    ("POST", rf"/api/gens/(?P<gens>[^/]+)/(run|verify|runs/{_S}/cancel)"),
    # one version, comment or message
    ("GET", rf"/api/versions/(?P<versions>[^/]+)(/(mesh|mesh\.bin|thumbnail|files/{_S}))?"),
    ("POST", r"/api/versions/(?P<versions>[^/]+)/measure"),
    ("PATCH", r"/api/comments/(?P<comments>\d+)"),
    ("POST", r"/api/comments/(?P<comments>\d+)/replies"),
    ("GET", rf"/api/comments/(?P<comments>\d+)/(snapshot|images/{_S})"),
    ("POST", r"/api/messages/(?P<messages>[^/]+)/read"),
    ("GET", r"/api/messages/(?P<messages>[^/]+)/snapshot"),
]
_RULES = [(frozenset(m.split()), re.compile(p)) for m, p in ALLOW]
_TABLES = {"versions": "versions", "comments": "comments", "messages": "messages",
           "sims": "sim_studies", "gens": "gen_studies"}


def init(data: Path):
    """Create the token on first start, like service.token."""
    global _token, _nets
    f = Path(os.environ.get("CLAD_DESIGNER_TOKEN_FILE") or data / "designer.token")
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as out:
                out.write(secrets.token_urlsafe(32))
        except FileExistsError:
            pass
    os.chmod(f, 0o600)
    _token = f.read_text().strip()
    _nets = parse_nets(os.environ.get("CLAD_DESIGNER_NET", ""))


def parse_nets(text):
    """A wrong entry raises: the server must not start with the restriction silently missing."""
    return tuple(ipaddress.ip_network(x.strip()) for x in text.split(",") if x.strip())


def is_token(authorization: str) -> bool:
    return bool(_token) and authorization[:7].lower() == "bearer " and hmac.compare_digest(
        authorization[7:].strip().encode("utf-8", "replace"), _token.encode())


def from_designer_net(client) -> bool:
    if not _nets or not client:
        return False
    try:
        ip = ipaddress.ip_address(client[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in n for n in _nets)


def match(method: str, path: str):
    """The named groups of the allowlist rule for this request, or None when no rule allows it."""
    for methods, rx in _RULES:
        if method in methods:
            m = rx.fullmatch(path)
            if m:
                return {k: v for k, v in m.groupdict().items() if v is not None}
    return None


def check(con, is_host, method: str, path: str, query: bytes = b""):
    """-> None if the designer may make this request, else 403 (not on the list) or 404 (not a host project's)."""
    who = match(method, path)
    if who is None:
        return 403
    refs = [who["ref"]] if "ref" in who else []
    if path == "/api/wait":
        refs += parse_qs(query.decode("latin-1")).get("project", [])
    for ref in refs:
        rows = con.execute("SELECT owner_id FROM projects WHERE id=? OR slug=?",
                           (int(ref) if ref.isascii() and ref.isdigit() and len(ref) < 19 else -1, ref)).fetchall()
        if not all(is_host(con, r) for r in rows):      # a missing project: the route answers 404 itself
            return 404
    for kind, table in _TABLES.items():
        if kind in who:
            i = who[kind]
            if not (i.isascii() and i.isdigit() and len(i) < 19):
                return 404
            row = con.execute(f"SELECT p.owner_id FROM {table} t JOIN projects p ON p.id=t.project_id WHERE t.id=?",
                              (int(i),)).fetchone()
            if row and not is_host(con, row):
                return 404
    return None
