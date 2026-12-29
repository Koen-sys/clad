"""`clad-local serve`: the local mode server (contract 41). bin/clad-local runs `python -m server.local_serve serve ...`.

    serve --data DIR [--port 0] --ready-file FILE

Listens on 127.0.0.1 only; with --port 0 on the same port as last time if that one is free. When /healthz answers, FILE is written atomically (mode 0600, it holds a login link):
{"version", "port", "login_url", "pid"}. SIGTERM/SIGINT stop the server, its warm worker and running jobs within 10 s.
It also stops when the program that started it is gone (CLAD_LOCAL_ORPHAN=1: keep running).

Exit codes: 0 stopped, 1 unexpected error, 2 wrong arguments, 3 already running on this data folder, 4 the data folder
cannot be used, 5 the port cannot be used, 6 the server cannot start. Every failure prints one line on stderr.
"""
import argparse
import fcntl
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOST = "127.0.0.1"
EX_ERROR, EX_USAGE, EX_RUNNING, EX_DATA, EX_PORT, EX_START = 1, 2, 3, 4, 5, 6
FORCE_AFTER = 8.0                  # the process is gone this long after SIGTERM at the latest
# settings of a server installation that must not leak in from the user's environment
DROP = ("CLAD_WORK", "CLAD_BACKUP_DIR", "CLAD_HOST", "CLAD_PORT", "CLAD_PUBLIC_URL", "CLAD_SECURE_COOKIES", "CLAD_MCP_ORIGINS",
        "CLAD_DESIGNER_NET", "CLAD_DESIGNER_TOKEN_FILE", "CLAD_PROXY_HEADERS", "CLAD_FORWARDED_ALLOW_IPS", "FORWARDED_ALLOW_IPS",
        "CLAD_SANDBOX", "CLAD_URL")


def fail(code, message):
    print("clad-local: " + " ".join(str(message).split())[:400], file=sys.stderr, flush=True)
    sys.exit(code)


def environment(data):
    for name in DROP:
        os.environ.pop(name, None)
    os.environ.update(CLAD_LOCAL="1", CLAD_TRUST_LOOPBACK="0", CLAD_SIGNUP="closed", CLAD_DATA=str(data),
                      CLAD_WORK=str(data / "work"), CLAD_BACKUP_DIR=str(data / "backups"))


def lock(data):
    f = open(data / "server.lock", "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fail(EX_RUNNING, "already running for this data folder")
    return f


def bound(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except BaseException:
        sock.close()
        raise
    return sock


def listen_socket(data, port):
    """The bound socket. With port 0 the port of the last start is taken again if it is free: the web UI's localStorage
    belongs to the address, port included."""
    if port:
        return bound(port)
    remembered = data / "local-port"
    try:
        last = int(remembered.read_text())
    except (OSError, ValueError):
        last = 0
    sock = None
    if 1024 <= last <= 65535:
        try:
            sock = bound(last)
        except OSError:
            pass
    sock = sock or bound(0)
    try:
        remembered.write_text(f"{sock.getsockname()[1]}\n")
    except OSError:
        pass            # only a convenience: the server runs without it
    return sock


def write_ready(path, info):
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(info, f)
    os.replace(tmp, path)


def announce(port, ready_file, version):
    from . import local
    url = f"http://{HOST}:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a proxy
    while True:
        try:
            with opener.open(url + "/healthz", timeout=2) as r:
                if r.status == 200:
                    break
        except OSError:
            pass
        time.sleep(0.05)
    try:
        write_ready(ready_file, {"version": version, "port": port, "pid": os.getpid(),
                                 "login_url": f"{url}/login/once?t={local.new_login_token()}"})
    except OSError as ex:
        print(f"clad-local: cannot write the ready file: {ex}", file=sys.stderr, flush=True)
        os.kill(os.getpid(), signal.SIGTERM)


def serve(args):
    data = Path(args.data).expanduser().resolve()
    ready = Path(args.ready_file).expanduser().resolve()
    try:
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        held = lock(data)
        ready.unlink(missing_ok=True)
    except OSError as ex:
        fail(EX_DATA, f"cannot use the folder: {ex}")
    try:
        sock = listen_socket(data, args.port)
    except (OSError, OverflowError) as ex:
        fail(EX_PORT, f"cannot use port {args.port}: {ex}")
    port = sock.getsockname()[1]
    environment(data)

    state = {"sandbox": None}

    def cleanup():
        sandbox = state["sandbox"]
        if sandbox is not None:
            sandbox.shutdown()
        ready.unlink(missing_ok=True)

    def stopped(*_):
        cleanup()
        os._exit(0)

    # uvicorn restores these and raises the signal again once it has shut down
    signal.signal(signal.SIGTERM, stopped)
    signal.signal(signal.SIGINT, stopped)
    try:
        import uvicorn

        from . import sandbox
        state["sandbox"] = sandbox
        from . import app as appmod, local
        from .serve import Server
    except Exception as ex:
        fail(EX_START, f"cannot start: {type(ex).__name__}: {ex}")

    class LocalServer(Server):
        stopping = False

        def handle_exit(self, sig, frame):
            if not self.stopping:
                self.stopping = True
                # running builds and jobs end now, so their requests can finish; and never later than FORCE_AFTER
                for delay, fn in ((0.2, sandbox.shutdown), (FORCE_AFTER, stopped)):
                    t = threading.Timer(delay, fn)
                    t.daemon = True
                    t.start()
            super().handle_exit(sig, frame)

    server = LocalServer(uvicorn.Config(appmod.app, host=HOST, port=port, log_level=os.environ.get("CLAD_LOG_LEVEL", "warning"),
                                        access_log=False, proxy_headers=False, timeout_graceful_shutdown=3))
    parent = os.getppid()
    if parent > 1 and os.environ.get("CLAD_LOCAL_ORPHAN") != "1":
        def watch():
            while os.getppid() == parent:
                time.sleep(2)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=watch, daemon=True, name="clad-parent").start()
    threading.Thread(target=announce, args=(port, ready, local.bundle_version()), daemon=True, name="clad-ready").start()
    try:
        server.run(sockets=[sock])
    except SystemExit:
        raise
    except Exception as ex:
        cleanup()
        fail(EX_START, f"cannot start: {type(ex).__name__}: {ex}")
    finally:
        del held
    cleanup()
    if not server.started:
        sys.exit(EX_START)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        fail(EX_USAGE, message)


def main(argv=None):
    p = Parser(prog="clad-local", description="Clad on this computer.")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=Parser)
    s = sub.add_parser("serve", help="start the server")
    s.add_argument("--data", required=True)
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--ready-file", required=True)
    sub.add_parser("version", help="print the version")
    args = p.parse_args(argv)
    if args.cmd == "version":
        from .local import bundle_version
        print(bundle_version())
        return
    serve(args)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as ex:
        fail(EX_ERROR, f"{type(ex).__name__}: {ex}")
