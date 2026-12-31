"""The source of the copyleft parts of the local mode archives (AGPL, GPL, LGPL): what it is, and fetching it.

One table of components is made from what an archive says it holds (LICENSES/INDEX.txt, the copyright files of the Ubuntu
packages and the wheels' own lists of the libraries they carry). build.py writes it into every archive as SOURCES.txt;
collect() downloads it into the release assets clad-sources-<version>-<group>.tar:

    python3 -I tools/local/sources.py --version 1.1.0 --archives dist --out dist

A component without a known source, or of another version than the one pinned here, stops with a message: the release
must not be published without it. Downloaded build scripts are only read as text, never run.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import conda  # noqa: E402
import noble  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
LIMIT = 2 * 1024 ** 3 - 1             # the largest file a GitHub release takes
COPYLEFT = re.compile(r"(?i)GPL|General Public|GNU (Library|Lesser)")


def github(repo, ref):
    return f"https://github.com/{repo}/archive/{ref}.tar.gz"


# ------------------------------------------------------------------ pinned sources, each for exactly one version
def url(name, version, address, sha=None, save=None):
    return {"kind": "url", "name": name, "version": version, "url": address, "sha": sha,
            "save": save or address.rstrip("/").rsplit("/", 1)[-1]}


def git(name, version, repo, commit):
    return {"kind": "git", "name": name, "version": version, "url": repo, "commit": commit}


GCC_ALMA = "8.5.0-28.el8_10.alma.1"
ALMA_SRPM = url("gcc (AlmaLinux 8: libgfortran, libquadmath, libgomp)", GCC_ALMA,
                f"https://vault.almalinux.org/8.10/BaseOS/Source/Packages/gcc-{GCC_ALMA}.src.rpm")
# libraries the wheels carry (their sboms): GCC's run-time ones need source, the others are under permissive licences
WHEEL_GCC = {"libgfortran", "libquadmath", "libgomp", "libgcc", "libstdc++"}
WHEEL_PERMISSIVE = {"bzip2-libs", "fontconfig", "freetype", "libpng", "libuuid", "libXau"}

PINNED = {   # INDEX.txt name: (version, group, [sources])
    "nanocct": ("8.0.2.2", "core", [
        url("nanocct", "8.0.2.2", github("bernhard-42/nanocct", "refs/tags/v8.0.2.2"), save="nanocct-8.0.2.2.tar.gz"),
        url("OpenCascade", "8.0.2", github("Open-Cascade-SAS/OCCT", "refs/tags/V8_0_2"), save="OCCT-8.0.2.tar.gz"),
        url("FreeImage", "3.19.15", github("danoli3/FreeImage", "refs/tags/3.19.15"), save="FreeImage-3.19.15.tar.gz")]),
    # gmsh's SDK build says what it links: OCC version 8.0.1, FLTK 1.5.0 (not released: the master of its build date), MED 6.0.1
    "gmsh": ("5.0.0", "sim", [
        url("gmsh", "5.0.0", "https://gmsh.info/src/gmsh-5.0.0-source.tgz"),
        url("OpenCascade (in gmsh)", "8.0.1", github("Open-Cascade-SAS/OCCT", "refs/tags/V8_0_1"), save="OCCT-8.0.1.tar.gz"),
        url("FLTK (in gmsh)", "1.5.0", github("fltk/fltk", "d6a52608ccb400201dd99341a85fd33689b8b3a2"), save="fltk-1.5.0.tar.gz"),
        url("MED (in gmsh)", "6.0.1", "https://deb.debian.org/debian/pool/main/m/med-fichier/med-fichier_6.0.1+repack.orig.tar.gz")]),
}

# ffmpeg: imageio-ffmpeg's tools/ffmpeg-sources.json names the BtbN/FFmpeg-Builds release its binary is from
FFMPEG = {"imageio": "0.8.2", "version": "n9.0.2-17-g2a571b6068", "commit": "2a571b606854520cf89804d8030c8b328e621689",
          "btbn": "6c9aec5fc9a72ec3abedd1fa84db141fa18cf52b", "gcc": "16.2.0"}
# build scripts of BtbN that do not go into a linux64 gpl 9.0 build
BTBN_UNUSED = re.compile(r"(^|/)(10-mingw[^/]*|50-fdk-aac|50-schannel|50-whisper|50-libcurl)(\.sh)?(/|$)")

# Bambu Studio and what its build links (deps/*.cmake of the tag, the Linux choices)
BAMBU = "02.09.02.65"
_GH = [("Assimp", "assimp/assimp", "refs/tags/v5.4.3"), ("Blosc", "tamasmeszaros/c-blosc", "refs/heads/v1.17.0_tm"),
       ("CGAL", "CGAL/cgal", "refs/tags/v5.4"), ("curl", "curl/curl", "refs/tags/curl-7_75_0"),
       ("cereal", "USCiLab/cereal", "refs/tags/v1.3.0"), ("FFmpeg", "FFmpeg/FFmpeg", "refs/tags/n7.0.2"),
       ("FreeType", "freetype/freetype", "refs/tags/VER-2-12-1"), ("GLFW", "glfw/glfw", "refs/tags/3.3.7"),
       ("GMP", "bambulab/gmp", "refs/tags/6.2.1"), ("libjpeg-turbo", "libjpeg-turbo/libjpeg-turbo", "refs/tags/3.0.1"),
       ("NLopt", "stevengj/nlopt", "refs/tags/v2.5.0"), ("OpenCascade", "Open-Cascade-SAS/OCCT", "refs/tags/V7_6_0"),
       ("OpenCSG", "floriankirsch/OpenCSG", "refs/tags/opencsg-1-4-2-release"), ("OpenCV", "opencv/opencv", "refs/tags/4.6.0"),
       ("OpenEXR", "AcademySoftwareFoundation/openexr", "refs/tags/v2.5.5"),
       ("OpenMeshCraft", "bambulab/OpenMeshCraft", "0e8d12c3df54804393593ab5d86c05caa340cbee"),
       ("OpenSSL", "openssl/openssl", "refs/tags/openssl-3.1.2"),
       ("OpenVDB", "tamasmeszaros/openvdb", "a68fd58d0e2b85f01adeb8b13d7555183ab10aa5"),
       ("libpng", "glennrp/libpng", "refs/tags/v1.6.35"), ("Qhull", "qhull/qhull", "refs/tags/v8.0.1"),
       ("oneTBB", "oneapi-src/oneTBB", "refs/tags/v2021.5.0"), ("zlib", "madler/zlib", "refs/tags/v1.2.13"),
       ("libnoise", "bambulab/libnoise", "refs/tags/v1.0.0"),
       # deps says "master": the last commit before the release was made
       ("wxWidgets", "bambulab/wxWidgets", "988b1d16116b18285384f79e7baac386f7a5cc06")]
BAMBU_SOURCES = [url("BambuStudio", BAMBU, github("bambulab/BambuStudio", f"refs/tags/v{BAMBU}"), save=f"BambuStudio-{BAMBU}.tar.gz"),
                 *[url(f"{n} (in Bambu Studio)", ref.rsplit("/", 1)[-1][:12], github(repo, ref),
                       save=f"{n}-{ref.rsplit('/', 1)[-1][:40]}.tar.gz") for n, repo, ref in _GH],
                 url("Boost (in Bambu Studio)", "1.84.0",
                     "https://github.com/boostorg/boost/releases/download/boost-1.84.0/boost-1.84.0.tar.gz",
                     "4d27e9efed0f6f152dc28db6430b9d3dfb40c0345da7342eaa5a987dde57bd95"),
                 url("libtiff (in Bambu Studio)", "4.1.0", "https://download.osgeo.org/libtiff/tiff-4.1.0.zip",
                     "6f3dbed9d2ecfed33c7192b5c01884078970657fa21b4ad28e3cdf3438eb2419"),
                 url("MPFR (in Bambu Studio)", "3.1.6", "https://ftp.gnu.org/gnu/mpfr/mpfr-3.1.6.tar.bz2")]


# ------------------------------------------------------------------ the table
class Missing(Exception):
    pass


def index_rows(text):
    """The rows of a LICENSES/INDEX.txt -> [(name, version, licence)]"""
    rows = []
    for ln in text.split("\n\n", 1)[1].split("\n\n")[0].splitlines():
        m = re.match(r"(.+?) (\(Ubuntu 24\.04[^)]*\)|\S+): (.*)", ln)
        if m:
            rows.append((m[1], m[2], m[3].split("  [")[0].split("  (no licence")[0]))
    return rows


def sbom_libs(texts):
    """The system libraries auditwheel put into wheels -> {(name, version)}"""
    found = set()
    for text in texts:
        for c in json.loads(text).get("components", []):
            if c.get("purl", "").startswith("pkg:rpm/"):
                found.add((c["name"], c["version"]))
    return found


def plan(rows, wheel_libs, copyright_of, version, lock=HERE / "ccx-lock.txt"):
    """What needs source for one archive -> [item]. copyright_of(package): the text of an Ubuntu package's copyright file."""
    items = []

    def add(group, item):
        items.append({"group": group, **item})

    def pinned(name, have, want):
        if have != want:
            raise Missing(f"{name} is {have}, the source pinned in tools/local/sources.py is for {want}: update it")

    for name, ver, licence in rows:
        if ver.startswith("(Ubuntu"):
            if COPYLEFT.search(copyright_of(name)):
                m = re.match(r"\(Ubuntu 24\.04, (\S+), source (\S+) (\S+)\)", ver)
                if not m:
                    raise Missing(f"{name}: INDEX.txt does not say which Ubuntu source package it is from")
                add("ubuntu", {"kind": "deb", "name": m[2], "version": m[3],
                               "url": f"https://launchpad.net/ubuntu/+source/{m[2]}/{m[3]}"})
        elif name in PINNED:
            want, group, sources = PINNED[name]
            pinned(name, ver, want)
            for s in sources:
                add(group, s)
        elif name == "imageio-ffmpeg":
            pinned(name, ver, FFMPEG["imageio"])
            add("render", {"kind": "btbn", "name": "ffmpeg and the libraries linked into it", "version": FFMPEG["version"],
                           "url": f"https://github.com/BtbN/FFmpeg-Builds/tree/{FFMPEG['btbn']}"})
        elif name == "Bambu Studio":
            pinned(name, ver, BAMBU)
            for s in BAMBU_SOURCES:
                add("print", s)
        elif COPYLEFT.search(licence):
            stem = f"/{name}-{ver}-"
            package = [(u, sha) for u, sha in conda.locked(lock) if stem in u]
            if not package:
                raise Missing(f"no known source for {name} {ver} ({licence}): add it to tools/local/sources.py")
            add("sim", {"kind": "conda", "name": name, "version": ver, "url": package[0][0], "sha": package[0][1]})
    for name, ver in sorted(wheel_libs):
        if name in WHEEL_GCC:
            if ver != GCC_ALMA:
                raise Missing(f"a wheel carries {name} {ver}, the source pinned in tools/local/sources.py is for {GCC_ALMA}")
            add("wheels", ALMA_SRPM)
        elif name not in WHEEL_PERMISSIVE:
            raise Missing(f"a wheel carries {name} {ver}: say in tools/local/sources.py whether it needs source")
    unique = {(i["group"], i["name"], i["version"]): i for i in items}
    return list(unique.values())


def release_url(version, repo="Koen-sys/clad"):
    """The source archives have a release of their own (tag sources-<version>), next to the app release v<version>."""
    return f"https://github.com/{repo}/releases/tag/sources-{version}"


def asset(version, group):
    return f"clad-sources-{version}-{group}.tar"


def sources_txt(items, version, repo="Koen-sys/clad"):
    lines = [f"Where the source of the copyleft (AGPL, GPL, LGPL) parts of this archive is. The files are assets of the release",
             release_url(version, repo), "",
             f"Clad {version} (AGPL-3.0-or-later), with the scripts that built this archive:",
             f"  {asset(version, 'clad')}", f"  https://github.com/{repo}/tree/v{version}"]
    for i in sorted(items, key=lambda i: (i["group"], i["name"].lower())):
        lines += ["", f"{i['name']} {i['version']}:", f"  {asset(version, i['group'])}", f"  {i['url']}"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ reading built archives
def read_archive(path):
    """-> (INDEX.txt, {ubuntu package: copyright}, [sbom json])"""
    index, copyrights, sboms = None, {}, []
    p = subprocess.Popen(["zstd" if path.suffix == ".zst" else "xz", "-dc", str(path)], stdout=subprocess.PIPE)
    with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
        for member in tar:
            parts = member.name.split("/")
            if not member.isfile():
                continue
            if parts[1:] == ["LICENSES", "INDEX.txt"]:
                index = tar.extractfile(member).read().decode()
            elif parts[1:2] == ["LICENSES"] and parts[-1].startswith("deb-"):
                copyrights[parts[-1][4:-len(".copyright")]] = tar.extractfile(member).read().decode("utf-8", "replace")
            elif len(parts) > 2 and parts[-2] == "sboms" and parts[-3].endswith(".dist-info"):
                text = tar.extractfile(member).read().decode()
                if '"pkg:rpm/' in text:
                    sboms.append(text)
    if p.wait() or index is None:
        sys.exit(f"cannot read LICENSES/INDEX.txt of {path}")
    return index, copyrights, sboms


def with_current_debs(rows, cache):
    """For archives built before INDEX.txt named the Ubuntu versions (dry runs only): today's versions."""
    found = noble._index(cache / "noble")
    out = []
    for name, ver, licence in rows:
        if ver == "(Ubuntu 24.04)":
            p = found[name]
            src = re.match(r"(\S+)(?: \((\S+)\))?", p.get("Source", name))
            ver = f"(Ubuntu 24.04, {p['Version']}, source {src[1]} {src[2] or p['Version']})"
        out.append((name, ver, licence))
    return out


# ------------------------------------------------------------------ fetching
def run(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def download(address, dest, sha=None):
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print("  get", address, flush=True)
        try:
            run("curl", "-fsSL", "--retry", "4", "--retry-all-errors", "--connect-timeout", "30", "--speed-limit", "1000",
                "--speed-time", "60", "-o", f"{dest}.part", address)
        except subprocess.CalledProcessError:
            if not (sha and from_previous(dest, sha)):
                raise Missing(f"cannot download {address}")
        else:
            os.rename(f"{dest}.part", dest)
    if sha and sha256(dest) != sha.lower():
        raise Missing(f"checksum of {address} does not match")
    return dest


def from_previous(dest, sha):
    """The upstream server is down: take the same file (same sha256) from an earlier release's source archives, listed in
    CLAD_SOURCES_PREVIOUS (space separated URLs of clad-sources-*.tar), searched one level deep into the .tar.gz inside."""
    import tarfile
    import urllib.request
    for address in os.environ.get("CLAD_SOURCES_PREVIOUS", "").split():
        print("  upstream unreachable, looking in", address, flush=True)
        try:
            with urllib.request.urlopen(address, timeout=60) as r, tarfile.open(fileobj=r, mode="r|") as outer:
                for m in outer:
                    if not m.isfile():
                        continue
                    if m.name.rsplit("/", 1)[-1] == dest.name:
                        found = outer.extractfile(m)
                    elif m.name.endswith((".tar.gz", ".tgz")):
                        found = None
                        with tarfile.open(fileobj=outer.extractfile(m), mode="r|gz") as inner:
                            for n in inner:
                                if n.isfile() and n.name.rsplit("/", 1)[-1] == dest.name:
                                    _save(inner.extractfile(n), dest)
                                    found = True
                                    break
                        if found and sha256(dest) == sha.lower():
                            return True
                        continue
                    else:
                        continue
                    _save(found, dest)
                    if sha256(dest) == sha.lower():
                        return True
        except (OSError, tarfile.TarError) as e:
            print("  ", e, flush=True)
    dest.unlink(missing_ok=True)
    return False


def _save(f, dest):
    with open(f"{dest}.part", "wb") as out:
        shutil.copyfileobj(f, out, 1 << 20)
    os.rename(f"{dest}.part", dest)


def fetch_deb(item, folder):
    src, ver = item["name"], item["version"]
    base = f"https://launchpad.net/ubuntu/+archive/primary/+sourcefiles/{src}/{ver}"
    dsc = download(f"{base}/{src}_{ver.split(':', 1)[-1]}.dsc", folder / f"{src}_{ver.split(':', 1)[-1]}.dsc")
    block = re.search(r"^Checksums-Sha256:\n((?: .*\n)+)", dsc.read_text(errors="replace"), re.M)
    if not block:
        raise Missing(f"{dsc.name} lists no files")
    for ln in block[1].splitlines():
        sha, _, name = ln.split()
        download(f"{base}/{name}", folder / name, sha)


def recipe_sources(text):
    """(urls, sha256) pairs of a conda recipe's "source:" section, without running the recipe."""
    section = re.search(r"^( *)source:\n((?:(?:\1[ -].*)?\n)+)", text, re.M)
    out, urls = [], []
    for ln in (section[2] if section else "").splitlines():
        if m := re.search(r"(https?://[^\s'\"]+)", ln):
            urls.append(m[1])
        elif (m := re.search(r"sha256:\s*([0-9a-f]{64})", ln)) and urls:
            out.append((urls, m[1]))
            urls = []
    return out


def fetch_conda(item, folder, cache):
    package = conda.fetch(item["url"], item["sha"], cache)
    conda.unpack(package, "info", folder / "unpacked")
    recipe = folder / "unpacked/info/recipe"
    shutil.move(recipe, folder / "recipe")
    shutil.rmtree(folder / "unpacked")
    # the rendered ones first: parent/meta.yaml of a split package is the unfilled template
    texts = [f for f in (folder / "recipe/rendered_recipe.yaml", folder / "recipe/meta.yaml") if f.is_file()]
    sources = [s for f in texts[:1] for s in recipe_sources(f.read_text())]
    if not sources:
        raise Missing(f"the recipe of {item['name']} names no source")
    for urls, sha in sources:
        name = urls[0].rsplit("/", 1)[-1]
        # the same GCC tarball for every runtime library of one build: kept once, in the cache
        for i, address in enumerate(urls):
            try:
                got = download(address, cache / sha[:16] / name, sha)
                break
            except Missing:
                if i == len(urls) - 1:
                    raise
        shared = folder.parent / "upstream" / name
        if not shared.exists():
            shared.parent.mkdir(parents=True, exist_ok=True)
            os.link(got, shared)


def checkout(repo, commit, dest, submodules=()):
    """The files of one commit. submodules: None for none, () for all, or the paths."""
    dest.mkdir(parents=True)
    g = ["git", "-C", str(dest), "-c", "advice.detachedHead=false"]
    run(*g, "init", "-q")
    run(*g, "remote", "add", "origin", repo)
    try:
        if subprocess.run([*g, "fetch", "-q", "--depth", "1", "origin", commit]).returncode == 0:
            run(*g, "checkout", "-q", "FETCH_HEAD")
        else:                                       # some servers give no single commit: everything, then pick it
            run(*g, "fetch", "-q", "--tags", "origin")
            run(*g, "checkout", "-q", commit)
        if submodules is not None:
            run(*g, "submodule", "update", "-q", "--init", "--recursive", "--depth", "1", "--", *submodules)
    except subprocess.CalledProcessError:
        raise Missing(f"cannot get {commit} of {repo}")


def pack_tree(tree, dest):
    run("tar", "--exclude=.git", "--exclude=.svn", "--owner=0", "--group=0", "--numeric-owner", "-czf", dest,
        "-C", tree.parent, tree.name)
    shutil.rmtree(tree)


def btbn_plan(scripts):
    """What the build scripts of BtbN/FFmpeg-Builds download, read from their text (they are not run).
    -> [(script name, [(folder, "git" | "svn", address, commit)], {submodule paths} | None, script text)]"""
    out = []
    for f in sorted(scripts.rglob("*.sh")):
        rel = f.relative_to(scripts).as_posix()
        text = f.read_text()
        if BTBN_UNUSED.search(rel) or re.search(r"^SCRIPT_SKIP=", text, re.M):
            continue
        var = dict(re.findall(r'^(SCRIPT_[A-Z]+\d?)="([^"$]*)"', text, re.M))
        repos = []
        for n in ("", "2", "3", "4"):
            address = var.get(f"SCRIPT_MIRROR{n}") or var.get(f"SCRIPT_REPO{n}")
            if not address:
                continue
            commit, rev = var.get(f"SCRIPT_COMMIT{n}"), var.get(f"SCRIPT_REV{n}")
            if not (commit or rev):
                raise Missing(f"ffmpeg: {rel} names {address} without a commit")
            repos.append((f"repo{n}" if n else "repo", "git" if commit else "svn", address, commit or rev))
        if not repos:
            raise Missing(f"ffmpeg: cannot read the source of {rel}")
        lines = re.findall(r"git submodule update --init[^\"'\n]*", text)
        paths = None
        if lines and not rel.startswith("25-openssl"):       # openssl's submodules are only test suites
            paths = {w for ln in lines for w in ln.split()[4:] if not w.startswith("-") and not w.isdigit()}
        out.append((rel[:-3].replace("/", "_"), repos, paths, text))
    return out


def fetch_btbn(folder, cache, vendor=True):
    repo = download(github("BtbN/FFmpeg-Builds", FFMPEG["btbn"]), folder / "FFmpeg-Builds-scripts.tar.gz")
    tmp = folder / "tmp"
    tmp.mkdir()
    run("tar", "-xzf", repo, "-C", tmp)
    scripts = next(tmp.iterdir()) / "scripts.d"
    jobs = btbn_plan(scripts)
    shutil.rmtree(tmp)
    checkout("https://github.com/FFmpeg/FFmpeg.git", FFMPEG["commit"], folder / "ffmpeg", None)
    pack_tree(folder / "ffmpeg", folder / f"ffmpeg-{FFMPEG['version']}.tar.gz")
    download(f"https://ftp.gnu.org/gnu/gcc/gcc-{FFMPEG['gcc']}/gcc-{FFMPEG['gcc']}.tar.xz",
             folder / f"gcc-{FFMPEG['gcc']}-runtime.tar.xz")
    for name, repos, submodules, text in jobs:
        print(" ffmpeg:", name, flush=True)
        top = folder / name
        top.mkdir()
        for sub, kind, address, commit in repos:
            if kind == "git":
                checkout(address, commit, top / sub, tuple(sorted(submodules)) if submodules is not None else None)
            else:
                try:
                    run("svn", "export", "-q", "--non-interactive", "--username", "anonymous", "--password", "",
                        f"{address}@{commit}", top / sub)
                except (subprocess.CalledProcessError, FileNotFoundError):
                    raise Missing(f"cannot get revision {commit} of {address} (is subversion installed?)")
        tree = top / "repo"
        if name.endswith("-amf"):                           # prebuilt third-party programs, which BtbN deletes too
            shutil.rmtree(tree / "Thirdparty", ignore_errors=True)
        if name.endswith("shaderc"):                        # its DEPS names what goes under third_party
            deps = (tree / "DEPS").read_text()
            var = dict(re.findall(r"'(\w+)':\s*'([^']+)'", deps))
            for part in ("glslang", "spirv-headers", "spirv-tools"):
                m = re.search(rf"'third_party/{part}':\s*Var\('(\w+)'\) \+ '([^'@]+)@' \+\s*Var\('(\w+)'\)", deps)
                if not m:
                    raise Missing(f"ffmpeg: shaderc's DEPS does not name {part}")
                checkout(var[m[1]] + m[2], var[m[3]], tree / "third_party" / part, None)
        if name.endswith("libopus"):                        # its neural models are downloaded by autogen.sh
            m = re.search(r'download_model\.sh "([0-9a-f]{64})"', (tree / "autogen.sh").read_text())
            if not m:
                raise Missing("ffmpeg: cannot find the model libopus downloads")
            download(f"https://media.xiph.org/opus/models/opus_data-{m[1]}.tar.gz", top / f"opus_data-{m[1]}.tar.gz", m[1])
        if "cargo " in text and vendor:                     # Rust: the crates linked in; cargo vendor builds nothing
            try:
                run("cargo", "vendor", "-q", "--versioned-dirs", top / "vendor", cwd=tree, stdout=subprocess.DEVNULL)
            except (subprocess.CalledProcessError, FileNotFoundError):
                raise Missing(f"ffmpeg: cannot collect the Rust crates of {name} (cargo vendor)")
        pack_tree(top, folder / f"{name}.tar.gz")


def slug(text):
    return re.sub(r"[^A-Za-z0-9.+_-]+", "-", text).strip("-")


def fetch(item, folder, cache, vendor=True):
    if item["kind"] == "url":
        download(item["url"], folder / item["save"], item["sha"])
    elif item["kind"] == "deb":
        fetch_deb(item, folder)
    elif item["kind"] == "conda":
        fetch_conda(item, folder, cache)
    elif item["kind"] == "btbn":
        fetch_btbn(folder, cache, vendor)


def clad_source(folder, version):
    """This checkout: the source of Clad and the scripts that build the archives."""
    run("git", "-C", ROOT, "archive", "--format=tar.gz", f"--prefix=clad-{version}/", "-o", folder / f"clad-{version}.tar.gz",
        "HEAD")


def collect(items, version, out, work, groups=None, vendor=True):
    """One tar per group; the downloads of a group are removed once it is packed (disk space)."""
    cache = work / "cache"
    made = []
    for group in ["clad", *sorted({i["group"] for i in items})]:
        if groups and group not in groups:
            continue
        print(f"== {asset(version, group)}", flush=True)
        stage = work / "sources" / group
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        mine = [i for i in items if i["group"] == group]
        if group == "clad":
            clad_source(stage, version)
        for i in mine:
            folder = stage / slug(f"{i['name']}-{i['version']}")
            folder.mkdir()
            fetch(i, folder, cache, vendor)
        (stage / "SOURCES.txt").write_text(sources_txt(mine, version))
        dest = out / asset(version, group)
        run("tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner", "-cf", dest, "-C", stage, ".")
        shutil.rmtree(stage)
        if dest.stat().st_size > LIMIT:
            raise Missing(f"{dest.name} is larger than a release asset may be: split the group")
        print(f"{dest.name}: {dest.stat().st_size / 1e6:.1f} MB", flush=True)
        made.append(dest)
    return made


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--version", required=True)
    p.add_argument("--archives", required=True, type=Path, help="the built bundle and packs")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--work", type=Path, help="downloads and staging (default <out>/../build)")
    p.add_argument("--list", action="store_true", help="only say what would be fetched")
    p.add_argument("--groups", help="only these (dry runs)")
    p.add_argument("--current-debs", action="store_true", help="dry runs on archives that do not name the Ubuntu versions")
    p.add_argument("--no-vendor", action="store_true", help="dry runs without cargo: leave the Rust crates out")
    a = p.parse_args(argv)
    work = (a.work or a.out.resolve().parent / "build").resolve()
    work.mkdir(parents=True, exist_ok=True)
    a.out.mkdir(parents=True, exist_ok=True)
    archives = sorted([*a.archives.glob(f"clad-local-{a.version}-*.tar.*"), *a.archives.glob(f"clad-pack-*-{a.version}-*.tar.*")])
    if len(archives) != 4:
        sys.exit(f"expected the bundle and three packs of {a.version} in {a.archives}, found {len(archives)}")
    try:
        items = {}
        for path in archives:
            index, copyrights, sboms = read_archive(path)
            rows = index_rows(index)
            if a.current_debs:
                rows = with_current_debs(rows, work / "cache")
            for i in plan(rows, sbom_libs(sboms), lambda n: copyrights.get(n, "GPL (no copyright file)"), a.version):
                items[(i["group"], i["name"], i["version"])] = i
        items = list(items.values())
        if a.list:
            print(sources_txt(items, a.version))
            return
        collect(items, a.version, a.out.resolve(), work, a.groups.split(",") if a.groups else None, not a.no_vendor)
    except Missing as ex:
        sys.exit(f"sources: {ex}")


if __name__ == "__main__":
    main()
