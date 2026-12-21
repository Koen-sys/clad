"""Built-in materials for simulations.

UNIT SYSTEM (everything in server/sim): length mm, force N, stress and modulus MPa (= N/mm2), mass tonne,
density tonne/mm3 (1 g/cm3 = 1e-9 t/mm3), acceleration mm/s2 (g = 9810), time s.
Strength is the tensile strength (printed plastics) or the yield strength (metals), in MPa.
"""
G_MM_S2 = 9810.0
KNOCKDOWN_DEFAULT = 0.5      # FDM parts are weaker than the datasheet along the layers: strength x 0.5 by default

# key: name, E (MPa), nu, density (g/cm3), strength (MPa), printed
_TABLE = [
    ("PLA", "PLA", 3500, 0.36, 1.24, 50, True),
    ("PETG", "PETG", 2100, 0.38, 1.27, 45, True),
    ("ABS", "ABS", 2200, 0.35, 1.04, 40, True),
    ("ASA", "ASA", 2000, 0.35, 1.07, 40, True),
    ("PA", "PA / Nylon", 1700, 0.40, 1.14, 45, True),
    ("PA-CF", "PA-CF (carbon filled nylon)", 5000, 0.35, 1.20, 70, True),
    ("AL6061", "Aluminium 6061-T6", 68900, 0.33, 2.70, 276, False),
    ("S235", "Steel S235", 210000, 0.30, 7.85, 235, False),
    ("SS304", "Stainless steel 304", 193000, 0.29, 8.00, 215, False),
]
MATERIALS = {k: {"key": k, "name": n, "E": E, "nu": nu, "density": d, "strength": s, "printed": pr,
                 "knockdown": KNOCKDOWN_DEFAULT if pr else 1.0}
             for k, n, E, nu, d, s, pr in _TABLE}


def table():
    return [dict(m) for m in MATERIALS.values()]


def resolve(spec):
    """A body's material spec ({key, plus optional overrides, or all values for a custom one}) -> a full, validated dict.
    Raises ValueError with a readable message."""
    spec = dict(spec or {})
    base = dict(MATERIALS.get(spec.get("key") or "PLA") or {"key": "custom", "name": "Custom", "printed": False,
                                                           "knockdown": 1.0})
    for k in ("E", "nu", "density", "strength", "knockdown"):
        if spec.get(k) is not None:
            base[k] = spec[k]
    for k in ("name", "printed"):
        if spec.get(k) is not None:
            base[k] = spec[k]
    try:
        for k in ("E", "nu", "density", "strength", "knockdown"):
            base[k] = float(base[k])
    except (KeyError, TypeError, ValueError):
        raise ValueError("material needs E, nu, density, strength") from None
    base["printed"] = bool(base.get("printed"))
    if not 1 <= base["E"] <= 1e7:
        raise ValueError("Young's modulus E must be between 1 and 1e7 MPa")
    if not 0 <= base["nu"] < 0.5:
        raise ValueError("Poisson's ratio must be between 0 and 0.5")
    if not 0 <= base["density"] <= 30:
        raise ValueError("density must be between 0 and 30 g/cm3")
    if not 0 < base["strength"] <= 1e5:
        raise ValueError("strength must be above 0 MPa")
    if not 0 < base["knockdown"] <= 1:
        raise ValueError("the print knock-down factor must be above 0 and at most 1")
    return base
