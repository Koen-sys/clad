"""MGN12H linear carriage (approximate generic model: one block, no balls, end seals or lube nipple).

Origin: for use with the `mgn12-rail-200` component placed at the same origin: the block is centred on x = 0 and y = 0 and
spans z = H1 .. H above the rail's underside, so the pair is correctly assembled without any transform. Units mm.
Hiwin MGN12H catalogue values: width W 27, length L 45.4 (steel block 32.4 + end caps), height H 13 (from the rail
underside), clearance below the block H1 3.0, mounting holes M3 on B x C = 20 x 20 (blind here, 3.5 deep). The rail channel
is 12.2 wide and leaves 0.2 mm above the 8 mm rail.
"""
from build123d import *
#PARAMS#

block = Pos(0, 0, H1) * Box(L, W, H - H1, align=(Align.CENTER, Align.CENTER, Align.MIN))
block -= Pos(0, 0, H1 - 0.01) * Box(L * 2, RAIL_W + 0.2, RAIL_H + 0.2 - H1 + 0.01, align=(Align.CENTER, Align.CENTER, Align.MIN))
for sx in (-1, 1):
    for sy in (-1, 1):
        block -= Pos(sx * C / 2, sy * B / 2, H) * Cylinder(HOLE_D / 2, HOLE_DEPTH * 2)
        cosmetic_thread("M3", at=(sx * C / 2, sy * B / 2, H), dir=(0, 0, -1))
part = block
