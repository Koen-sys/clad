"""flex() and compression_spring() for part code (contract 18). Worker side only (inside the sandbox).

A flexible part has a shape for every length in [min, max]. flex() returns the length to model NOW: `free` in a normal
build, the requested one in a length build (server/springs.py puts it into <build dir>/.flex_length; a dot file, so no
aux file of a part can be mistaken for it). Axis +Z, bottom seat at z = 0, top seat at z = length.
"""
import math
from pathlib import Path

LENGTH_FILE = ".flex_length"
GAP = 0.01          # mm left between touching coils, so that the solid stays valid
END_TURNS = 0.75    # closed turns at each end (pitch = wire)
BLEND = 0.4         # turns over which the pitch ramps up


def _num(name, v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"spring: {name} must be a finite number, not {v!r}")
    return float(v)


class Flex:
    def __init__(self, build_dir):
        f = Path(build_dir) / LENGTH_FILE
        self.request = float(f.read_text()) if f.is_file() else None
        self.spec = self.length = None

    def globals(self):
        return {"flex": self.flex, "compression_spring": self.compression_spring}

    def flex(self, free, min, max=None, rate=None):
        """Declare the part flexible and return the length to model now."""
        if self.spec is not None:
            raise ValueError("flex() may only be called once per part (compression_spring() calls it itself)")
        free, mn = _num("free", free), _num("min", min)
        mx = free if max is None else _num("max", max)
        if not 0 < mn <= free <= mx:
            raise ValueError(f"flex(): need 0 < min <= free <= max, got min={mn:g} free={free:g} max={mx:g}")
        rate = None if rate is None else _num("rate", rate)
        if rate is not None and rate <= 0:
            raise ValueError("flex(): rate (N/mm) must be positive")
        length = free if self.request is None else self.request
        if not mn - 0.006 <= length <= mx + 0.006:
            raise ValueError(f"flex(): length {length:g} is outside {mn:g}..{mx:g}")
        self.spec = {"free": round(free, 4), "min": round(mn, 4), "max": round(mx, 4),
                     "rate": None if rate is None else round(rate, 5)}
        self.length = length
        return length

    def compression_spring(self, od, wire, free, coils, ends="closed", G=79300, min=None, rate=None):
        """Round-wire helical compression spring. coils = total coils; ends: "closed", "ground" or "open"."""
        od, wire, free, coils, G = (_num(n, v) for n, v in (("od", od), ("wire", wire), ("free", free), ("coils", coils), ("G", G)))
        if ends not in ("closed", "ground", "open"):
            raise ValueError(f'compression_spring: ends must be "closed", "ground" or "open", not {ends!r}')
        if wire <= 0 or od <= 2 * wire:
            raise ValueError("compression_spring: need wire > 0 and od > 2 x wire")
        if not 0 < coils <= 200:
            raise ValueError("compression_spring: coils must be between 0 and 200")
        active = coils if ends == "open" else coils - 2
        if active <= 0:
            raise ValueError(f"compression_spring: {coils:g} total coils leave no active coil with {ends} ends "
                             "(closed and ground ends use 2 coils)")
        solid = wire * (coils if ends == "ground" else coils + 1)
        mn = solid if min is None else _num("min", min)
        if mn < solid - 1e-6:
            raise ValueError(f"compression_spring: min={mn:g} is below the solid length {solid:g} mm")
        if free <= solid + coils * GAP:
            raise ValueError(f"compression_spring: free length {free:g} must be above the solid length {solid:g} mm")
        D = od - wire
        if rate is None:
            rate = G * wire ** 4 / (8 * D ** 3 * active)
        return _helix(D / 2, wire, coils, ends, self.flex(free, mn, rate=rate))

    def check(self, positions):
        """The shape must be as long as flex() said (bottom seat at z = 0). positions = mesh.json's flat vertex list
        (the B-rep bounding box of a trimmed sweep can be loose)."""
        lo, hi = min(positions[2::3]), max(positions[2::3])
        tol = max(0.1, 0.01 * self.length)
        if abs(hi - lo - self.length) > tol or abs(lo) > tol:
            raise ValueError(f"flex() returned length {self.length:g} mm but the shape runs from z = {lo:.3f} to "
                             f"{hi:.3f}: build the geometry from the returned length, along +Z, bottom seat at z = 0")


def _helix(R, wire, coils, ends, L):
    """Swept solid with Z extent exactly 0..L. Near the solid length the wire section shrinks by up to GAP."""
    from build123d import Align, Circle, Cylinder, Plane, Spline, Vector, sweep
    ground = ends == "ground"
    d = min(wire, L / coils - GAP if ground else (L - coils * GAP) / (coils + 1))
    open_ = ends == "open"
    steps = 36 if coils <= 40 else 20
    n = int(math.ceil(coils * steps))
    du = coils / n

    def ramp(u):
        """0 in the closed end turns, 1 in the active coils, smooth in between."""
        if open_:
            return 1.0
        s = max(0.0, (min(u, coils - u) - (END_TURNS - BLEND / 2)) / BLEND)
        s = 1.0 if s > 1 else s
        return s * s * (3 - 2 * s)

    base = 0.0 if open_ else d + GAP
    area = sum(ramp((i + 0.5) * du) for i in range(n)) * du
    if ground:                  # centreline from face to face: the planes at 0 and L grind the end coils flat
        rise = L
    else:                       # the end caps are tilted by the helix angle: their Z half-height is d/2 cos(a)
        rise = L - d
        for _ in range(3):
            pitch = rise / coils if open_ else base
            rise = L - d / math.hypot(1.0, pitch / (2 * math.pi * R))
    extra = max(0.0, (rise - base * coils) / area)
    z = 0.0 if ground else (L - rise) / 2
    pts = []
    for i in range(n + 1):
        a = 2 * math.pi * i * du
        pts.append(Vector(R * math.cos(a), R * math.sin(a), z))
        z += (base + extra * ramp((i + 0.5) * du)) * du
    path = Spline(*pts)
    part = sweep(Plane(origin=path @ 0, z_dir=path % 0) * Circle(d / 2), path=path, is_frenet=True)
    if ground:
        part = part & Cylinder(R + d, L, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return part
