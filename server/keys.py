"""API key storage (Fernet) and validation. A key is never returned, logged or passed to subprocesses."""
import os
import secrets
import stat
from pathlib import Path

import anthropic
from cryptography.fernet import Fernet, InvalidToken

# Read the env keys once, then remove them from the process environment so build subprocesses never inherit them.
_ENV_SECRET = os.environ.pop("CLAD_SECRET_KEY", None)
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

_fernet = None


def write_secret_file(path: Path, data: str):
    """Create a file readable only by the owner (0600) without a window where it is world-readable."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)


def init(data_dir: Path):
    global _fernet
    if _ENV_SECRET:
        key = _ENV_SECRET.strip().encode()
    else:
        f = Path(data_dir) / "secret.key"
        if not f.exists():
            try:
                write_secret_file(f, Fernet.generate_key().decode())
            except FileExistsError:
                pass
        os.chmod(f, stat.S_IRUSR | stat.S_IWUSR)
        key = f.read_text().strip().encode()
    _fernet = Fernet(key)


def encrypt(api_key: str) -> str:
    return _fernet.encrypt(api_key.encode()).decode()


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet.decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def hint(api_key: str) -> str:
    return f"sk-ant-…{api_key[-4:]}"


def make_client(api_key: str):
    """One client per request/run. Tests replace this function with a fake."""
    return anthropic.Anthropic(api_key=api_key, max_retries=2)


class KeyRejected(Exception):
    pass


def validate(api_key: str):
    """One free call (models.list, limit 1). Raises KeyRejected with a user-facing message."""
    if not (20 <= len(api_key) <= 300) or any(c.isspace() for c in api_key):
        raise KeyRejected("That API key was not accepted")
    try:
        make_client(api_key).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise KeyRejected("That API key was not accepted")
    except anthropic.PermissionDeniedError:
        raise KeyRejected("That API key was not accepted (permission denied for this key)")
    except anthropic.APIConnectionError:
        raise KeyRejected("Could not reach Anthropic to check the key. Try again in a moment.")
    except anthropic.APIStatusError as ex:
        raise KeyRejected(f"Anthropic returned an error while checking the key (HTTP {ex.status_code}).")
