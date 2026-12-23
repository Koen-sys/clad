"""The design improvement loop (contract 20 section 7). The logic tests replace the solver (improve._solve) by numbers the test
sets; builds, anchors and the assembly check are real. One test runs the whole loop with real small solves."""
import json
import threading

import pytest

from conftest import ROOT, new_user
from test_sim import build, needs_solver
from test_sim_assembly import add_inst, faces_of, new_project, two_blocks
from test_sim_mates import mate
from test_vibration_validation import face

OK = "the test allows this"                      # user_ok: every limit looser than the defaults needs it
BEAM = "from build123d import *\npart = Box({}, {}, {}, align=(Align.MIN, Align.CENTER, Align.MIN))\n"


def ends(admin, vid, length):
    """(clamped face, loaded face) of a beam along x."""
    fs = faces_of(admin, vid)
    return face(fs, "x", -1), face(fs, "x", 1)


class Project:
    def __init__(self, appmod, admin, name, size=(60, 8, 4)):
        from server import designer
        self.m, self.admin, self.designer = appmod, admin, designer
        self.slug = new_project(admin, name)
        self.vid = build(admin, self.slug, BEAM.format(*size))
        self.pid = admin.get(f"/api/projects/{self.slug}").json()["id"]
        self.part = admin.get(f"/api/projects/{self.slug}/parts").json()[0]["slug"]
        self.wall, self.tip = ends(admin, self.vid, size[0])

    def tool(self, tool_name, /, **inp):
        text, err = self.designer.run_tool(self.pid, tool_name, inp)
        assert not err, text
        return text

    def setup(self, goal="at_speed tip 30um", limits="mass_pct=60 sf_min=2 size_pct=none", static=True, user_ok=OK, **vib):
        common = {"bodies": [f"part:{self.part}"], "materials": [{"body": "all", "material": "S235"}], "mesh": "coarse",
                  "fixtures": [{"on": f"face:{self.wall}"}]}
        if static:
            self.tool("sim_setup", name="hold", type="static", loads=[{"kind": "force", "on": f"face:{self.tip}", "value": 10,
                                                                        "direction": "-z"}], **common)
        out = self.tool("sim_setup", name="shake", type="vibration",
                        loads=[{"kind": "force", "on": f"face:{self.tip}", "value": 10, "direction": "z"}],
                        vibration={"speeds": ["spindle 6000"], "watch": [f"tip=face:{self.tip}"], "goal": goal, "limits": limits,
                                   "parts": self.part, **({"user_ok": user_ok} if user_ok else {}),
                                   **({"static_study": "hold"} if static else {}), "modes": 6, **vib}, **common)
        r = json.loads(out)
        assert r["ready"], r
        self.sid = r["study"]
        return r

    def rebuild(self, size, part=None):
        build(self.admin, self.slug, BEAM.format(*size), part=part or self.part)

    def improve(self, note=""):
        return self.tool("sim_improve", study="shake", note=note)

    def rounds(self):
        r = self.admin.get(f"/api/sims/{self.sid}/rounds")
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def fake(monkeypatch):
    """Replace the two solves. fake.values = what the next round "measures"."""
    from server.sim import improve

    class Fake:
        values = {"amp": 40.0, "mass": 1.0, "sf": 8.0, "static_sf": 6.0, "static_disp": 0.1}
        calls, error, gate, runs, checks, check_error = 0, None, None, {}, [], None

        def set(self, **kw):
            self.values = {**self.values, **kw}

        def check(self, run, groups, factor):
            """A real solve with a guessed stiffness changed: `real` where given, else exactly what was predicted."""
            if self.check_error:
                raise improve.Failed(self.check_error)
            v, case = self.runs[run], (groups[0][1], factor)
            self.checks.append((run, *case))
            amp = (v.get("real") or {}).get(case, (v.get("guess") or {}).get(case, v["amp"]))
            return run, 0.0, {"results": [{"id": "o1", "name": "tip", "speeds": [{"amp_um": amp}], "peak": {"amp_um": amp * 3}}], "primary": "o1",
                              "margins": [], "mass": {"total_kg": 1.0, "bodies": []}, "stress": {"safety_factor": 4, "safety_factor_speed": 8, "worst_speed": {"value": 10.0}, "peak": {"value": 20.0}}}, {}

        def __call__(self, m, job, sid, what, check=None):
            if check:
                return self.check(*check)
            self.calls += 1
            if self.gate:
                assert self.gate.wait(30)
            if self.error:
                raise improve.Failed(f"{what} run 1 failed: {self.error}")
            v = self.values
            with m.db() as con:
                row = con.execute("SELECT * FROM sim_studies WHERE id=?", (sid,)).fetchone()
            cfg = json.loads(row["config"])
            if what == "static":
                return 1, 0.0, {"safety_factor": v["static_sf"], "max_disp": {"value": v["static_disp"]}}, {}
            from server.sim import store
            with m.db() as con:                                              # the touching faces of the real geometry
                p = con.execute("SELECT * FROM projects WHERE id=?", (row["project_id"],)).fetchone()
                found = store.diagnose(m, con, p, "vibration", store.load_config(row["config"]))["contacts"]
            at = [b["id"] for b in cfg["bodies"]]
            snap = {"bodies": [{"id": b["id"], "part": b["part"], "instance": b["instance"]} for b in cfg["bodies"]], "bcs": [],
                    "contacts": [{"a": at.index(c["a"]), "b": at.index(c["b"])} for c in found],
                    "vib": {"joints": cfg["vib"]["joints"], "links": []}}
            speeds = [{"amp_um": v["amp"]}]
            s = {"results": [{"id": "o1", "name": "tip", "speeds": speeds, "peak": {"amp_um": v["amp"] * 3}}], "primary": "o1",
                 "margins": [{"margin_pct": 40.0}], "mass": {"total_kg": v["mass"], "bodies": [{"kg": v["mass"]}]},
                 "stress": {"safety_factor": v["sf"] / 2, "safety_factor_speed": v["sf"], "worst_speed": {"value": 10.0},
                            "peak": {"value": 20.0}}}
            if v.get("push"):
                s["push"] = {"um_per_n": v["push"], "share": {b["id"]: v.get("share", {}).get(b["part"], 0.5) for b in cfg["bodies"]}}
            if v.get("guess"):
                s["effects"] = {"metric": "at_speed", "value": v["amp"], "guess": [
                    {"label": k, "factor": f, "value": x, "groups": [["joint", k, "drive"]]} for (k, f), x in v["guess"].items()]}
            self.runs[len(self.runs) + 1] = dict(v)
            return len(self.runs), 0.0, s, snap

    f = Fake()
    f.runs, f.checks = {}, []
    monkeypatch.setattr(improve, "_solve", f)
    return f


# ---------------------------------------------------------------------- the logic
def test_verdicts_and_round_list(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Verdicts")
    p.setup(goal="at_speed tip 10um", limits="mass_pct=10 sf_min=2 static_disp_pct=10 size_pct=none", max_rounds=20)
    r = p.rounds()
    assert (r["status"], r["baseline"], r["best"], r["rounds"], r["warnings"]) == ("no rounds", None, None, [], [])
    out = p.improve()
    assert "Round 1 of study" in out and ": baseline" in out and len(out) <= 1500, out
    assert fake.calls == 2                                              # vibration and static
    out = p.improve("again")
    assert out.startswith("nothing changed since round 1") and fake.calls == 2
    steps = [((60, 8, 4.5), {"amp": 30.0, "mass": 1.05}, "improved"),
             ((60, 8, 9), {"amp": 5.0, "mass": 2.0}, "rejected: mass of the parts 2 kg, +100%"),
             ((60, 8, 4.6), {"amp": 29.5, "mass": 1.05}, "no gain"),
             ((60, 8, 4.7), {"amp": 29.4, "mass": 1.05}, "levelled off"),
             ((60, 8, 4.8), {"amp": 20.0, "static_disp": 0.2}, "rejected: static displacement 0.2 mm, +100%"),
             ((60, 8, 4.9), {"amp": 20.0, "static_disp": 0.1, "sf": 1.5}, "rejected: safety factor 1.5"),
             ((60, 8, 5), {"amp": 9.0, "sf": 8.0}, "target met")]
    for i, (size, values, verdict) in enumerate(steps, 2):
        p.rebuild(size)
        fake.set(**values)
        out = p.improve(f"step {i}")
        assert out.startswith(f"Round {i} of study {p.sid} 'shake': {verdict}"), (verdict, out)
        assert len(out) <= 1500
    r = p.rounds()
    assert r["status"] == "target met" and r["baseline"] == 1 and r["best"] == 8 and [x["n"] for x in r["rounds"]] == list(range(1, 9))
    two = r["rounds"][1]
    assert r["design_rounds"] == {"used": 7, "max": 20, "left": 13} and r["setup_changes"] == []
    assert set(two) == {"n", "note", "verdict", "violated", "unverified", "guess", "metrics", "versions", "run", "static_run", "created"}
    assert set(two["metrics"]) == {"objective", "unit", "amp_um", "peak_um", "margin_pct", "sf", "mass_kg", "static_sf",
                                   "static_disp", "push_pct", "size"}
    assert two["metrics"]["objective"] == 30 and two["metrics"]["unit"] == "um" and two["metrics"]["size"] == [60, 8, 4.5]
    assert two["versions"] == {p.part: 2} and two["note"] == "step 2" and two["violated"] == []
    assert r["rounds"][2]["violated"][0].startswith("mass of the parts 2 kg") and two["run"] is None       # the faked runs do not exist


def test_new_baseline_when_the_question_changes_but_not_after_a_rebuild(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Baseline")
    p.setup()
    p.improve()
    p.rebuild((70, 8, 4))                                # longer: the tip face moves, it is still the same load
    fake.set(amp=50.0)
    out = p.improve()
    assert "new baseline" not in out and "Round 2" in out and "no gain" in out, out
    for change in ({"speeds": ["spindle 9000"]}, {"goal": "at_speed tip 20um"}, {"mass": [f"face:{p.tip} 50g"]}):
        p.tool("sim_setup", study="shake", vibration=change)
        out = p.improve()
        assert "new baseline: loads, speeds, goal or outputs changed" in out and ": baseline" in out, (change, out)
    wall, tip = p.wall, p.tip
    other = next(f["id"] for f in faces_of(admin, p.admin.get(f"/api/sims/{p.sid}").json()["version"]["id"])
                 if f["id"] not in (wall, tip))
    watch = {"watch": [f"tip=face:{other}"]}                                                  # another face watched
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": watch})
    assert err and "what 'tip' is measured on changed" in out, out
    p.tool("sim_setup", study="shake", vibration={**watch, "user_ok": "watch that face instead"})
    assert "new baseline" in p.improve()
    assert p.rounds()["baseline"] == 6 and p.rounds()["best"] == 6
    p.tool("sim_setup", study="shake", vibration={"max_rounds": 2})                           # not part of the question
    assert "nothing changed since round 6" in p.improve()


def test_limits_that_cannot_be_checked_and_a_weak_baseline(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Unchecked")
    p.setup(limits="sf_min=2 static_disp_pct=10 size_pct=none mass_pct=none", static=False)
    fake.set(sf=1.0)
    out = p.improve()
    assert "not checked: bending under the real loads (no static study); static safety factor (no static study)" in out, out
    assert "later rounds only count when" in out                   # no push check and no static study: said at the start
    assert "already in the baseline: safety factor 1 below 2" in out and ": baseline" in out
    p.rebuild((60, 8, 5))
    fake.set(amp=35.0, sf=1.1)                                     # still below 2, but not worse than the baseline
    out = p.improve()
    assert ": unverified: bending not checked" in out and "BENDING NOT CHECKED" in out and p.rounds()["best"] == 1, out
    p.rebuild((60, 8, 6))
    fake.set(amp=25.0, sf=0.5)
    assert "rejected: safety factor 0.5, below the baseline's 1" in p.improve()


def test_frozen_parts_interference_and_contacts(appmod, admin, fake):
    ctx = two_blocks(admin, "Imp Assembly")
    p = Project.__new__(Project)
    from server import designer
    p.m, p.admin, p.designer, p.slug = appmod, admin, designer, ctx["slug"]
    p.pid = admin.get(f"/api/projects/{ctx['slug']}").json()["id"]
    r = json.loads(p.tool("sim_setup", name="shake", type="vibration", bodies=["assembly"], mesh="coarse",
                          fixtures=[{"on": f"inst:{ctx['ia']} face:{ctx['wallA']}"}],
                          loads=[{"kind": "force", "on": f"inst:{ctx['ib']} face:{ctx['tipB']}", "value": 5, "direction": "z"}],
                          vibration={"speeds": ["6000"], "watch": [f"tip=inst:{ctx['ib']} face:{ctx['tipB']}"], "user_ok": OK,
                                     "goal": "peak tip", "parts": "blk-b", "limits": "sf_min=none mass_pct=none size_pct=none"}))
    assert r["ready"], r
    p.sid = r["study"]
    assert ": baseline" in p.improve()
    p.rebuild((30, 4, 5), part="blk-a")
    out = p.improve()
    assert "rejected: frozen part blk-a changed (v1 -> v2)" in out and "lost contact" not in out, out
    p.rebuild((30, 4, 4), part="blk-a")                       # v3: the same shape, still another version
    assert "frozen part blk-a changed (v1 -> v3)" in p.improve()
    p.tool("sim_setup", study="shake", vibration={"parts": "blk-a,blk-b", "user_ok": "you may change A too"})
    assert ": baseline" in p.improve()
    other = add_inst(admin, p.slug, "blk-b", (10, 0, 2), "C")             # overlaps A and B
    out = p.improve()
    assert "new interference" in out and "rejected" in out and "C" in out, out
    admin.delete(f"/api/projects/{p.slug}/assembly/instances/{other}")
    admin.patch(f"/api/projects/{p.slug}/assembly/instances/{ctx['ib']}", json={"at": [31, 0, 0]})     # pulled apart
    out = p.improve()
    assert f"lost contact inst:{ctx['ia']} - inst:{ctx['ib']}" in out, out


def test_failed_rounds_max_rounds_and_one_round_at_a_time(appmod, admin, fake):
    from server.sim import improve
    p = Project(appmod, admin, "Imp Failed")
    p.setup(goal="at_speed tip", max_rounds=3)
    fake.error = "out of memory"
    out = p.improve()
    assert ": failed: vibration run 1 failed: out of memory" in out and p.rounds()["baseline"] is None, out
    fake.error = None
    out = p.improve()                                      # a failed solve can be tried again without a change
    assert "Round 2" in out and "first baseline: not counted, 3 of 3 design rounds left" in out, out
    assert p.rounds()["baseline"] == 2 and p.rounds()["design_rounds"] == {"used": 0, "max": 3, "left": 3}
    # a failed build is a round, without solving, once
    r = admin.post(f"/api/projects/{p.slug}/parts/{p.part}/versions", json={"source": "part = nonsense", "message": "x"})
    assert r.status_code == 422
    calls = fake.calls
    out = p.improve("broke it")
    assert f"failed: build of {p.part} failed" in out and fake.calls == calls, out
    assert "design round 1 of 3, 2 left" in out                                        # a failed round counts
    assert "nothing changed since round 3" in p.improve()
    # "still running": the same round, not a second one
    p.rebuild((60, 8, 5))
    fake.set(amp=30.0)
    fake.gate = threading.Event()
    one = improve.step(appmod, p.pid, "shake", "slow", wait_s=0.2)
    two = improve.step(appmod, p.pid, "shake", "slow", wait_s=0.2)
    assert one["running"] and two["running"] and one["n"] == two["n"] == 4 and "call sim_improve again" in two["text"]
    assert p.rounds()["status"] == "running" and p.rounds()["rounds"][-1]["verdict"] == "running"
    fake.gate.set()
    out = p.improve()
    assert out.startswith("Round 4") and "design round 2 of 3, 1 left" in out and len(p.rounds()["rounds"]) == 4, out
    fake.gate = None
    p.rebuild((60, 8, 6))
    fake.set(amp=20.0)
    out = p.improve()
    assert ": max rounds" in out and "design round 3 of 3, the last one" in out, out
    p.rebuild((60, 8, 7))
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})
    assert err and out.startswith("max rounds: 3 of 3 design rounds used") and "best is round 5" in out, out
    assert len(p.rounds()["rounds"]) == 5


def test_a_lost_anchor_uses_no_round_and_says_what_to_pick(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Anchor")
    p.setup()
    p.improve()
    build(admin, p.slug, "from build123d import *\npart = Pos(30, 0, 4) * Sphere(4)\n", part=p.part)
    for _ in range(2):
        out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})
        assert err and out.startswith("No round was used or created") and fake.calls == 2, out
    assert f"study 'shake': " in out and "study 'hold': " in out and f"was face:{p.wall}" in out and "most likely face:0" in out, out
    assert f"clad sim set {p.slug} {p.sid} " in out and '--fix "part:' in out and '--force "part:' in out and '--watch "tip=part:' in out, out
    assert "needs the user's ok" in out and "10N 0,0,1" in out and len(out.split("\n")) >= 8, out
    r = p.rounds()
    assert len(r["rounds"]) == 1 and r["best"] == 1 and r["design_rounds"]["used"] == 0
    # the commands as written are accepted by the CLI's parser and by sim_setup
    for spec in cli_specs(out):
        if spec.get("study") == str(p.sid):
            spec.setdefault("vibration", {})["user_ok"] = OK
        p.tool("sim_setup", **spec)
    study = admin.get(f"/api/sims/{p.sid}").json()
    assert [b["face_ids"] for b in study["bcs"]] == [[0], [0]] and study["vib"]["outputs"][0]["face_ids"] == [0]


def test_a_part_turned_over_does_not_take_its_loads_along(appmod, admin, fake):
    """The part keeps its own coordinates when it is turned over, so its loads would jump to the other end without a word."""
    p = assembly_project(appmod, admin, "Imp Turned")
    p.improve("start")
    iid, tip = p.ctx["ib"], p.ctx["tipB"]
    r = admin.patch(f"/api/projects/{p.slug}/assembly/instances/{iid}", json={"at": [p.ctx["la"] + p.ctx["lb"], 0, 0], "rot": [0, 0, 180]})
    assert r.status_code == 200, r.text
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake", "note": "turned over"})
    assert err and out.startswith("No round was used or created") and fake.calls == 2, out
    assert "went along to another place" in out and "needs the user's ok" not in out, out
    for spec in cli_specs(out):                                    # picked again at the old place: without the user's ok
        p.tool("sim_setup", **spec)
    study = admin.get(f"/api/sims/{p.sid}").json()
    new = study["vib"]["outputs"][0]["face_ids"]
    assert new != [tip] and [b["face_ids"] for b in study["bcs"] if b["kind"] == "force"] == [new]
    fake.set(amp=30.0)
    out = p.improve("turned over")
    assert "improved" in out.split("\n")[0] and "new baseline" not in out and "setup changed" not in out and "violated" not in out, out
    # another place still needs the user's words
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"name": "shake", "vibration": {"watch": [f"tip=inst:{iid} face:{tip}"]}})
    assert err and "measured on changed" in out, out


def test_a_part_outside_the_static_study_is_named_as_unchecked(appmod, admin, fake):
    p = assembly_project(appmod, admin, "Imp Outside")
    a = f"inst:{p.ctx['ia']}"
    p.tool("sim_setup", name="hold", type="static", bodies=[a], fixtures=p.common["fixtures"],
           loads=[{**p.load, "on": f"{a} face:{face(faces_of(admin, p.ctx['va']), 'x', 1)}"}])
    assert "not checked: strength of blk-b under the static loads (not in the static study)" in p.improve("start")


def cli_specs(text):
    """The sim_setup input of every `clad sim set ...` line in an answer, parsed by bin/clad itself."""
    import shlex
    import sys
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader
    loader = SourceFileLoader("clad_cli_repick", str(ROOT / "bin/clad"))
    cli = module_from_spec(spec_from_loader("clad_cli_repick", loader))
    loader.exec_module(cli)
    out, argv = [], sys.argv
    cli.cmd_sim = lambda a: out.append({**cli._sim_spec(a, True), "study": a.args[2]})
    cli.heartbeat = lambda *a, **k: None
    try:
        for line in text.split("\n"):
            if line.startswith("clad sim set "):
                sys.argv = shlex.split(line)
                cli.main()
    finally:
        sys.argv = argv
    assert len(out) == 2
    return out


def test_hints_limits_near_the_edge_and_moved_instances(appmod, admin, fake, monkeypatch):
    from server.sim import improve
    p = assembly_project(appmod, admin, "Imp Hints", goal="at_speed tip 10um", max_rounds=8)
    solve = fake.__call__

    def with_reach(m, job, sid, what):
        n, t, s, snap = solve(m, job, sid, what)
        if what == "vibration":
            s["effects"] = {"items": [], "reach": {"best": fake.values["reach"], "metric": "at_speed"}}
        return n, t, s, snap
    monkeypatch.setattr(improve, "_solve", with_reach)
    fake.set(reach=33.0)
    out = p.improve()
    assert "looks out of reach within the limits by small changes" in out and "about 33 um" in out, out
    p.rebuild((30, 4, 3.9), part="blk-b")
    fake.set(reach=10.5, mass=1.104, amp=39.9)
    out = p.improve()
    assert "out of reach" not in out, out
    assert "mass of the parts 1.104 kg, +10.4% (limit +10%: at most 1.1 kg of parts; the attached --mass does not count)" in out, out
    for h, amp in ((3.8, 39.5), (3.7, 39.2)):
        p.rebuild((30, 4, h), part="blk-b")
        fake.set(mass=1.0, amp=amp)
        out = p.improve()
    assert ": levelled off" in out and "each gained under 5%; 5 design rounds left" in out and "different kind of change" in out, out
    asm = f"/api/projects/{p.slug}/assembly"
    admin.patch(f"{asm}/instances/{p.ctx['ib']}", json={"at": [31, 0, 0]})
    out = p.tool("sim_improve", study="shake", revert=True)
    assert f"clad asm {p.slug} move {p.ctx['ib']} --at=30,0,0 --rot=0,0,0" in out, out


def test_setup_refuses_bad_goals(appmod, admin):
    p = Project(appmod, admin, "Imp Goals")
    p.setup()
    for vib, text in (({"goal": "quiet"}, "start with at_speed"), ({"goal": "peak nose 5um"}, "nothing is called 'nose'"),
                      ({"limits": "weight=3"}, "unknown limit 'weight'"), ({"parts": "ghost"}, "no part 'ghost'"),
                      ({"parts": []}, "name the parts that may change"),
                      ({"static_study": "nope"}, "static_study"), ({"static_study": "shake"}, "not static"),
                      ({"speeds": []}, "needs running speeds")):
        out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {**vib, **(
            {"goal": "at_speed tip"} if "speeds" in vib else {})}})
        assert err and text in out, (vib, out)
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "hold"})
    assert err and "improve works on a vibration study" in out
    p.tool("sim_setup", study="shake", vibration={"goal": "none"})
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})
    assert err and "has no goal" in out and p.rounds()["status"] == "no goal", out


def test_revert_writes_the_best_source_and_builds_nothing(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Revert")
    p.setup()
    p.improve()
    p.rebuild((60, 8, 5))
    fake.set(amp=30.0)
    p.improve("thicker")
    p.rebuild((60, 8, 6))
    fake.set(amp=45.0)
    p.improve("worse")
    wd = appmod.work_dir(p.slug, p.part) / "part.py"
    before = admin.get(f"/api/projects/{p.slug}/parts/{p.part}/versions").json()
    r = admin.post(f"/api/sims/{p.sid}/improve", json={"revert": True})
    assert r.status_code == 200, r.text
    text = r.json()["text"]
    assert "best is round 2" in text and f"wrote v2 to {wd}" in text and "clad build" in text, text
    assert wd.read_text() == BEAM.format(60, 8, 5)
    assert admin.get(f"/api/projects/{p.slug}/parts/{p.part}/versions").json() == before
    out = p.tool("sim_improve", study="shake", revert=True)                  # a tool caller cannot read the work dir
    assert BEAM.format(60, 8, 5).strip() in out
    # a pruned version keeps its source in the database
    for h in range(10):
        p.rebuild((60, 8, 7 + h / 10))
    wd.write_text("junk")
    assert "wrote v2" in p.tool("sim_improve", study="shake", revert=True) and wd.read_text() == BEAM.format(60, 8, 5)


def test_runs_of_baseline_and_best_survive_pruning(appmod, admin, fake, monkeypatch):
    from server.sim import improve, store
    p = Project(appmod, admin, "Imp Prune")
    p.setup(static=False)
    fake.set(push=[1.0, 1.0, 1.0])
    p.improve()
    p.rebuild((60, 8, 5))
    fake.set(amp=30.0)
    p.improve()
    snap = json.dumps({"bodies": [{"version_id": p.vid, "version_num": 1, "material": {"key": "S235"}}]})
    with appmod.db() as con:
        for n in range(1, 8):
            con.execute("INSERT INTO sim_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,?,'done',?,?)",
                        (p.sid, p.pid, n, snap, 100.0 + n))
        for rnd, run in ((1, 1), (2, 2)):
            d = json.loads(con.execute("SELECT data FROM sim_rounds WHERE study_id=? AND n=?", (p.sid, rnd)).fetchone()[0])
            con.execute("UPDATE sim_rounds SET data=? WHERE study_id=? AND n=?",
                        (json.dumps({**d, "run": run, "run_created": 100.0 + run}), p.sid, rnd))
        assert improve.protected_runs(con, p.sid) == {1, 2}
    monkeypatch.setattr(store, "MAX_RUNS_KEPT", 3)
    from server.sim import routes
    routes.RUNNER._prune(p.sid)
    with appmod.db() as con:
        assert [r[0] for r in con.execute("SELECT n FROM sim_runs WHERE study_id=? ORDER BY n", (p.sid,))] == [1, 2, 5, 6, 7]
    assert [x["run"] for x in p.rounds()["rounds"]] == [1, 2]
    assert admin.delete(f"/api/sims/{p.sid}/runs/2").status_code == 204
    r = p.rounds()
    assert [x["n"] for x in r["rounds"]] == [1, 2] and [x["run"] for x in r["rounds"]] == [1, None] and r["best"] == 2


def test_other_users_and_deletion(appmod, admin, fake):
    other = new_user(appmod, "improve-other@example.com")
    p = Project(appmod, admin, "Imp Delete")
    p.setup()
    p.improve()
    assert other.get(f"/api/sims/{p.sid}/rounds").status_code == 404
    assert other.post(f"/api/sims/{p.sid}/improve", json={}).status_code == 404
    def rounds_left():
        with appmod.db() as con:
            return con.execute("SELECT COUNT(*) FROM sim_rounds WHERE project_id=?", (p.pid,)).fetchone()[0]
    assert rounds_left() == 1
    assert admin.delete(f"/api/sims/{p.sid}").status_code == 204
    assert rounds_left() == 0
    p.setup()
    p.improve()
    assert rounds_left() == 1
    assert admin.delete(f"/api/projects/{p.slug}").status_code == 204
    assert rounds_left() == 0


# ---------------------------------------------------------------------- what the user decided, enforced by the server
def assembly_project(appmod, admin, name, user_ok=None, **vib):
    """Two bonded blocks with a static study; only blk-b may change; default limits."""
    from server import designer
    ctx = two_blocks(admin, name)
    p = Project.__new__(Project)
    p.m, p.admin, p.designer, p.slug, p.ctx = appmod, admin, designer, ctx["slug"], ctx
    p.pid = admin.get(f"/api/projects/{ctx['slug']}").json()["id"]
    p.common = {"bodies": ["assembly"], "mesh": "coarse", "fixtures": [{"on": f"inst:{ctx['ia']} face:{ctx['wallA']}"}]}
    p.load = {"kind": "force", "on": f"inst:{ctx['ib']} face:{ctx['tipB']}", "value": 5, "direction": "z"}
    p.tool("sim_setup", name="hold", type="static", loads=[p.load], **p.common)
    r = json.loads(p.tool("sim_setup", name="shake", type="vibration", loads=[p.load], **p.common, vibration={
        "speeds": ["6000"], "watch": [f"tip=inst:{ctx['ib']} face:{ctx['tipB']}"], "goal": "at_speed tip", "parts": "blk-b",
        "static_study": "hold", **({"user_ok": user_ok} if user_ok else {}), **vib}))
    assert r["ready"], r
    p.sid = r["study"]
    return p


def test_each_limit_alone_rejects_and_round_nine_is_refused(appmod, admin, fake):
    p = assembly_project(appmod, admin, "Imp Limits")
    assert ": baseline" in p.improve()
    ctx, asm = p.ctx, f"/api/projects/{p.slug}/assembly"
    good = dict(fake.values)

    def rejected(text, height=None, **values):
        if height:                                                    # a change of the named part, outer size kept
            p.rebuild((30, 4, height), part="blk-b")
        fake.set(**{**good, "amp": 20.0, **values})                   # better than the baseline, but over one limit
        out = p.improve()
        assert ": rejected: " in out, out
        r = p.rounds()
        violated = r["rounds"][-1]["violated"]
        assert violated and all(text in v for v in violated), (text, violated)
        assert r["best"] == 1 and r["baseline"] == 1
    rejected("mass of the parts", height=3.9, mass=1.11)
    rejected("static displacement", height=3.8, static_disp=0.111)
    rejected("safety factor 1.9", height=3.7, sf=1.9)
    rejected("static safety factor 1.9", height=3.6, static_sf=1.9)
    p.rebuild((30.2, 4, 4), part="blk-b")                              # the named part, but the outer size grows 0.2 mm
    rejected("size x 60.2 mm, was 60")
    p.rebuild((30, 4, 4), part="blk-b")
    extra = add_inst(admin, p.slug, "blk-b", (10, 0, 0), "C")          # inside A and B: interference, same outer size
    rejected("new interference")
    admin.delete(f"{asm}/instances/{extra}")
    rejected("mass of the parts", height=3.4, mass=1.11)
    p.rebuild((30, 4, 4), part="blk-b")
    p.rebuild((30, 4, 3.9), part="blk-a")                              # a frozen part, size unchanged
    rejected("frozen part blk-a changed (v1 -> v2)")
    assert len(p.rounds()["rounds"]) == 9                              # the baseline and eight design rounds
    assert p.rounds()["design_rounds"] == {"used": 8, "max": 8, "left": 0}
    p.rebuild((30, 4, 4), part="blk-a")
    calls = fake.calls
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})
    assert err and "max rounds: 8 of 8 design rounds used" in out and "user_ok" in out, out
    r = admin.post(f"/api/sims/{p.sid}/improve", json={"wait": 60})
    assert r.status_code == 409 and "max rounds" in r.text and fake.calls == calls and len(p.rounds()["rounds"]) == 9
    p.tool("sim_setup", study="shake", vibration={"user_ok": "yes, go on"})
    assert "Round 10" in p.improve() and p.rounds()["user_ok"][-1]["text"] == "yes, go on"


def test_frozen_instances_and_bought_components(appmod, admin, fake):
    from server import library
    library.seed_missing(["bearing-608"])
    p = assembly_project(appmod, admin, "Imp Bought")
    added = p.designer.run_tool(p.pid, "library_add", {"slug": "bearing-608", "at": [10, 0, 6]})
    assert not added[1], added
    bought = next(x["slug"] for x in admin.get(f"/api/projects/{p.slug}/parts").json() if x["kind"] == "library")
    assert ": baseline" in p.improve()
    asm = f"/api/projects/{p.slug}/assembly"
    iid = next(i["id"] for i in admin.get(asm).json()["instances"] if i["part"] == bought)
    admin.patch(f"{asm}/instances/{iid}", json={"at": [12, 0, 6]})
    out = p.improve()
    assert f"instance {iid} of frozen part {bought} was moved" in out and ": rejected" in out, out
    admin.delete(f"{asm}/instances/{iid}")
    assert f"instance {iid} of frozen part {bought} was removed" in p.improve()
    add_inst(admin, p.slug, bought, (14, 0, 6))                   # back, but elsewhere (the freed id is used again)
    assert f"instance {iid} of frozen part {bought} was moved" in p.improve()
    add_inst(admin, p.slug, bought, (30, 0, 6), "second")
    assert f"of frozen part {bought} was added" in p.improve()
    # naming a bought component is not enough: it has to be confirmed with the user's words
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {"parts": f"blk-b,{bought}"}})
    assert err and f"lets a bought component change: {bought}" in out and "user_ok" in out, out
    r = json.loads(p.tool("sim_setup", study="shake", vibration={"parts": f"blk-b,{bought}", "user_ok": "move the bearing too"}))
    assert bought in r["vibration"]["goal"]
    assert ": baseline" in p.improve()
    iid = next(i["id"] for i in admin.get(asm).json()["instances"] if i["part"] == bought)
    admin.patch(f"{asm}/instances/{iid}", json={"at": [11, 0, 6]})
    assert "frozen" not in p.improve()


def test_loosening_needs_the_users_words(appmod, admin, fake, service):
    p = assembly_project(appmod, admin, "Imp Loosen")
    stored = lambda: admin.get(f"/api/sims/{p.sid}").json()["vib"]["goal"]                            # noqa: E731
    before = stored()
    for change, text in (({"limits": "mass_pct=20"}, "mass_pct 10 -> 20"), ({"limits": "sf_min=1.5"}, "sf_min 2 -> 1.5"),
                         ({"limits": "static_disp_pct=none"}, "static_disp_pct removed"), ({"limits": "size_pct=1"}, "size_pct 0 -> 1"),
                         ({"max_rounds": 9}, "max_rounds 8 -> 9"), ({"parts": "blk-a,blk-b"}, "adds part blk-a")):
        out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": change})
        assert err and "needs the user's ok" in out and text in out and stored() == before, (change, out)
        out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {**change, "user_ok": "yes do that"}})
        assert not err, out
        assert stored() != before and p.rounds()["user_ok"][-1] == {**p.rounds()["user_ok"][-1], "text": "yes do that", "what": text}
        p.tool("sim_setup", study="shake", vibration={"limits": "mass_pct=10 sf_min=2 static_disp_pct=10 size_pct=0",
                                                      "max_rounds": 8, "parts": "blk-b"})              # tightening is free
        assert stored() == before, change
    out = p.improve()
    assert 'user ok: "yes do that"' in out, out
    # the ways around it
    loose = {**before, "limits": {**before["limits"], "mass_pct": 50.0}}
    r = service.patch(f"/api/sims/{p.sid}", json={"vib": {"goal": loose}})
    assert r.status_code == 400 and "needs the user's ok" in r.text and stored() == before, r.text
    copy = service.post(f"/api/sims/{p.sid}/duplicate").json()
    r = service.patch(f"/api/sims/{copy['id']}", json={"vib": {"goal": loose}})
    assert r.status_code == 400, r.text
    r = service.post(f"/api/projects/{p.slug}/sims", json={"name": "new", "type": "vibration",
                                                           "config": {"bodies": copy["bodies"], "vib": {"goal": loose}}})
    assert r.status_code == 400, r.text
    p.tool("sim_setup", study="shake", vibration={"goal": "none"})                               # delete and set it again
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {
        "goal": "at_speed tip", "parts": "blk-b", "limits": "mass_pct=50"}})
    assert err and "mass_pct 10 -> 50" in out, out
    assert service.delete(f"/api/sims/{p.sid}").status_code == 204                               # and the whole study
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"name": "again", "type": "vibration", "loads": [p.load], **p.common,
                                                        "vibration": {"speeds": ["6000"], "goal": "at_speed tip", "parts": "blk-a",
                                                                      "watch": [f"tip={p.load['on']}"]}})
    assert err and "adds part blk-a" in out, out
    # the logged-in user in the window may set what they like
    r = admin.patch(f"/api/sims/{copy['id']}", json={"vib": {"goal": {**loose, "parts": ["blk-a", "blk-b"]}}})
    assert r.status_code == 200, r.text
    r = json.loads(p.tool("sim_setup", study=str(copy["id"]), vibration={"speeds": ["6000"]}))
    assert "may change blk-a, blk-b" in r["vibration"]["goal"] and "mass_pct=50" in r["vibration"]["goal"]


def test_a_new_baseline_keeps_the_references_and_the_count(appmod, admin, fake):
    p = assembly_project(appmod, admin, "Imp Trick", max_rounds=2)
    assert ": baseline" in p.improve()
    fake.set(mass=1.3)                                        # heavier, then "another question" to get a new baseline
    p.rebuild((30, 4, 3.9), part="blk-b")
    p.tool("sim_setup", study="shake", vibration={"speeds": ["9000"]})
    out = p.improve()
    assert "new baseline" in out and "rejected: mass of the parts 1.3 kg, +30%" in out, out
    assert p.rounds()["best"] == 1                            # a rejected design is no new start
    p.rebuild((30, 4, 4), part="blk-a")                       # a frozen part, then a smaller static load
    p.tool("sim_setup", study="hold", loads=[{**p.load, "value": 1}])
    fake.set(mass=1.0)
    out = p.improve()
    assert "frozen part blk-a changed (v1 -> v2)" in out and "static study's loads or fixtures changed" in out, out
    p.tool("sim_setup", study="hold", loads=[p.load])
    p.tool("sim_setup", study="shake", vibration={"speeds": ["12000"]})           # only the setup: free, but no reset
    out = p.improve()
    assert "Round 4" in out and "changed setup only, same geometry: not counted, 0 of 2 design rounds left" in out, out
    assert "nothing changed" in p.improve()
    p.rebuild((30, 4, 3.8), part="blk-b")
    p.tool("sim_setup", study="shake", vibration={"speeds": ["3000"]})             # a new baseline does not buy a design round
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})
    assert err and "max rounds: 2 of 2 design rounds" in out, out
    p.tool("sim_setup", study="shake", vibration={"user_ok": "start over from this design"})
    fake.set(mass=1.3)
    assert ": baseline" in p.improve()                        # new references: today's design


def test_the_locked_axis_warning_is_in_every_answer(appmod, admin, fake, service):
    from server.sim import improve, vibration
    p = assembly_project(appmod, admin, "Imp Warning", goal="at_speed tip 30um")
    mf = mate(service, p.ctx, "slider")
    want = vibration.locked_line([{"id": mf, "type": "slider", "effect": "bonded", "treatment": "locked"}])

    def has(text):
        assert want in text.split("\n") and len(text) <= 1500, text
    has(p.improve())                                                                                  # baseline
    has(p.improve())                                                                                  # nothing changed
    p.rebuild((30, 4, 3.9), part="blk-b")
    fake.gate = threading.Event()
    has(improve.step(appmod, p.pid, "shake", wait_s=0.2)["text"])                                     # still running
    assert p.rounds()["warnings"] == [want]
    fake.gate.set()
    fake.set(amp=10.0)
    out = p.improve()
    assert ": target met" in out
    has(out)
    has(p.tool("sim_improve", study="shake", revert=True).split("\nSources")[0][:1500])
    fake.error = "boom"
    p.rebuild((30, 4, 3.8), part="blk-b")
    has(p.improve())                                                                                  # failed
    r = admin.post(f"/api/sims/{p.sid}/improve", json={"wait": 30})
    has(r.json()["text"])
    g = p.rounds()
    assert g["warnings"] == [want]
    fake.error = None
    p.tool("sim_setup", study="shake", vibration={"max_rounds": 1})
    p.rebuild((30, 4, 3.7), part="blk-b")
    out, err = p.designer.run_tool(p.pid, "sim_improve", {"study": "shake"})                          # refused
    assert err
    has(out)
    # a long answer is shortened, the warning stays
    long = "Round 1\n" + "\n".join("x" * 200 for _ in range(20))
    cut = improve.with_lines(long, [want], 1500)
    has(cut)


def test_an_easier_goal_needs_the_users_words(appmod, admin, fake, service):
    p = assembly_project(appmod, admin, "Imp Goal", goal="at_speed tip 30um")             # the first goal is free
    ctx = p.ctx
    stored = lambda: admin.get(f"/api/sims/{p.sid}").json()["vib"]["goal"]                          # noqa: E731

    def setup(**vib):
        return p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": vib})

    def refused(text, **vib):
        before = admin.get(f"/api/sims/{p.sid}").json()["vib"]
        out, err = setup(**vib)
        assert err and "needs the user's ok" in out and text in out, (vib, out)
        assert admin.get(f"/api/sims/{p.sid}").json()["vib"] == before

    refused("target 30 -> 40 um", goal="at_speed tip 40um")
    refused("metric at_speed -> peak", goal="peak tip 30um")
    refused("max_rounds 8 -> 12", max_rounds=12)
    refused("min_gain_pct 5 -> 1", min_gain_pct=1)
    refused("what 'tip' is measured on changed", watch=[f"tip=inst:{ctx['ia']} face:{ctx['wallA']}"])
    out, err = setup(watch=[f"tip=inst:{ctx['ib']} face:{ctx['tipB']}"], max_rounds=6, min_gain_pct=8, goal="at_speed tip 20um")
    assert not err, out                                                    # the same face again, everything else tighter
    refused("target 20 -> 30 um", goal="at_speed tip 30um")               # tighter is the new mark
    out, err = setup(goal="at_speed tip")                                  # no target at all: harder ...
    assert not err, out
    refused("target 20 -> 25 um", goal="at_speed tip 25um")               # ... and no way round the old one
    out, err = setup(goal="margin 25%")
    assert err and "metric at_speed -> margin" in out, out
    refused("judged point tip -> wall", watch=[f"tip=inst:{ctx['ib']} face:{ctx['tipB']}", f"wall=inst:{ctx['ia']} face:{ctx['wallA']}"],
            goal="at_speed wall")
    # the pair the goal refers to
    out, err = setup(user_ok="judge the tip against the wall", relative=["tip-wall"], goal="at_speed tip-wall 30um",
                     watch=[f"tip=inst:{ctx['ib']} face:{ctx['tipB']}", f"wall=inst:{ctx['ia']} face:{ctx['wallA']}"])
    assert not err, out
    refused("what 'tip-wall' is measured on changed", watch=[f"tip=inst:{ctx['ib']} face:{ctx['tipB']}",
                                                             f"wall=inst:{ctx['ib']} face:{ctx['tipB']}"])
    # REST with service access goes through the same gate; the window does not
    easier = {"vib": {"goal": {**stored(), "target": 99.0}}}
    r = service.patch(f"/api/sims/{p.sid}", json=easier)
    assert r.status_code == 400 and "target 30 -> 99 um" in r.text, r.text
    assert admin.patch(f"/api/sims/{p.sid}", json=easier).status_code == 200 and stored()["target"] == 99
    out, err = setup(goal="at_speed tip-wall 99um")
    assert not err, out


def test_margin_goal_a_lower_target_is_easier(appmod, admin, fake):
    p = assembly_project(appmod, admin, "Imp Margin", goal="margin 25%")
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {"goal": "margin 10%"}})
    assert err and "target 25 -> 10 %" in out, out
    out, err = p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {"goal": "margin 40%"}})
    assert not err, out


def test_every_answer_names_setup_changes_since_the_start(appmod, admin, fake):
    p = assembly_project(appmod, admin, "Imp Changes", goal="at_speed tip 30um", damping=0.02)
    ctx = p.ctx
    assert "setup changed" not in p.improve() and p.rounds()["setup_changes"] == []
    p.tool("sim_setup", study="shake", vibration={"damping": 0.05})
    fake.set(amp=10.0)
    out = p.improve()                                                      # "target met", by damping alone
    line = "setup changed since the start: damping 0.02 -> 0.05"
    assert ": target met" in out and out.split("\n")[1] == line and len(out) <= 1500, out
    assert line in p.improve() and line in p.tool("sim_improve", study="shake", revert=True)    # nothing changed, revert
    assert p.rounds()["setup_changes"] == ["damping 0.02 -> 0.05"]
    p.tool("sim_setup", study="shake", loads=[{**p.load, "value": 2}], vibration={
        "speeds": ["3000"], "links": [f"inst:{ctx['ia']} face:{ctx['wallA']} to inst:{ctx['ib']} face:{ctx['tipB']} axial=500"]})
    changes = p.rounds()["setup_changes"]
    assert len(changes) == 4 and any(c.startswith("speeds ") and "3000" in c for c in changes), changes
    assert any(c.startswith(f"force on inst:{ctx['ib']} magnitude 5") and "magnitude 2" in c for c in changes), changes
    assert any(c.startswith("link ") and "none -> axial=500" in c for c in changes), changes
    out = p.improve()
    assert out.split("\n")[1].startswith("setup changed since the start: damping 0.02 -> 0.05; speeds ") and len(out) <= 1500, out
    p.tool("sim_setup", study="shake", vibration={"user_ok": "this is the new start"})
    assert "setup changed" not in p.improve() and p.rounds()["setup_changes"] == []


def test_joint_stiffness_is_a_setup_change(appmod, admin, fake, service):
    p = assembly_project(appmod, admin, "Imp Joint")
    mf = mate(service, p.ctx, "slider")
    p.tool("sim_setup", study="shake", vibration={"joints": [f"{mf} drive=8000"]})
    p.improve()
    p.tool("sim_setup", study="shake", vibration={"joints": [f"{mf} drive=20000"]})
    out = p.improve()
    assert f"joint stiffness of mate {mf} drive=8000 -> drive=20000" in out and "not counted" in out, out


# ---------------------------------------------------------------------- the whole loop, really solved
def test_a_round_without_checked_bending_never_counts(appmod, admin, fake):
    """The Desktop CNC case: the static study only holds another part than the one that gets weaker."""
    p = assembly_project(appmod, admin, "Imp Bending")
    a = f"inst:{p.ctx['ia']}"
    p.tool("sim_setup", name="hold", type="static", bodies=[a], fixtures=p.common["fixtures"],
           loads=[{**p.load, "on": f"{a} face:{face(faces_of(admin, p.ctx['va']), 'x', 1)}"}])
    fake.set(push=[1.0, 2.0, 1.0], share={"blk-b": 0.3})
    p.improve("start")
    steps = [({"amp": 30.0, "push": [1.0, 2.0, 1.24]}, "rejected: ", "gives way 24% more under a push along z"),
             ({"amp": 30.0, "push": [1.0, 2.0, 1.05], "share": {"blk-b": 0.0}}, "improved", "+5% since the start (worst direction: z)"),   # loaded at the start
             ({"amp": 20.0, "push": None}, "unverified: bending not checked", "the start has no push check")]
    for i, (values, verdict, text) in enumerate(steps, 2):
        p.rebuild((30, 4, 4 - i / 100), part="blk-b")
        fake.set(**values)
        out = p.improve()
        assert f": {verdict}" in out and text in out, out
    r = p.rounds()
    assert r["best"] == 3 and r["rounds"][3]["unverified"] and r["rounds"][2]["metrics"]["push_pct"] == 5
    assert ": max" not in out and "best so far: round 3" in out


@pytest.mark.parametrize("held", [True, False])
def test_a_part_the_push_does_not_load_must_be_in_the_static_study(appmod, admin, fake, held):
    p = assembly_project(appmod, admin, f"Imp Off Path {held}")
    if not held:                                                       # the static study holds blk-a only
        a = f"inst:{p.ctx['ia']}"
        p.tool("sim_setup", name="hold", type="static", bodies=[a], fixtures=p.common["fixtures"],
               loads=[{**p.load, "on": f"{a} face:{face(faces_of(admin, p.ctx['va']), 'x', 1)}"}])
    fake.set(push=[1.0, 1.0, 1.0], share={"blk-b": 0.0})
    p.improve("start")
    p.rebuild((30, 4, 3.9), part="blk-b")
    fake.set(amp=5.0)
    out = p.improve()
    assert (": improved" if held else ": unverified: bending of blk-b not checked") in out, out
    assert p.rounds()["best"] == (2 if held else 1)


def test_stiffer_joints_cannot_hide_a_weaker_part(appmod, admin, fake):
    from server.sim import improve
    ref = {}
    was = {"push_um": [1.0, 2.0, 4.0], "hold_key": "a", "geo": "g1"}
    assert improve.push_factor(ref, was, True) == [1, 1, 1]
    assert improve.push_factor(ref, {**was, "geo": "g2", "push_um": [1.0, 2.0, 4.8]}, False)[2] == pytest.approx(1.2)
    # supports made stiffer and the part changed at once: unknown; the same geometry measured first: the factor carries over
    assert improve.push_factor(ref, {"push_um": [0.5, 1.0, 2.0], "hold_key": "b", "geo": "g3"}, False) is None
    assert improve.push_factor(ref, {"push_um": [0.5, 1.0, 2.4], "hold_key": "b", "geo": "g2"}, False)[2] == pytest.approx(1.2)
    assert improve.push_factor(ref, {"push_um": [0.5, 1.0, 2.0], "hold_key": "b", "geo": "g3"}, False) == pytest.approx([1, 1, 1])


def test_a_static_study_linked_after_the_change_is_no_reference(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Late Static")
    p.setup(limits="sf_min=2 static_disp_pct=10 size_pct=none mass_pct=none", static=False)
    p.improve("start")
    p.rebuild((60, 8, 3))
    p.tool("sim_setup", name="hold", type="static", bodies=[f"part:{p.part}"], materials=[{"body": "all", "material": "S235"}],
           fixtures=[{"on": f"face:{p.wall}"}], loads=[{"kind": "force", "on": f"face:{p.tip}", "value": 10, "direction": "-z"}])
    p.tool("sim_setup", study="shake", vibration={"static_study": "hold"})
    fake.set(amp=20.0, static_disp=0.3)
    out = p.improve("thinner, and only now a static study")
    assert ": unverified" in out and "linked after the parts changed" in out, out
    p.rebuild((60, 8, 2.9))
    assert ": unverified" in p.improve("again")


RAILS = ("40000 N/mm of rails", 0.6), ("40000 N/mm of rails", 1.6)
SCREW = ("7000 N/mm of screw", 0.6), ("7000 N/mm of screw", 1.6)
ALL = ("all guessed values", 0.6), ("all guessed values", 1.6)


def cases(*values):
    """{case: value} for rails, screw and all together, each with the guess 40 % lower and 60 % higher."""
    return dict(zip((*RAILS, *SCREW, *ALL), values))


def guess_project(appmod, admin, fake, name, **vib):
    p = Project(appmod, admin, name)
    p.setup(**vib)
    fake.set(guess=cases(44.0, 38.0, 48.0, 36.0, 52.0, 34.0))
    p.improve("start")
    fake.checks.clear()
    p.rebuild((60, 8, 4.5))
    return p


def test_a_gain_that_depends_on_a_guess_is_rejected(appmod, admin, fake):
    p = guess_project(appmod, admin, fake, "Imp Guess")
    fake.set(amp=32.0, guess=cases(43.0, 30.0, 58.0, 28.0, 90.0, 27.0))              # 20 % better, far worse when the screw is softer
    out = p.improve("lighter")
    assert "Round 2" in out and ": guess-dependent" in out.split("\n")[0], out
    assert "NOT ACCEPTED: 20% better than the start only if the guessed stiffness is right; 73.1% worse with all guessed values 40% lower" in out, out
    assert "it depends most on the 7000 N/mm of screw: ask the user for a datasheet or measured value" in out and len(out) <= 1500, out
    assert fake.checks == []                                                          # that clear: no solve needed
    r = p.rounds()
    assert r["best"] == 1 and r["rounds"][1]["guess"]["ok"] is False and r["rounds"][1]["guess"]["ask"] == SCREW[0][0]
    p.rebuild((60, 8, 4.7))                                                           # the next round is compared with the start, not with that one
    fake.set(amp=33.0, guess=cases(30.0, 28.0, 32.0, 26.0, 34.0, 24.0))
    out = p.improve("stiffer")
    assert ": improved" in out and "holds when the guesses are off: still at least" in out and p.rounds()["best"] == 3, out


def test_a_robust_gain_is_accepted_after_solving_the_close_cases(appmod, admin, fake):
    p = guess_project(appmod, admin, fake, "Imp Robust")
    fake.set(amp=36.0, guess=cases(39.6, 34.2, 43.2, 32.4, 46.8, 30.6))               # 10 % better everywhere
    out = p.improve("thicker")
    assert ": improved" in out and "still at least 10% better" in out and "solved)" in out, out
    seen = {c[1:] for c in fake.checks}
    assert set(ALL) <= seen and len(seen) == 3 and p.rounds()["best"] == 2, fake.checks      # both together, the weakest single one


def test_a_close_call_is_decided_by_the_solve_not_by_the_prediction(appmod, admin, fake):
    p = guess_project(appmod, admin, fake, "Imp Close")
    good = cases(39.6, 34.2, 43.2, 32.4, 46.8, 30.6)
    fake.set(amp=36.0, guess=good, real={ALL[0]: 53.0})                               # predicted 10 % better, solved 1.9 % worse
    out = p.improve("thicker")
    assert ": guess-dependent" in out and "1.9% worse with all guessed values 40% lower (solved: 52 -> 53 um)" in out, out
    p.rebuild((60, 8, 4.7))
    fake.set(real={SCREW[0]: 48.5, ALL[0]: 50.0})                                     # a single value that the prediction got wrong
    out = p.improve("other")
    assert ": guess-dependent" in out and "with 7000 N/mm of screw 40% lower (solved" in out and p.rounds()["best"] == 1, out
    p.rebuild((60, 8, 4.9))
    fake.set(real=None)
    fake.check_error = "vibration run 9 failed: out of memory"
    out = p.improve("third")
    assert ": guess-dependent" in out and "could not be confirmed with a real solve" in out and p.rounds()["best"] == 1, out


def test_the_value_that_matters_most_is_the_one_that_helps_when_known(appmod, admin, fake):
    """No single guess turns the gain, both together do: name the one that restores it when it is known and the other is still off."""
    from server.sim.improve import robust
    goal = {"metric": "at_speed", "target": None}

    def data(value, *v, **without):
        c = [{"label": k, "factor": f, "value": x} for (k, f), x in cases(*v).items()]
        c[4]["without"] = {RAILS[0][0]: without["rails"], SCREW[0][0]: without["screw"]}
        return {"metrics": {"objective": value}, "guess": {"cases": c, "predicted": True}}
    base = data(40.0, 44.0, 38.0, 48.0, 36.0, 40.0, 34.0, rails=48.0, screw=44.0)
    real = {("base", *ALL[0]): 40.0, ("now", *ALL[0]): 50.0}
    solve = lambda who, x: real[(who, x["label"], x["factor"])]                                                      # noqa: E731
    got = robust(goal, base, data(36.0, 40.0, 34.0, 43.0, 32.0, 50.0, 30.0, rails=49.0, screw=40.0), solve)
    assert not got["ok"] and got["ask"] == SCREW[0][0] and got["ask_enough"] is True, got
    got = robust(goal, base, data(36.0, 40.0, 34.0, 43.0, 32.0, 50.0, 30.0, rails=52.0, screw=45.0), solve)
    assert got["ask"] == SCREW[0][0] and got["ask_enough"] is False, got


def test_target_met_needs_the_target_with_other_guesses_too(appmod, admin, fake):
    p = guess_project(appmod, admin, fake, "Imp Target")                              # the goal: at most 30 um
    fake.set(amp=20.0, guess=cases(24.0, 18.0, 28.0, 17.0, 36.0, 16.0))
    out = p.improve("stiffer")
    assert ": improved" in out and "target met" not in out.split("\n")[0], out
    assert "the target is only met if the guessed stiffness is right: 36 um with all guessed values 40% lower; most on the 7000 N/mm of screw" in out, out
    p.rebuild((60, 8, 6))
    fake.set(amp=15.0, guess=cases(16.0, 14.0, 17.0, 13.0, 19.0, 12.0))
    assert ": target met" in p.improve("much stiffer")


def test_a_start_that_meets_the_target_only_with_the_guess(appmod, admin, fake):
    p = Project(appmod, admin, "Imp Start Target")
    p.setup()
    fake.set(amp=29.0, guess=cases(29.5, 28.0, 29.6, 28.0, 29.8, 27.0), real={ALL[0]: 31.0})
    out = p.improve("start")
    assert ": baseline" in out and "the target is only met if the guessed stiffness is right: 31 um" in out, out


def test_a_crash_in_the_guess_check_never_counts(appmod, admin, fake, monkeypatch):
    from server.sim import improve
    p = guess_project(appmod, admin, fake, "Imp Crash")
    fake.set(amp=20.0)
    monkeypatch.setattr(improve, "robust", lambda *a, **k: 1 / 0)
    out = p.improve("x")
    assert "failed: internal error" in out and p.rounds()["best"] == 1, out


def test_a_guess_cannot_be_relabelled_as_known(appmod, admin, fake, service):
    p = assembly_project(appmod, admin, "Imp Relabel")
    mf = mate(service, p.ctx, "slider")

    def joint(text, **kw):
        return p.designer.run_tool(p.pid, "sim_setup", {"study": "shake", "vibration": {"joints": [f"{mf} {text}"], **kw}})

    def sources():
        return p.admin.get(f"/api/sims/{p.sid}").json()["stiffness_sources"]
    assert not joint("drive=8000 basis=estimate")[1]
    p.improve()
    used = p.rounds()
    for basis in ("datasheet", "measured", "THK"):
        out, err = joint(f"drive=8000 basis={basis}")
        assert err and "cannot be called known without the user, nothing was changed" in out and "8000" in out, out
    out, err = joint("drive=8000 basis=datasheet", user_ok="yes go ahead")                       # agreeing is not giving the value
    assert err and "cannot be called known" in out, out
    assert [x["state"] for x in sources()] == ["guess"]
    out, err = joint("drive=9000 basis=datasheet")                                               # a new claim: allowed, still a guess
    assert not err and "9000 N/mm" in out and "not confirmed by the user: counts as a guess" in out, out
    assert sources()[0]["state"] == "guess"
    out, err = joint("drive=9000 basis=datasheet", user_ok="the datasheet says 9.000 N/mm")
    row = sources()[0]
    assert not err and row["state"] == "known" and row["said"] == "the datasheet says 9.000 N/mm" and "given by the user" in row["source"], (out, row)
    assert p.rounds()["rounds"][0]["n"] == used["rounds"][0]["n"] and "Round 2" in p.improve()   # no fresh count for giving a value
    assert not joint("drive=9500 basis=datasheet")[1] and sources()[0]["state"] == "guess"       # another value: not what the user gave


def test_a_value_typed_in_the_window_is_known(appmod, admin, fake, service):
    p = assembly_project(appmod, admin, "Imp Typed")
    mf = str(mate(service, p.ctx, "slider"))
    cfg = lambda k, basis: {"vib": {**p.admin.get(f"/api/sims/{p.sid}").json()["vib"], "joints": {mf: {"drive": k, "basis": basis}}}}    # noqa: E731
    state = lambda: [x["state"] for x in p.admin.get(f"/api/sims/{p.sid}").json()["stiffness_sources"]]                               # noqa: E731
    assert p.admin.patch(f"/api/sims/{p.sid}", json=cfg(8000, "estimate")).status_code == 200 and state() == ["guess"]
    r = service.patch(f"/api/sims/{p.sid}", json=cfg(8000, "datasheet"))
    assert r.status_code >= 400 and "without the user" in r.text and state() == ["guess"], r.text
    assert p.admin.patch(f"/api/sims/{p.sid}", json=cfg(8000, "datasheet")).status_code == 200 and state() == ["known"]


def test_numbers_in_the_users_words():
    from server.sim.known import is_guess, numbers
    assert {40000.0} == numbers("40.000 N/mm") == numbers("40,000") == numbers("40 000 N/mm") == numbers("4e4") == numbers("40 kN/mm") == numbers("40 N/um")
    assert numbers("yes, fine") == set() and 7.5 in numbers("7,5")
    assert is_guess("") and is_guess("datasheet") and is_guess("estimate") and not is_guess("datasheet, given by the user") and not is_guess("spring rate")


def test_the_loop_can_be_switched_off(appmod, admin, fake, monkeypatch):
    import os
    import subprocess
    import sys
    from server.sim import improve
    p = Project(appmod, admin, "Imp Off")
    p.setup()
    assert admin.get(f"/api/sims/{p.sid}").json()["improve"] is True
    monkeypatch.setattr(improve, "ENABLED", False)
    for r in (admin.get(f"/api/sims/{p.sid}/rounds"), admin.post(f"/api/sims/{p.sid}/improve", json={"note": "x"})):
        assert r.status_code == 403 and "switched off" in r.json()["detail"]
    study = admin.get(f"/api/sims/{p.sid}").json()
    assert study["improve"] is False and study["type"] == "vibration"
    for name, inp in (("sim_improve", {"study": "shake"}), ("sim_setup", {"study": "shake", "vibration": {"goal": "at_speed tip 5um"}})):
        text, err = p.designer.run_tool(p.pid, name, inp)
        assert err and "switched off" in text, text
    p.tool("sim_setup", study="shake", vibration={"speeds": ["spindle 7000"]})                     # the simulation itself still works
    code = ("from server import designer as d, mcp_server as s; assert len(s.TOOLS) > 20; "
            "assert 'sim_improve' not in str(d.TOOLS) + d.SYSTEM_PROMPT + s.INSTRUCTIONS + str(list(s.TOOLS)); print('clean')")
    data = appmod.DATA / "switch-off"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "CLAD_SIM_IMPROVE": "0", "CLAD_DATA": str(data), "CLAD_WORK": str(data / "work")})
    assert out.stdout.strip().endswith("clean"), out.stderr[-800:]


@needs_solver
def test_a_thinner_part_that_shakes_less_but_gives_way_is_rejected(appmod, admin, capsys):
    """Real solves, no static study: running just above the resonance, a thinner beam moves away from it and bends far more."""
    p = Project(appmod, admin, "Imp Thinner")
    p.setup(goal="at_speed tip 0.01um", limits="mass_pct=10 sf_min=none static_disp_pct=10 size_pct=none", static=False, speeds=["spindle 60000"])
    first = p.improve("start")
    p.rebuild((60, 8, 3.6))
    out = p.improve("height 4 -> 3.6 mm")
    r = p.rounds()
    a, b = (x["metrics"] for x in r["rounds"])
    assert b["amp_um"] < 0.8 * a["amp_um"] and b["push_pct"] == pytest.approx(((4 / 3.6) ** 3 - 1) * 100, rel=0.03), (first, out)
    assert ": rejected: tip gives way" in out and r["best"] == 1, out
    with admin.stream("GET", f"/api/sims/{p.sid}/runs/1") as x:
        x.read()
        push = x.json()["summary"]["push"]["um_per_n"]
    theory = 60 ** 3 / (3 * 210000 * 8 * 4 ** 3 / 12) * 1000                                          # F L3 / 3 E I, um per N
    assert push[2] == pytest.approx(theory, rel=0.03)
    with capsys.disabled():
        print(f"\n{out}\npush z {push[2]:.4g} um/N, beam theory {theory:.4g}")


@needs_solver
def test_the_whole_loop_with_real_solves(appmod, admin, capsys):
    p = Project(appmod, admin, "Imp Real")
    setup = p.setup(goal="at_speed tip 30um", limits="mass_pct=60 sf_min=2 static_disp_pct=10 size_pct=none")
    out = [json.dumps(setup, separators=(",", ":")), p.improve()]
    assert ": baseline" in out[-1] and "static disp" in out[-1], out[-1]
    p.rebuild((60, 8, 5))
    out.append(p.improve("height 4 -> 5 mm"))
    assert ": improved" in out[-1], out[-1]
    p.rebuild((60, 30, 5))
    out.append(p.improve("width 8 -> 30 mm"))
    assert ": rejected: mass of the parts" in out[-1], out[-1]
    out.append(p.improve("nothing"))
    assert out[-1].startswith("nothing changed since round 3"), out[-1]
    p.rebuild((60, 8, 6))
    out.append(p.improve("height 6 mm, width back to 8"))
    assert not any("out of reach" in x for x in out), "the target is reached below, so no round may call it out of reach"
    assert ": target met" in out[-1] and all(len(x) <= 1500 for x in out[1:] if not x.startswith("nothing")), out[-1]
    r = p.rounds()
    assert r["baseline"] == 1 and r["best"] == 4 and all(x["run"] and x["static_run"] for x in r["rounds"])
    amp = [x["metrics"]["amp_um"] for x in r["rounds"]]
    assert amp[1] == pytest.approx(amp[0] * 0.8 ** 3, rel=0.05) and amp[3] == pytest.approx(amp[0] / 1.5 ** 3, rel=0.05)
    result = p.tool("sim_results", study="shake")
    assert "at running speed" in result and "tip:" in result
    s = admin.get(f"/api/sims/{p.sid}/runs/1").json()["summary"]["stress"]
    assert s["safety_factor_speed"] > s["safety_factor"] > 0
    with capsys.disabled():
        print("\n" + "\n\n".join(f"{x}\n({len(x)} characters)" for x in [*out, result]))


@needs_solver
def test_guessed_support_robust_and_dependent_gain_with_real_solves(appmod, admin, capsys):
    """The same thicker beam on a guessed support. Far below the resonance it is better whatever the support; just below it, a softer
    support puts the old beam past the resonance and the thicker one on it."""
    p = Project(appmod, admin, "Imp Real Guess")
    soft = {"fixtures": [{"on": f"face:{p.wall}", "stiffness": "400000", "basis": "estimate"}]}

    def study(rpm):
        p.setup(goal="at_speed tip 0.01um", limits="mass_pct=60 sf_min=none static_disp_pct=10 size_pct=none", static=False, speeds=[f"spindle {rpm}"])
        p.tool("sim_setup", study="shake", **soft)
        out = [p.improve("start")]
        p.rebuild((60, 8, 5))
        return [*out, p.improve("height 4 -> 5 mm")]
    first, out = study(6000)
    assert ": baseline" in first and ": improved" in out and "holds when the guesses are off" in out, out
    f1 = admin.get(f"/api/sims/{p.sid}/runs/1").json()["summary"]["modes"][0]["freq"]
    p.rebuild((60, 8, 4))
    first, bad = study(round(60 * 0.97 * f1))
    assert ": baseline" in first and ": guess-dependent" in bad and "NOT ACCEPTED" in bad and "40% lower" in bad, bad
    assert p.rounds()["best"] == 3, p.rounds()["best"]
    with capsys.disabled():
        print(f"\nfirst mode {f1:.4g} Hz\n{out}\n\n{bad}")
