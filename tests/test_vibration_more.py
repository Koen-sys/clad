"""Contract 20: cases checked against exact rigid-body theory (steel cubes on soft springs are rigid): torque, load phase, a mass on
an arm, link tilt stiffness, base units and the axis taken from a cylinder face."""
import math

import numpy as np

from test_sim import build, needs_solver
from test_sim_assembly import add_inst, add_part, faces_of, new_project
from test_vibration_validation import RHO, check, face, solve, table, vstudy

pytestmark = needs_solver
A = 20.0
MC = RHO * A ** 3
CUBE = "from build123d import *\npart = Box(20, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"


def skew(r):
    return np.array([[0, -r[2], r[1]], [r[2], 0, -r[0]], [-r[1], r[0], 0]], float)


def freqs(K, masses, cube_at):
    """Natural frequencies (Hz) of a rigid cube (centre cube_at) + point masses; K 6x6 on (u, theta) at the origin."""
    M = np.zeros((6, 6))
    for m, r, J in [(MC, cube_at, MC * A * A / 6)] + [(m, r, 0.0) for m, r in masses]:
        G = np.hstack([np.eye(3), -skew(r)])
        M += m * G.T @ G
        M[3:, 3:] += J * np.eye(3)
    w2 = np.linalg.eigvals(np.linalg.solve(M, K)).real
    return np.sort(np.sqrt(w2)) / (2 * math.pi)


def feet(k, a=A):
    """6x6 stiffness about the origin of an area-uniform foundation (kx, ky, kz) under a square a x a at z = 0."""
    i = a * a / 12
    return np.diag([k[0], k[1], k[2], k[2] * i, k[2] * i, (k[0] + k[1]) * i])


def cube(admin, name, bcs, vib, k=(1000, 1000, 1000), src=CUBE, pick=None):
    slug = new_project(admin, name)
    v = build(admin, slug, src)
    fs = faces_of(admin, v)
    ids = {"top": face(fs, "z", 1), "bottom": face(fs, "z", -1), "side": face(fs, "x", 1), **(pick(fs) if pick else {})}
    f = lambda x: {**{q: w for q, w in x.items() if q != "on"}, "face_ids": [ids[x["on"]]], "version_id": v}       # noqa: E731
    allbc = [{"id": "feet", "kind": "fixed", "name": "feet", "on": "bottom", "stiffness": list(k)}] + bcs
    base = {"damping": 0.02, "modes": 6, "fmin": 5, "fmax": 3000, "speeds": [{"name": "s", "min_rpm": 600}],
            "outputs": [{"name": "side", "body": "b1", "face_ids": [ids["side"]], "version_id": v}]}
    return vstudy(admin, slug, name, [{"part": slug, "material": {"key": "S235"}}], [f(b) for b in allbc], {**base, **vib}, size=8)


def amp(summ):
    return summ["results"][0]["speeds"][0]["amp_um"]


def dyn(f, fn, z=0.02):
    r = f / fn
    return 1 / math.hypot(1 - r * r, 2 * z * r)


def test_torque_and_mass_on_an_arm(admin):
    K = feet((1000, 1000, 1000))
    sid = cube(admin, "Vib Torque", [{"id": "t", "kind": "torque", "on": "top", "magnitude": 1000.0, "axis": [0, 0, 1]}], {})
    summ, _ = solve(admin, sid)
    kr = K[5, 5]
    fz = math.sqrt(kr / (MC * A * A / 6)) / (2 * math.pi)
    rows = [("torque: tangential motion of the side (um)", amp(summ), 1000 / kr * 10 * 1000 * dyn(10, fz))]
    ref = freqs(K, [], np.array([0, 0, 10.0]))
    rows += [(f"free cube, mode {i + 1} (Hz)", summ["modes"][i]["freq"], ref[i]) for i in range(6)]
    table("rigid cube on feet, torque", rows)
    check(rows, 0.01)
    arm, m = np.array([35.0, 10.0, 45.0]), 3e-4
    sid = cube(admin, "Vib Arm", [{"id": "m", "kind": "mass", "on": "top", "magnitude": m * 1000, "cog": arm.tolist()},
                                  {"id": "f", "kind": "force", "on": "side", "magnitude": 1.0, "dir": {"mode": "vector", "vec": [1, 0, 0]}}], {})
    summ, _ = solve(admin, sid)
    ref = freqs(K, [(m, arm)], np.array([0, 0, 10.0]))
    rows = [(f"mass on an arm, mode {i + 1} (Hz)", summ["modes"][i]["freq"], ref[i]) for i in range(6)]
    table("rigid cube on feet, mass on an arm", rows)
    check(rows, 0.01)


def test_load_phase(admin):
    fx = lambda i, ph: {"id": i, "kind": "force", "on": "top", "magnitude": 10.0, "phase": ph,                      # noqa: E731
                        "dir": {"mode": "vector", "vec": [0, 0, 1]}}
    a = {}
    for ph in (0, 90, 180):
        a[ph] = amp(solve(admin, cube(admin, f"Vib Phase {ph}", [fx("a", 0), fx("b", ph)], {}))[0])
    fz = math.sqrt(1000 / MC) / (2 * math.pi)
    rows = [("in phase (um)", a[0], 20.0 * dyn(10, fz)), ("90 degrees apart (um)", a[90], 20.0 / math.sqrt(2) * dyn(10, fz))]
    table("two equal loads", rows)
    check(rows, 0.01)
    assert a[180] < 1e-3 * a[0]


def test_base_units(admin):
    a = {}
    for unit, val in (("g", 1.0), ("mm/s2", 9810.0), ("um", 100.0)):
        a[unit] = amp(solve(admin, cube(admin, f"Vib Base {unit[:2]}", [], {"base": {"axis": "z", "value": val, "unit": unit}}))[0])
    fz = math.sqrt(1000 / MC) / (2 * math.pi)
    T = math.hypot(1, 2 * 0.02 * 10 / fz) * dyn(10, fz)
    rows = [("1 g (um)", a["g"], 9810 / (20 * math.pi) ** 2 * 1000 * T), ("9810 mm/s2 (um)", a["mm/s2"], a["g"]), ("100 um (um)", a["um"], 100 * T)]
    table("base shaking units", rows)
    check(rows, 0.01)


def test_axis_from_a_cylinder(admin):
    src = CUBE + "part = part - Pos(0, 0, 10) * Rot(90, 0, 0) * Cylinder(4, 40)\n"
    pick = lambda fs: {"bore": next(f["id"] for f in fs if "cyl" in f["type"].lower())}                            # noqa: E731
    a = [amp(solve(admin, cube(admin, f"Vib Bore {i}", [{"id": "u", "kind": "unbalance", "on": "bore", "magnitude": 1000.0, **ax}], {},
                               src=src, pick=pick))[0]) for i, ax in enumerate(({}, {"axis": [0, 1, 0]}, {"axis": [0, 0, 1]}))]
    print("\nunbalance: axis from the bore, given y, given z:", a)
    assert abs(a[0] / a[1] - 1) < 1e-4 and abs(a[2] / a[1] - 1) > 1e-3


def test_link_with_tilt(admin):
    """Cube B above a clamped cube A with a 10 mm gap: spring at the middle of the gap."""
    slug = new_project(admin, "Vib Tilt")
    v = {n: add_part(admin, slug, n, CUBE) for n in ("low", "high")}
    i1, i2 = add_inst(admin, slug, "low", [0, 0, 0]), add_inst(admin, slug, "high", [0, 0, 30])
    fs = faces_of(admin, v["low"])
    top, bot, side = face(fs, "z", 1), face(fs, "z", -1), face(fs, "x", 1)
    ka, kl, kt = 2000.0, 700.0, 3e5
    vib = {"damping": 0.02, "modes": 6, "fmin": 5, "fmax": 3000, "speeds": [{"name": "s", "min_rpm": 600}],
           "outputs": [{"name": "side", "body": "b2", "face_ids": [side], "version_id": v["high"]}],
           "links": [{"id": "k", "name": "rubber", "a": {"body": "b1", "face_ids": [top], "version_id": v["low"]},
                      "b": {"body": "b2", "face_ids": [bot], "version_id": v["high"]}, "axial": ka, "lateral": kl, "tilt": kt, "basis": "test"}]}
    bodies = [{"id": "b1", "instance": i1, "material": {"key": "S235"}}, {"id": "b2", "instance": i2, "material": {"key": "S235"}}]
    sid = vstudy(admin, slug, "Vib Tilt", bodies, [
        {"id": "w", "kind": "fixed", "body": "b1", "face_ids": [bot], "version_id": v["low"]},
        {"id": "f", "kind": "force", "body": "b2", "face_ids": [side], "version_id": v["high"], "magnitude": 1.0,
         "dir": {"mode": "vector", "vec": [1, 0, 0]}}], vib, size=8)
    summ, _ = solve(admin, sid)
    got = [m["freq"] for m in summ["modes"]]
    ref = {how: freqs(np.diag([kl, kl, ka, kt, kt, z]), [], np.array([0, 0, 15.0])) for how, z in (("tilt about 3 axes", kt), ("no twist", 1e-9))}
    print("\nlink with tilt: computed", got, "theory", ref, summ["warnings"])
    assert min(max(abs(a / b - 1) for a, b in zip(got, r) if b > 1) for r in ref.values()) < 0.01


def test_links_on_one_long_face_act_only_under_each_block(admin):
    """Two small blocks linked (stiff) to the whole top face of a cantilever: a beam with two point masses, not a rigid beam."""
    L, b, h, E, gap = 200.0, 20.0, 8.0, 210000.0, 1.0
    at = (70.0, 160.0)
    slug = new_project(admin, "Vib Rail Seat")
    v = {"beam": add_part(admin, slug, "beam", f"from build123d import *\npart = Box({L}, {b}, {h}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"),
         "blk": add_part(admin, slug, "blk", "from build123d import *\npart = Box(16, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")}
    inst = [add_inst(admin, slug, "beam", [0, 0, 0])] + [add_inst(admin, slug, "blk", [x, 0, h + gap]) for x in at]
    fb, fk = faces_of(admin, v["beam"]), faces_of(admin, v["blk"])
    top, wall, tip, low = face(fb, "z", 1), face(fb, "x", -1), face(fb, "x", 1), face(fk, "z", -1)
    pick = lambda body, f, part: {"body": body, "face_ids": [f], "version_id": v[part]}                             # noqa: E731
    vib = {"damping": 0.02, "modes": 8, "fmin": 5, "fmax": 1500, "speeds": [{"name": "s", "min_rpm": 600}],
           "outputs": [{"name": "tip", **pick("b1", tip, "beam")}],
           "links": [{"id": f"k{i}", "name": f"block {i}", "a": pick("b1", top, "beam"), "b": pick(f"b{i + 2}", low, "blk"),
                      "axial": 1e6, "lateral": 1e6, "tilt": 1e9, "basis": "test"} for i in range(2)]}
    sid = vstudy(admin, slug, "Vib Rail Seat", [{"id": f"b{i + 1}", "instance": x, "material": {"key": "S235"}} for i, x in enumerate(inst)],
                 [{"id": "w", "kind": "fixed", **pick("b1", wall, "beam")},
                  {"id": "f", "kind": "force", "magnitude": 1.0, "dir": {"mode": "vector", "vec": [0, 0, 1]}, **pick("b1", tip, "beam")}], vib, size=8)
    summ, _ = solve(admin, sid)
    got = [m["freq"] for m in summ["modes"]]
    # Euler-Bernoulli beam elements; the beam is rigid over the 16 mm that each block holds, blocks = mass + rotary inertia
    n, l, mb = 400, L / 400, RHO * 16 * 20 * 20
    K, M = np.zeros((2 * n + 2,) * 2), np.zeros((2 * n + 2,) * 2)
    for e in range(n):
        EI = E * b * h ** 3 / 12 * (1e4 if any(abs((e + 0.5) * l - a) < 8 for a in at) else 1)
        s = slice(2 * e, 2 * e + 4)
        K[s, s] += EI / l ** 3 * np.array([[12, 6 * l, -12, 6 * l], [6 * l, 4 * l * l, -6 * l, 2 * l * l],
                                           [-12, -6 * l, 12, -6 * l], [6 * l, 2 * l * l, -6 * l, 4 * l * l]])
        M[s, s] += RHO * b * h * l / 420 * np.array([[156, 22 * l, 54, -13 * l], [22 * l, 4 * l * l, 13 * l, -3 * l * l],
                                                     [54, 13 * l, 156, -22 * l], [-13 * l, -3 * l * l, -22 * l, 4 * l * l]])
    for a in at:
        i = 2 * round(a / l)
        M[i, i] += mb
        M[i + 1, i + 1] += mb * (16 ** 2 + 20 ** 2) / 12 + mb * (10 + gap + h / 2) ** 2
    f1, f2 = np.sqrt(np.sort(np.linalg.eigvals(np.linalg.solve(M[2:, 2:], K[2:, 2:])).real)[:2]) / (2 * math.pi)
    rows = [("bending mode 1 (Hz)", min(got, key=lambda g: abs(g - f1)), f1), ("bending mode 2 (Hz)", min(got, key=lambda g: abs(g - f2)), f2)]
    table("cantilever with two blocks linked to its long top face", rows)
    print("  all modes", got, summ["checks"])
    check(rows, 0.02)


def test_screw_holes_are_filled_but_mass_and_used_faces_stay(admin):
    """A plate with 12 screw holes: the filled mesh is much smaller, has the true mass and the same frequencies as the fine mesh with
    its holes; a hole that is a measuring point stays."""
    slug = new_project(admin, "Vib Holes")
    v = add_part(admin, slug, "plate", "from build123d import *\npart = Box(120, 40, 8, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
                 "for i in range(6):\n    for y in (-12, 12):\n        part -= Pos(15 + 18 * i, y, 4) * Cylinder(2.5, 9)\n")
    inst, f = add_inst(admin, slug, "plate", [0, 0, 0]), faces_of(admin, v)
    hole = min((x for x in f if x["type"] == "CYLINDER"), key=lambda x: -x["center"][0])["id"]
    pick = lambda fid: {"body": "b1", "face_ids": [fid], "version_id": v}                                            # noqa: E731
    got = {}
    for level, size in (("coarse", 7.2), ("fine", 8)):
        vib = {"damping": 0.02, "modes": 6, "fmin": 5, "fmax": 3000, "speeds": [{"name": "s", "min_rpm": 6000}],
               "outputs": [{"name": "tip", **pick(face(f, "x", 1))}, {"name": "hole", **pick(hole)}]}
        bcs = [{"id": "w", "kind": "fixed", **pick(face(f, "x", -1))},
               {"id": "f", "kind": "force", "magnitude": 1.0, "dir": {"mode": "vector", "vec": [0, 0, 1]}, **pick(face(f, "x", 1))}]
        got[level] = solve(admin, vstudy(admin, slug, f"holes {level}", [{"id": "b1", "instance": inst, "material": {"key": "S235"}}],
                                         bcs, vib, size=size, mesh=level))[0]
    c, g = got["coarse"], got["fine"]
    dof = [3 * x["mesh"]["nodes"] for x in (c, g)]
    rows = [("total mass (kg)", c["mass"]["total_kg"], g["mass"]["total_kg"])] + \
        [(f"mode {i + 1} (Hz)", c["modes"][i]["freq"], g["modes"][i]["freq"]) for i in range(4)] + \
        [(f"{n} at speed (um)", c["results"][i]["speeds"][0]["amp_um"], g["results"][i]["speeds"][0]["amp_um"]) for i, n in enumerate(("tip", "hole"))]
    table(f"filled screw holes ({dof[0]} DOF) against the fine mesh with holes ({dof[1]} DOF)", rows)
    assert any("screw holes" in n for n in c.get("notes") or []) and not any("screw holes" in n for n in g.get("notes") or [])
    assert dof[0] < 0.4 * dof[1]
    check(rows[:1], 0.002)
    check(rows[1:], 0.04)
