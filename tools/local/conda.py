"""A small conda environment from a lock file ("url sha256" per line): the packages are unpacked, nothing is run. Enough
for CalculiX, whose program finds its libraries relative to itself. conda-meta/ holds what build.py reads of a package."""
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path


def locked(lock):
    """[(url, sha256)]"""
    return [tuple(ln.split()) for ln in Path(lock).read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def fetch(url, sha, folder):
    dest = Path(folder) / url.rsplit("/", 1)[-1]
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "clad-build"})
        with urllib.request.urlopen(req, timeout=120) as r, open(f"{dest}.part", "wb") as f:
            shutil.copyfileobj(r, f)
        Path(f"{dest}.part").rename(dest)
    if hashlib.sha256(dest.read_bytes()).hexdigest() != sha:
        sys.exit(f"checksum of {dest} does not match")
    return dest


def unpack(package, part, into):
    """part: "pkg" (the files) or "info" (metadata and the recipe it was built from) of a .conda file"""
    into.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(package) as z:
        name = next(n for n in z.namelist() if n.startswith(f"{part}-") and n.endswith(".tar.zst"))
        with z.open(name) as src:
            p = subprocess.Popen(["tar", "--zstd", "-x", "-C", str(into)], stdin=subprocess.PIPE)
            shutil.copyfileobj(src, p.stdin)
            p.stdin.close()
            if p.wait():
                sys.exit(f"cannot unpack {package}")


def environment(lock, prefix, cache):
    shutil.rmtree(prefix, ignore_errors=True)
    (prefix / "conda-meta").mkdir(parents=True)
    for url, sha in locked(lock):
        package = fetch(url, sha, cache)
        info = prefix.parent / "conda-info"
        shutil.rmtree(info, ignore_errors=True)
        unpack(package, "info", info)
        unpack(package, "pkg", prefix)
        meta = json.loads((info / "info/index.json").read_text())
        meta = {k: meta.get(k) for k in ("name", "version", "build", "license")} | {"url": url, "sha256": sha}
        (prefix / "conda-meta" / f"{package.stem}.json").write_text(json.dumps(meta) + "\n")
        shutil.rmtree(info)
    return prefix
