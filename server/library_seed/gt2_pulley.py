"""GT2 20-tooth timing pulley for a 6 mm belt, 5 mm bore (approximate generic model).

Origin: centre of the bottom of the hub, axis Z, the pulley occupies z = 0 .. 16. Units mm.
GT2 (2 mm pitch): pitch diameter = 20 x 2 / pi = 12.73 mm, outer diameter = pitch diameter - 2 x 0.254 = 12.22 mm,
tooth depth about 0.75 mm (modelled as 20 round grooves of 0.7 mm radius). Flanges 16 mm, hub 9 mm x 7, belt section 7 mm
between the 1 mm flanges, M3 grub screw hole through the hub.
"""
from build123d import *
import math
#PARAMS#

pd = TEETH * 2.0 / math.pi
od = pd - 2 * 0.254
hub = Cylinder(HUB_D / 2, HUB_L, align=(Align.CENTER, Align.CENTER, Align.MIN))
fl1 = Pos(0, 0, HUB_L) * Cylinder(FLANGE_D / 2, 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
teeth = Pos(0, 0, HUB_L + 1) * Cylinder(od / 2, BELT_L, align=(Align.CENTER, Align.CENTER, Align.MIN))
teeth -= Pos(0, 0, HUB_L + 1) * (PolarLocations(od / 2, TEETH) * Cylinder(0.7, BELT_L, align=(Align.CENTER, Align.CENTER, Align.MIN)))
fl2 = Pos(0, 0, HUB_L + 1 + BELT_L) * Cylinder(FLANGE_D / 2, 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
part = hub + fl1 + teeth + fl2
part -= Cylinder(BORE_D / 2, 40)
part -= Pos(HUB_D / 4 + BORE_D / 4, 0, HUB_L / 2) * (Rot(0, 90, 0) * Cylinder(1.25, HUB_D / 2 - BORE_D / 2 + 1))
cosmetic_thread("M3", at=(BORE_D / 2, 0, HUB_L / 2), dir=(1, 0, 0))      # the grub screw hole
