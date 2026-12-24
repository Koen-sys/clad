"""Generic NEMA stepper motor (approximate generic model, not a manufacturer model).

Origin: centre of the mounting face, Z along the shaft. Shaft towards +Z, body towards -Z. Units mm.
Dimensions follow NEMA ICS 16 / typical datasheets (e.g. 17HS4401 for NEMA 17, 23HS5628 for NEMA 23):
  NEMA 17: face 42.3 square, mounting holes M3 on a 31.0 mm square, boss 22 x 2, shaft 5 mm D-shaft 24 mm long
           (flat 0.5 mm deep over the last 15 mm), body length 40 mm.
  NEMA 23: face 56.4 square, mounting holes M5 on a 47.14 mm square (1.856 in), boss 38.1 x 1.6 (1.5 in),
           shaft 6.35 mm (1/4 in) D-shaft 20.6 mm long (flat 0.5 deep over 15 mm), body length 56 mm.
Corner trim, hole depth and body length are typical values, not normative.
"""
from build123d import *
#PARAMS#

body = Box(FACE, FACE, LENGTH, align=(Align.CENTER, Align.CENTER, Align.MAX))      # z from -LENGTH to 0
body = body & Cylinder(CORNER_D / 2, LENGTH, align=(Align.CENTER, Align.CENTER, Align.MAX))   # trimmed corners
boss = Cylinder(BOSS_D / 2, BOSS_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
shaft = Cylinder(SHAFT_D / 2, SHAFT_L, align=(Align.CENTER, Align.CENTER, Align.MIN))
flat = Pos(SHAFT_D / 2 - FLAT_DEPTH, 0, SHAFT_L - FLAT_L) * Box(10, 10, FLAT_L + 1, align=(Align.MIN, Align.CENTER, Align.MIN))   # D-flat on +X
part = body + boss + shaft
for sx in (-1, 1):
    for sy in (-1, 1):
        part -= Pos(sx * HOLE_PITCH / 2, sy * HOLE_PITCH / 2, 0) * Cylinder(HOLE_D / 2, HOLE_DEPTH * 2)   # blind holes into the face
        cosmetic_thread(f"M{HOLE_D:g}", at=(sx * HOLE_PITCH / 2, sy * HOLE_PITCH / 2, 0), dir=(0, 0, -1))
part -= flat
