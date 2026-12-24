"""The rule engine: which presets, which changes to them, and the allowlist for agent/user overrides.

The base is the printer's own "High Quality" preset of a layer height (else Fine, Balanced, Optimal, Standard). Features
nobody sees take the speeds of the 0.20 Standard preset; outer wall, top surface, overhang, bridge, first layer and the
outer wall acceleration are never touched. Temperatures always come from the filament preset."""
import math

from . import profiles
from .profiles import first, num

RATIO = 2.2             # recommended = the finest layer height whose total time is at most RATIO x plain Standard
FAST_KEYS = ("inner_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed", "gap_infill_speed",
             "default_acceleration", "travel_speed")
KIND_ORDER = ("High Quality", "Fine", "Balanced Quality", "Optimal", "Standard", "Extra Fine")
HEIGHTS_04 = (0.08, 0.12, 0.16, 0.20)
WARPING = ("ABS", "ASA", "PA", "PC", "PPA", "PPS")


class RecipeError(ValueError):
    pass


def layer_options(presets, machine, nozzle):
    """-> ([(key, height, process preset name, label)], reference preset name). Finest first, reference ('standard') last."""
    found = {}
    for name, d in presets.compatible("process", machine):
        height, kind = profiles.process_kind(name)
        if height is None:
            continue
        rank = KIND_ORDER.index(kind) if kind in KIND_ORDER else len(KIND_ORDER) + 1
        cur = found.setdefault(round(height, 2), {})
        cur[kind] = (rank, name)
    if not found:
        raise RecipeError("the slicer has no print settings for this printer and nozzle")
    standard = [h for h in found if "Standard" in found[h]]
    want = float(nozzle) * 0.5
    ref_h = min(standard or found, key=lambda h: (abs(h - want), h))
    ref = found[ref_h].get("Standard", min(found[ref_h].values()))[1]
    heights = [h for h in HEIGHTS_04 if h in found] if nozzle == "0.4" else []
    if not heights:
        heights = sorted(h for h in found if h <= want + 1e-9) or [ref_h]
    out = []
    for h in sorted(heights):
        name = min(found[h].values())[1]
        out.append((f"{h:g}", h, name, f"{h:.2f} mm {profiles.process_kind(name)[1]}"))
    out.append(("standard", ref_h, ref, f"{ref_h:.2f} mm Standard (reference)"))
    return out, ref


def truthy(v):
    return str(v).lower() in ("1", "true", "on", "yes")


def drop_twin(presets, options, reference):
    """An option at the reference's height that is the reference preset with nothing changed is not offered twice."""
    out = []
    for key, height, name, label in options:
        if key != "standard" and name == reference:
            if build(presets, name, reference, standard=False, support=False, brim=False)[0] == \
                    build(presets, name, reference, standard=True, support=False, brim=False)[0]:
                continue
            label += ", adjusted"
        out.append((key, height, name, label))
    return out


def slice_order(options, nozzle):
    """Reference first, then the heights most likely to be recommended (near 0.3 x nozzle), the finest last."""
    want = 0.3 * float(nozzle)
    rest = sorted((o for o in options if o[0] != "standard"), key=lambda o: (abs(o[1] - want), -o[1]))
    return ["standard"] + [o[0] for o in rest]


def recommend(options):
    """options: [{key, layer_height, time_s}] -> the recommended key."""
    ref = next((o for o in options if o["key"] == "standard"), None)
    fine = sorted((o for o in options if o["key"] != "standard"), key=lambda o: o["layer_height"])
    if not fine:
        return "standard"
    if not ref:
        return fine[-1]["key"]
    for o in fine:
        if o["time_s"] <= RATIO * ref["time_s"]:
            return o["key"]
    return "standard"


# ------------------------------------------------------------------ overrides
def _f(lo, hi):
    return ("float", lo, hi)


def _i(lo, hi):
    return ("int", lo, hi)


def _c(*choices):
    return ("choice", choices)


_PCT = ("percent", 0, 100)
_BOOL = ("bool",)
_SPEED = _f(1, 600)
ALLOWED = {
    "wall_loops": _i(1, 10), "top_shell_layers": _i(0, 30), "bottom_shell_layers": _i(0, 30),
    "sparse_infill_density": _PCT,
    "sparse_infill_pattern": _c("grid", "gyroid", "crosshatch", "cubic", "adaptivecubic", "rectilinear", "line",
                                "honeycomb", "3dhoneycomb", "triangles", "tri-hexagon", "lightning", "concentric",
                                "supportcubic", "zig-zag"),
    "top_surface_pattern": _c("monotonic", "monotonicline", "rectilinear", "concentric", "alignedrectilinear",
                              "hilbertcurve", "archimedeanchords", "octagramspiral"),
    **{k: _SPEED for k in ("outer_wall_speed", "inner_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed",
                           "top_surface_speed", "gap_infill_speed", "support_speed", "support_interface_speed",
                           "bridge_speed", "initial_layer_speed", "initial_layer_infill_speed", "travel_speed")},
    **{k: _f(100, 20000) for k in ("default_acceleration", "outer_wall_acceleration", "top_surface_acceleration",
                                   "initial_layer_acceleration", "travel_acceleration")},
    "enable_support": _BOOL, "support_type": _c("tree(auto)", "normal(auto)"), "support_threshold_angle": _i(0, 90),
    "support_on_build_plate_only": _BOOL, "support_base_pattern_spacing": _f(0.5, 10), "support_top_z_distance": _f(0, 1), "support_interface_top_layers": _i(0, 10),
    "brim_type": _c("auto_brim", "outer_only", "inner_only", "outer_and_inner", "no_brim", "brim_ears"),
    "brim_width": _f(0, 20), "brim_object_gap": _f(0, 2),
    "seam_position": _c("nearest", "aligned", "back", "random"),
    "ironing_type": _c("no ironing", "top", "topmost", "solid"), "ironing_speed": _f(1, 300), "ironing_flow": _PCT,
    "elefant_foot_compensation": _f(0, 1), "xy_hole_compensation": _f(-0.5, 0.5),
    "xy_contour_compensation": _f(-0.5, 0.5), "wall_generator": _c("classic", "arachne"),
    "detect_thin_wall": _BOOL, "only_one_wall_top": _BOOL, "precise_z_height": _BOOL,
}


def check_override(key, value):
    """One override -> the preset string. Raises RecipeError for anything outside the allowlist."""
    spec = ALLOWED.get(key)
    if spec is None:
        raise RecipeError(f"setting {str(key)[:60]!r} cannot be changed. Allowed: {', '.join(sorted(ALLOWED))}")
    bad = RecipeError(f"{key}: bad value {str(value)[:40]!r} ({_describe(spec)})")
    s = str(value).strip()
    if spec[0] == "bool":
        s = s.lower()
        if s in ("1", "true", "on", "yes"):
            return "1"
        if s in ("0", "false", "off", "no"):
            return "0"
        raise bad
    if spec[0] == "choice":
        if s not in spec[1]:
            raise bad
        return s
    try:
        x = float(s[:-1] if spec[0] == "percent" and s.endswith("%") else s)
    except ValueError:
        raise bad from None
    if not math.isfinite(x) or not spec[1] <= x <= spec[2] or (spec[0] == "int" and x != int(x)):
        raise bad
    return f"{x:g}%" if spec[0] == "percent" else f"{x:g}"


def _describe(spec):
    if spec[0] == "bool":
        return "on or off"
    if spec[0] == "choice":
        return "one of " + ", ".join(spec[1])
    return f"{spec[1]:g} to {spec[2]:g}" + (" %" if spec[0] == "percent" else "")


def check_overrides(d):
    if not isinstance(d, dict) or len(d) > 40:
        raise RecipeError("settings must be {key: value}")
    return {k: check_override(k, v) for k, v in d.items()}


def _like(base_value, value):
    """Keep the preset's shape: per-nozzle settings are lists."""
    return [value] * len(base_value) if isinstance(base_value, list) else value


# ------------------------------------------------------------------ the process preset
def build(presets, preset_name, reference, *, standard, support, brim, overrides=None,
          sparse=False, bed_only=False):
    """-> (flat process preset, changed keys). standard: the untouched reference preset (still with the job's supports,
    brim and overrides, so the options stay comparable)."""
    d = presets.flat("process", preset_name)
    base = dict(d)
    ref = presets.flat("process", reference)
    if not standard:
        for k in FAST_KEYS:
            if k in ref and k in d and num(ref[k]) > num(d[k]):
                d[k] = ref[k]
        d["seam_position"] = "aligned"
    if support:
        d.update(enable_support="1", support_type=f"{'normal' if support == 'normal' else 'tree'}(auto)",
                 support_interface_top_layers="2")
        if sparse:
            d["support_base_pattern_spacing"] = _like(d.get("support_base_pattern_spacing"), "5")
        if bed_only:
            d["support_on_build_plate_only"] = _like(d.get("support_on_build_plate_only"), "1")
    if brim:
        d.update(brim_type="outer_only", brim_width="5")
    for k, v in (overrides or {}).items():
        v = check_override(k, v)
        d[k] = _like(d.get(k), v)
    changed = sorted(k for k in d if d[k] != base.get(k))
    return d, changed


def recipe_on(v):
    return str(first(v)) == "1"


def explain(d, *, height, support, support_parts, brim, brim_why, overrides, option_key, recommended):
    """The short list 'what was chosen and why'."""
    out = []
    if option_key == recommended:
        why = f"The finest height that stays within {RATIO:g}x the time of a standard print."
    elif option_key == "standard":
        why = "The printer's plain standard settings, as a reference."
    else:
        why = "Chosen instead of the recommended quality."
    out.append({"label": "Layer height", "value": f"{height:g} mm", "why": why})

    def speed(k):
        return f"{num(d.get(k)):g} mm/s"

    out.append({"label": "Visible walls", "value": speed("outer_wall_speed"),
                "why": "Outer walls, top and overhangs keep the quality preset's speeds."})
    if option_key != "standard":
        out.append({"label": "Hidden parts", "value": speed("inner_wall_speed"),
                    "why": "Inner walls and infill print at standard speed: you cannot see them."})
    seam = str(first(d.get("seam_position")) or "aligned")
    out.append({"label": "Seam", "value": seam, "why": "Keeps the start of each layer in one tidy line."
                if seam in ("aligned", "back") else "Set on request."})
    on = str(first(d.get("enable_support"))) == "1"
    normal = str(first(d.get("support_type"))).startswith("normal")
    why = f"Overhangs on {', '.join(support_parts)}." if support_parts else "The slicer found areas that would print in the air."
    if normal:
        why += " Normal supports: quicker to print or to calculate than tree supports here."
    if str(first(d.get("support_base_pattern_spacing"))) == "5":
        why += " Their inside is printed sparser (5 mm lines) to save material."
    if recipe_on(d.get("support_on_build_plate_only")):
        why += " They stand on the bed only, so they leave no marks on the part."
    out.append({"label": "Supports", "value": ("normal supports" if normal else "tree supports") if on else "off",
                "why": why if on else "Nothing overhangs too far."})
    brim_on = first(d.get("brim_type")) not in (None, "no_brim", "auto_brim")
    out.append({"label": "Brim", "value": "5 mm" if brim_on else "automatic",
                "why": brim_why or "The slicer adds one only where it is needed."})
    for k in sorted(overrides or {}):
        out.append({"label": k.replace("_", " "), "value": str(first(d.get(k))), "why": "Changed on request."})
    return out


# ------------------------------------------------------------------ materials
def material_info(presets, filament_preset):
    d = presets.flat("filament", filament_preset)
    kind = str(first(d.get("filament_type")) or "?")
    bed = "Textured PEI Plate"
    if num(d.get("textured_plate_temp")) <= 0:
        bed = "High Temp Plate" if num(d.get("hot_plate_temp")) > 0 else "Cool Plate"
    return {"type": kind, "bed": bed,
            "abrasive": "-CF" in kind or "-GF" in kind or num(d.get("required_nozzle_HRC")) >= 40,
            "warps": kind.split("-")[0] in WARPING, "flexible": kind.startswith("TPU")}


def material_warnings(info, name, printer, enclosed):
    out = []
    short = printer.replace("Bambu Lab ", "")
    if info["warps"] and not enclosed:
        out.append(f"{name} warps and needs an enclosed printer; the {short} is open.")
    if info["abrasive"]:
        out.append(f"{name} is abrasive: use a hardened steel nozzle.")
    if info["flexible"]:
        out.append(f"{name} is flexible: feed it from the spool holder, not through the AMS.")
    return out
