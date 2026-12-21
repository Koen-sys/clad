"""LM8UU linear ball bushing (approximate generic model: one solid sleeve, no balls or seals).

Origin: centre of the bushing, axis Z. Units mm.
Dimensions from the usual LM8UU datasheet (THK/Igus style): bore 8, outer diameter 15, length 24, retaining-ring
grooves 17.5 mm apart, groove width 1.1 mm, groove diameter 14.3 mm.
"""
from build123d import *
#PARAMS#

sleeve = Cylinder(OUTER_D / 2, LENGTH) - Cylinder(BORE_D / 2, LENGTH)
for z in (-GROOVE_SPACING / 2, GROOVE_SPACING / 2):
    sleeve -= Pos(0, 0, z) * (Cylinder(OUTER_D, GROOVE_W) - Cylinder(GROOVE_D / 2, GROOVE_W))
part = sleeve
