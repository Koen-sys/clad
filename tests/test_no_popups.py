"""Contract 52: no browser popups. The web UI asks with its own dialog (web/dialog.js) and tells with its own toast."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
# the globals, also as window.x; not somebody's own method or a longer name
NATIVE = re.compile(r"(?<![\w$.])(?:(?:window|self|globalThis)\s*\.\s*)?(?:alert|confirm|prompt)\s*\(")
# leaving must never ask: pages save on "pagehide" instead
UNLOAD = re.compile(r"beforeunload", re.I)


def files():
    return [p for p in WEB.rglob("*") if p.suffix in (".js", ".html") and "vendor" not in p.parts]


def found(pattern):
    return [f"{p.relative_to(WEB)}:{n}: {line.strip()[:120]}"
            for p in files() for n, line in enumerate(p.read_text().splitlines(), 1) if pattern.search(line)]


def test_the_pattern_finds_the_globals_only():
    for bad in ("alert(x)", "if (!confirm ('a')) return", "const n = prompt('b')", "window.alert(m)", "x ? y : confirm(z)"):
        assert NATIVE.search(bad), bad
    for good in ("confirmDlg('a')", "d.confirm()", "app.prompt(x)", "ask('a')", "setPrompt(1)"):
        assert not NATIVE.search(good), good


def test_no_native_dialogs():
    assert len(files()) > 40
    assert found(NATIVE) == []


def test_no_leave_site_question():
    assert found(UNLOAD) == []
