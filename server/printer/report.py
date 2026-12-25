"""The printer's status reports -> the status Clad shows. Reports are partial: they are merged into the last full
state. Anything of the wrong type counts as missing; nothing is guessed.

Where the field names come from. The printer is not documented by Bambu:
  [D] OpenBambuAPI mqtt.md (github.com/Doridian/OpenBambuAPI): the classic top-level names.
  [H] ha-bambulab, pybambu/models.py (github.com/greghesp/ha-bambulab): the newer `device` block, dual nozzles.
  [?] not verified: an assumption of ours.
None of them has been observed by us on a real printer."""
import json
import math

# [D] and [H]; everything else in a report is thrown away
KEEP = ("gcode_state", "gcode_file", "subtask_name", "mc_percent", "mc_remaining_time", "layer_num", "total_layer_num",
        "nozzle_temper", "nozzle_target_temper", "bed_temper", "bed_target_temper", "chamber_temper", "ams", "vt_tray",
        "vir_slot", "device", "hms", "print_error", "sdcard", "home_flag")
DEVICE = ("extruder", "bed", "ctc")
MAX_STATE = 2 << 20
MAX_ITEMS = 64
DUAL_NOZZLE = ("X2D", "H2D", "H2D Pro", "H2C")          # [H]
STATES = {"IDLE": "idle", "PREPARE": "preparing", "SLICING": "preparing", "RUNNING": "printing", "PAUSE": "paused",
          "FINISH": "finished", "FAILED": "failed"}     # [D] [H]
SEE = "See the printer's screen, or search this code on wiki.bambulab.com."


def _merge(old, new, depth=0):
    if depth > 8:
        return new
    if isinstance(old, dict) and isinstance(new, dict):
        out = dict(old)
        for k, v in new.items():
            out[k] = _merge(old.get(k), v, depth + 1)
        return out
    # lists of objects with an id (AMS units, trays, nozzles) arrive partially too [?]
    if isinstance(old, list) and isinstance(new, list) and new and all(isinstance(x, dict) and "id" in x for x in old + new):
        out = {str(x["id"]): x for x in old}
        for x in new:
            out[str(x["id"])] = _merge(out.get(str(x["id"])), x, depth + 1)
        return list(out.values())[:MAX_ITEMS]
    return new


def merge(state, report):
    new = {k: report[k] for k in KEEP if k in report}
    if isinstance(new.get("device"), dict):
        new["device"] = {k: v for k, v in new["device"].items() if k in DEVICE}
    out = _merge(state, new)
    if len(json.dumps(out)) > MAX_STATE:                # endless new keys: start again from this report
        return new if len(json.dumps(new)) <= MAX_STATE else {}
    return out


def _dict(v):
    return v if isinstance(v, dict) else {}


def _list(v):
    return [x for x in v if isinstance(x, dict)][:MAX_ITEMS] if isinstance(v, list) else []


def _num(v, lo=-100, hi=10 ** 7):
    """A sensible finite number (the printer sends some as strings), else None."""
    if isinstance(v, str) and len(v) < 16:
        try:
            v = float(v)
        except ValueError:
            return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or not math.isfinite(v):
        return None
    return int(v) if v == int(v) else round(float(v), 1)


def _int(v):
    n = _num(v, 0, 2 ** 40)
    return int(n) if n is not None else None


def _text(v):
    if not isinstance(v, str) or not v.strip():
        return None
    return v[:200].encode("utf-8", "replace").decode()              # a lone surrogate would break the JSON answer


def _temps(packed):
    """[H] new firmware: low 16 bits = current, high 16 bits = target."""
    n = _int(packed)
    return {"temp": n & 0xFFFF, "target": (n >> 16) & 0xFFFF} if n is not None else None


def _nozzles(s, model):
    device = _dict(s.get("device"))
    info = sorted((x for x in _list(_dict(device.get("extruder")).get("info")) if _int(x.get("id")) in (0, 1)),
                  key=lambda x: _int(x["id"]))                                   # [H] ids: 0 right, 1 left
    dual = model.removeprefix("Bambu Lab ") in DUAL_NOZZLE or len(info) > 1
    out = [{**t, "name": ("Right" if _int(x["id"]) == 0 else "Left") if dual else None}
           for x in info if (t := _temps(x.get("temp")))]
    if out or dual:                       # [H] on dual-nozzle printers the top-level values jump between the nozzles
        return out
    temp, target = _num(s.get("nozzle_temper")), _num(s.get("nozzle_target_temper"))     # [D]
    return [{"temp": temp, "target": target, "name": None}] if temp is not None or target is not None else []


def _bed(s):
    packed = _temps(_dict(_dict(_dict(s.get("device")).get("bed")).get("info")).get("temp"))     # [H]
    return packed or {"temp": _num(s.get("bed_temper")), "target": _num(s.get("bed_target_temper"))}     # [D]


def _chamber(s):
    packed = _temps(_dict(_dict(_dict(s.get("device")).get("ctc")).get("info")).get("temp"))     # [H]
    return packed["temp"] if packed else _num(s.get("chamber_temper"))                           # [D]


def _active(s):
    """(AMS unit, tray) that feeds the nozzle in use, or None when the report does not say."""
    extruder = _dict(_dict(s.get("device")).get("extruder"))
    info = _list(extruder.get("info"))
    if info:                              # [H] state bits 4-7: the active nozzle; snow = unit << 8 | tray
        state = _int(extruder.get("state"))
        cur = ((state >> 4) & 0xF) if state is not None else (0 if len(info) == 1 else None)
        snow = next((_int(x.get("snow")) for x in info if _int(x.get("id")) == cur), None)
        if snow is None:
            return None
        return (255, 255) if snow == 255 else (snow >> 8, snow & 0xFF)
    now = _int(_dict(s.get("ams")).get("tray_now"))                              # [D] [H]
    if now is None:
        return None
    if now >= 254:
        return (255, 255) if now == 255 else (254, 0)
    return (now, 0) if now >= 80 else (now >> 2, now & 3)


def _filament(tray, slot, active):
    color = _text(tray.get("tray_color"))                                        # [D] RRGGBBAA
    remain = _num(tray.get("remain"), 0, 100)                                    # [D] -1 = unknown
    return {"slot": slot, "type": _text(tray.get("tray_type")), "active": active, "remain": remain,
            "color": "#" + color[:6] if color and len(color) >= 6 and all(c in "0123456789abcdefABCDEF" for c in color) else None}


def _filaments(s):
    active, out = _active(s), []
    for unit in _list(_dict(s.get("ams")).get("ams")):                           # [D]
        u = _int(unit.get("id"))
        for tray in _list(unit.get("tray")):
            t = _int(tray.get("id"))
            if u is None or t is None or u > 255 or t > 15:
                continue
            slot = f"{'ABCD'[u]}{t + 1}" if u < 4 else f"AMS HT {chr(65 + u - 128)}" if 128 <= u < 136 else f"AMS {u} slot {t + 1}"
            out.append(_filament(tray, slot, None if active is None else active[0] == u and (u >= 128 or active[1] == t)))
    external = _list(s.get("vir_slot")) or ([_dict(s.get("vt_tray"))] if _dict(s.get("vt_tray")) else [])     # [H] / [D]
    for tray in external:
        if not _text(tray.get("tray_type")):
            continue
        i = _int(tray.get("id"))
        slot = "External" if len(external) < 2 else f"External {'right' if i == 255 else 'left'}"          # [?]
        out.append(_filament(tray, slot, None if active is None else active[1] != 255 and active[0] in (i, 254)
                                 if len(external) < 2 else active[0] == i and active[1] != 255))           # [?]
    return out


def _errors(s):
    out = []
    for h in _list(s.get("hms")):                                                # [D] [H]
        attr, code = _int(h.get("attr")), _int(h.get("code"))
        if attr is not None and code is not None:
            out.append({"code": "HMS_%04X_%04X_%04X_%04X" % ((attr >> 16) & 0xFFFF, attr & 0xFFFF,
                                                             (code >> 16) & 0xFFFF, code & 0xFFFF), "text": SEE})
    err = _int(s.get("print_error"))                                             # [D] [H]
    if err:
        out.append({"code": f"{(err >> 16) & 0xFFFF:04X}_{err & 0xFFFF:04X}", "text": SEE})
    return out


def storage(s):
    """False when the printer says it has no USB drive / SD card, True when it says it has one, else None."""
    card = s.get("sdcard")                                                       # [D]; newer text values [?]
    if isinstance(card, bool):
        return card
    if isinstance(card, str) and card:
        return "NO_SD" not in card.upper()
    flags = _num(s.get("home_flag"), -2 ** 33, 2 ** 33)                          # [H] bits 8 and 9
    return None if flags is None else bool(int(flags) & 0x300)


def status(s, model):
    remaining = _num(s.get("mc_remaining_time"), 0)                              # [D] minutes
    raw = _text(s.get("gcode_state"))
    return {"state": STATES.get(raw, "unknown") if raw else "unknown",
            "job": _text(s.get("subtask_name")) or _text(s.get("gcode_file")),
            "percent": _num(s.get("mc_percent"), 0, 100), "remaining_s": None if remaining is None else int(remaining * 60),
            "layer": _int(s.get("layer_num")), "layers": _int(s.get("total_layer_num")),
            "nozzles": _nozzles(s, model), "bed": _bed(s), "chamber": _chamber(s),
            "filaments": _filaments(s), "errors": _errors(s)}


def _stem(name):
    name = (_text(name) or "").rsplit("/", 1)[-1].casefold()
    for suffix in (".3mf", ".gcode"):
        name = name.removesuffix(suffix)
    return name.removesuffix("_plate_1")


def is_job(s, filename):
    """Is this uploaded file the printer's current job? [?] which of the two names a printer fills in."""
    want = _stem(filename)
    return (STATES.get(_text(s.get("gcode_state"))) in ("preparing", "printing", "paused")
            and want in (_stem(s.get("subtask_name")), _stem(s.get("gcode_file"))))
