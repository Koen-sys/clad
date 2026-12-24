"""Starter set of the component library: build123d generator scripts with standard dimensions (all marked generic).

Each entry names a template script in this directory and the parameters substituted for its `#PARAMS#` line, so the part.py
stored for a seeded component is a complete, readable build123d script (the dimension sources are in each template's
docstring). Seeding happens through server.library (only when the library is empty, or by the admin "re-seed missing" action).
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def spec(key, value, unit=""):
    return {"key": key, "value": str(value), "unit": unit}


def _screw(size, d, dk, k, s, t, mass):
    return dict(slug=f"m{d}-socket-head-screw-20", name=f"ISO 4762 M{d} x 20 socket head screw", category="fastener",
                description=f"M{d} x 20 mm socket head cap screw (ISO 4762 / DIN 912). Smooth shank at the nominal diameter (cosmetic thread). "
                            "Origin: underside of the head, head towards +Z, shank towards -Z.",
                tags=["screw", "bolt", "iso 4762", "din 912", "socket head", f"m{d}", "fastener"], template="screw",
                params=dict(D=d, HEAD_D=dk, HEAD_K=k, HEX_S=s, HEX_T=t, LENGTH=20),
                specs=[spec("thread", f"M{d}"), spec("length", 20, "mm"), spec("head_d", dk, "mm"), spec("head_h", k, "mm"),
                       spec("hex_key", s, "mm"), spec("mass", mass, "g")])


def _nut(d, s, m, mass):
    return dict(slug=f"m{d}-hex-nut", name=f"ISO 4032 M{d} hex nut", category="fastener",
                description=f"M{d} hexagon nut, style 1 (ISO 4032 / DIN 934 like). Smooth bore at the nominal diameter (cosmetic thread). "
                            "Origin: centre of the bottom face, the nut spans z = 0 .. thickness.",
                tags=["nut", "hex nut", "iso 4032", f"m{d}", "fastener"], template="nut", params=dict(D=d, S=s, M=m),
                specs=[spec("thread", f"M{d}"), spec("across_flats", s, "mm"), spec("thickness", m, "mm"), spec("mass", mass, "g")])


SEED = [
    dict(slug="nema-17", name="NEMA 17 stepper motor", category="motor",
         description="Generic NEMA 17 stepper (like a 17HS4401), 40 mm body. Origin: centre of the mounting face, shaft towards +Z, "
                     "body towards -Z. Four M3 blind mounting holes on a 31 mm square, 22 mm centring boss, 5 mm D-shaft.",
         tags=["stepper", "motor", "nema17", "nema 17", "42mm"], template="stepper",
         params=dict(FACE=42.3, LENGTH=40, CORNER_D=53.0, BOSS_D=22, BOSS_H=2, SHAFT_D=5, SHAFT_L=24, FLAT_DEPTH=0.5, FLAT_L=15,
                     HOLE_PITCH=31, HOLE_D=3, HOLE_DEPTH=4.5),
         specs=[spec("shaft_d", 5, "mm"), spec("hole_pitch", 31, "mm"), spec("body_size", 42.3, "mm"), spec("body_length", 40, "mm"),
                spec("mount_screw", "M3"), spec("boss_d", 22, "mm"), spec("boss_h", 2, "mm"), spec("shaft_length", 24, "mm"),
                spec("mass", 280, "g")]),
    dict(slug="nema-23", name="NEMA 23 stepper motor", category="motor",
         description="Generic NEMA 23 stepper (like a 23HS5628), 56 mm body. Origin: centre of the mounting face, shaft towards +Z, "
                     "body towards -Z. Four M5 blind mounting holes on a 47.14 mm square, 38.1 mm boss, 6.35 mm D-shaft.",
         tags=["stepper", "motor", "nema23", "nema 23", "57mm"], template="stepper",
         params=dict(FACE=56.4, LENGTH=56, CORNER_D=70.0, BOSS_D=38.1, BOSS_H=1.6, SHAFT_D=6.35, SHAFT_L=20.6, FLAT_DEPTH=0.5,
                     FLAT_L=15, HOLE_PITCH=47.14, HOLE_D=5, HOLE_DEPTH=5),
         specs=[spec("shaft_d", 6.35, "mm"), spec("hole_pitch", 47.14, "mm"), spec("body_size", 56.4, "mm"),
                spec("body_length", 56, "mm"), spec("mount_screw", "M5"), spec("boss_d", 38.1, "mm"), spec("boss_h", 1.6, "mm"),
                spec("shaft_length", 20.6, "mm"), spec("mass", 700, "g")]),
    dict(slug="bearing-608", name="608 ball bearing", category="bearing",
         description="608 deep-groove ball bearing 8 x 22 x 7 mm, modelled as one solid ring. Origin: centre of the bearing, axis Z.",
         tags=["bearing", "608", "608zz", "skate", "ball bearing"], template="bearing",
         params=dict(BORE_D=8, OUTER_D=22, WIDTH=7),
         specs=[spec("bore_d", 8, "mm"), spec("outer_d", 22, "mm"), spec("width", 7, "mm"), spec("mass", 12, "g")]),
    dict(slug="bearing-625", name="625 ball bearing", category="bearing",
         description="625 deep-groove ball bearing 5 x 16 x 5 mm, modelled as one solid ring. Origin: centre of the bearing, axis Z.",
         tags=["bearing", "625", "625zz", "ball bearing"], template="bearing",
         params=dict(BORE_D=5, OUTER_D=16, WIDTH=5),
         specs=[spec("bore_d", 5, "mm"), spec("outer_d", 16, "mm"), spec("width", 5, "mm"), spec("mass", 5, "g")]),
    dict(slug="lm8uu", name="LM8UU linear bearing", category="bearing",
         description="LM8UU linear ball bushing for 8 mm rods (8 x 15 x 24 mm) with its two retaining-ring grooves, as one solid "
                     "sleeve. Origin: centre of the bushing, axis Z.",
         tags=["linear bearing", "lm8uu", "bushing", "8mm rod"], template="lm8uu",
         params=dict(BORE_D=8, OUTER_D=15, LENGTH=24, GROOVE_SPACING=17.5, GROOVE_W=1.1, GROOVE_D=14.3),
         specs=[spec("bore_d", 8, "mm"), spec("outer_d", 15, "mm"), spec("length", 24, "mm"), spec("mass", 14, "g")]),
    _screw("M3", 3, 5.5, 3, 2.5, 1.3, 1.6),
    _screw("M4", 4, 7.0, 4, 3, 2, 3.5),
    _screw("M5", 5, 8.5, 5, 4, 2.5, 5.0),
    _nut(3, 5.5, 2.4, 0.3),
    _nut(5, 8.0, 4.7, 1.2),
    dict(slug="vslot-2020-200", name="2020 V-slot extrusion, 200 mm", category="extrusion",
         description="20 x 20 mm V-slot aluminium extrusion, 200 mm long, slot opening 6.2 mm, 4.2 mm centre bore. Origin: centre "
                     "of the profile at one end, running along +Z.",
         tags=["extrusion", "2020", "v-slot", "vslot", "aluminium", "profile"], template="vslot2020",
         params=dict(SIZE=20, BORE_D=4.2, LENGTH=200),
         specs=[spec("profile", "20 x 20", "mm"), spec("length", 200, "mm"), spec("slot_opening", 6.2, "mm"),
                spec("bore_d", 4.2, "mm"), spec("mass", 98, "g")]),
    dict(slug="mgn12-rail-200", name="MGN12 linear rail, 200 mm", category="linear motion",
         description="MGN12 miniature linear rail, 200 mm, 8 counterbored M3 holes on a 25 mm pitch. Origin: centred on x = 0 and "
                     "y = 0, underside on z = 0, running along X. Pairs with the MGN12H carriage at the same origin.",
         tags=["rail", "linear rail", "mgn12", "hiwin", "linear guide"], template="mgn12_rail",
         params=dict(WIDTH=12, HEIGHT=8, LENGTH=200, PITCH=25, E=12.5, HOLES=8, HOLE_D=3.5, CB_D=6, CB_DEPTH=4.5),
         specs=[spec("rail_width", 12, "mm"), spec("rail_height", 8, "mm"), spec("hole_pitch", 25, "mm"),
                spec("length", 200, "mm"), spec("mass", 130, "g")]),
    dict(slug="mgn12h-carriage", name="MGN12H linear carriage", category="linear motion",
         description="MGN12H carriage block (long version, 27 x 45.4 mm), four M3 holes on a 20 x 20 mm pattern. Origin: centred on "
                     "x = 0 and y = 0 with the correct height above the rail underside, so it sits on `mgn12-rail-200` placed at "
                     "the same origin.",
         tags=["carriage", "block", "linear rail", "mgn12h", "mgn12", "hiwin"], template="mgn12h_carriage",
         params=dict(W=27, L=45.4, H=13, H1=3.0, B=20, C=20, RAIL_W=12, RAIL_H=8, HOLE_D=2.5, HOLE_DEPTH=3.5),
         specs=[spec("width", 27, "mm"), spec("length", 45.4, "mm"), spec("height", 13, "mm"), spec("hole_pattern", "20 x 20", "mm"),
                spec("mount_screw", "M3"), spec("mass", 90, "g")]),
    dict(slug="gt2-pulley-20t", name="GT2 20T pulley, 5 mm bore", category="pulley",
         description="GT2 timing pulley, 20 teeth, 5 mm bore, 6 mm belt, 16 mm flanges, M3 grub screw. Origin: centre of the hub "
                     "bottom, axis Z, spanning z = 0 .. 16.",
         tags=["pulley", "gt2", "timing", "20t", "belt"], template="gt2_pulley",
         params=dict(TEETH=20, BORE_D=5, HUB_D=9, HUB_L=7, FLANGE_D=16, BELT_L=7),
         specs=[spec("teeth", 20), spec("bore_d", 5, "mm"), spec("pitch", 2, "mm"), spec("pitch_d", 12.73, "mm"),
                spec("outer_d", 12.22, "mm"), spec("belt_width", 6, "mm"), spec("mass", 9, "g")]),
]
for _e in SEED:
    _e.setdefault("generic", True)


def source(entry):
    """The complete part.py of a seed entry (template with its parameter lines filled in)."""
    text = (HERE / f"{entry['template']}.py").read_text()
    lines = "\n".join(f"{k} = {v!r}" for k, v in entry["params"].items())
    return text.replace("#PARAMS#", lines)
