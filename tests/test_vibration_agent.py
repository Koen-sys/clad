"""Contract 20 section 7, the agent interface of vibration studies: sim_setup `vibration` in one call, its parsing, the CLI, the
tool schemas, and the notes of section 6 (safety factor at running speed, fixture stiffness and gravity that are ignored)."""
import json
import math
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import pytest

from conftest import ROOT
from test_sim import build, needs_solver
from test_sim_agent import clad, cli_server  # noqa: F401  (fixture)
from test_sim_assembly import add_inst, add_part, faces_of, new_project, run, two_blocks
from test_sim_mates import mate
from test_vibration_validation import face


def blocks(admin, name):
    """Two touching blocks A (0..30) and B (30..60 along x); -> ids, faces and the targets the tests use."""
    ctx = two_blocks(admin, name)
    fa, fb = faces_of(admin, ctx["va"]), faces_of(admin, ctx["vb"])
    ia, ib = ctx["ia"], ctx["ib"]
    ctx.update(pid=admin.get(f"/api/projects/{ctx['slug']}").json()["id"], wall=f"inst:{ia} face:{ctx['wallA']}",
               tip=f"inst:{ib} face:{ctx['tipB']}", topA=f"inst:{ia} face:{face(fa, 'z', 1)}", topB=f"inst:{ib} face:{face(fb, 'z', 1)}",
               endA=f"inst:{ia} face:{face(fa, 'x', 1)}", endB=f"inst:{ib} face:{face(fb, 'x', -1)}")
    return ctx


def setup(ctx, **inp):
    from server import designer
    return designer.run_tool(ctx["pid"], "sim_setup", inp)


def ok(ctx, **inp):
    text, err = setup(ctx, **inp)
    assert not err, text
    assert len(text) <= 2500
    return json.loads(text)


def test_parsing_says_what_to_write():
    from server.sim import vibspec
    from server.sim.store import SimError
    assert vibspec.speed("spindle 8000-12000 orders=1,2") == {"name": "spindle", "min_rpm": 8000, "max_rpm": 12000, "orders": [1, 2]}
    assert vibspec.speed("1500 rpm") == {"name": None, "min_rpm": 1500, "max_rpm": 1500}
    assert vibspec.base("1g z") == {"value": 1, "unit": "g", "axis": "z"} and vibspec.base("none") is None
    assert vibspec.base("5um 0,1,1")["axis"] == [0, 1, 1]
    assert vibspec.freq_range("20-600") == (20, 600) and vibspec.freq_range("auto") == (None, None)
    assert vibspec.stiffness("500N/mm") == 500 and vibspec.stiffness("1,2,3e3") == [1, 2, 3000]
    t = lambda on, what: ("b1", [int(on.split("face:")[1])])                                        # noqa: E731
    assert vibspec.mass("face:8 300g cog 10, 0, 50", t) == ("b1", [8], 0.3, [10, 0, 50])
    assert vibspec.mass("face:8 1.2kg", t)[2:] == (1.2, None)
    ln = vibspec.links(["face:4 to face:1 axial=9000 basis=datasheet MGN12H name=rail a"], t)[0]
    assert ln["axial"] == 9000 and ln["basis"] == "datasheet MGN12H" and ln["name"] == "rail a" and ln["b"]["face_ids"] == [1]
    assert vibspec.links("spring=12 tilt=1e6", t)[0]["spring"] == 12
    js, touched = vibspec.joints(["7 trans=3e4 rot=2e8 basis=estimate"], {"7": "slider"}, {})
    assert js == {"7": {"trans": 3e4, "rot": 2e8, "basis": "estimate"}} and touched == ["7"]
    js, _ = vibspec.joints("7 drive=800 rot=rigid", {"7": "slider"}, js)                             # only what is given changes
    assert js["7"] == {"trans": 3e4, "rot": None, "basis": "estimate", "drive": 800}
    assert vibspec.joints("7 none", {"7": "slider"}, js)[0] == {}
    outs = [{"name": "tool"}, {"name": "bed-left"}]
    assert vibspec.relative(["tool-bed-left"], outs) == [{"name": "tool-bed-left", "a": "tool", "b": "bed-left"}]
    for call, text in ((lambda: vibspec.speed("fast"), 'write e.g. "spindle 8000-12000"'),
                       (lambda: vibspec.base("1 z"), '"1g z"'), (lambda: vibspec.freq_range("600"), '"20-600"'),
                       (lambda: vibspec.mass("face:8", t), "kg or g"), (lambda: vibspec.links("face:4 axial=1", t), "'to'"),
                       (lambda: vibspec.links("face:4 to face:1", t), "axial=N/mm"),
                       (lambda: vibspec.joints("9 trans=1", {"7": "slider"}, {}), "no mate 9. Mates: 7 slider"),
                       (lambda: vibspec.joints("7 stiff=1", {"7": "slider"}, {}), "Allowed: trans"),
                       (lambda: vibspec.relative(["tool-nose"], outs), "two watched names (tool, bed-left)"),
                       (lambda: vibspec.watch(["face:1"], t, []), '"tool=inst:5 face:9"')):
        with pytest.raises(SimError) as ex:
            call()
        assert text in str(ex.value), (text, str(ex.value))


def test_one_call_for_every_load_type_and_updates(appmod, admin, service):
    ctx = blocks(admin, "Vib Agent")
    mf = mate(service, ctx, "slider")
    r = ok(ctx, name="shake", bodies=["assembly"], materials=[{"body": "all", "material": "S235"}], mesh="coarse",
           fixtures=[{"on": ctx["wall"]}, {"on": ctx["topA"], "stiffness": "500N/mm", "basis": "estimate"}],
           loads=[{"kind": "force", "on": ctx["tip"], "value": 20, "direction": "+z", "phase": 90},
                  {"kind": "unbalance", "on": ctx["topB"], "value": 30, "direction": "x"},
                  {"kind": "torque", "on": ctx["tip"], "value": 200, "direction": "x"}],
           vibration={"mass": [f"{ctx['topB']} 1.2kg cog 45,0,20"], "speeds": ["spindle 8000-12000 orders=1,2"],
                      "watch": [f"tool={ctx['tip']}", f"bed={ctx['topA']}"], "relative": ["tool-bed"],
                      "joints": [f"{mf} trans=30000 rot=2e8 drive=8000 damping=0.03 basis=estimate"],
                      "damping": 0.02, "range": "20-900", "modes": 30, "goal": "at_speed tool-bed 15um", "parts": "blk-b"})
    assert r["type"] == "vibration" and r["ready"], r                            # a new study with `vibration` is a vibration study
    text = json.dumps(r)
    for part in ("force 20N", "phase 90", "unbalance 30 g mm", "torque 200 N mm", "mass 1.2 kg", "cog [45.0, 0.0, 20.0]",
                 "stiffness 500.0 N/mm"):
        assert part in text, (part, text)
    v = r["vibration"]
    assert v["range"] == "20-900 Hz" and v["modes"] == 30 and v["damping"] == 0.02 and v["relative"] == ["tool-bed = tool - bed"]
    assert v["speeds"] == ["spindle 8000-12000 rpm orders 1,2"] and v["watch"][0].startswith("tool = inst:")
    assert v["joints"] == [f"mate {mf} trans=30000 rot=2e+08 drive=8000 damping=0.03 (estimate)"]
    assert v["goal"].startswith("at_speed tool-bed <= 15 um; may change blk-b; limits mass_pct=10 sf_min=2 static_disp_pct=10 "
                                "size_pct=0; static_study none")
    print(f"\n{json.dumps(r, separators=(',', ':'))}\n({len(json.dumps(r, separators=(',', ':')))} characters)")
    sid = r["study"]
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["mates"][0]["treatment"] == "spring" and s["vib"]["goal"]["limits"]["sf_min"] == 2
    ids = {o["name"]: o["id"] for o in s["vib"]["outputs"]}
    # updating changes only what is given
    r = ok(ctx, study="shake", vibration={"speeds": ["6000"], "limits": "sf_min=3 mass_pct=5"})
    s2 = admin.get(f"/api/sims/{sid}").json()
    assert s2["bcs"] == s["bcs"] and s2["vib"]["outputs"] == s["vib"]["outputs"] and s2["vib"]["joints"] == s["vib"]["joints"]
    assert s2["vib"]["speeds"][0]["min_rpm"] == 6000 and s2["vib"]["goal"]["limits"] == {"sf_min": 3, "mass_pct": 5, "static_disp_pct": 10, "size_pct": 0}
    assert s2["vib"]["goal"]["target"] == 15 and s2["vib"]["damping"] == 0.02 and s2["type"] == "vibration"
    # new loads keep the mass; new mass keeps the loads; outputs keep their ids by name, so pairs still point at them
    ok(ctx, study="shake", loads=[{"kind": "force", "on": ctx["tip"], "value": 5}])
    s3 = admin.get(f"/api/sims/{sid}").json()
    assert sorted(b["kind"] for b in s3["bcs"]) == ["fixed", "fixed", "force", "mass"]
    r = ok(ctx, study="shake", vibration={"mass": [], "watch": [f"bed={ctx['topA']}", f"tool={ctx['tip']}"], "base": "1g z"})
    s4 = admin.get(f"/api/sims/{sid}").json()
    assert sorted(b["kind"] for b in s4["bcs"]) == ["fixed", "fixed", "force"] and r["vibration"]["base"] == "1g along z"
    assert {o["name"]: o["id"] for o in s4["vib"]["outputs"]} == ids and s4["vib"]["relative"] == s3["vib"]["relative"]
    # a moving mate without a stiffness is locked, with the warning
    r = ok(ctx, study="shake", vibration={"joints": [f"{mf} none"]})
    assert any("counts as locked" in w for w in r["warnings"]) and "joints" not in r["vibration"]


def test_links_and_errors(appmod, admin):
    ctx = blocks(admin, "Vib Agent Links")
    base = {"name": "l", "bodies": ["assembly"], "type": "vibration", "mesh": "coarse", "fixtures": [{"on": ctx["wall"]}],
            "loads": [{"kind": "force", "on": ctx["tip"], "value": 1}]}
    r = ok(ctx, **base, vibration={"watch": [f"tool={ctx['tip']}"],
                                   "links": [f"{ctx['endA']} to {ctx['endB']} axial=900 lateral=300 basis=datasheet"]})
    assert r["ready"] and r["vibration"]["links"][0].startswith("link 1: inst:") and "axial=900 lateral=300" in r["vibration"]["links"][0]
    for inp, text in (({"vibration": {"watch": [f"tool=inst:{ctx['ib']}"]}}, "pick faces on one body"),
                      ({"vibration": {"speeds": ["x"]}}, "write e.g."), ({"vibration": {"watched": []}}, "vibration takes an object"),
                      ({"loads": [{"kind": "pressure", "on": ctx["tip"], "value": 1}]}, "use kind force"),
                      ({"loads": [{"kind": "unbalance", "on": ctx["tip"]}]}, "needs a value (g mm)"),
                      ({"loads": [{"kind": "torque", "on": ctx["tip"], "value": 1, "direction": "push"}]}, "the axis"),
                      ({"vibration": {"joints": ["3 trans=1"]}}, "no mate 3"), ({"vibration": {"limits": "sf_min=2"}}, "give the goal"),
                      ({"vibration": {"goal": "peak tool"}}, "name the parts that may change"),
                      ({"vibration": {"goal": "at_speed tool 1um"}}, "needs running speeds")):
        out, err = setup(ctx, study="l", **inp)
        assert err and text in out, (inp, out)
    out, err = setup(ctx, name="s", bodies=["assembly"], type="static", vibration={"damping": 0.1})
    assert err and "add type vibration" in out
    out, err = setup(ctx, name="s", bodies=["assembly"], loads=[{"kind": "torque", "on": ctx["tip"], "value": 1}])
    assert err and "only works in a vibration study" in out


def test_notes_for_ignored_stiffness_and_gravity(appmod, admin):
    ctx = blocks(admin, "Vib Agent Notes")
    common = {"bodies": ["assembly"], "mesh": "coarse", "fixtures": [{"on": ctx["wall"], "stiffness": "500"}],
              "loads": [{"kind": "force", "on": ctx["tip"], "value": 1}, {"kind": "gravity"}]}
    r = ok(ctx, name="st", type="static", **common)
    assert any("static study treats this fixture as rigid" in n for n in r["notes"]), r
    r = ok(ctx, name="mo", type="modal", **common)
    assert any("modal study treats this fixture as rigid" in n for n in r["notes"]), r
    common["loads"] = [{"kind": "force", "on": ctx["tip"], "value": 1}, {"kind": "gravity"}]
    r = ok(ctx, name="vi", type="vibration", vibration={"watch": [f"tool={ctx['tip']}"]}, **common)
    assert any("gravity has no influence" in n for n in r["notes"]) and not any("gravity [" in b for b in r["bcs"]), r


def test_long_answers_are_shortened_not_cut():
    from server.sim.agent import _fit
    out = _fit({"study": 1, "name": "n", "type": "vibration", "ready": False, "bcs": ["x" * 90] * 40, "problems": ["p" * 200] * 6,
                "vibration": {"watch": ["w" * 100] * 12, "links": ["l" * 150] * 20}})
    r = json.loads(out)
    assert len(out) <= 2500 and r["left_out"]["bcs"] > 0 and r["problems"] and r["study"] == 1


def test_tool_schemas():
    from server import designer, mcp_server
    from test_designer_assembly import strict_usage
    tools = {t["name"]: t for t in designer.TOOLS}
    for name in ("sim_setup", "sim_run", "sim_results", "sim_improve"):
        assert not tools[name].get("strict") and tools[name]["input_schema"]["additionalProperties"] is False, name
        assert name in mcp_server.TOOLS and "project" in mcp_server.TOOLS[name]["schema"]["required"]
    n, optional, unions, bad = strict_usage(designer.TOOLS)
    assert n <= 20 and optional <= 24 and unions <= 16 and not bad
    assert tools["sim_setup"]["input_schema"]["properties"]["vibration"]["type"] == "object"
    assert set(tools["sim_improve"]["input_schema"]["properties"]) == {"study", "note", "revert", "wait_s"}
    assert "Only when the user asks" in tools["sim_improve"]["description"]
    assert "Only when the user asks" in tools["sim_setup"]["description"].replace("\n", " ")
    assert designer.check_input("sim_setup", tools["sim_setup"]["input_schema"], {
        "loads": [{"kind": "unbalance", "on": "face:1", "value": 3, "phase": 10}], "vibration": {"goal": "peak a"},
        "fixtures": [{"on": "face:0", "stiffness": "5", "basis": "estimate"}], "type": "vibration"}) is None


def test_cli_options_become_the_tool_input(monkeypatch):
    loader = SourceFileLoader("clad_cli", str(ROOT / "bin/clad"))
    cli = module_from_spec(spec_from_loader("clad_cli", loader))
    loader.exec_module(cli)
    import sys
    got = {}
    monkeypatch.setattr(cli, "cmd_sim", lambda a: got.update(spec=cli._sim_spec(a)))
    monkeypatch.setattr(cli, "heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", [
        "clad", "sim", "new", "p", "--type", "vibration", "--force", "inst:5 face:3 20N +x phase=90", "--unbalance",
        "inst:5 face:3 30gmm z", "--torque", "inst:5 face:3 200Nmm z", "--base", "1g z", "--mass", "inst:4 face:8 1.2kg", "--soft",
        "inst:1 face:2 500N/mm damping=0.1 basis=estimate", "--fix", "inst:1 face:6", "--speed", "spindle 8000-12000", "--watch",
        "tool=inst:5 face:9", "--watch", "bed=inst:1 face:4", "--relative", "tool-bed", "--joint",
        "7 trans=30000 rot=2e8 drive=8000 damping=0.03 basis=estimate", "--link", "inst:2 face:4 to inst:3 face:1 axial=9000",
        "--damping", "0.02", "--range", "20-600", "--goal", "at_speed tool-bed 15um", "--limit", "mass_pct=10 sf_min=2",
        "--static-study", "hold", "--max-rounds", "5", "--min-gain", "3", "--parts", "gantry,rib", "--user-ok", "yes, add the rib"])
    cli.main()
    s = got["spec"]
    assert s["loads"] == [
        {"kind": "force", "on": "inst:5 face:3", "value": 20.0, "direction": "+x", "phase": 90.0},
        {"kind": "unbalance", "on": "inst:5 face:3", "value": 30.0, "direction": "z"},
        {"kind": "torque", "on": "inst:5 face:3", "value": 200.0, "direction": "z"}]
    assert s["fixtures"] == [{"on": "inst:1 face:6"}, {"on": "inst:1 face:2", "stiffness": "500N/mm", "damping": "0.1",
                                                        "basis": "estimate"}]
    v = s["vibration"]
    assert v["watch"] == ["tool=inst:5 face:9", "bed=inst:1 face:4"] and v["limits"] == "mass_pct=10 sf_min=2"
    assert v["parts"] == "gantry,rib" and v["user_ok"] == "yes, add the rib"
    assert v["base"] == "1g z" and v["static_study"] == "hold" and v["max_rounds"] == 5 and v["min_gain_pct"] == 3
    from server.sim import vibspec
    assert set(v) <= set(vibspec.KEYS) and s["type"] == "vibration"


@needs_solver
def test_cli_setup_run_improve_rounds(cli_server, admin):  # noqa: F811
    ctx = blocks(admin, "Vib Agent Cli")
    r = clad(cli_server, "sim", "new", ctx["slug"], "--name", "shake", "--type", "vibration", "--bodies", "assembly", "--material",
             "all=S235", "--fix", ctx["wall"], "--force", f"{ctx['tip']} 5N z", "--speed", "motor 6000", "--watch",
             f"tool={ctx['tip']}", "--watch", f"bed={ctx['topA']}", "--relative", "tool-bed", "--mesh", "coarse", "--modes", "6",
             "--goal", "at_speed tool-bed", "--limit", "sf_min=2", "--parts", "blk-b")
    assert r.returncode == 0 and "READY" in r.stdout and "watch: tool = inst:" in r.stdout and "goal:" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "run", ctx["slug"], "shake", "--wait")
    assert r.returncode == 0 and "tool-bed:" in r.stdout and "at running speed" in r.stdout, r.stdout + r.stderr
    print("\n" + r.stdout + f"({len(r.stdout.strip())} characters)")
    main = next(x for x in r.stdout.splitlines() if x.startswith("tool-bed:"))        # still rising at 200 Hz: no resonance
    assert "highest " in main and " at 200 Hz, the end of the range" in main and "(mode" not in main, main
    assert r.stdout.rstrip().endswith("1 estimated value"), r.stdout
    res = json.loads(clad(cli_server, "sim", "results", ctx["slug"], "shake", "--json").stdout)
    peak = (res.get("summary") or res)["results"][0]["peak"]
    assert peak["edge"] is True and peak["freq"] == 200, peak
    r = clad(cli_server, "sim", "improve", ctx["slug"], "shake", "--note", "as designed")
    assert r.returncode == 0 and ": baseline" in r.stdout and "not checked: bending under the real loads" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "rounds", ctx["slug"], "shake")
    assert "design rounds: 0 of 8 used, 8 left" in r.stdout, r.stdout
    assert r.returncode == 0 and "baseline round 1, best round 1" in r.stdout and "(as designed)" in r.stdout, r.stdout + r.stderr
    print(r.stdout)
    r = clad(cli_server, "sim", "show", ctx["slug"], "shake")
    assert r.returncode == 0 and "watch tool on" in r.stdout and "speed motor" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "improve", ctx["slug"], "shake", "--revert")
    assert r.returncode == 0 and "no part changed" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "set", ctx["slug"], "shake", "--limit", "mass_pct=40")
    assert r.returncode != 0 and "needs the user's ok" in r.stdout + r.stderr, r.stdout + r.stderr
    r = clad(cli_server, "sim", "set", ctx["slug"], "shake", "--limit", "mass_pct=40", "--user-ok", "40% is fine")
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'user ok (' in clad(cli_server, "sim", "rounds", ctx["slug"], "shake").stdout
    r = clad(cli_server, "sim", "rounds", ctx["slug"])                                    # without a study: those with a goal
    assert r.returncode == 0 and "shake: at_speed tool-bed" in r.stdout and "1 rounds" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "new", "--help")
    assert r.returncode == 0 and "the spin axis" in " ".join(r.stdout.split()) and "replaces all" in r.stdout
    r = clad(cli_server, "sim", "set", ctx["slug"], "shake", "--goal", "quiet")
    assert r.returncode != 0 and "start with at_speed" in r.stdout + r.stderr


# ---------------------------------------------------------------------- links beside a bonded path; lost faces
def test_link_between_the_bonded_faces_has_no_effect_and_says_so(appmod, admin, service):
    """Both bodies are in one bonded group (locked mate) and the link sits on the glued faces."""
    ctx = blocks(admin, "Vib Glued Link")
    mf = mate(service, ctx, "slider")
    r = ok(ctx, name="glued", type="vibration", bodies=["assembly"], mesh="coarse", mates=[f"{mf}=locked"],
           fixtures=[{"on": ctx["wall"]}], loads=[{"kind": "force", "on": ctx["tip"], "value": 1, "direction": "z"}],
           vibration={"watch": [f"tool={ctx['tip']}"], "modes": 6, "links": [f"{ctx['endA']} to {ctx['endB']} axial=900"]})
    assert r["ready"], r
    checks = admin.get(f"/api/sims/{r['study']}").json()["checks"]
    assert not any("could not be checked" in c for c in checks), checks
    s = run(admin, r["study"])["summary"]
    assert any("link 'link 1' has no effect" in w for w in s["warnings"]), s["warnings"]


L_BASE = ("from build123d import *\npart = Pos(20, 2, -6) * Box(100, 40, 20) + Pos(-15, 2, 22) * Box(30, 40, 36)\n")      # stiff L
L_BEAM = "from build123d import *\npart = Pos(30, 2, 22) * Box(60, 4, 4)\n"                                        # x 0..60, z 20..24
L_STUB = "from build123d import *\npart = Pos(60, 2, 10) * Box(8, 4, 12)\n"                                        # x 56..64, z 4..16


@needs_solver
def test_link_beside_a_bonded_path_is_a_spring_in_parallel(appmod, admin):
    """A cantilever on an L base, a stub on the same base 4 mm under its tip, a spring between them: all one bonded group.
    Hand calculation (Rayleigh): the bending mode along the spring goes up by sqrt(1 + k / (w0^2 m/4)), the other one not."""
    slug = new_project(admin, "Vib Parallel Link")
    ids, faces = {}, {}
    for name, src in (("base", L_BASE), ("beam", L_BEAM), ("stub", L_STUB)):
        faces[name] = faces_of(admin, add_part(admin, slug, name, src))
    asm = f"/api/projects/{slug}/assembly"
    for i in admin.get(asm).json()["instances"]:                  # building a further part placed it somewhere: start over
        admin.delete(f"{asm}/instances/{i['id']}")
    for name in faces:
        ids[name] = add_inst(admin, slug, name, (0, 0, 0), name)
    ctx = {"slug": slug, "pid": admin.get(f"/api/projects/{slug}").json()["id"]}
    pick = lambda part, x, y, z: next(f"inst:{ids[part]} face:{f['id']}" for f in faces[part]                   # noqa: E731
                                      if all(abs(a - b) < 1e-6 for a, b in zip(f["center"], (x, y, z))))
    tip, bottom, stub_top = pick("beam", 60, 2, 22), pick("base", 20, 2, -16), pick("stub", 60, 2, 16)
    common = dict(type="vibration", bodies=["assembly"], materials=[{"body": "all", "material": "S235"}], mesh="medium", fixtures=[{"on": bottom}],
                  loads=[{"kind": "force", "on": tip, "value": 1, "direction": "z"}])
    watch = {"watch": [f"tool={tip}"], "modes": 6, "range": "100-3000", "damping": 0.01}

    def modes(name, **vib):
        r = ok(ctx, name=name, **common, vibration={**watch, **vib})
        assert r["ready"], r["problems"]
        return [x["freq"] for x in run(admin, r["study"])["summary"]["modes"]][:2], r["study"]
    free, _ = modes("without")
    kg = 60 * 4 * 4 * 7850e-9
    k = 0.2 * (2 * math.pi * free[1]) ** 2 * kg / 4 / 1000                    # N/mm: a fifth of the beam's modal stiffness
    linked, sid = modes("with", links=[f"{tip} to {stub_top} axial={k:.4g} lateral=0"])
    checks = admin.get(f"/api/sims/{sid}").json()["checks"]
    assert not any("could not be checked" in c for c in checks), checks
    print(f"\nwithout {free}, with {k:.3g} N/mm {linked}")
    up = [b / a for a, b in zip(free, linked)]
    assert min(up) == pytest.approx(1.0, abs=0.01) and max(up) == pytest.approx(math.sqrt(1.2), rel=0.015), up


HOLED = "from build123d import *\npart = Pos(15, 2, 4) * (Box(30, 4, 8) - Rot(90, 0, 0) * Cylinder(1.5, 8))\n"


def test_lost_faces_are_reported_by_name(appmod, admin):
    """A rebuild removes the faces: unbalance, torque (axis from the face), force, mass, output and link all say so."""
    ctx = blocks(admin, "Vib Lost Faces")
    fb = faces_of(admin, build(admin, ctx["slug"], HOLED, part="blk-b"))
    ib = ctx["ib"]
    bore = next(f"inst:{ib} face:{f['id']}" for f in fb if f["type"] == "CYLINDER")
    last = f"inst:{ib} face:{fb[-1]['id']}"
    r = ok(ctx, name="lost", type="vibration", bodies=["assembly"], mesh="coarse", fixtures=[{"on": ctx["wall"]}],
           loads=[{"kind": "unbalance", "on": bore, "value": 5}, {"kind": "torque", "on": bore, "value": 5},
                  {"kind": "force", "on": last, "value": 1}],
           vibration={"watch": [f"tool={last}"], "mass": [f"{last} 10g"], "links": [f"{ctx['endA']} to {last} axial=50"]})
    build(admin, ctx["slug"], "from build123d import *\npart = Pos(4, 2, 4) * Sphere(4)\n", part="blk-b")      # one face
    s = admin.get(f"/api/sims/{r['study']}").json()
    text = " / ".join(s["checks"])
    assert "could not be checked" not in text and "index" not in text, text
    for name in ("output tool", "link 1 side b"):
        assert name in text, (name, text)
    out, err = setup(ctx, study="lost")
    assert not err, out
    problems = " / ".join(json.loads(out)["problems"])
    assert "could not be checked" not in problems and "index" not in problems, problems
    for bc in s["bcs"]:
        if bc["kind"] != "fixed":
            assert bc["blocked"] and bc["name"] in problems, (bc["name"], problems)
    run_r = admin.post(f"/api/sims/{r['study']}/run")
    assert run_r.status_code == 409 and all(x["name"] in run_r.text for x in s["bcs"] if x["kind"] != "fixed"), run_r.text
