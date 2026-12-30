"""Shared libraries for the packs from Ubuntu 24.04 packages (the release Bambu Studio is built for, and old enough for
today's desktops), not from the computer that builds. No root: the .debs are downloaded and only unpacked."""
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIRROR = os.environ.get("CLAD_UBUNTU_MIRROR", "http://archive.ubuntu.com/ubuntu")
SUITES = ("noble", "noble-updates", "noble-security")
GLIBC_MAX = 39                      # 2.39, Ubuntu 24.04
# drivers, data and services: never carried (the desktop has its own graphics driver)
SKIP = re.compile(r"^(libc6|libc-bin|libllvm|mesa|libgl1-mesa|libglx-mesa|libegl-mesa|libgbm|libdrm|adwaita|humanity|ubuntu-mono|"
                  r"hicolor|fonts-|dconf|gsettings|glib-networking|gstreamer1.0-plugins|systemd|libsystemd|libpam|debconf|dpkg|"
                  r"perl|python|shared-mime|xkb|x11-common|sensible|ucf|install-info|libapparmor|bubblewrap|xdg-)|-(data|common|bin|doc)$")


def _get(url, dest):
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["curl", "-fsSL", "--retry", "5", "--retry-all-errors", "--connect-timeout", "20", "--speed-limit", "1000",
                        "--speed-time", "30", "-o", f"{dest}.part", url], check=True)
        os.rename(f"{dest}.part", dest)
    return dest


def _index(cache):
    """{package: fields} of main and universe; the newest suite wins."""
    out = {}
    for suite in SUITES:
        for comp in ("main", "universe"):
            f = _get(f"{MIRROR}/dists/{suite}/{comp}/binary-amd64/Packages.gz", cache / f"Packages-{suite}-{comp}.gz")
            for block in gzip.decompress(f.read_bytes()).decode("utf-8", "replace").split("\n\n"):
                fields = dict(re.findall(r"^([A-Za-z0-9-]+): (.*)$", block, re.M))
                if "Package" in fields:
                    out[fields["Package"]] = fields
    return out


class Pool:
    """The unpacked packages: .libdirs to resolve against, .owner(soname) for the licence files."""

    def __init__(self, names, work, cache):
        index = _index(cache / "noble")
        todo, chosen = list(names), {}
        while todo:
            name = todo.pop()
            if name in chosen:
                continue
            p = index.get(name)
            if not p:
                sys.exit(f"Ubuntu 24.04 has no package {name}")
            chosen[name] = p
            for group in (p.get("Pre-Depends", "") + "," + p.get("Depends", "")).split(","):
                alts = [a.split()[0].split(":")[0] for a in group.split("|") if a.strip()]
                pick = next((a for a in alts if a in index), None)
                if pick and not SKIP.search(pick):
                    todo.append(pick)
        self.chosen = chosen
        self.root = work / "noble"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self._owner = {}
        for name, p in sorted(chosen.items()):
            deb = _get(f"{MIRROR}/{p['Filename']}", cache / "noble/debs" / Path(p["Filename"]).name)
            if hashlib.sha256(deb.read_bytes()).hexdigest() != p["SHA256"]:
                sys.exit(f"checksum of {deb.name} does not match")
            listing = subprocess.run(["dpkg-deb", "--fsys-tarfile", str(deb)], capture_output=True, check=True).stdout
            names_in = subprocess.run(["tar", "-t"], input=listing, capture_output=True, check=True).stdout.decode()
            for path in names_in.splitlines():
                if ".so" in path:
                    self._owner[path.rsplit("/", 1)[-1]] = name
            subprocess.run(["tar", "-x", "-C", str(self.root)], input=listing, check=True)
        base = self.root / "usr/lib/x86_64-linux-gnu"
        self.libdirs = ":".join(str(d) for d in (base, base / "pulseaudio", self.root / "lib/x86_64-linux-gnu") if d.is_dir())

    def has(self, soname):
        return soname in self._owner

    def copyrights(self, sonames, out):
        rows = []
        for pkg in sorted({self._owner[s] for s in sonames if s in self._owner}):
            f = self.root / "usr/share/doc" / pkg / "copyright"
            if f.is_file():
                shutil.copyfile(f, out / f"deb-{pkg}.copyright")
                p = self.chosen[pkg]
                src = re.match(r"(\S+)(?: \((\S+)\))?", p.get("Source", pkg))
                which = f"(Ubuntu 24.04, {p['Version']}, source {src[1]} {src[2] or p['Version']})"
                rows.append((pkg, which, f"see deb-{pkg}.copyright", 1))
        return rows


def check_glibc(tree):
    """Stops when a file under tree needs a newer glibc than Ubuntu 24.04 has."""
    for f in tree.rglob("*"):
        if f.is_symlink() or not f.is_file():
            continue
        data = f.read_bytes()
        if data[:4] != b"\x7fELF":
            continue
        need = max((int(m) for m in re.findall(rb"GLIBC_2\.(\d+)(?:\.\d+)?\x00", data)), default=0)
        if need > GLIBC_MAX:
            sys.exit(f"{f} needs glibc 2.{need}, newer than Ubuntu 24.04")
