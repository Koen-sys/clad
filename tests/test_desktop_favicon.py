"""The desktop app (desktop/connect.html) recognises a Clad server by the natural size of /favicon.png: an image is the
only thing a file:// page can check without CORS, and it has to work with servers that are already installed. Changing the
size of web/favicon.png locks every installed desktop app out: keep it, or ship a new connect.html first."""
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_favicon_size_matches_the_desktop_app():
    head = (ROOT / "web" / "favicon.png").read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    size = struct.unpack(">II", head[16:24])
    want = int(re.search(r"const ICON = (\d+);", (ROOT / "desktop" / "connect.html").read_text()).group(1))
    assert size == (want, want) == (64, 64)
