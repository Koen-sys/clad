"""Parametric L-bracket for 3D printing. Units: mm. Z up, bed at z=0."""
from build123d import *

width = 30          # along Y
base_len = 50       # along X
height = 40         # vertical leg
thickness = 4
hole_d = 3.4        # M3 clearance
fillet_r = 3

with BuildPart() as bracket:
    # base plate
    Box(base_len, width, thickness, align=(Align.MIN, Align.CENTER, Align.MIN))
    # vertical leg
    Box(thickness, width, height, align=(Align.MIN, Align.CENTER, Align.MIN))
    # inside fillet between legs
    inner = bracket.edges().filter_by(Axis.Y).group_by(Axis.X)[1].sort_by(Axis.Z)[0]
    fillet(inner, fillet_r)
    # mounting holes in base
    with Locations((base_len - 10, -8, thickness), (base_len - 10, 8, thickness)):
        Hole(hole_d / 2)
    # holes in vertical leg
    with BuildSketch(Plane.YZ.offset(0)) as sk:
        with Locations((0, height - 10)):
            Circle(hole_d / 2)
    extrude(amount=thickness, mode=Mode.SUBTRACT)

part = bracket.part
