"""library("name", rev=None) for part code (contract 13).

Two halves:
  * server side (never inside the sandbox): find_calls(source) parses the part code with ast and returns the literal
    (slug, rev) pairs it asks for; server.library copies those revisions' BREPs next to part.py before the build.
  * worker side (inside the sandbox): init_globals(part_py) gives the worker's runpy the `library` function, which
    only reads the BREP copies in the build's own directory. The sandbox stays closed.
"""
import ast
import re
from pathlib import Path

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
PREFIX = "lib__"


class LibraryCallError(ValueError):
    pass


def brep_name(slug, rev=None):
    """File name of a component's BREP copy in the build dir (rev None = whichever revision is the latest)."""
    return f"{PREFIX}{slug}__" + ("latest" if rev is None else f"r{int(rev)}") + ".brep"


def find_calls(source):
    """-> sorted list of unique (slug, rev|None) for every library("slug"[, rev=N]) call. Raises LibraryCallError."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []                       # the build reports the syntax error itself
    out = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "library"):
            continue
        where = f"line {n.lineno}"
        name = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "name"), None)
        if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
            raise LibraryCallError(f'library() needs a literal component name, e.g. library("nema-17") ({where})')
        rev_node = n.args[1] if len(n.args) > 1 else next((k.value for k in n.keywords if k.arg == "rev"), None)
        rev = None
        if rev_node is not None:
            if not (isinstance(rev_node, ast.Constant) and (rev_node.value is None or
                                                              (isinstance(rev_node.value, int) and not isinstance(rev_node.value, bool)))):
                raise LibraryCallError(f"library(..., rev=) must be an integer literal or None ({where})")
            rev = rev_node.value
        slug = name.value.strip().lower()
        if not SLUG_RE.match(slug):
            raise LibraryCallError(f"{name.value!r} is not a component slug like 'nema-17' ({where})")
        out.append((slug, rev))
    return sorted(set(out), key=lambda t: (t[0], -1 if t[1] is None else t[1]))


def make_library(build_dir):
    """The function injected into part code (worker side). Reads only <build_dir>/lib__*.brep."""
    cache = {}

    def library(name, rev=None):
        """Shape of a library component, in the component's own coordinates (read-only copy)."""
        from build123d import import_brep
        slug = str(name).strip().lower()
        if not SLUG_RE.match(slug):
            raise ValueError(f"library({name!r}): not a component slug")
        path = Path(build_dir) / brep_name(slug, rev)
        if not path.is_file():
            raise FileNotFoundError(f"library({name!r}, rev={rev!r}) was not prepared for this build: use a literal name "
                                    f'and revision, e.g. library("{slug}")')
        key = path.name
        if key not in cache:
            cache[key] = import_brep(str(path))
        return cache[key].moved(__import__("build123d").Location())     # a fresh copy each call

    return library


def init_globals(part_py):
    return {"library": make_library(Path(part_py).resolve().parent)}
