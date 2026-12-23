"""Contract 20, predicted effects: the small system on the reduced body matrices against real solves of the changed design (stiffer
column, denser arm, heavier attached mass, stiffer feet), below, near and above the main resonance. Limit: 10 % of the change plus
0.5 percentage point."""
from test_sim import needs_solver
from test_sim_assembly import add_inst, add_part, faces_of, new_project
from test_vibration_validation import face, solve, vstudy

pytestmark = needs_solver
E, DENS, ARM, TOOL, FEET = 70000.0, 2.7, 70.0, 0.08, 2e5


def box(x, y, z):
    return f"from build123d import *\npart = Box({x}, {y}, {z}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"


class Machine:
    """A column on flexible feet with an arm on top and a tool (attached mass, unbalance) at the arm's end."""

    def __init__(self, admin):
        self.admin, self.slug = admin, new_project(admin, "Vib Effects")
        self.v = {"column": add_part(admin, self.slug, "column", box(12, 12, 60)),
                  "arm": add_part(admin, self.slug, "arm", box(ARM, 16, 8))}
        self.ic = add_inst(admin, self.slug, "column", [0, 0, 0])
        self.ia = add_inst(admin, self.slug, "arm", [0, 0, 60])
        fc, fa = faces_of(admin, self.v["column"]), faces_of(admin, self.v["arm"])
        self.foot, self.end, self.n = face(fc, "z", -1), face(fa, "x", 1), 0

    def solve(self, rpm, column=1.0, arm=1.0, tool=1.0, feet=1.0):
        self.n += 1
        on = lambda body, f, part: {"body": body, "face_ids": [f], "version_id": self.v[part]}                     # noqa: E731
        mat = lambda e, d: {"key": "custom", "E": e, "nu": 0.33, "density": d, "strength": 200}                     # noqa: E731
        bcs = [{"id": "feet", "kind": "fixed", "name": "feet", "stiffness": [FEET * feet] * 3, **on("b1", self.foot, "column")},
               {"id": "tool", "kind": "mass", "name": "tool", "magnitude": TOOL * tool, **on("b2", self.end, "arm")},
               {"id": "u", "kind": "unbalance", "name": "spin", "magnitude": 20.0, "axis": [0, 1, 0], **on("b2", self.end, "arm")}]
        vib = {"damping": 0.03, "modes": 12, "fmin": 10, "fmax": 1500,
               "speeds": [{"name": f"s{i}", "min_rpm": r} for i, r in enumerate(rpm)],
               "outputs": [{"name": "tool", **on("b2", self.end, "arm")}]}
        sid = vstudy(self.admin, self.slug, f"run {self.n}", [{"id": "b1", "instance": self.ic, "material": mat(E * column, DENS)},
                                                              {"id": "b2", "instance": self.ia, "material": mat(E, DENS * arm)}],
                     bcs, vib, size=6)
        return solve(self.admin, sid)[0]


def test_predicted_effects_match_real_solves(admin, capsys):
    m = Machine(admin)
    first = m.solve([600])
    f1 = first["modes"][0]["freq"]
    rpm = [round(60 * f1 * x) for x in (0.6, 0.97, 1.7)]
    changes = {("body", "b1", "stiffness"): {"column": 1.2}, ("body", "b2", "mass"): {"arm": 1.1},
               ("body", "b2", "attached mass"): {"tool": 1.1}, ("support", "feet", "stiffness"): {"feet": 1.2}}
    solved = {k: m.solve(rpm, **mod) for k, mod in changes.items()}
    bad, rows = [], []
    for i, (r, where) in enumerate(zip(rpm, ("below", "near", "above"))):
        base = m.solve([r])
        assert base["checks"]["effect_residual_pct"] < 0.5, base["checks"]
        assert base["regime"] == ("stiffness", "resonance", "mass")[i], base["regime_note"]
        value = base["results"][0]["speeds"][0]["amp_um"]
        assert abs(base["effects"]["value"] / value - 1) < 1e-3, (base["effects"]["value"], value)
        got = {(x["kind"], x["id"], x["change"]): x["effect"] for x in base["effects"]["items"]}
        for key, s in solved.items():
            real = (s["results"][0]["speeds"][i]["amp_um"] / value - 1) * 100
            rows.append(f"  {where:5s} {r / 60:6.1f} Hz  {key[1]:4s} {key[2]:13s} predicted {got[key]:+8.2f}%  solved {real:+8.2f}%  "
                        f"off {abs(got[key] - real):5.2f}")
            if abs(got[key] - real) > 0.1 * abs(real) + 0.5:
                bad.append(rows[-1])
        rows.append(f"  {where}: regime {base['regime']}: {base['regime_note']}")
    with capsys.disabled():
        print(f"\nVALIDATION predicted effects against real solves (first resonance {f1:.1f} Hz)\n" + "\n".join(rows))
    assert not bad, "\n".join(bad)


def test_guessed_stiffness_range_matches_real_solves(admin, capsys):
    """The judged value with a guessed support stiffness 40 % lower and 60 % higher, against real solves of those supports."""
    m, soft, bad, rows = Machine(admin), 0.02, [], []
    f1 = m.solve([600], feet=soft)["modes"][0]["freq"]
    rpm = [round(60 * f1 * x) for x in (0.6, 0.97, 1.7)]
    real = {f: m.solve(rpm, feet=soft * f) for f in (0.6, 1.6)}
    for i, r in enumerate(rpm):
        s = m.solve([r], feet=soft)
        value = s["results"][0]["speeds"][0]["amp_um"]
        assert {x["factor"] for x in s["effects"]["guess"]} == {0.6, 1.6} and "feet" in s["effects"]["guess"][0]["label"], s["effects"]
        for x in s["effects"]["guess"]:
            true = real[x["factor"]]["results"][0]["speeds"][i]["amp_um"]
            rows.append(f"  {r / 60:6.1f} Hz  feet x{x['factor']}: now {value:8.4g} um, predicted {x['value']:8.4g}, solved {true:8.4g}, off {(x['value'] / true - 1) * 100:+.2f}%")
            if abs(x["value"] - true) > 0.1 * abs(true - value) + 0.01 * value:
                bad.append(rows[-1])
    with capsys.disabled():
        print("\nVALIDATION guessed stiffness lower and higher against real solves\n" + "\n".join(rows))
    assert not bad, "\n".join(bad)


def test_a_check_solve_equals_a_run_with_the_changed_stiffness(admin, appmod):
    """The improvement loop's check (same mesh, guessed stiffness scaled in the snapshot) against a normal run set up that way."""
    from server.sim import improve, routes
    m, soft = Machine(admin), 0.02
    want = m.solve([600], feet=soft * 0.6)["results"][0]["speeds"][0]["amp_um"]
    m.solve([600], feet=soft)
    sid = admin.get(f"/api/projects/{m.slug}/sims").json()
    sid = max(x["id"] for x in (sid if isinstance(sid, list) else sid["studies"]))
    job = {"phase": "", "cancelled": False}
    n = improve._solve(appmod, job, sid, "vibration")[0]                               # as the loop does: the mesh stays with the run
    runs = lambda: [r["n"] for r in admin.get(f"/api/sims/{sid}/runs").json()]                                       # noqa: E731
    before = runs()
    s = improve._solve(appmod, job, sid, "vibration", (n, [["support", "feet", "stiffness"]], 0.6))[2]
    got = s["results"][0]["speeds"][0]["amp_um"]
    assert abs(got / want - 1) < 1e-4, (got, want)
    assert runs() == before                                                            # a check does not stay in the list
