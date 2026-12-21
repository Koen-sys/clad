"""Contract 11 validation: the whole pipeline (gmsh mesh -> CalculiX -> post-processing) against closed-form solutions.
Medium mesh, steel S235 (E = 210000 MPa, nu = 0.3)."""
import numpy as np
import pytest

from test_sim import build, needs_solver, wait_run

E, NU = 210000.0, 0.3
pytestmark = needs_solver


def study(admin, name, src, fixed_pick, load, material="S235", gravity=None, size=None):
    slug = admin.post("/api/projects", json={"name": name}).json()["slug"]
    vid = build(admin, slug, src)
    faces = admin.get(f"/api/versions/{vid}/mesh").json()["faces"]
    pick = lambda f: [x["id"] for x in faces if f(x)][0]                                # noqa: E731
    fix = pick(fixed_pick)
    bcs = [{"id": "f", "kind": "fixed", "face_ids": [fix], "version_id": vid}]
    if load:
        bcs.append({"id": "l", "kind": load["kind"], "face_ids": [pick(load["face"])], "version_id": vid,
                    "magnitude": load["magnitude"], **({"dir": load["dir"]} if "dir" in load else {})})
    sid = admin.post(f"/api/projects/{slug}/sims", json={"name": name}).json()["id"]
    r = admin.patch(f"/api/sims/{sid}", json={"bodies": [{"part": slug, "version": "latest", "material": {"key": material}}],
                                              "bcs": bcs, "gravity": gravity or {"on": False, "dir": [0, 0, -1]},
                                              "mesh": {"level": "medium", "size": size}})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 202, r.text
    run = wait_run(admin, sid, r.json()["n"], timeout=180)
    assert run["status"] == "done", run
    res = admin.get(f"/api/sims/{sid}/runs/{run['n']}/surface").content
    lay = admin.get(f"/api/sims/{sid}/runs/{run['n']}/results").json()["layout"]
    V = lay["vertices"]
    arr = np.frombuffer(res, dtype="<f4", count=V * 3 * 2 + V * 2)
    pos, disp = arr[:V * 3].reshape(-1, 3), arr[V * 3:V * 6].reshape(-1, 3)
    vm, um = arr[V * 6:V * 7], arr[V * 7:V * 8]
    return run["summary"], pos, disp, vm, um


def at_x(face, x0, tol=1e-6):
    return abs(face["center"][0] - x0) < tol and abs(face["normal"][0]) > 0.9


def test_cantilever_tip_load_vs_beam_theory(admin):
    L, h, P = 80.0, 5.0, 100.0
    src = f"from build123d import *\npart = Box({L}, {h}, {h}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
    summ, pos, disp, vm, um = study(admin, "Val Cantilever", src, lambda f: at_x(f, 0), dict(
        kind="force", face=lambda f: at_x(f, L), magnitude=P, dir={"mode": "vector", "vec": [0, 0, -1]}))
    I = h ** 4 / 12
    tip = P * L ** 3 / (3 * E * I)
    print(f"\nVALIDATION cantilever: tip {summ['max_disp']['value']:.5f} mm vs PL^3/3EI {tip:.5f} mm; "
          f"root stress {summ['max_vm']['value']:.2f} vs {P * L * (h / 2) / I:.2f} MPa")
    # shear deformation adds ~0.3% (Timoshenko); the closed form to compare with is Euler-Bernoulli
    assert summ["max_disp"]["value"] == pytest.approx(tip, rel=0.05)
    assert disp[:, 2].min() == pytest.approx(-tip, rel=0.05)
    # bending stress on the top/bottom faces, one beam height away from the support (past the clamped end's local effect)
    for x in (10.0, 20.0, 40.0):
        sel = (np.abs(pos[:, 0] - x) < 0.6) & (np.abs(pos[:, 2] - h) < 1e-3)
        assert sel.sum() > 2
        expect = P * (L - x) * (h / 2) / I
        assert vm[sel].mean() == pytest.approx(expect, rel=0.06), x
    # root: the peak over the surface is the bending stress at the support (and a little local overshoot at the corners)
    root = P * L * (h / 2) / I
    assert summ["max_vm"]["value"] == pytest.approx(root, rel=0.05)
    assert summ["reaction"]["sum"][2] == pytest.approx(P, rel=1e-3) and summ["reaction"]["error_pct"] < 0.2
    assert summ["safety_factor"] == pytest.approx(235 / summ["max_vm"]["value"], rel=0.01)


def test_plate_in_tension(admin):
    L, w, t, P = 100.0, 40.0, 4.0, 8000.0
    src = f"from build123d import *\npart = Box({L}, {w}, {t}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
    summ, pos, disp, vm, um = study(admin, "Val Plate", src, lambda f: at_x(f, 0), dict(
        kind="force", face=lambda f: at_x(f, L), magnitude=P, dir={"mode": "normal_out"}))
    sigma = P / (w * t)
    mid = (pos[:, 0] > 35) & (pos[:, 0] < 65)
    print(f"VALIDATION plate: sigma {vm[mid].mean():.3f} vs P/A {sigma:.3f} MPa; elongation {disp[:, 0].max():.6f} vs "
          f"{P * L / (w * t * E):.6f} mm")
    assert vm[mid].mean() == pytest.approx(sigma, rel=0.03)
    assert vm[mid].max() == pytest.approx(sigma, rel=0.06)
    delta = P * L / (w * t * E)
    assert disp[:, 0].max() == pytest.approx(delta, rel=0.03)
    assert summ["reaction"]["error_pct"] < 0.2


def test_pressure_and_gravity(admin):
    L, w, t = 100.0, 40.0, 4.0
    src = f"from build123d import *\npart = Box({L}, {w}, {t}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
    # pressure on the free end face pushes into the part: compression sigma = p, shortening p*L/E
    summ, pos, disp, vm, um = study(admin, "Val Pressure", src, lambda f: at_x(f, 0), dict(
        kind="pressure", face=lambda f: at_x(f, L), magnitude=5.0))
    mid = (pos[:, 0] > 35) & (pos[:, 0] < 65)
    assert vm[mid].mean() == pytest.approx(5.0, rel=0.03)
    assert disp[:, 0].min() == pytest.approx(-5.0 * L / E, rel=0.03)
    assert summ["reaction"]["error_pct"] < 0.2
    # self weight of a cantilever: w L^4 / (8 E I)
    L, h = 100.0, 5.0
    src = f"from build123d import *\npart = Box({L}, {h}, {h}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
    summ, pos, disp, vm, um = study(admin, "Val Gravity", src, lambda f: at_x(f, 0), None,
                                    gravity={"on": True, "dir": [0, 0, -1]})
    wl = 7.85e-9 * 9810.0 * h * h
    expect = wl * L ** 4 / (8 * E * (h ** 4 / 12))
    assert summ["max_disp"]["value"] == pytest.approx(expect, rel=0.05)
    assert summ["reaction"]["sum"][2] == pytest.approx(wl * L, rel=1e-3)
