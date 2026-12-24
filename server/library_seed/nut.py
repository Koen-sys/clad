"""ISO 4032 hexagon nut style 1 (approximate generic model: smooth bore at the nominal diameter, cosmetic thread).

Origin: centre of the bottom face, axis Z, the nut occupies z = 0 .. m. Units mm.
Dimensions from ISO 4032: M3: s (across flats) 5.5, m (thickness) 2.4     M5: s 8.0, m 4.7.
Corners are chamfered 30 degrees from a bearing circle of 0.85 s (ISO 4032 dw min is about 0.84 s).
"""
from build123d import *
#PARAMS#

corner_r = S / 3 ** 0.5                                    # across-corners radius
hexa = extrude(RegularPolygon(corner_r, 6), amount=M)
r1 = 0.425 * S
h = (corner_r + 0.05 - r1) * 0.5774                        # tan 30 degrees
env = Cone(r1, corner_r + 0.05, h, align=(Align.CENTER, Align.CENTER, Align.MIN)) \
    + Pos(0, 0, h) * Cylinder(corner_r + 0.05, M - 2 * h, align=(Align.CENTER, Align.CENTER, Align.MIN)) \
    + Pos(0, 0, M - h) * Cone(corner_r + 0.05, r1, h, align=(Align.CENTER, Align.CENTER, Align.MIN))
nut = hexa & env
part = nut - Cylinder(D / 2, M * 3)
cosmetic_thread(f"M{D}")                                   # drawn only: the bore stays smooth
