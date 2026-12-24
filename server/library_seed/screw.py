"""ISO 4762 (DIN 912) socket head cap screw, 20 mm long (approximate generic model: smooth shank at the nominal diameter, cosmetic thread).

Origin: centre of the underside of the head (bearing face), axis Z. Head towards +Z, shank towards -Z. Units mm.
Dimensions from ISO 4762 (maximum head diameter dk, head height k = d, hex socket s, socket depth t min):
  M3: dk 5.5, k 3, s 2.5, t 1.3     M4: dk 7.0, k 4, s 3, t 2     M5: dk 8.5, k 5, s 4, t 2.5
"""
from build123d import *
#PARAMS#

head = Cylinder(HEAD_D / 2, HEAD_K, align=(Align.CENTER, Align.CENTER, Align.MIN))
shank = Cylinder(D / 2, LENGTH, align=(Align.CENTER, Align.CENTER, Align.MAX))
screw = head + shank
screw = chamfer(screw.edges().filter_by_position(Axis.Z, HEAD_K - 0.01, HEAD_K + 0.01), 0.25)
screw = chamfer(screw.edges().filter_by_position(Axis.Z, -LENGTH - 0.01, -LENGTH + 0.01), 0.3)
socket = Pos(0, 0, HEAD_K) * extrude(RegularPolygon(HEX_S / 3 ** 0.5, 6), amount=-HEX_T)
part = screw - socket
cosmetic_thread(f"M{D}", at=(0, 0, -LENGTH))               # drawn only: the shank stays smooth
