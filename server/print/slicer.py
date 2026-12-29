"""One headless Bambu Studio run: one material, one process preset, sandboxed like every solver
(server/sandbox.py: no network, writes only its job dir, memory and time caps). We place the parts ourselves
(--load-assemble-list): Studio's own arranging does not spill over to more plates.

Numbers come from slicing ONE plate per run (a many-plate run needs far more memory, and plates are cached one by one);
the project to download is a run over all plates of a material without --slice (a few seconds at most)."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import threading
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import quoteattr

from .. import sandbox
from . import profiles
from .store import env_int

OUT = "out.3mf"
MAX_3MF = 200 << 20
_slots = None
_slots_lock = threading.Lock()


class SliceError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


class Controls:
    """The running slices of one job, so that cancel kills them all."""

    def __init__(self):
        self.cancelled = False
        self._live = set()
        self._lock = threading.Lock()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            live = list(self._live)
        for c in live:
            c.cancel()

    def new(self):
        c = sandbox.Control()
        with self._lock:
            if self.cancelled:
                raise Cancelled()
            self._live.add(c)
        return c

    def done(self, c):
        with self._lock:
            self._live.discard(c)


def parallel():
    return env_int("CLAD_SLICE_PARALLEL", 2)


def cpu_pct():
    """The cores shared by the slicers running at once (tree supports are heavy)."""
    return max(400, (os.cpu_count() or 4) * 100 // parallel())


def mem_free_mb():
    """Memory available on this computer now (None when unknown)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def mem_cap(limit, alone=False):
    """The cap in MB of a slicer started now: never more than its share of the free memory minus CLAD_SLICE_MEM_RESERVE_MB,
    so slicing cannot push Clad or its neighbours out of memory. At least 1 GB (enough for ordinary plates)."""
    free = mem_free_mb()
    if free is None:
        return limit
    return min(limit, max(1024, (free - env_int("CLAD_SLICE_MEM_RESERVE_MB", 768)) // (1 if alone else parallel())))


def slots():
    """Server-wide: never more slicers at once than CLAD_SLICE_PARALLEL."""
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(parallel())
        return _slots


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cache_key(job, hashes, version):
    plates = [[[hashes[o["stl"]], o["x"], o["y"]] for o in pl] for pl in job["plates"]]
    blob = json.dumps([2, version, job["machine"], job["process"], job["filament"], job["bed"], plates], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def assemble_list(job, stl_dir):
    plates, i = [], 0
    for n, objs in enumerate(job["plates"]):
        out = []
        for o in objs:
            i += 1
            out.append({"path": str(stl_dir / o["stl"]), "count": 1, "filaments": [1], "assemble_index": [i],
                        "pos_x": [o["x"]], "pos_y": [o["y"]], "pos_z": [0], "print_params": {}})
        plates.append({"plate_name": f"plate-{n + 1}", "need_arrange": False, "plate_params": {}, "objects": out})
    return {"plates": plates}


def _plate_extras(path):
    """{plate number: (filament m, seconds)} from the 3mf's slice_info.config."""
    out = {}
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("Metadata/slice_info.config")
        if info.file_size > 8 << 20:
            return out
        for pl in ET.fromstring(z.read(info)).findall("plate"):
            meta = {m.get("key"): m.get("value") for m in pl.findall("metadata")}
            used = sum(float(f.get("used_m") or 0) for f in pl.findall("filament"))
            out[int(meta.get("index", 0))] = (round(used, 2), float(meta.get("prediction") or 0))
    return out


def support_share(path):
    """The part of the extruded filament of a sliced project's (one plate) G-code that is support."""
    total = support = 0.0
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"Metadata/plate_\d+\.gcode", n)]
        for name in names:
            if z.getinfo(name).file_size > 1 << 30:
                continue
            is_support = False
            with z.open(name) as f:
                for line in f:
                    if line.startswith((b"; FEATURE:", b"; CHANGE_LAYER")):
                        if line[2] == 70:                           # "F"EATURE
                            is_support = line[11:].strip().startswith(b"Support")
                        continue
                    if line[:2] not in (b"G1", b"G2", b"G3"):
                        continue
                    code = line.split(b";", 1)[0]
                    i = code.find(b" E")
                    if i < 0 or not (b" X" in code or b" Y" in code or b" I" in code):
                        continue
                    e = float(code[i + 2:].split(None, 1)[0])
                    if e > 0:                                       # relative E (M83), as Studio writes it
                        total += e
                        if is_support:
                            support += e
    return support / total if total else 0.0


def parse(out_dir, job):
    """result.json + out.3mf -> [{time_s, filament_g, filament_m, warning, bboxes}] per plate, in the job's plate order."""
    res = sandbox.read_json(out_dir / "result.json", 32 << 20)
    by_id = {int(p.get("id", i + 1)): p for i, p in enumerate(res.get("sliced_plates") or [])}
    f = out_dir / OUT
    st = os.lstat(f)
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_3MF:
        raise SliceError("the slicer's project file is not usable")
    extras = _plate_extras(f)
    share = support_share(f) if len(job["plates"]) == 1 else 0.0
    out = []
    for n in range(1, len(job["plates"]) + 1):
        p = by_id.get(n)
        if p is None:
            raise SliceError(f"the slicer left plate {n} out")
        out.append({"time_s": int(round(float(p.get("total_predication") or p.get("main_predication") or 0))),
                    "filament_g": round(sum(float(x.get("total_used_g") or 0) for x in p.get("filaments") or []), 1),
                    "filament_m": extras.get(n, (0, 0))[0],
                    "filament_support_g": round(share * sum(float(x.get("total_used_g") or 0)
                                                            for x in p.get("filaments") or []), 1), "warning": str(p.get("warning_message") or "")[:400],
                    "bboxes": [o.get("bbox") for o in p.get("objects") or []]})
    return out


def error_text(res, out_dir):
    if res.sandbox_error:
        return res.sandbox_error
    if res.timed_out:
        return "slicing took too long"
    try:
        msg = str(sandbox.read_json(out_dir / "result.json", 1 << 20).get("error_string") or "")
    except (OSError, ValueError):
        msg = ""
    if not msg or msg.startswith("Success"):
        msg = "the slicer stopped unexpectedly (" + (
            "out of memory" if res.returncode in (-9, 137) else f"exit {res.returncode}") + ")"
    return msg[:300]


_alone = threading.Lock()


@contextlib.contextmanager
def room(alone):
    """One slicer slot, or all of them (for a plate that needs the memory to itself)."""
    s = slots()
    if not alone:
        with s:
            yield
        return
    with _alone:
        for _ in range(parallel()):
            s.acquire()
        try:
            yield
        finally:
            for _ in range(parallel()):
                s.release()


def run(job, stl_dir, out_dir, ctls, slice_it=True, extra=()):
    """_run; a plate that ran out of memory gets one more try with no other slicer beside it and a higher cap."""
    try:
        return _run(job, stl_dir, out_dir, ctls, slice_it, env_int("CLAD_SLICE_MEM_MB", 3072), extra=extra)
    except SliceError as err:
        if "out of memory" not in str(err):
            raise
        return _run(job, stl_dir, out_dir, ctls, slice_it, env_int("CLAD_SLICE_MEM_RETRY_MB", 4608), alone=True, extra=extra)


def _run(job, stl_dir, out_dir, ctls, slice_it, mem_mb, alone=False, extra=()):
    """job: {machine, process, filament (flat presets), bed, plates: [[{stl, x, y}]]}. Writes out.3mf into out_dir
    and returns the parsed plates (slice_it) or None (only the project file)."""
    root = profiles.slicer_dir()
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    for name, key in (("m.json", "machine"), ("p.json", "process"), ("f.json", "filament")):
        (out_dir / name).write_text(json.dumps({**job[key], "from": "system"}))
    (out_dir / "a.json").write_text(json.dumps(assemble_list(job, stl_dir.resolve())))
    d = out_dir.resolve()
    argv = [profiles.binary(), "--debug", "1", "--datadir", d / "dd", "--curr-bed-type", job["bed"],
            "--load-settings", f"{d}/m.json;{d}/p.json", "--load-filaments", d / "f.json",
            "--load-assemble-list", d / "a.json", *(["--slice", "0"] if slice_it else []),
            "--export-3mf", OUT, *extra, "--outputdir", d]
    timeout = env_int("CLAD_SLICE_TIMEOUT", 900)
    libs = ":".join(str(x) for x in (root / "app" / "bin", root / "libs"))
    with room(alone):
        ctl = ctls.new()
        try:
            res = sandbox.run(["server.print.slicer"], rw_dir=out_dir, ro_paths=[stl_dir, "/etc/fonts", "/var/cache/fontconfig"],
                              timeout=timeout, mem_mb=mem_cap(mem_mb, alone), cpu_s=timeout * 8, cpu_pct=cpu_pct(),
                              exec_cmd=argv, exec_paths=[root], exec_env={"LD_LIBRARY_PATH": libs, "LC_ALL": "C"}, ctl=ctl)
        finally:
            ctls.done(ctl)
    shutil.rmtree(d / "dd", ignore_errors=True)
    if ctls.cancelled:
        raise Cancelled()
    sandbox.sanitize_dir(out_dir)
    if res.returncode != 0 or res.timed_out or not (out_dir / OUT).is_file() \
            or (slice_it and not (out_dir / "result.json").is_file()):
        (out_dir / "slicer.log").write_text((res.stdout[-20000:] + "\n" + res.stderr[-20000:]))
        raise SliceError(error_text(res, out_dir))
    if not slice_it:
        if (out_dir / OUT).stat().st_size > MAX_3MF:
            raise SliceError("the slicer's project file is too large")
        return None
    try:
        return parse(out_dir, job)
    except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile) as ex:
        raise SliceError(f"the slicer's answer cannot be read ({type(ex).__name__})") from None


def fix_flush(d):
    """Give the purge tables of a project's settings the sizes Studio reads: with N filaments and E nozzles the matrix
    has E blocks of N x N (from * N + to), the vector 2 N and the multipliers E. Headless Studio leaves its 4-filament,
    one-nozzle defaults in; the desktop app then reads past them (NaN, "Failed to serialize flush_volumes_matrix")."""
    nozzles = len(d.get("nozzle_diameter") or [])
    n = len(d.get("filament_colour") or d.get("filament_settings_id") or [])
    old = d.get("flush_volumes_matrix")
    if not (nozzles and n and old):
        return
    blocks = len(d.get("flush_multiplier") or []) or 1
    side = int(round((len(old) / blocks) ** 0.5))
    if side * side * blocks != len(old):
        side = 0
    vector = list(d.get("flush_volumes_vector") or [])[:2 * n]
    vector += ["140"] * (2 * n - len(vector))
    if len(old) != n * n * nozzles or blocks != nozzles:
        new = []
        for e in range(nozzles):
            start = min(e, blocks - 1) * side * side
            for i in range(n):
                for j in range(n):
                    if i == j:
                        new.append("0")
                    elif i < side and j < side:
                        new.append(old[start + i * side + j])
                    else:
                        new.append(f"{float(vector[2 * i]) + float(vector[2 * j + 1]):g}")
        d["flush_volumes_matrix"] = new
    d["flush_volumes_vector"] = vector
    for key, fill in (("flush_multiplier", "1"), ("flush_multiplier_fast", "1.2")):
        if key in d:
            d[key] = (list(d[key]) + [fill] * nozzles)[:nozzles]


def finish_3mf(src, dst, names, changed, supported=()):
    """Copy the project: give the objects their part names and tell Studio which settings differ from the preset
    (otherwise it may load the plain system preset over them), and size the purge tables (fix_flush). names: in the order of the assemble list; supported:
    the same order, a support type = switch supports of that type on for that object only, None = leave it."""
    tmp = dst.with_name(dst.name + ".tmp")
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "Metadata/model_settings.config":
                def rename(mo):
                    i = int(mo.group(1)) - 1
                    if not 0 <= i < len(names):
                        return mo.group(0)
                    kind = supported[i] if i < len(supported) else None
                    more = (f'<metadata key="enable_support" value="1"/><metadata key="support_type" value={quoteattr(kind)}/>'
                            if kind else "")
                    return f'<metadata key="name" value={quoteattr(names[i])}/>{more}'
                data = re.sub(r'<metadata key="name" value="assemble_(\d+)"\s*/>', rename, data.decode("utf-8")).encode()
            elif info.filename == "Metadata/project_settings.config":
                d = json.loads(data)
                d["different_settings_to_system"] = [";".join(changed), "", ""]
                fix_flush(d)
                data = json.dumps(d, indent=4).encode()
            out.writestr(info, data)
    os.replace(tmp, dst)
