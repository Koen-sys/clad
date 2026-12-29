"""One-time links to a sliced 3MF (contract 40): Bambu Studio fetches the file itself and has no login cookie.
The token is the only secret. Kept in memory as a hash, so a restart ends all links."""
import hashlib
import secrets
import time

TTL = 10 * 60
USES = 3            # Bambu Studio may retry
MAX_LINKS = 500
_links: dict = {}   # sha256(token) -> [path, file name, expires, uses left]


def _sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create(path, name):
    now = time.time()
    for k in [k for k, v in _links.items() if v[2] <= now or v[3] <= 0]:
        del _links[k]
    while len(_links) >= MAX_LINKS:
        del _links[next(iter(_links))]
    token = secrets.token_urlsafe(32)
    _links[_sha(token)] = [path, name, now + TTL, USES]
    return token


def take(token, name, use=True):
    """-> the file's path, or None. use=False (HEAD) does not count."""
    v = _links.get(_sha(token))
    if not v or v[1] != name or v[2] <= time.time() or v[3] <= 0:
        return None
    if use:
        v[3] -= 1
    return v[0]
