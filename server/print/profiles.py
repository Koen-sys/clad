"""Bambu Studio's system presets: flattening (`inherits` + `include`) and lookup by `compatible_printers`.

Preset names differ per printer (H2D has "Fine", not "High Quality"; X1E uses the X1C filaments), so a preset is never
found by building its name."""
import json
import os
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPEN_PRINTERS = ("A1", "A1 mini", "P1P", "A2L")
_lock = threading.RLock()
_cache = {}


def slicer_dir():
    return Path(os.environ.get("CLAD_SLICER") or ROOT / "slicer").resolve()


def binary():
    return slicer_dir() / "app" / "bin" / "bambu-studio"


def slicer_status():
    """(ok, message, version)."""
    try:
        if not (binary().is_file() and os.access(binary(), os.X_OK) and (slicer_dir() / "VERSION").is_file()):
            return False, "The slicer is not installed. On the server run: tools/install_slicer.sh", None
    except OSError:                                     # e.g. a directory this user may not enter
        return False, "The slicer cannot be read on this server.", None
    try:
        version = (slicer_dir() / "VERSION").read_text().strip()[:40]
    except OSError:
        return False, "The slicer's VERSION file cannot be read. Run tools/install_slicer.sh again.", None
    return True, "", version


class Presets:
    def __init__(self, base):
        self.index = {k: {p.stem: p for p in (base / k).rglob("*.json")} for k in ("machine", "process", "filament")}
        self.flat_cache = {}
        self._machines = None
        self._compat = {}

    def flat(self, kind, name, _depth=0):
        key = (kind, name)
        if key not in self.flat_cache:
            if _depth > 12 or name not in self.index[kind]:
                raise KeyError(f"no {kind} preset {name!r}")
            d = json.loads(self.index[kind][name].read_text())
            out = dict(self.flat(kind, d["inherits"], _depth + 1)) if d.get("inherits") else {}
            for inc in d.get("include", []):
                out.update({k: v for k, v in self.flat(kind, inc, _depth + 1).items()
                            if k not in ("name", "type", "from", "setting_id", "instantiation")})
            out.update(d)
            out.pop("inherits", None)
            out.pop("include", None)
            self.flat_cache[key] = out
        return dict(self.flat_cache[key])

    def _selectable(self, kind):
        for name in sorted(self.index[kind]):
            if " template " in name:
                continue
            try:
                d = self.flat(kind, name)
            except (KeyError, ValueError, OSError):
                continue
            if d.get("instantiation") == "true":
                yield name, d

    def machines(self):
        """{model: {"nozzles": {nozzle: machine preset name}, "bed": [x, y, z], "enclosed": bool}}"""
        if self._machines is None:
            out = {}
            for name, d in self._selectable("machine"):
                model, nozzle = d.get("printer_model"), d.get("printer_variant")
                if not (model and nozzle and str(model).startswith("Bambu Lab ")):
                    continue
                area = [tuple(map(float, p.split("x"))) for p in d.get("printable_area", [])]
                if not area:
                    continue
                bed = [max(p[0] for p in area), max(p[1] for p in area), float(d.get("printable_height", 0))]
                e = out.setdefault(model, {"nozzles": {}, "bed": bed, "enclosed": model[10:] not in OPEN_PRINTERS})
                e["nozzles"][nozzle] = name
            self._machines = dict(sorted(out.items()))
        return self._machines

    def compatible(self, kind, machine):
        """[(name, flat preset)] of the process or filament presets usable with this machine preset."""
        if (kind, "*") not in self._compat:
            self._compat[(kind, "*")] = list(self._selectable(kind))
        if (kind, machine) not in self._compat:
            self._compat[(kind, machine)] = [(n, d) for n, d in self._compat[(kind, "*")]
                                             if machine in (d.get("compatible_printers") or [])]
        return self._compat[(kind, machine)]

    def filaments(self, machine):
        """{id: {"id", "name", "type", "preset"}}; the id is the preset's name without the printer suffix."""
        out = {}
        for name, d in self.compatible("filament", machine):
            base = name.split(" @")[0].strip()
            cur = out.get(base)
            if cur is None or len(name) < len(cur["preset"]):
                out[base] = {"id": base, "name": base, "preset": name, "type": first(d.get("filament_type")) or "?"}
        return out

    def material_ids(self):
        """Every filament id any printer has: {id: type}."""
        out = {}
        for model in self.machines().values():
            for machine in model["nozzles"].values():
                for k, v in self.filaments(machine).items():
                    out[k] = v["type"]
        return out


def first(v):
    return v[0] if isinstance(v, list) and v else (v if isinstance(v, str) else None)


def num(v, default=0.0):
    try:
        return float(str(first(v)).rstrip("%"))
    except (TypeError, ValueError):
        return default


def presets():
    """The presets of the installed slicer (cached). Raises KeyError/OSError without a slicer."""
    base = slicer_dir() / "app" / "resources" / "profiles" / "BBL"
    with _lock:
        hit = _cache.get(str(base))
        if hit is None:
            if not base.is_dir():
                raise OSError("no slicer presets")
            hit = _cache[str(base)] = Presets(base)
        return hit


def process_kind(name):
    """'0.12mm High Quality @BBL X1C' -> (0.12, 'High Quality')"""
    m = re.match(r"([\d.]+)mm\s+(.*?)\s*(?:@|$)", name)
    return (float(m.group(1)), m.group(2).strip()) if m else (None, name)
