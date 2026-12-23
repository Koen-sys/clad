"""Contract 20: vibration studies (config, anchors, readiness problems, mates, links, flexible fixtures, masses, summary text)."""
import json
import math

import numpy as np
import pytest

from test_sim import build, needs_solver
from test_sim_assembly import faces_of, make_study, new_project, run, two_blocks
from test_sim_mates import mate
from test_springs import BLOCK, SPRING, add, build as build_part, face as z_face, flex, insts, new_project as spring_project
from test_vibration_validation import face, solve, speeds, vstudy

pytestmark = needs_solver
BOX = "from build123d import *\npart = Box({}, 10, 10, align=(Align.MIN, Align.CENTER, Align.MIN))\n"


def blocks(admin, name):
    """Two touching steel blocks (A 0..30, B 30..60 along X); the study parts of the tests below."""
    ctx = two_blocks(admin, name)
    fa, fb = faces_of(admin, ctx["va"]), faces_of(admin, ctx["vb"])
    ctx.update(topA=face(fa, "z", 1), topB=face(fb, "z", 1), bodies=[{"instance": ctx[k], "material": {"key": "S235"}} for k in ("ia", "ib")])
    return ctx


def pieces(ctx, joints=None):
    bcs = [{"id": "w", "kind": "fixed", "name": "wall", "body": "b1", "face_ids": [ctx["wallA"]], "version_id": ctx["va"]},
           {"id": "f", "kind": "force", "name": "shake", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"], "magnitude": 5,
            "phase": 30, "dir": {"mode": "vector", "vec": [0, 1, 1]}}]
    vib = {"modes": 8, "joints": joints or {}, "speeds": [{"name": "spindle", "min_rpm": 6000, "max_rpm": 9000, "orders": [1, 2]}],
           "outputs": [{"id": "tool", "name": "tool", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"]},
                       {"id": "bed", "name": "bed", "body": "b1", "face_ids": [ctx["topA"]], "version_id": ctx["va"]}],
           "relative": [{"name": "tool vs bed", "a": "tool", "b": "bed"}]}
    return bcs, vib


def brief(admin, sid, detail=False):
    return admin.get(f"/api/sims/{sid}/brief", params={"detail": detail}).json()["text"]


def test_config_defaults_validation_and_old_studies(admin, appmod):
    ctx = blocks(admin, "Vib Config")
    bcs, vib = pieces(ctx)
    r = admin.post(f"/api/projects/{ctx['slug']}/sims", json={"name": "c", "type": "vibration", "config": {"bodies": ctx["bodies"]}})
    s = r.json()
    assert s["type"] == "vibration" and s["vib"]["modes"] == 20 and s["vib"]["range"] == [5, 500] and s["vib"]["outputs"] == []
    sid = s["id"]
    s = admin.patch(f"/api/sims/{sid}", json={"bcs": bcs, "vib": vib}).json()
    assert s["vib"]["range"] == pytest.approx([30, 600]) and s["vib"]["speeds"][0]["orders"] == [1, 2]
    assert s["vib"]["relative"] == [{"name": "tool vs bed", "a": "tool", "b": "bed"}]
    assert s["vib"]["outputs"][0]["face_ids"] == [ctx["tipB"]] and s["vib"]["outputs"][0]["status"] == "exact"
    assert [b.get("phase") for b in s["bcs"]] == [None, 30] and not s["checks"], s["checks"]
    s = admin.patch(f"/api/sims/{sid}", json={"vib": {"damping": 0.02, "fmax": 900}}).json()         # keys replace, the rest stays
    assert s["vib"]["damping"] == 0.02 and s["vib"]["range"] == pytest.approx([30, 900]) and len(s["vib"]["outputs"]) == 2
    for bad in ({"modes": 41}, {"base": {"axis": "q", "value": 1}}, {"base": {"value": 1, "unit": "inch"}}, {"nonsense": 1},
                {"relative": [{"a": "tool", "b": "nope"}]}, {"links": [{"a": {"body": "b1", "face_ids": [0]}}]},
                {"speeds": [{"min_rpm": 100, "max_rpm": 50}]}):
        assert admin.patch(f"/api/sims/{sid}", json={"vib": bad}).status_code == 400, bad
    for bad in ({"kind": "mass"}, {"kind": "unbalance"}, {"kind": "fixed", "stiffness": [1, 2]}):
        assert admin.patch(f"/api/sims/{sid}", json={"bcs": [{"id": "x", "face_ids": [0], "version_id": ctx["va"], **bad}]}).status_code == 400
    # a study stored before vibration existed loads and keeps working
    st = make_study(admin, ctx)
    with appmod.db() as con:
        cfg = json.loads(con.execute("SELECT config FROM sim_studies WHERE id=?", (st,)).fetchone()["config"])
        for k in ("vib", "mates", "modal"):
            cfg.pop(k, None)
        con.execute("UPDATE sim_studies SET config=? WHERE id=?", (json.dumps(cfg), st))
    s = admin.get(f"/api/sims/{st}").json()
    assert s["type"] == "static" and not s["checks"] and s["vib"]["links"] == []


def test_readiness_problems(admin):
    ctx = blocks(admin, "Vib Problems")
    sid = vstudy(admin, ctx["slug"], "p", ctx["bodies"], [], {"base": {"axis": "z", "value": 1, "unit": "g"}})
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 409 and "Add a fixture" in r.text and "point to watch" in r.text, r.text
    admin.patch(f"/api/sims/{sid}", json={"vib": {"base": None, "links": [
        {"name": "soft", "a": {"body": "b1", "face_ids": [ctx["topA"]]}, "b": {"body": "b2", "face_ids": [ctx["topB"]]}}],
        "outputs": [{"name": "o", "body": "b2", "face_ids": []}]}})
    r = admin.post(f"/api/sims/{sid}/run")
    for text in ("Add a load", "link soft: give it a stiffness", "output o: pick its faces first"):
        assert text in r.text, (text, r.text)
    assert any("give it a stiffness" in c for c in admin.get(f"/api/sims/{sid}").json()["checks"])
    two = [{"id": f"m{i}", "kind": "mass", "name": f"motor {i}", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"], "magnitude": 1,
            "cog": [70, 0, 10 * i]} for i in (1, 2)]
    admin.patch(f"/api/sims/{sid}", json={"bcs": two})
    assert "motor 1 and motor 2 are on the same face" in admin.post(f"/api/sims/{sid}/run").text
    st = make_study(admin, ctx)
    r = admin.patch(f"/api/sims/{st}", json={"bcs": [{"id": "m", "kind": "mass", "name": "motor", "body": "b2", "face_ids": [ctx["tipB"]],
                                                      "version_id": ctx["vb"], "magnitude": 1}]})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/sims/{st}/run")
    assert r.status_code == 409 and "only works in a vibration study" in r.text


def test_locked_mates_warn_and_the_text_stays_short(admin, service):
    ctx = blocks(admin, "Vib Locked")
    mf = mate(service, ctx, "slider")
    bcs, vib = pieces(ctx)
    sid = vstudy(admin, ctx["slug"], "locked", ctx["bodies"], bcs, vib)
    s = admin.get(f"/api/sims/{sid}").json()
    want = (f"mate {mf} slider counts as locked, which is stiffer than a real axis: real vibration may be worse than shown. "
            "Give it a stiffness.")
    assert s["mates"][0]["treatment"] == "locked" and s["mates"][0]["effect"] == "bonded" and s["warnings"] == [want]
    summ, cur = solve(admin, sid)
    assert want in summ["warnings"]
    text = brief(admin, sid)
    print("\n" + text + f"\n({len(text)} characters)")
    assert len(text) <= 1600 and f"warning: mate {mf} slider counts as locked" in text and "tool vs bed:" in text
    assert "effect on tool vs bed: " in text and "mass +10%: " in text and "stiffness +20%: " in text and "most strained: " in text
    assert "stiffen:" not in text and "lighten:" not in text and "(x/y/z)" in text and "screwed joints are softer" in text
    assert summ["regime"] in ("stiffness", "resonance", "mass") and summ["regime_note"] in text and "resonance" in text
    assert summ["weak_spots"]["strain"] and summ["effects"]["items"] and summ["checks"]["effect_residual_pct"] < 0.5
    assert [r["kind"] for r in summ["results"]] == ["output", "output", "relative"] and summ["primary"] == "r1"
    assert len(summ["results"][2]["speeds"]) == 2 and summ["results"][2]["speeds"][1]["order"] == 2
    assert summ["safety_factor"] > 0 and summ["mass"]["total_kg"] == pytest.approx(2 * 30 * 4 * 4 * 7.85e-6, rel=1e-3)
    assert [c["id"] for c in cur["curves"]] == ["tool", "bed", "r1"] and cur["frames"][0]["kind"] == "speed"
    assert len(brief(admin, sid, True)) > len(text)
    # several of them: still one line, never cut off
    from server.sim import summary
    mates = [{"id": i, "type": "cylindrical", "treatment": "locked", "effect": "bonded"} for i in range(1, 41)]
    long = dict(summ, joints={"mates": mates}, results=[dict(r, name="n" * 40) for r in summ["results"] * 4])
    out = summary.vibration_text("Study 1 'x' run 1 done (vibration", long, {})
    line = next(x for x in out.split("\n") if x.startswith("warning: mates"))
    assert len(out) <= 1600 and line.endswith("Give them a stiffness.") and "1 cylindrical, 2 cylindrical" in line and "more" in line
    # an explicit lock warns too; free and spring do not
    s = admin.patch(f"/api/sims/{sid}", json={"mates": {str(mf): "locked"}}).json()
    assert s["warnings"] == [want]
    s = admin.patch(f"/api/sims/{sid}", json={"mates": {str(mf): "free"}}).json()
    assert s["mates"][0]["effect"] == "joint" and s["warnings"] == [] and s["mates_cfg"] == {str(mf): "free"}


def test_free_joint_moves_without_resistance(admin, service):
    ctx = blocks(admin, "Vib Free")
    mf = mate(service, ctx, "slider")
    bcs, vib = pieces(ctx)
    bcs[1]["dir"] = {"mode": "vector", "vec": [1, 0, 0]}
    sid = vstudy(admin, ctx["slug"], "free", ctx["bodies"], bcs, {**vib, "damping": 0.02}, extra={"mates": {str(mf): "free"}})
    summ, _ = solve(admin, sid)
    assert summ["modes"][0]["freq"] < 1 and any("no static correction" in w for w in summ["warnings"])
    row = summ["results"][0]["speeds"][0]                             # a free mass: F / (m w^2)
    m = 7.85e-9 * 30 * 16
    assert row["amp_um"] == pytest.approx(5 / (m * (2 * math.pi * row["freq"]) ** 2) * 1000, rel=0.02)


def test_free_free_without_a_fixture(admin):
    ctx = blocks(admin, "Vib Free Free")
    bcs, vib = pieces(ctx)
    sid = vstudy(admin, ctx["slug"], "ff", ctx["bodies"], bcs[1:], vib)
    assert not admin.get(f"/api/sims/{sid}").json()["checks"]
    summ, _ = solve(admin, sid)
    assert sum(m["freq"] < 1 for m in summ["modes"]) == 6 and len(summ["modes"]) == 14
    assert summ["results"][0]["peak"]["amp_um"] > 0 and max(summ["checks"].values()) < 2


def test_spring_joint_and_anchors_after_a_rebuild(admin, service):
    ctx = blocks(admin, "Vib Spring Joint")
    mf = mate(service, ctx, "slider")
    bcs, vib = pieces(ctx, {str(mf): {"trans": 3e4, "rot": 2e7, "drive": 800, "basis": "datasheet"}})
    bcs.append({"id": "m", "kind": "mass", "name": "motor", "body": "b2", "face_ids": [ctx["topB"]], "version_id": ctx["vb"],
                "magnitude": 0.3, "cog": [45, 0, 20]})
    bcs.append({"id": "t", "kind": "torque", "name": "twist", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"],
                "magnitude": 100, "axis": [1, 0, 0]})
    sid = vstudy(admin, ctx["slug"], "sj", ctx["bodies"], bcs, vib)
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["mates"][0]["treatment"] == "spring" and s["contacts"][0]["mate"]["joint"] and not s["checks"], s["checks"]
    assert s["warnings"] == []
    summ, _ = solve(admin, sid)
    print("\n" + brief(admin, sid))
    print("residuals", summ["checks"], "modes", [m["freq"] for m in summ["modes"]])
    assert max(summ["checks"].values()) < 2
    assert any("trans 30000 N/mm (datasheet, " in e for e in summ["estimates"]), summ["estimates"]        # and who confirmed it
    assert summ["mass"]["bodies"][1]["attached_kg"] == pytest.approx(0.3)
    assert any(x["kind"] == "joint" for x in summ["weak_spots"]["strain"])
    # rebuild part B shorter: the tip face moves and keeps its anchor, the joint and the outputs follow
    build(admin, ctx["slug"], BOX.format(30).replace("10, 10", "4, 4"), part="blk-b")
    build(admin, ctx["slug"], BOX.format(28).replace("10, 10", "4, 4"), part="blk-b")
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["vib"]["outputs"][0]["status"] in ("moved", "exact") and s["vib"]["outputs"][0]["face_ids_now"]
    res = run(admin, sid)
    s = admin.get(f"/api/sims/{sid}").json()
    assert res["n"] == 2 and s["vib"]["outputs"][0]["status"] == "exact" and s["vib"]["outputs"][0]["version_id"] != ctx["vb"]
    # a face that is gone blocks the run and names the item
    build(admin, ctx["slug"], "from build123d import *\npart = Pos(14, 0, 2) * Sphere(2)\n", part="blk-b")
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 409 and "output tool" in r.text, r.text


def test_link_between_touching_faces_and_flexible_feet(admin):
    ctx = blocks(admin, "Vib Link")
    k, ma = 100.0, 0.1
    fa, fb = faces_of(admin, ctx["va"]), faces_of(admin, ctx["vb"])
    bcs = [{"id": "w", "kind": "fixed", "name": "feet", "body": "b1", "face_ids": [face(fa, "z", -1)], "version_id": ctx["va"],
            "stiffness": 1e6, "basis": "estimate"},
           {"id": "m", "kind": "mass", "name": "load", "body": "b2", "face_ids": [ctx["topB"]], "version_id": ctx["vb"], "magnitude": ma},
           {"id": "f", "kind": "force", "name": "shake", "body": "b2", "face_ids": [ctx["topB"]], "version_id": ctx["vb"], "magnitude": 1,
            "dir": {"mode": "vector", "vec": [1, 0, 0]}}]
    link = {"name": "screws", "axial": k, "lateral": 1000, "tilt": 1e7, "basis": "estimate",
            "a": {"body": "b1", "face_ids": [face(fa, "x", 1)], "version_id": ctx["va"]},
            "b": {"body": "b2", "face_ids": [face(fb, "x", -1)], "version_id": ctx["vb"]}}
    vib = {"modes": 12, "fmin": 10, "fmax": 400, "links": [link],
           "outputs": [{"name": "end", "body": "b2", "face_ids": [ctx["tipB"]], "version_id": ctx["vb"]}]}
    sid = vstudy(admin, ctx["slug"], "link", ctx["bodies"], bcs, vib)
    s = admin.get(f"/api/sims/{sid}").json()
    assert not s["checks"] and not s["floating"], (s["checks"], s["floating"])
    summ, _ = solve(admin, sid)
    fn = math.sqrt(k / (7.85e-9 * 30 * 16 + ma * 1e-3)) / (2 * math.pi)       # B on the axial spring, not bonded to A
    main = summ["results"][0]
    got = summ["modes"][main["peak"]["mode"] - 1]["freq"]
    print(f"\nlink: {got:.2f} Hz vs {fn:.2f} Hz, residuals {summ['checks']}")
    assert got == pytest.approx(fn, rel=0.02) and max(summ["checks"].values()) < 2
    assert main["peak"]["damping"] == pytest.approx(0.03, rel=0.05)
    assert any("link 'screws': axial 100 N/mm (estimate)" in e for e in summ["estimates"])
    assert any("support 'feet'" in e for e in summ["estimates"])


def test_link_takes_seats_and_rate_from_a_spring(service):
    slug = spring_project(service, "Vib Coil", [("block", BLOCK), ("spring", SPRING)])
    a, b = add(service, slug, "block", at=[0, 0, 0]), add(service, slug, "block", at=[0, 0, 35])
    sp = add(service, slug, "spring", at=[60, 0, 0])
    vid = insts(service, slug)[a]["version_id"]
    top, bot = z_face(service, vid, 5, 1), z_face(service, vid, 0, -1)
    rate = flex(service, slug, sp, between=[f"{a}:face:{top}", f"{b}:face:{bot}"])["flex"]["rate"]
    bcs = [{"id": "w", "kind": "fixed", "name": "base", "body": "b1", "face_ids": [bot], "version_id": vid},
           {"id": "f", "kind": "force", "name": "shake", "body": "b2", "face_ids": [z_face(service, vid, 5, 1)], "version_id": vid,
            "magnitude": 0.1}]
    vib = {"modes": 6, "fmin": 5, "fmax": 300, "links": [{"name": "coil", "spring": sp, "tilt": 1e6}],
           "outputs": [{"name": "plate", "body": "b2", "face_ids": [top], "version_id": vid}]}
    sid = vstudy(service, slug, "coil", [{"instance": i, "material": {"key": "PLA"}} for i in (a, b)], bcs, vib)
    s = service.get(f"/api/sims/{sid}").json()
    assert not s["checks"], s["checks"]
    summ, _ = solve(service, sid)
    fn = math.sqrt(rate / (1.24e-9 * 20 * 20 * 5)) / (2 * math.pi)
    got = summ["modes"][summ["results"][0]["peak"]["mode"] - 1]["freq"]
    print(f"\nspring link: rate {rate:.4g} N/mm, {got:.2f} Hz vs {fn:.2f} Hz")
    assert got == pytest.approx(fn, rel=0.02)
    assert any("spring rate" in e for e in summ["estimates"])


def test_respond_is_pure_numpy():
    from server.sim import vibpost
    f, fn, z = np.array([50.0, 100.0]), np.array([100.0]), np.array([0.05])
    wn = 2 * math.pi * 100
    u = vibpost.respond(f, fn, z, np.array([[2.0]]), np.array([[1.0], [1.0]]), np.array([[[1.0, 0, 0]]]), np.array([[[3.0 / wn ** 2, 0, 0]]]))
    w = 2 * math.pi * 50
    assert u.shape == (2, 1, 3)
    assert u[0, 0, 0] == pytest.approx(2 / (wn ** 2 - w ** 2 + 2j * 0.05 * wn * w) + 1 / wn ** 2)
    assert vibpost.peak_amplitude(np.array([1, 1j, 0])) == pytest.approx(1)          # a circle of radius 1
    s = np.array([100, 0, 0, 0, 0, 0]) * np.exp(1j)
    assert vibpost.peak_von_mises(s) == pytest.approx(100)
