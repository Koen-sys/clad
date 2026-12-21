"""2020 V-slot aluminium extrusion, 200 mm (approximate generic model of the OpenBuilds V-Slot 20x20 profile).

Origin: centre of the profile at one end; the extrusion runs along +Z (z = 0 .. LENGTH). Units mm.
Taken from the published profile: 20 x 20 outer square, slot opening 6.2 mm, centre bore 4.2 mm (tapped M5), about 0.5 kg/m.
The T-cavity (11 mm wide under a 1.8 mm lip, 4.55 mm deep) and the 1 mm opening chamfers are approximations of the
drawing, so the cross-section area (about 182 mm2) is close to the real profile but the corners are simplified.
"""
from build123d import *
#PARAMS#

H = SIZE / 2
cavity_pts = [(-3.1, 9.0), (-3.1, 8.2), (-5.5, 8.2), (-3.0, 3.65), (3.0, 3.65), (5.5, 8.2), (3.1, 8.2), (3.1, 9.0),
              (4.1, 10.05), (-4.1, 10.05)]
section = Rectangle(SIZE, SIZE)
for k in range(4):
    cav = Polygon(*cavity_pts, align=None)
    section -= Rot(0, 0, 90 * k) * cav
section -= Circle(BORE_D / 2)
part = extrude(section, amount=LENGTH)
