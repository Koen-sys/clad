"""The one saved printer (table `printer`, row 1). The access code is stored encrypted and never leaves the server
except to the printer itself."""
import base64
import os
import stat
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .. import auth

INFO = b"clad printer access code v1"


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS printer(
        id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,
        serial TEXT NOT NULL, code_enc TEXT NOT NULL, fp_mqtt TEXT, fp_ftps TEXT, created REAL NOT NULL, updated REAL NOT NULL)""")


def _fernet(data):
    """Keyed from data/secret.key. Older installs have it (it encrypted the removed API keys); newer ones don't, so it
    is made here the same way: a Fernet key in a file only the owner can read."""
    f = data / "secret.key"
    if not f.exists():
        try:
            auth.write_secret_file(f, Fernet.generate_key().decode())
        except FileExistsError:
            pass
    os.chmod(f, stat.S_IRUSR | stat.S_IWUSR)
    key = HKDF(hashes.SHA256(), 32, salt=None, info=INFO).derive(f.read_bytes().strip())
    return Fernet(base64.urlsafe_b64encode(key))


def load(m):
    with m.db() as con:
        return con.execute("SELECT * FROM printer WHERE id=1").fetchone()


def access_code(m, row):
    """The code in clear text, or None when the key file changed since it was saved."""
    try:
        return _fernet(m.DATA).decrypt(row["code_enc"].encode()).decode()
    except (InvalidToken, ValueError):
        return None


def save(m, name, model, host, serial, code):
    """code None keeps the stored one (the caller has checked that host and serial are unchanged)."""
    now = time.time()
    enc = _fernet(m.DATA).encrypt(code.encode()).decode() if code else None
    with m.db() as con:
        old = con.execute("SELECT * FROM printer WHERE id=1").fetchone()
        same = old and old["host"] == host and old["serial"] == serial
        con.execute("INSERT OR REPLACE INTO printer(id, name, model, host, serial, code_enc, fp_mqtt, fp_ftps, created, updated) "
                    "VALUES(1,?,?,?,?,?,?,?,?,?)",
                    (name, model, host, serial, enc or old["code_enc"], old["fp_mqtt"] if same else None,
                     old["fp_ftps"] if same else None, old["created"] if old else now, now))


def trust(m, updated, **pins):
    """Remember certificate fingerprints (fp_mqtt=, fp_ftps=), unless the settings changed meanwhile."""
    with m.db() as con:
        for k, v in pins.items():
            assert k in ("fp_mqtt", "fp_ftps")
            con.execute(f"UPDATE printer SET {k}=? WHERE id=1 AND updated=?", (v, updated))


def delete(m):
    with m.db() as con:
        con.execute("DELETE FROM printer")
