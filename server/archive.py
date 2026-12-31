"""The zip files Clad moves things in (contracts 44 and 51): writing and streaming them, and reading ones nobody trusts."""
import asyncio
import contextvars
import gzip
import io
import json
import math
import os
import re
import shutil
import stat
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

CLAD_VERSION = "1.1.0"
CHUNK = 1024 * 1024
what = contextvars.ContextVar("what", default="project")        # named in error messages


def max_bytes():
    """CLAD_IMPORT_MAX_MB: the largest file accepted, and the largest total it may unpack to."""
    try:
        return max(1, int(os.environ.get("CLAD_IMPORT_MAX_MB", "4096"))) * 1024 * 1024
    except ValueError:
        return 4096 * 1024 * 1024


MAX_ENTRIES = 200_000
MAX_DIRECTORY = 64 * 1024 * 1024        # the zip's own file list
MAX_DATA_JSON = 256 * 1024 * 1024
MAX_FILE = 2 * 1024 * 1024 * 1024
MAX_JSON_FILE = 256 * 1024 * 1024
MAX_VIEW = 512 * 1024 * 1024            # a view mesh, unpacked
MAX_ROWS = 500_000
MAX_TEXT = 4 * 1024 * 1024

SEG = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_ .+()-]{0,118}[A-Za-z0-9_)+-])?")
EXTS = {".py", ".step", ".stp", ".stl", ".3mf", ".brep", ".json", ".log", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".gz",
        ".bin", ".npz", ".mp4", ".txt", ".csv", ".dxf"}
STORED = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".gz", ".3mf", ".npz", ".mp4"}
import_lock = threading.Lock()


class TransferError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _ext(name):
    return os.path.splitext(name)[1].lower()


def _ok_name(name):
    return bool(SEG.fullmatch(name)) and _ext(name) in EXTS


# ====================================================================== writing
def _walk(base, arc, out):
    """Every regular, allowed file under base -> (arcname, path). Symlinks and hidden files are left out."""
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if e.is_symlink() or not SEG.fullmatch(e.name) or ".tmp." in e.name:      # a picture being written
            continue
        if e.is_dir():
            _walk(e.path, f"{arc}/{e.name}", out)
        elif e.is_file() and _ext(e.name) in EXTS:
            out.append((f"{arc}/{e.name}", Path(e.path)))


def _one(path, arc, out):
    path = Path(path)
    if _ok_name(path.name) and path.is_file() and not path.is_symlink():
        out.append((arc, path))
        return True
    return False


def link_files(files, stage, copies=()):
    """[(arcname, path)] into the folder `stage` -> [(arcname, staged path)]. A hard link costs nothing and keeps the content
    when the original is removed meanwhile; `copies` are files that are edited in place."""
    staged = []
    for arc, path in files:
        dest = stage / str(len(staged))
        try:
            os.link(path, dest)
        except OSError:
            shutil.copyfile(path, dest)
        staged.append((arc, dest))
    for arc, path in copies:
        dest = stage / f"w{len(staged)}"
        shutil.copyfile(path, dest)
        staged.append((arc, dest))
    return staged


class _Sink(io.RawIOBase):
    """What zipfile writes, collected until the response takes it (not seekable: zipfile adds data descriptors)."""
    def __init__(self):
        self.parts, self.size = [], 0

    def writable(self):
        return True

    def write(self, b):
        self.parts.append(bytes(b))
        self.size += len(b)
        return len(b)

    def take(self):
        out, self.parts, self.size = b"".join(self.parts), [], 0
        return out


def _zipinfo(name, stored=False):
    zi = zipfile.ZipInfo(name, time.localtime()[:6])
    zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    zi._compresslevel = zi.compress_level = 1          # fast; the big files are meshes and STEP text
    return zi


def stream(manifest, data, staged, stage):
    """The zip, piece by piece: at most about one chunk is held."""
    sink = _Sink()
    try:
        with zipfile.ZipFile(sink, "w", allowZip64=True) as z:
            z.writestr(_zipinfo("manifest.json"), json.dumps(manifest))
            z.writestr(_zipinfo("data.json"), json.dumps(data))
            for arc, path in staged:
                with open(path, "rb") as src, z.open(_zipinfo(arc, _ext(arc) in STORED), "w", force_zip64=True) as dst:
                    while chunk := src.read(CHUNK):
                        dst.write(chunk)
                        if sink.size >= CHUNK:
                            yield sink.take()
                if sink.size >= CHUNK:
                    yield sink.take()
        yield sink.take()
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _new_tmp(m, kind):
    root = m.DATA / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob(f"{kind}-*"):               # left by a server that was stopped half way
        try:
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    d = root / f"{kind}-{uuid.uuid4().hex}"
    d.mkdir()
    return d


# ====================================================================== reading
def _bad(msg):
    return TransferError(f"not a valid Clad {what.get()} file: {msg}")


def _open(path, allowed):
    """The zip with every entry checked; -> (ZipFile, {name: ZipInfo})."""
    try:
        with open(path, "rb") as f:
            end = zipfile._EndRecData(f)
        if not end:
            raise _bad("not a zip file")
        if end[zipfile._ECD_SIZE] > MAX_DIRECTORY or end[zipfile._ECD_ENTRIES_TOTAL] > MAX_ENTRIES:
            raise _bad("too many files")
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeDecodeError, NotImplementedError) as ex:
        raise _bad(str(ex)) from None
    infos, total = {}, 0
    for zi in z.infolist():
        name = zi.orig_filename
        if name not in ("manifest.json", "data.json") and not allowed(name):
            raise _bad(f"unexpected entry {name[:80]!r}")
        mode = zi.external_attr >> 16
        if mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise _bad(f"{name[:80]!r} is not a plain file")
        if zi.flag_bits & 1 or zi.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _bad(f"{name[:80]!r}: encrypted or unknown compression")
        if name in infos:
            raise _bad(f"{name[:80]!r} is in it twice")
        if zi.file_size > MAX_FILE:
            raise TransferError(f"{name[:80]!r} is too large", 413)
        total += zi.file_size
        infos[name] = zi
    if total > max_bytes():
        raise TransferError(f"the file unpacks to more than {max_bytes() // CHUNK} MB (CLAD_IMPORT_MAX_MB)", 413)
    return z, infos, total


def _json(z, infos, name, limit):
    zi = infos.get(name)
    if zi is None:
        raise _bad(f"{name} is missing")
    if zi.file_size > limit:
        raise TransferError(f"{name} is too large", 413)
    try:
        return json.loads(z.read(zi), parse_constant=_no_constant)
    except (ValueError, RecursionError, zipfile.BadZipFile, EOFError) as ex:
        raise _bad(f"{name}: {str(ex)[:120]}") from None


def _no_constant(s):
    raise ValueError(f"{s} is not allowed")


def _check_value(v, typ, where):
    if v is None:
        if typ.endswith("?"):
            return None
        raise _bad(f"{where} is missing")
    k = typ[0]
    if k == "i" and isinstance(v, int) and not isinstance(v, bool) and abs(v) < 2 ** 62:
        return v
    if k == "f" and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    if k == "s" and isinstance(v, str) and len(v) <= MAX_TEXT:
        return v
    if k == "j" and isinstance(v, str) and len(v) <= 16 * MAX_TEXT:
        try:
            x = json.loads(v, parse_constant=_no_constant)
        except (ValueError, RecursionError):
            raise _bad(f"{where} is not JSON") from None
        if isinstance(x, (dict, list)):
            return v
    raise _bad(f"{where} has the wrong type")


def _check_content(path, name):
    """The file is what its name says. Nothing is executed or parsed by the CAD kernel."""
    ext = _ext(name)
    with open(path, "rb") as f:
        head = f.read(2048)
    size = path.stat().st_size
    magic = {".png": (b"\x89PNG",), ".jpg": (b"\xff\xd8",), ".jpeg": (b"\xff\xd8",), ".gif": (b"GIF8",), ".webp": (b"RIFF",),
             ".gz": (b"\x1f\x8b",), ".3mf": (b"PK",), ".npz": (b"PK",)}.get(ext)
    ok = True
    if not size:
        return
    if magic:
        ok = head.startswith(magic)
    elif ext == ".mp4":
        ok = head[4:8] == b"ftyp"
    elif ext in (".step", ".stp"):
        ok = head.lstrip().upper().startswith(b"ISO-10303-21")
    elif ext == ".json":
        ok = size <= MAX_JSON_FILE
        if ok:
            try:
                json.loads(path.read_bytes(), parse_float=bool)     # valid or not; the numbers are not kept
            except (ValueError, RecursionError):
                ok = False
    if ok and ext == ".gz":                     # the server unpacks view meshes for some browsers
        total = 0
        try:
            with gzip.open(path, "rb") as z:
                while chunk := z.read(CHUNK):
                    total += len(chunk)
                    if total > MAX_VIEW:
                        ok = False
                        break
        except (OSError, EOFError, ValueError):
            ok = False
        except Exception:                       # zlib.error
            ok = False
    if not ok:
        raise _bad(f"{name[:80]!r} is not a {ext[1:]} file")


def _extract(z, infos, stage):
    """Every file into stage/<its name under files/>. The names were checked in _open."""
    for name, zi in infos.items():
        if not name.startswith("files/"):
            continue
        dest = stage.joinpath(*name.split("/")[1:])
        dest.parent.mkdir(parents=True, exist_ok=True)
        left = zi.file_size
        try:
            with z.open(zi) as src, open(dest, "xb") as out:
                while chunk := src.read(CHUNK):
                    left -= len(chunk)
                    if left < 0:
                        raise _bad(f"{name[:80]!r} is larger than it says")
                    out.write(chunk)
        except (zipfile.BadZipFile, EOFError, FileExistsError, NotADirectoryError, IsADirectoryError) as ex:
            raise _bad(f"{name[:80]!r}: {ex}") from None
        except OSError as ex:
            raise TransferError(f"could not unpack: {ex.strerror}", 507) from None
        except Exception as ex:                  # zlib.error
            if isinstance(ex, TransferError):
                raise
            raise _bad(f"{name[:80]!r}: {ex}") from None
        _check_content(dest, name)


def plain_name(name, areas):
    """An entry files/<area>/... with safe names and an allowed type."""
    parts = name.split("/")
    return len(parts) >= 3 and parts[0] == "files" and parts[1] in areas and all(SEG.fullmatch(x) for x in parts[2:]) \
        and _ext(name) in EXTS and len(name) <= 400


def read_manifest(z, infos, fmt, version):
    manifest = _json(z, infos, "manifest.json", 1024 * 1024)
    if not isinstance(manifest, dict) or manifest.get("format") != fmt or not isinstance(manifest.get("version"), int):
        raise _bad("manifest")
    if manifest["version"] > version:
        raise TransferError(f"this file was made by a newer Clad ({what.get()} format {manifest['version']}, "
                            f"this server reads {version}). Update this server first.")
    if manifest["version"] < 1:
        raise _bad("manifest version")
    return manifest


def check_space(total, folder):
    free = shutil.disk_usage(folder).free
    if total + 200 * CHUNK > free:
        raise TransferError(f"not enough disk space: the {what.get()} needs {total // CHUNK} MB, {free // CHUNK} MB are free", 507)


def refused(ex, log):
    """Errors that mean the data in a file does not fit together -> a clear refusal instead of a 500."""
    if isinstance(ex, (KeyError, TypeError, ValueError, AttributeError, RecursionError)) \
            or type(ex).__name__ in ("IntegrityError", "InterfaceError"):
        log.warning("%s import refused", what.get(), exc_info=True)
        return _bad("its data does not fit together")
    return None


async def receive(m, request: Request, upload, filename, run_import):
    """The body (or one multipart file) is streamed to disk, then run_import(path, scratch folder) runs, one at a time."""
    limit = max_bytes()
    tmp = await run_in_threadpool(_new_tmp, m, "import")
    try:
        path, size = tmp / filename, 0
        too_big = TransferError(f"the file is larger than {limit // CHUNK} MB (CLAD_IMPORT_MAX_MB)", 413)
        try:
            declared = int(request.headers.get("content-length", "0"))
        except ValueError:
            declared = 0
        if upload is None and declared > limit:
            raise too_big
        with open(path, "wb") as f:
            if upload is None:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise too_big
                    await run_in_threadpool(f.write, chunk)
            else:
                while chunk := await upload.read(CHUNK):
                    size += len(chunk)
                    if size > limit:
                        raise too_big
                    await run_in_threadpool(f.write, chunk)

        def run():
            with import_lock:                        # one at a time: memory and disk
                return run_import(path, tmp)
        return await run_in_threadpool(run)
    except TransferError as ex:
        raise HTTPException(ex.status, str(ex)) from None
    finally:
        await asyncio.shield(run_in_threadpool(shutil.rmtree, tmp, True))
