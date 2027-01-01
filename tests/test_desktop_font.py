"""The desktop app's own pages are compiled into the launcher and must look like the web app without asking anyone: they
carry Exo 2 themselves, with its licence, and their content security policy lets an inline font load."""
import base64
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_pages_carry_the_app_font():
    fonts = {w: (ROOT / f"web/fonts/exo-2-latin-{w}-normal.woff2").read_bytes() for w in (400, 600, 700)}
    licence = (ROOT / "web/fonts/OFL.txt").read_text().strip()
    for name in ("connect", "update", "chooser"):
        page = (ROOT / f"desktop/{name}.html").read_text()
        got = {int(w): base64.b64decode(d) for w, d in
               re.findall(r"@font-face\{font-family:'Exo 2';font-weight:(\d+);src:url\(data:font/woff2;base64,([^)]+)\)", page)}
        assert got == fonts, name
        assert licence in page, name
    assert "font-src data:" in (ROOT / "desktop/connect.html").read_text()        # its policy is in the page,
    assert "font-src data:" in (ROOT / "desktop/src/http.rs").read_text()         # the other two get it as a header
