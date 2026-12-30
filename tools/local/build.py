"""The work of tools/build_local_bundle.sh (see there)."""
import argparse
import email.parser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))     # build.py runs with python -I
import conda  # noqa: E402
import noble  # noqa: E402
import sources  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PLATFORM = "linux-x86_64"
PYTHON = "3.13.18"
PBS_DATE = "20261215"
PBS_URL = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_DATE}"
PBS = (f"cpython-{PYTHON}+{PBS_DATE}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
       "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7")
PBS_FULL = (f"cpython-{PYTHON}+{PBS_DATE}-x86_64-unknown-linux-gnu-pgo+lto-full.tar.zst",      # for the licence texts only
            "c7446c04b81330391f2c1da0a72bc83fef5ecb125f66e3de584d0955ce11143a")
NOT_IN_CORE = ("gmsh", "pytest", "httpx", "-r ")
GLIBC = re.compile(r"^(ld-linux.*|libc|libm|libdl|librt|libpthread|libresolv)\.so")
# the sim pack takes gmsh's libraries except these: every desktop has them and they go with the graphics driver
SIM_PACKAGES = ["libglu1-mesa", "libopengl0", "libxcursor1", "libxfixes3", "libxft2", "libxinerama1", "libxrender1", "libfontconfig1",
                "libfreetype6", "libgomp1"]
FROM_SYSTEM = re.compile(r"^(libstdc\+\+|libgcc_s|libz|libGL|libGLX|libGLdispatch|libX11|libXext|libxcb|libXau|libXdmcp)\.so")


def run(*cmd, **kw):
    print("+", " ".join(str(c) for c in cmd)[:240], flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def requirement(name):
    for f in ("requirements.txt", "requirements-render.txt"):
        for ln in (ROOT / f).read_text().splitlines():
            if ln.startswith(name + "=="):
                return ln.strip()
    sys.exit(f"{name} is not pinned in requirements*.txt")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, dest, sha=None):
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        run("curl", "-fL", "--retry", "3", "-sS", "-o", f"{dest}.part", url)
        os.rename(f"{dest}.part", dest)
    if sha and sha256(dest) != sha:
        sys.exit(f"checksum of {dest} does not match")
    return dest


def uv():
    return os.environ.get("UV") or shutil.which("uv") or str(Path.home() / ".local/bin/uv")


def ldd(path, libpath=""):
    """{soname: resolved path or None}"""
    out = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env={"LD_LIBRARY_PATH": libpath,
                                                                                  "PATH": "/usr/bin:/bin"}).stdout
    found = {}
    for ln in out.splitlines():
        m = re.match(r"\s*(\S+) => (not found|\S+)", ln)
        if m:
            found[m[1]] = None if m[2] == "not found" else m[2]
    return found


def clean(tree):
    for d in list(tree.rglob("__pycache__")):
        shutil.rmtree(d, ignore_errors=True)


def compile_pyc(python, *trees):
    """Shipped .pyc: sandboxed builds cannot write them, and the first start would be slow without. Not tied to file times."""
    subprocess.run([str(python), "-I", "-m", "compileall", "-q", "-j", "4", "--invalidation-mode", "unchecked-hash",
                    *map(str, trees)], stdout=subprocess.DEVNULL, check=False)


# ------------------------------------------------------------------ licences
def licence_of(meta):
    text = meta.get("License-Expression") or meta.get("License") or ""
    text = text.strip().splitlines()[0][:80] if text.strip() else ""
    classes = [c.split("::")[-1].strip() for c in meta.get_all("Classifier", []) if c.startswith("License ::")]
    return text or "; ".join(classes) or "not stated"


def python_licences(site, out):
    """Copies the licence files of every installed distribution. -> rows (name, version, licence, files copied)"""
    rows = []
    for info in sorted(site.glob("*.dist-info")):
        meta = email.parser.Parser().parsestr((info / "METADATA").read_text(errors="replace"), headersonly=True)
        name, version, files = meta["Name"], meta["Version"], 0
        licence = licence_of(meta)
        for f in info.rglob("*"):
            if f.is_file() and (re.match(r"(?i)(licen[cs]e|copying|notice|authors)", f.name) or "licenses" in f.parts):
                shutil.copyfile(f, out / f"{name}-{f.name}")
                files += 1
                # some packages (ocpsvg) name their licence only by its text
                if licence == "not stated" and re.match(r"\s*Apache License\s+Version 2\.0", f.read_text(errors="replace")):
                    licence = "Apache-2.0 (from its licence file)"
        rows.append((name, version, licence, files))
    return rows


def write_index(out, rows, notes=()):
    lines = ["Licences of what this archive holds. Texts are in this folder.", ""]
    for name, version, lic, files in rows:
        flag = "  [COPYLEFT]" if re.search(r"(?i)\b(A|L)?GPL|General Public", lic) else ""
        lines.append(f"{name} {version}: {lic}{flag}" + ("" if files else "  (no licence file in the package)"))
    (out / "INDEX.txt").write_text("\n".join(lines + ["", *notes]) + "\n")


def write_sources(folder, version):
    """SOURCES.txt of one archive, from what its LICENSES say. Stops the build if a copyleft part has no known source."""
    lic = folder / "LICENSES"
    libs = sources.sbom_libs(f.read_text() for f in folder.rglob("*.dist-info/sboms/*.json"))
    try:
        items = sources.plan(sources.index_rows((lic / "INDEX.txt").read_text()), libs,
                             lambda n: (lic / f"deb-{n}.copyright").read_text(errors="replace"), version)
    except sources.Missing as ex:
        sys.exit(f"sources: {ex}")
    (folder / "SOURCES.txt").write_text(sources.sources_txt(items, version))


def common_licence(name, out, as_name=None):
    shutil.copyfile(Path("/usr/share/common-licenses") / name, out / (as_name or f"{name}.txt"))


# ------------------------------------------------------------------ core
def build_core(stage, work, cache, version):
    top = stage / "clad-local"
    shutil.rmtree(top, ignore_errors=True)
    top.mkdir(parents=True)
    run("tar", "-xzf", fetch(f"{PBS_URL}/{PBS[0]}", cache / PBS[0], PBS[1]), "-C", top)
    py = top / "python"
    python = py / "bin/python3"
    reqs = work / "requirements-core.txt"
    reqs.write_text("\n".join(ln for ln in (ROOT / "requirements.txt").read_text().splitlines()
                              if not ln.startswith(NOT_IN_CORE))
                    + "\n" + (HERE / "requirements-local.txt").read_text())
    run(uv(), "pip", "install", "--python", python, "--link-mode", "copy", "--no-progress",
        "-r", reqs, "-c", HERE / "constraints.txt")

    lib = py / f"lib/python{PYTHON.rsplit('.', 1)[0]}"
    site = lib / "site-packages"
    # not used by a server: pip, Tk, headers, test suites, the programs packages install (their paths would be wrong)
    for d in [py / "include", lib / "ensurepip", lib / "idlelib", lib / "tkinter", lib / "turtledemo", lib / "test",
              *site.glob("pip"), *site.glob("pip-*"), *py.glob("lib/tcl*"), *py.glob("lib/tk*"), *py.glob("lib/itcl*"),
              *py.glob("lib/thread*"), *py.glob("lib/libtcl*"), *lib.glob("lib-dynload/_tkinter*"),
              *site.glob("scipy/**/tests"), *site.glob("numpy/**/tests")]:
        if d.is_dir():
            shutil.rmtree(d)
        elif d.exists():
            d.unlink()
    for f in (py / "bin").iterdir():
        if not f.name.startswith("python") or f.name.endswith("config"):
            f.unlink()

    for name in ("server", "web", "examples", "bin"):
        shutil.copytree(ROOT / name, top / "app" / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (site / "clad.pth").write_text("../../../../app\n../../../../packs/sim/site-packages\n"
                                   "../../../../packs/render/site-packages\n")
    (top / "bin").mkdir()
    shutil.copy(HERE / "clad-local", top / "bin/clad-local")
    os.chmod(top / "bin/clad-local", 0o755)
    (top / "VERSION").write_text(version + "\n")

    lic = top / "LICENSES"
    lic.mkdir()
    rows = python_licences(site, lic)
    shutil.copyfile(lib / "LICENSE.txt", lic / "CPython-LICENSE.txt")
    rows.insert(0, ("CPython (python-build-standalone)", PYTHON, "PSF-2.0", 1))
    full = fetch(f"{PBS_URL}/{PBS_FULL[0]}", cache / PBS_FULL[0], PBS_FULL[1])
    tmp = work / "pbs-licenses"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    run("tar", "--zstd", "-xf", full, "-C", tmp, "--wildcards", "python/licenses/*")
    for f in (tmp / "python/licenses").iterdir():
        shutil.copyfile(f, lic / f"python-build-{f.name}")
    shutil.rmtree(tmp)
    common_licence("LGPL-2.1", lic, "OCCT-LGPL-2.1.txt")
    write_index(lic, rows, [
        "Also inside: the libraries CPython is built with (python-build-*.txt) and OpenCascade (OCCT, LGPL-2.1 with the",
        "OCCT exception, in the nanocct wheel) [COPYLEFT]. three.js and fonts under app/web keep their own notices.",
        "Clad itself (app/) is AGPL-3.0-or-later (clad.txt) [COPYLEFT]. Where the source of the copyleft parts is: ../SOURCES.txt."])
    shutil.copyfile(ROOT / "LICENSE", lic / "clad.txt")
    write_sources(top, version)
    compile_pyc(python, lib, top / "app")

    bad = {}
    for so in site.rglob("*.so*"):
        libpath = f"{so.parent}:" + ":".join(str(p) for p in site.glob("*.libs"))
        for name, path in ldd(so, libpath).items():
            if path is None:
                bad.setdefault(name, so.name)
    if bad:
        print("libraries not found on this computer (must be on the user's):", bad)
    return python


# ------------------------------------------------------------------ packs
def pack_dir(stage, name, version):
    d = stage / name
    shutil.rmtree(d, ignore_errors=True)
    (d / "LICENSES").mkdir(parents=True)
    (d / "VERSION").write_text(version + "\n")
    return d


def pip_target(python, target, *reqs):
    run(uv(), "pip", "install", "--python", python, "--target", target, "--no-deps", "--link-mode", "copy", "--no-progress", *reqs)
    shutil.rmtree(target / "bin", ignore_errors=True)
    (target / ".lock").unlink(missing_ok=True)


def build_sim(stage, work, cache, version, python):
    d = pack_dir(stage, "sim", version)
    pip_target(python, d / "site-packages", requirement("gmsh"))
    ccx_env = (Path(os.environ["CLAD_CCX_ENV"]) if os.environ.get("CLAD_CCX_ENV")
               else conda.environment(HERE / "ccx-lock.txt", work / "ccx-env", cache / "conda"))
    pool = noble.Pool(SIM_PACKAGES, work, cache)
    if not (ccx_env / "bin/ccx").is_file():
        sys.exit(f"no CalculiX at {ccx_env}/bin/ccx (set CLAD_CCX_ENV)")
    for sub in ("ccx/bin", "ccx/lib", "syslib"):
        (d / sub).mkdir(parents=True)
    shutil.copy(ccx_env / "bin/ccx", d / "ccx/bin/ccx")          # its RPATH is $ORIGIN/../lib
    # until everything is found: two names for one file (libblas and liblapack are both OpenBLAS) show up one at a time
    copied = {}                                                  # real file -> name in ccx/lib
    while True:
        new = [n for n, p in ldd(d / "ccx/bin/ccx").items()
               if not (d / "ccx/lib" / n).exists() and (p is None or Path(p).resolve().is_relative_to(ccx_env.resolve()))]
        if not new:
            break
        for name in new:
            src = (ccx_env / "lib" / name).resolve()
            if not src.is_file():
                sys.exit(f"ccx: {name} not found in {ccx_env}/lib")
            if src in copied:
                os.symlink(copied[src], d / "ccx/lib" / name)
            else:
                shutil.copy(src, d / "ccx/lib" / name)
                copied[src] = name
    if missing := [n for n, p in ldd(d / "ccx/bin/ccx").items() if p is None]:
        sys.exit(f"ccx: {missing} not found")
    gmsh = next((d / "site-packages").rglob("libgmsh.so*"))
    syslib = []
    for name, path in ldd(gmsh, pool.libdirs).items():
        if GLIBC.match(name) or FROM_SYSTEM.match(name):
            continue
        if path is None or not Path(path).is_relative_to(pool.root):
            sys.exit(f"gmsh: {name} is in none of the Ubuntu packages (SIM_PACKAGES)")
        shutil.copy(path, d / "syslib" / name)
        syslib.append(name)

    lic = d / "LICENSES"
    rows = python_licences(d / "site-packages", lic)
    for meta in sorted((ccx_env / "conda-meta").glob("*.json")):
        m = json.loads(meta.read_text())
        rows.append((m["name"], m["version"], m.get("license") or "not stated", 1))
    for n in ("GPL-2", "GPL-3", "LGPL-2.1", "BSD"):
        common_licence(n, lic)
    rows += pool.copyrights(syslib, lic)
    noble.check_glibc(d)
    write_index(lic, rows, ["gmsh is GPL/AGPL and is loaded into the server's Python as a library. CalculiX is a separate",
                            "program (GPL-2.0-or-later). CalculiX and its libraries are conda-forge builds."])
    write_sources(d, version)
    return d


def build_render(stage, work, cache, version, python):
    d = pack_dir(stage, "render", version)
    pip_target(python, d / "site-packages", requirement("pyluxcore"), requirement("imageio-ffmpeg"))
    for p in (d / "site-packages").glob("pyluxcoretest"):
        shutil.rmtree(p)
    lic = d / "LICENSES"
    rows = python_licences(d / "site-packages", lic)
    for n in ("Apache-2.0", "GPL-3"):
        common_licence(n, lic)
    write_index(lic, rows, ["The ffmpeg program inside imageio-ffmpeg is a GPL build [COPYLEFT]; it is run, never linked."])
    write_sources(d, version)
    compile_pyc(python, d / "site-packages")
    return d


def build_print(stage, work, cache, version, python):
    d = pack_dir(stage, "print", version)
    script = (ROOT / "tools/install_slicer.sh").read_text()
    # the script's list is for the newest Ubuntu; libjxl has another name in 24.04 and comes in as a dependency
    packages = [p for p in re.search(r'^PKGS="([^"]+)"', script, re.M)[1].split() if not p.startswith("libjxl")]
    # named here because noble.SKIP leaves them out as mere dependencies; the slicer links them
    pool = noble.Pool(packages + ["libstdc++6", "libgcc-s1", "libgomp1", "libdrm2", "libgbm1", "libsystemd0"], work, cache)
    run("bash", ROOT / "tools/install_slicer.sh", "--all-libs", d / "slicer",
        env={**os.environ, "CLAD_SLICER_LIBDIRS": pool.libdirs, "CLAD_SLICER_CACHE": ""})
    noble.check_glibc(d / "slicer")
    if host := [f.name for f in (d / "slicer/libs").iterdir() if not pool.has(f.name)]:
        sys.exit(f"the slicer took libraries from this computer, not from an Ubuntu 24.04 package: {host}")
    lic = d / "LICENSES"
    rows = [("Bambu Studio", (d / "slicer/VERSION").read_text().strip(), "AGPL-3.0", 1)]
    shutil.copyfile(fetch("https://www.gnu.org/licenses/agpl-3.0.txt", cache / "agpl-3.0.txt"), lic / "AGPL-3.0.txt")
    rows += pool.copyrights([p.name for p in (d / "slicer/libs").iterdir()], lic)
    for n in ("GPL-2", "GPL-3", "LGPL-2.1", "LGPL-3", "Apache-2.0"):
        common_licence(n, lic)
    write_index(lic, rows, ["Source of Bambu Studio: https://github.com/bambulab/BambuStudio [COPYLEFT]. Its libraries come from",
                            "Ubuntu 24.04 packages (LGPL and others, see the copyright files)."])
    write_sources(d, version)
    return d


def archive(folder, out, base):
    ext, comp = ("tar.zst", "zstd -19 -T4") if shutil.which("zstd") else ("tar.xz", "xz -6 -T4")
    dest = out / f"{base}.{ext}"
    dest.unlink(missing_ok=True)
    run("tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner", "-I", comp, "-cf", dest,
        "-C", folder.parent, folder.name)
    size = sum(f.lstat().st_size for f in folder.rglob("*") if f.is_file() and not f.is_symlink())
    print(f"{dest.name}: {dest.stat().st_size / 1e6:.1f} MB to download, {size / 1e6:.1f} MB unpacked")
    return dest


def main():
    cargo = re.search(r'^version = "([^"]+)"', (ROOT / "desktop/Cargo.toml").read_text(), re.M)[1]
    p = argparse.ArgumentParser()
    p.add_argument("--version", default=cargo)
    p.add_argument("--out", default=ROOT / "dist", type=Path)
    p.add_argument("--work", type=Path)
    p.add_argument("--packs", default="sim,render,print")
    p.add_argument("--only-packs", action="store_true", help="the core is already in --work")
    p.add_argument("--keep", action="store_true", help="keep the unpacked trees in --work")
    a = p.parse_args()
    out = a.out.resolve()
    work = (a.work or out.parent / "build").resolve()
    stage, cache = work / "stage", work / "cache"
    for d in (out, stage, cache):
        d.mkdir(parents=True, exist_ok=True)
    python = stage / "clad-local/python/bin/python3"
    if not a.only_packs:
        build_core(stage, work, cache, a.version)
        archive(stage / "clad-local", out, f"clad-local-{a.version}-{PLATFORM}")
    elif not python.is_file():
        sys.exit(f"--only-packs needs the core's Python at {python}: build without it first")
    for name in [x for x in a.packs.split(",") if x and x != "none"]:
        folder = {"sim": build_sim, "render": build_render, "print": build_print}[name](stage, work, cache, a.version, python)
        archive(folder, out, f"clad-pack-{name}-{a.version}-{PLATFORM}")
        if not a.keep:
            shutil.rmtree(folder)


if __name__ == "__main__":
    main()
