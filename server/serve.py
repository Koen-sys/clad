# SPDX-License-Identifier: AGPL-3.0-or-later
"""Launcher: `python -m server.serve`. Runs uvicorn with a Server whose handle_exit first tells the SSE streams to end,
so a restart is not held up by never-ending event streams while ordinary requests (builds) still drain.

Env: CLAD_HOST (0.0.0.0), CLAD_PORT (8801), CLAD_SHUTDOWN_TIMEOUT (CLAD_BUILD_TIMEOUT + 30 = 150), CLAD_LOG_LEVEL (info),
CLAD_PROXY_HEADERS / CLAD_FORWARDED_ALLOW_IPS (uvicorn defaults)."""
import os

import uvicorn

from . import activity


class Server(uvicorn.Server):
    def handle_exit(self, sig, frame):
        activity.SHUTDOWN.set()
        super().handle_exit(sig, frame)


def main():
    build_timeout = int(os.environ.get("CLAD_BUILD_TIMEOUT", "120"))
    kw = {}
    if "CLAD_PROXY_HEADERS" in os.environ:
        kw["proxy_headers"] = os.environ["CLAD_PROXY_HEADERS"] not in ("0", "false", "")
    if "CLAD_FORWARDED_ALLOW_IPS" in os.environ:
        kw["forwarded_allow_ips"] = os.environ["CLAD_FORWARDED_ALLOW_IPS"]
    if os.environ.get("CLAD_DESIGNER_NET") and "*" in os.environ.get("CLAD_FORWARDED_ALLOW_IPS", os.environ.get("FORWARDED_ALLOW_IPS", "")):
        # the designer restriction goes by the client address: it must not be settable with X-Forwarded-For
        print("WARNING CLAD_FORWARDED_ALLOW_IPS=* ignored because CLAD_DESIGNER_NET is set", flush=True)
        kw["forwarded_allow_ips"] = "127.0.0.1"
    cfg = uvicorn.Config("server.app:app", host=os.environ.get("CLAD_HOST", "0.0.0.0"),
                         port=int(os.environ.get("CLAD_PORT", "8801")),
                         log_level=os.environ.get("CLAD_LOG_LEVEL", "info"),
                         timeout_graceful_shutdown=int(os.environ.get("CLAD_SHUTDOWN_TIMEOUT", build_timeout + 30)), **kw)
    Server(cfg).run()


if __name__ == "__main__":
    main()
