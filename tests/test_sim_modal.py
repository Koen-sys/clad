"""Contract 12, step 3: modal analysis (CalculiX *FREQUENCY) against beam theory, free-free, assemblies."""
import math

import pytest

from test_sim import build, needs_solver, wait_run
from test_sim_assembly import add_inst, add_part, block, end_face, faces_of, make_study, new_project, run, two_blocks

pytestmark = needs_solver
E, RHO = 210000.0, 7.85e-9            # MPa, tonne/mm3 (steel S235)


def beam_study(admin, name, L=60.0, h=4.0, fixed=True, modes=6, mesh="medium"):
    slug = new_project(admin, name)
    v = build(admin, slug, block(L, h))
    faces = faces_of(admin, v)
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": name, "type": "modal"}).json()["id"]
    bcs = [{"id": "f", "kind": "fixed", "face_ids": [end_face(faces, 0)], "version_id": v}] if fixed else []
    r = admin.patch(f"/api/sims/{sid}", json={"bodies": [{"part": slug, "material": {"key": "S235"}}], "bcs": bcs,
                                              "modal": {"modes": modes}, "mesh": {"level": mesh, "size": None}})
    assert r.status_code == 200, r.text
    return slug, sid


def euler_beam(L, h, beta_l):
    I, A = h ** 4 / 12, h * h
    return beta_l ** 2 / (2 * math.pi * L ** 2) * math.sqrt(E * I / (RHO * A))


def test_cantilever_first_bending_frequency(admin):
    L, h = 60.0, 4.0
    slug, sid = beam_study(admin, "Modal Cantilever", L, h)
    res = run(admin, sid)
    summ = res["summary"]
    f = [m["freq"] for m in summ["modes"]]
    exact = euler_beam(L, h, 1.875104)
    print(f"\nVALIDATION cantilever mode 1: {f[0]:.2f} Hz vs Euler-Bernoulli {exact:.2f} Hz ({(f[0] / exact - 1) * 100:+.2f}%); "
          f"modes {[round(x, 1) for x in f]}")
    assert summ["type"] == "modal" and len(f) == 6 and summ["rigid_modes_skipped"] == 0 and not summ["free_free"]
    assert f[0] == pytest.approx(exact, rel=0.03)
    assert f[1] == pytest.approx(exact, rel=0.03)                  # square section: two bending planes
    assert f[2] == pytest.approx(euler_beam(L, h, 4.694091), rel=0.05)
    assert all(b > a - 1e-6 for a, b in zip(f, f[1:]))
    assert summ["eff_mass_cumulative"] and summ["eff_mass_cumulative"][1] > 0.5
    lay = admin.get(f"/api/sims/{sid}/runs/{res['n']}/results").json()["layout"]
    raw = admin.get(f"/api/sims/{sid}/runs/{res['n']}/modes").content
    assert lay["modes"] == 6 and len(raw) == 6 * lay["vertices"] * 3 * 4
    assert admin.get(f"/api/sims/{sid}/runs/{res['n']}/surface").status_code == 200


def test_free_free_beam_has_six_rigid_modes(admin):
    L, h = 60.0, 4.0
    slug, sid = beam_study(admin, "Modal FreeFree", L, h, fixed=False, modes=4)
    summ = run(admin, sid)["summary"]
    exact = euler_beam(L, h, 4.730041)
    f = [m["freq"] for m in summ["modes"]]
    print(f"\nVALIDATION free-free: {summ['rigid_modes_skipped']} rigid modes at {summ['rigid_freqs']} Hz, first bending {f[0]:.1f} Hz "
          f"vs {exact:.1f} Hz ({(f[0] / exact - 1) * 100:+.2f}%)")
    assert summ["free_free"] and summ["rigid_modes_skipped"] == 6 and "rigid" in summ["rigid_note"]
    assert max(summ["rigid_freqs"]) < 0.5 and len(f) == 4
    assert f[0] == pytest.approx(exact, rel=0.03)


def test_modal_assembly_of_two_bonded_parts(admin):
    ctx = two_blocks(admin, "Modal Assembly", 30.0, 30.0)
    sid = make_study(admin, ctx, kind="modal", mesh="medium", extra={"modal": {"modes": 4}})
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["type"] == "modal" and not s["floating"]
    summ = run(admin, sid)["summary"]
    exact = euler_beam(60.0, 4.0, 1.875104)
    print(f"\nVALIDATION modal assembly: two bonded 30 mm blocks {summ['modes'][0]['freq']:.2f} Hz vs one 60 mm beam {exact:.2f} Hz")
    assert summ["modes"][0]["freq"] == pytest.approx(exact, rel=0.03)
    assert len(summ["bodies"]) == 2


def test_modal_ignores_loads_and_validates_settings(admin):
    ctx = two_blocks(admin, "Modal Loads")
    sid = make_study(admin, ctx, kind="static", mesh="coarse")
    r = admin.patch(f"/api/sims/{sid}", json={"type": "modal", "modal": {"modes": 3}})
    assert r.status_code == 200 and r.json()["type"] == "modal"
    summ = run(admin, sid)["summary"]                 # the Pull load is ignored
    assert len(summ["modes"]) == 3
    for bad in ({"modes": 0}, {"modes": 21}, {"modes": 4, "fmin": 500, "fmax": 100}):
        assert admin.patch(f"/api/sims/{sid}", json={"modal": bad}).status_code == 400, bad
    assert admin.patch(f"/api/sims/{sid}", json={"type": "thermal"}).status_code == 400
