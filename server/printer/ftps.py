"""Implicit FTPS (port 990) to the printer's external storage. Python's ftplib only does explicit TLS, and the data
connection must resume the TLS session of the control connection, which ftplib does not do either."""
import contextlib
import ftplib
import io
import socket
import ssl
import threading

from . import net

CHUNK = 1 << 16
ERRORS = (OSError, EOFError, ftplib.Error, ssl.SSLError, ValueError)
MAX_NAMES = 20000


class FTPS(ftplib.FTP_TLS):
    trust_server_pasv_ipv4_address = False          # always the printer's address, never the one in the PASV answer

    def __init__(self, address, pin, timeout=10):
        super().__init__(context=net.tls_context(pin), timeout=timeout)
        self.address = address
        self._data = None

    def connect(self):
        self.host, self.port = self.address, net.port("ftps")
        raw = socket.create_connection((self.host, self.port), self.timeout)
        self.af = raw.family
        try:
            self.sock = self.context.wrap_socket(raw, server_hostname=self.host)     # checks the pin
        except BaseException:
            raw.close()
            raise
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def open(self, code):
        """Login and protect the data channel."""
        self.connect()
        self.sendcmd("USER bblp")
        self.sendcmd("PASS " + code)
        self.voidcmd("PBSZ 0")
        self.voidcmd("PROT P")
        self._prot_p = True

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        try:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        except BaseException:
            conn.close()
            raise
        self._data = conn
        return conn, size

    def names(self):
        """File names in the root of the storage."""
        out = []

        def line(text):
            if len(out) >= MAX_NAMES:
                raise ValueError("too many files")
            out.append(text.rsplit("/", 1)[-1])
        self.retrlines("NLST", line)
        return out

    def file_size(self, name):
        self.voidcmd("TYPE I")
        return self.size(name)

    def store(self, name, data, progress=None):
        """Upload bytes. No TLS shutdown of the data connection (the printer is reported to hang on it); the caller
        checks the size afterwards, so a 426 for that alone does not count. The sending side is closed first and what the
        printer sent is read: closing with unread data (TLS 1.3 tickets) resets the connection and loses the end."""
        self.voidcmd("TYPE I")
        f, sent = io.BytesIO(data), 0
        with self.transfercmd("STOR " + name) as conn:
            while chunk := f.read(CHUNK):
                conn.sendall(chunk)
                sent += len(chunk)
                if progress:
                    progress(sent, len(data))
            with contextlib.suppress(OSError):
                socket.socket.shutdown(conn, socket.SHUT_WR)
                conn.settimeout(5)
                while socket.socket.recv(conn, CHUNK):
                    pass
        try:
            self.voidresp()
        except ftplib.error_temp as ex:
            if not str(ex).startswith("426"):
                raise

    def kill(self):
        for s in (self._data, self.sock):
            with contextlib.suppress(OSError, AttributeError):
                socket.socket.shutdown(s, socket.SHUT_RDWR)

    def bye(self):
        with contextlib.suppress(*ERRORS):
            if self.sock:
                self.voidcmd("QUIT")
        with contextlib.suppress(*ERRORS):
            self.close()


@contextlib.contextmanager
def session(address, pin, code, seconds, timeout=10):
    """A logged-in connection that is cut after `seconds`, however slowly the other side answers."""
    ftp = FTPS(address, pin, min(timeout, max(1, seconds)))
    timer = threading.Timer(max(1, seconds), ftp.kill)
    timer.daemon = True
    timer.start()
    try:
        ftp.open(code)
        yield ftp
    finally:
        timer.cancel()
        ftp.bye()


def code_of(ex):
    """The reply number of an FTP error; never the server's words (they could repeat what we sent)."""
    text = str(ex)[:3]
    return text if isinstance(ex, ftplib.Error) and text.isdigit() else None


def explain(ex):
    n = code_of(ex)
    if n:
        return f"the printer answered {n}"
    if isinstance(ex, (TimeoutError, socket.timeout)):
        return "no answer in time"
    if isinstance(ex, ssl.SSLError):
        return "the secure connection failed"
    return "the connection was cut"


def upload(ftp, name, data, progress=None):
    """Store a NEW file and check its size. A failed or cut-off upload is left for the caller to remove
    (remove(), over a fresh connection)."""
    ftp.store(name, data, progress)
    size = ftp.file_size(name)
    if size != len(data):
        raise ValueError(f"only {size} of {len(data)} bytes arrived")


def remove(address, pin, code, name):
    """Delete a file this run made. -> True when it is gone."""
    try:
        with session(address, pin, code, 10, 5) as ftp:
            try:
                ftp.delete(name)
            except ftplib.error_perm:               # refused from the start: there is nothing to delete
                return name not in ftp.names()
        return True
    except (*ERRORS, net.CertChanged):
        return False


def free_name(taken, stem, suffix):
    """stem.suffix, else stem-2.suffix ... that no file has (the printer's storage ignores case)."""
    have = {n.casefold() for n in taken}
    name, i = stem + suffix, 1
    while name.casefold() in have:
        i += 1
        name = f"{stem}-{i}{suffix}"
    return name
