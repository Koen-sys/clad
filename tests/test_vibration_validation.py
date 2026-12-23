"""Contract 20 section 10: the whole vibration pipeline (gmsh -> CalculiX -> superposition) against closed-form solutions and
against CalculiX *STEADY STATE DYNAMICS. Limits: 1% single mass, 3% cantilever displacement, 6% stress. Every figure is printed."""
import json
import math

import numpy as np
import pytest

from test_sim import build, needs_solver
from test_sim_assembly import add_inst, add_part, block, faces_of, new_project, run, two_blocks
from test_sim_mates import mate

pytestmark = needs_solver
E, RHO = 210000.0, 7.85e-9
ZETA = 0.02


def face(faces, axis, sign, at=None):
    """The planar face with normal sign*axis (at the given coordinate, else the outermost)."""
    k = "xyz".index(axis)
    fs = [f for f in faces if f.get("normal") and f["normal"][k] * sign > 0.9 and (at is None or abs(f["center"][k] - at) < 1e-6)]
    return max(fs, key=lambda f: f["center"][k] * sign)["id"]


def vstudy(admin, slug, name, bodies, bcs, vib, size=None, mesh="coarse", extra=None):
    r = admin.post(f"/api/projects/{slug}/sims", json={"name": name, "type": "vibration", "config": {"bodies": bodies}})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    r = admin.patch(f"/api/sims/{sid}", json={"bcs": bcs, "vib": vib, "mesh": {"level": mesh, "size": size}, **(extra or {})})
    assert r.status_code == 200, r.text
    return sid


def solve(admin, sid):
    res = run(admin, sid)
    curves = admin.get(f"/api/sims/{sid}/runs/{res['n']}/vib").json()
    return res["summary"], curves


def table(title, rows):
    print(f"\nVALIDATION {title}")
    for name, got, want in rows:
        print(f"  {name:44s} computed {got:12.6g}  theory {want:12.6g}  error {(got / want - 1) * 100:+7.3f}%")


def check(rows, rel):
    for name, got, want in rows:
        assert got == pytest.approx(want, rel=rel), name


def speeds(freqs):
    return [{"name": n, "min_rpm": 60 * f} for n, f in freqs]


def at_speed(summ, name, curve=0):
    return next(r for r in summ["results"][curve]["speeds"] if r["speed"] == name)


# ---------------------------------------------------------------------- single mass on a spring
K, MASS_KG = 1000.0, 0.5
M = RHO * 20 ** 3 + MASS_KG * 1e-3                       # tonne: the 20 mm cube and the attached mass
FN = math.sqrt(K / M) / (2 * math.pi)


def sdof(r, z=ZETA):
    return 1 / math.sqrt((1 - r * r) ** 2 + (2 * z * r) ** 2)


def transmit(r, z=ZETA):
    return math.sqrt(1 + (2 * z * r) ** 2) * sdof(r, z)


def cube_study(admin, name, load_bcs, base=None):
    slug = new_project(admin, name)
    v = build(admin, slug, "from build123d import *\npart = Box(20, 20, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
    fs = faces_of(admin, v)
    top, bot = face(fs, "z", 1), face(fs, "z", -1)
    ids = {"top": top, "bottom": bot}
    bcs = [{"id": "feet", "kind": "fixed", "name": "feet", "face_ids": [bot], "version_id": v, "stiffness": [1e8, 1e8, K]},
           {"id": "pay", "kind": "mass", "name": "payload", "face_ids": [top], "version_id": v, "magnitude": MASS_KG}]
    bcs += [{**b, "face_ids": [ids[b.pop("on")]], "version_id": v} for b in load_bcs]
    vib = {"damping": ZETA, "modes": 6, "fmin": 20, "fmax": 600, "base": base,
           "speeds": speeds([("r05", 0.5 * FN), ("r1", FN), ("r2", 2 * FN)]),
           "outputs": [{"name": "top", "body": "b1", "face_ids": [top], "version_id": v}]}
    return vstudy(admin, slug, name, [{"part": slug, "material": {"key": "S235"}}], bcs, vib, size=8)


def test_single_mass_force(admin):
    P = 10.0
    sid = cube_study(admin, "Vib SDOF Force", [{"id": "f", "kind": "force", "on": "top", "magnitude": P,
                                                "dir": {"mode": "vector", "vec": [0, 0, -1]}}])
    summ, cur = solve(admin, sid)
    x0 = P / K * 1000
    main = summ["results"][0]
    mode = summ["modes"][main["peak"]["mode"] - 1]
    rows = [("natural frequency (Hz)", mode["freq"], FN), ("peak frequency (Hz)", main["peak"]["freq"], FN * math.sqrt(1 - 2 * ZETA ** 2)),
            ("peak amplitude (um), static x 1/(2z)", main["peak"]["amp_um"], x0 / (2 * ZETA))]
    rows += [(f"amplitude at {r:g} x resonance (um)", at_speed(summ, n)["amp_um"], x0 * sdof(r)) for n, r in
             (("r05", 0.5), ("r1", 1.0), ("r2", 2.0))]
    rows.append(("velocity at resonance (mm/s RMS)", at_speed(summ, "r1")["velocity_mm_s"], 2 * math.pi * FN * x0 * sdof(1) / 1000 / 2 ** .5))
    table("single mass on a spring, force", rows)
    print("  residuals", summ["checks"], "modes", [m["freq"] for m in summ["modes"]])
    check(rows, 0.01)
    assert max(summ["checks"].values()) < 0.5
    assert summ["mass"]["total_kg"] == pytest.approx(M * 1000, rel=1e-3)
    assert len(cur["freq"]) == len(cur["curves"][0]["amp_um"]) and cur["frames"]
    n = summ["mesh"]
    lay = admin.get(f"/api/sims/{sid}/runs/1/results").json()["layout"]
    assert len(admin.get(f"/api/sims/{sid}/runs/1/vib.bin").content) == lay["frames"] * lay["vertices"] * 7 * 4
    assert len(admin.get(f"/api/sims/{sid}/runs/1/modes").content) == lay["modes"] * lay["vertices"] * 3 * 4
    assert n["nodes"] > 0


def test_single_mass_unbalance(admin):
    U = 100.0                                                        # g mm; on the sprung face, rotating in the x-z plane
    sid = cube_study(admin, "Vib SDOF Unbalance", [{"id": "u", "kind": "unbalance", "on": "bottom", "magnitude": U,
                                                    "axis": [0, 1, 0]}])
    summ, _ = solve(admin, sid)
    me = U * 1e-6
    rows = [(f"amplitude at {r:g} x resonance (um)", at_speed(summ, n)["amp_um"], me / M * r * r * sdof(r) * 1000) for n, r in
            (("r05", 0.5), ("r1", 1.0), ("r2", 2.0))]
    table("single mass on a spring, unbalance", rows)
    check(rows, 0.01)


def test_single_mass_base_shaking(admin):
    sid = cube_study(admin, "Vib SDOF Base", [], base={"axis": "z", "value": 1.0, "unit": "g"})
    summ, _ = solve(admin, sid)
    rows = []
    for n, r in (("r05", 0.5), ("r1", 1.0), ("r2", 2.0)):
        row = at_speed(summ, n)
        xb = 9810 / (2 * math.pi * r * FN) ** 2 * 1000
        rows += [(f"transmissibility at {r:g} x resonance", row["transmissibility"], transmit(r)),
                 (f"absolute amplitude at {r:g} x resonance (um)", row["amp_um"], xb * transmit(r))]
    table("single mass on a spring, shaking base", rows)
    check(rows, 0.01)


# ---------------------------------------------------------------------- cantilever
L, H, P = 80.0, 5.0, 1.0
EI, RA = E * H ** 4 / 12, RHO * H * H
BL = np.array([1.875104, 4.694091, 7.854757, 10.995541, 14.137168, 17.278760])
WN = (BL / L) ** 2 * math.sqrt(EI / RA)
F1 = WN[0] / (2 * math.pi)
XS = np.linspace(0, L, 4001)


def shapes():
    """phi_k(x) and phi_k''(x), normalised to int phi^2 = L."""
    out = []
    for bl in BL:
        b = bl / L
        s = (math.cosh(bl) + math.cos(bl)) / (math.sinh(bl) + math.sin(bl))
        phi = np.cosh(b * XS) - np.cos(b * XS) - s * (np.sinh(b * XS) - np.sin(b * XS))
        d2 = b * b * (np.cosh(b * XS) + np.cos(b * XS) - s * (np.sinh(b * XS) + np.sin(b * XS)))
        out.append((phi, d2))
    return np.array([p for p, _ in out]), np.array([d for _, d in out])


PHI, D2 = shapes()


def beam(f, gamma, static):
    """Modal sum with static correction: gamma_k = modal force / modal mass, static = static value of the same quantity."""
    def at(shape):
        W = 2 * math.pi * f
        d = WN ** 2 - W ** 2 + 2j * ZETA * WN * W
        return (shape * gamma / d).sum() + static - (shape * gamma / WN ** 2).sum()
    return at


def tip_force(f):
    return abs(beam(f, P * PHI[:, -1] / (RA * L), P * L ** 3 / (3 * EI))(PHI[:, -1]))


def stress(f, x):
    i = int(round(x / L * (len(XS) - 1)))
    return abs(beam(f, P * PHI[:, -1] / (RA * L), P * (L - x) / EI)(D2[:, i])) * E * H / 2


def cantilever(admin, name, load=True, base=None):
    slug = new_project(admin, name)
    v = build(admin, slug, block(L, H))
    fs = faces_of(admin, v)
    fix, tip = face(fs, "x", -1), face(fs, "x", 1)
    bcs = [{"id": "w", "kind": "fixed", "name": "wall", "face_ids": [fix], "version_id": v}]
    if load:
        bcs.append({"id": "f", "kind": "force", "name": "tip", "face_ids": [tip], "version_id": v, "magnitude": P,
                    "dir": {"mode": "vector", "vec": [0, 0, -1]}})
    vib = {"damping": ZETA, "modes": 10, "fmin": 50, "fmax": 1500, "base": base,
           "speeds": speeds([("r05", 0.5 * F1), ("r1", F1), ("r2", 2 * F1)]),
           "outputs": [{"name": "tip", "body": "b1", "face_ids": [tip], "version_id": v}]}
    return vstudy(admin, slug, name, [{"part": slug, "material": {"key": "S235"}}], bcs, vib, size=2.5)


@pytest.fixture(scope="module")
def forced(admin):
    sid = cantilever(admin, "Vib Cantilever")
    return (sid, *solve(admin, sid))


def test_cantilever_tip_and_root_stress(admin, forced):
    sid, summ, cur = forced
    main = summ["results"][0]
    rows = [("first natural frequency (Hz)", summ["modes"][0]["freq"], F1),
            ("peak amplitude (um)", main["peak"]["amp_um"], max(tip_force(f) for f in F1 * np.linspace(.98, 1.02, 401)) * 1000)]
    rows += [(f"tip at {r:g} x f1 (um)", at_speed(summ, n)["amp_um"], tip_force(r * F1) * 1000) for n, r in
             (("r05", 0.5), ("r1", 1.0), ("r2", 2.0))]
    table("cantilever, tip force", rows)
    check(rows, 0.03)
    # the surface file holds the response at the worst running speed (= resonance)
    lay = admin.get(f"/api/sims/{sid}/runs/1/results").json()["layout"]
    V = lay["vertices"]
    arr = np.frombuffer(admin.get(f"/api/sims/{sid}/runs/1/surface").content, "<f4", V * 8)
    pos, vm = arr[:V * 3].reshape(-1, 3), arr[V * 6:V * 7]
    f = summ["worst"]["freq"]
    srows = []
    for x in (10.0, 20.0, 40.0):
        sel = (np.abs(pos[:, 0] - x) < 1.3) & (np.abs(pos[:, 2] - H) < 1e-3)
        got = float(np.mean(vm[sel] / [stress(f, px) for px in pos[sel, 0]])) * stress(f, x)
        srows.append((f"bending stress at x = {x:g} mm at resonance (MPa)", got, stress(f, x)))
    srows.append(("root stress at resonance, peak (MPa)", summ["stress"]["peak"]["value"], stress(main["peak"]["freq"], 0.0)))
    table("cantilever stress at resonance", srows)
    print("  residuals", summ["checks"], "safety factor", summ["safety_factor"])
    check(srows, 0.06)
    assert max(summ["checks"].values()) < 1


def test_cantilever_base_excitation(admin):
    sid = cantilever(admin, "Vib Cantilever Base", load=False, base={"axis": "z", "value": 1.0, "unit": "g"})
    summ, _ = solve(admin, sid)
    a = 9810.0
    gamma = -a * np.trapezoid(PHI, XS, axis=1) / L
    rows = []
    for n, r in (("r05", 0.5), ("r1", 1.0), ("r2", 2.0)):
        W = 2 * math.pi * r * F1
        rel = beam(r * F1, gamma, -RA * a * L ** 4 / (8 * EI))(PHI[:, -1])
        rows.append((f"absolute tip at {r:g} x f1 (um)", at_speed(summ, n)["amp_um"], abs(rel - a / W ** 2) * 1000))
        rows.append((f"transmissibility at {r:g} x f1", at_speed(summ, n)["transmissibility"], abs(rel - a / W ** 2) / (a / W ** 2)))
    table("cantilever, shaking base", rows)
    check(rows, 0.03)


# ---------------------------------------------------------------------- two masses with a link
def test_two_masses_with_a_link(admin):
    slug = new_project(admin, "Vib Two Mass")
    v = add_part(admin, slug, "cube", "from build123d import *\npart = Box(10, 10, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))\n")
    ia, ib = add_inst(admin, slug, "cube", (0, 0, 0), "A"), add_inst(admin, slug, "cube", (0, 0, 30), "B")
    fs = faces_of(admin, v)
    top, bot, side = face(fs, "z", 1), face(fs, "z", -1), face(fs, "x", 1)
    k1, k2, P = 2000.0, 1000.0, 10.0
    m1, m2 = RHO * 1000 + 0.2e-3, RHO * 1000 + 0.1e-3
    w2 = np.sort(np.linalg.eigvals(np.array([[(k1 + k2) / m1, -k2 / m1], [-k2 / m2, k2 / m2]])).real)
    f = np.sqrt(w2) / (2 * math.pi)
    bcs = [{"id": "feet", "kind": "fixed", "name": "feet", "body": "b1", "face_ids": [bot], "version_id": v, "stiffness": [1e7, 1e7, k1]},
           {"id": "ma", "kind": "mass", "name": "mass A", "body": "b1", "face_ids": [side], "version_id": v, "magnitude": 0.2,
            "cog": [0, 0, 5]},
           {"id": "mb", "kind": "mass", "name": "mass B", "body": "b2", "face_ids": [top], "version_id": v, "magnitude": 0.1},
           {"id": "f", "kind": "force", "name": "push", "body": "b2", "face_ids": [top], "version_id": v, "magnitude": P,
            "dir": {"mode": "vector", "vec": [0, 0, -1]}}]
    vib = {"damping": ZETA, "modes": 16, "fmin": 20, "fmax": 1000, "speeds": speeds([("between", float(f[0] + f[1]) / 2)]),
           "outputs": [{"name": "A", "body": "b1", "face_ids": [top], "version_id": v},
                       {"name": "B", "body": "b2", "face_ids": [top], "version_id": v}],
           "links": [{"name": "spring", "a": {"body": "b1", "face_ids": [top], "version_id": v},
                      "b": {"body": "b2", "face_ids": [bot], "version_id": v}, "axial": k2, "lateral": 1e6, "tilt": 1e8}]}
    sid = vstudy(admin, slug, "two", [{"instance": i, "material": {"key": "S235"}} for i in (ia, ib)], bcs, vib, size=5)
    summ, cur = solve(admin, sid)
    z = sorted(m["freq"] for m in summ["modes"] if m["excited"])
    W = 2 * math.pi * float(f[0] + f[1]) / 2
    Kc = np.array([[k1 + k2, -k2], [-k2, k2]])
    Mm = np.diag([m1, m2])
    # modal damping: the same ratio on both modes
    vals, vec = np.linalg.eigh(np.diag([m1 ** -.5, m2 ** -.5]) @ Kc @ np.diag([m1 ** -.5, m2 ** -.5]))
    phi = np.diag(np.diag(Mm) ** -.5) @ vec
    x = sum(phi[:, i] * phi[1, i] * P / (vals[i] - W * W + 2j * ZETA * math.sqrt(vals[i]) * W) for i in range(2))
    rows = [("mode 1 (Hz)", z[0], float(f[0])), ("mode 2 (Hz)", z[1], float(f[1])),
            ("amplitude of A between the modes (um)", at_speed(summ, "between", 0)["amp_um"], abs(x[0]) * 1000),
            ("amplitude of B between the modes (um)", at_speed(summ, "between", 1)["amp_um"], abs(x[1]) * 1000)]
    table("two masses with a link", rows)
    print("  residuals", summ["checks"])
    check(rows, 0.01)
    assert max(summ["checks"].values()) < 1


# ---------------------------------------------------------------------- a sliding joint with drive stiffness
def test_sliding_joint_with_drive_stiffness(admin, service):
    ctx = two_blocks(admin, "Vib Slider")
    mf = mate(service, ctx, "slider")
    k, P, z = 500.0, 5.0, 0.03
    m = RHO * 30 * 16 + 0.2e-3
    # in series with the drive: the two steel blocks (E A / L each), too little to matter for damping but not for 1% accuracy
    ke = 1 / (1 / k + 2 * 30 / (E * 16))
    zz = z * ke / k + 0.003 * (1 - ke / k)                 # strain energy share: spring 0.03, steel 0.003
    fn = math.sqrt(ke / m) / (2 * math.pi)
    bcs = [{"id": "w", "kind": "fixed", "name": "wall", "body": "b1", "face_ids": [ctx["wallA"]], "version_id": ctx["va"]},
           {"id": "m", "kind": "mass", "name": "carriage", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"], "magnitude": 0.2},
           {"id": "f", "kind": "force", "name": "drive", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"], "magnitude": P,
            "dir": {"mode": "vector", "vec": [1, 0, 0]}}]
    vib = {"modes": 6, "fmin": 20, "fmax": 1000, "joints": {str(mf): {"drive": k, "damping": z, "basis": "test"}},
           "speeds": speeds([("half", 0.5 * fn), ("res", fn)]),
           "outputs": [{"name": "end", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"]}]}
    sid = vstudy(admin, ctx["slug"], "slide", [{"instance": i, "material": {"key": "S235"}} for i in (ctx["ia"], ctx["ib"])], bcs, vib)
    summ, _ = solve(admin, sid)
    mode = summ["results"][0]["peak"]["mode"]
    rows = [("natural frequency (Hz)", summ["modes"][mode - 1]["freq"], fn),
            ("damping of that mode (spring energy)", summ["modes"][mode - 1]["damping"], zz),
            ("amplitude at 0.5 x resonance (um)", at_speed(summ, "half")["amp_um"], P / ke * sdof(0.5, zz) * 1000),
            ("amplitude at resonance (um)", at_speed(summ, "res")["amp_um"], P / ke * sdof(1, zz) * 1000)]
    table("sliding joint with drive stiffness", rows)
    print("  residuals", summ["checks"], "weak spots", summ["weak_spots"]["strain"][0])
    check(rows, 0.01)
    assert summ["weak_spots"]["strain"][0]["kind"] == "joint" and summ["weak_spots"]["strain"][0]["share"] > 0.95
    assert not any("counts as locked" in w for w in summ["warnings"])


# ---------------------------------------------------------------------- against CalculiX itself
def test_own_response_against_ccx_steady_state_dynamics(admin, appmod, forced, tmp_path):
    from server.sim import vibdeck, vibpost
    from server.sim.solvers.ccx import CcxSolver
    sid, summ, _ = forced
    s = admin.get(f"/api/sims/{sid}").json()
    with appmod.db() as con:
        snap = json.loads(con.execute("SELECT snapshot FROM sim_runs WHERE study_id=? AND n=1", (sid,)).fetchone()["snapshot"])
    npz = next((appmod.DATA / "projects" / str(s["project_id"]) / "sims" / str(sid) / "meshcache").glob("*/mesh.npz"))
    arr = np.load(npz)
    mesh = {k: arr[k] for k in arr.files}
    solver = CcxSolver()
    fields = solver.vibration(tmp_path, mesh, snap, log=lambda *_: None)
    md = vibpost.Model(mesh, fields, snap)
    ids, w = vibdeck.Faces(mesh).weights(0, snap["vib"]["outputs"][0]["faces"], "tip")
    nm = len(md.fn)
    deck = (tmp_path / "job.inp").read_text().split("*STEP")[0]
    F = fields["cases"][0]["F"] * fields["cases"][0]["amp"].real
    lo, hi = 0.5 * md.fn[0], 2.0 * md.fn[0]
    deck += "\n".join(["*STEP", "*FREQUENCY, STORAGE=YES", str(nm), "*END STEP", "*STEP", "*STEADY STATE DYNAMICS", f"{lo:.8g},{hi:.8g},5,1.",
                       "*MODAL DAMPING", f"1,{nm},{ZETA}", "*CLOAD"]
                      + [f"{n + 1}, {d + 1}, {F[n, d]:.7E}" for n, d in zip(*np.nonzero(F))] + ["*NODE FILE", "U", "*END STEP"]) + "\n"
    ssd = tmp_path / "ssd"
    ssd.mkdir()
    (ssd / "job.inp").write_text(deck)
    solver._run(ssd, None, 300, 2048, lambda *_: None)
    blocks, cur, freq = {}, None, None
    for line in (ssd / "job.frd").read_text().splitlines():
        if line.startswith("  100C"):
            freq = float(line[12:24])
        elif line.startswith(" -4"):
            name = line[5:13].strip()
            cur = blocks.setdefault(freq, {}).setdefault(name, np.zeros((len(mesh["nodes"]), 3))) if name in ("DISP", "DISPI") else None
        elif line.startswith(" -3"):
            cur = None
        elif cur is not None and line.startswith(" -1"):
            cur[int(line[3:13]) - 1] = [float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)]
    fr = np.array([f for f, b in sorted(blocks.items()) if "DISPI" in b])
    ref = np.array([w @ (blocks[f]["DISP"] + 1j * blocks[f]["DISPI"])[ids] for f in fr])
    phi = np.einsum("mnc,n->mc", md.phi[:, ids], w)
    stat = np.einsum("mnc,n->mc", md.static_u[:, ids], w)
    own = vibpost.respond(fr, md.fn, md.zeta, md.gamma, md.coef(fr), phi)
    corr = vibpost.respond(fr, md.fn, md.zeta, md.gamma, md.coef(fr), phi, stat)
    print("\nVALIDATION own superposition against ccx *STEADY STATE DYNAMICS (tip, z)")
    for f, a, b, c in zip(fr, ref[:, 2], own[:, 2], corr[:, 2]):
        print(f"  {f:8.2f} Hz  ccx {abs(a) * 1000:10.5f} um  own {abs(b) * 1000:10.5f} um ({abs(b - a) / abs(a) * 100:.4f}%)  "
              f"with static correction {abs(c) * 1000:10.5f} um")
    assert len(fr) >= 5
    assert np.abs(own[:, 2] - ref[:, 2]).max() / np.abs(ref[:, 2]).max() < 0.01
    assert (np.abs(own[:, 2] - ref[:, 2]) / np.abs(ref[:, 2])).max() < 0.01
