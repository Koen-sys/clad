"""MGN12 miniature linear rail, 200 mm (approximate generic model, Hiwin MGN12 dimensions).

Origin: the rail is centred on x = 0 and y = 0, its underside is the plane z = 0, it runs along X. Units mm.
Hiwin MGN12 catalogue values: rail width WR 12, rail height HR 8, mounting holes: 3.5 through, 6 counterbore 4.5 deep
(M3 screws), pitch P 25, end distance E 12.5 for a 200 mm rail (8 holes). The two ball grooves per side are simplified to
one shallow 0.9 mm groove.
"""
from build123d import *
#PARAMS#

w = WIDTH / 2
g = w - 0.9
profile = [(-w, 0), (w, 0), (w, 2.6), (g, 3.5), (g, 4.8), (w, 5.7), (w, HEIGHT), (-w, HEIGHT), (-w, 5.7), (-g, 4.8), (-g, 3.5), (-w, 2.6)]
rail = extrude(Plane.YZ * Polygon(*profile, align=None), amount=LENGTH)      # profile in the YZ plane, runs along +X
bb = rail.bounding_box()
rail = Pos(-(bb.min.X + bb.max.X) / 2, 0, 0) * rail                          # centred on x = 0
for k in range(HOLES):
    x = -LENGTH / 2 + E + k * PITCH
    rail -= Pos(x, 0, HEIGHT) * Cylinder(HOLE_D / 2, HEIGHT * 2)
    rail -= Pos(x, 0, HEIGHT - CB_DEPTH) * Cylinder(CB_D / 2, CB_DEPTH * 2, align=(Align.CENTER, Align.CENTER, Align.MIN))
part = rail
