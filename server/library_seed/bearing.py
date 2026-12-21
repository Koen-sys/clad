"""Generic deep-groove ball bearing as one solid ring (approximate generic model: no balls, cage or shields).

Origin: centre of the bearing, axis Z, width centred on z = 0. Units mm.
Dimensions (bore x outer diameter x width): 608 = 8 x 22 x 7 (ISO 15, also the skate/3D-printer bearing),
625 = 5 x 16 x 5 (ISO 15 series 625). Edge chamfer 0.3 mm (typical r_min 0.3 for 608, 0.3 for 625).
"""
from build123d import *
#PARAMS#

ring = Cylinder(OUTER_D / 2, WIDTH) - Cylinder(BORE_D / 2, WIDTH)
part = chamfer(ring.edges(), 0.3)
