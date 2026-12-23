"""Contract 18 through the Claudes' tools: the built-in designer's run_tool and loop, and MCP. Few builds, shared."""
import json

import pytest

from conftest import BOX, new_user, text_msg, tool_msg
from test_designer import setup  # noqa: F401  (fixture)
from test_designer_assembly import context, fails, ok, strict_usage
from test_springs import BLOCK, MIN, SPRING, add, face, insts, new_project


@pytest.fixture(scope="module")
def own(appmod, admin):
    """block (top face = seat A), block above it (bottom face = seat B), a free spring; and another user's project."""
    slug = new_project(admin, "Spring Tools", [("block", BLOCK), ("spring", SPRING)])
    a = add(admin, slug, "block", at=[0, 0, 0])
    b = add(admin, slug, "block", at=[0, 0, 35])
    s = add(admin, slug, "spring", at=[60, 0, 0])
    vid = insts(admin, slug)[a]["version_id"]
    other = new_user(appmod, "springother@example.com")
    fslug = new_project(other, "Spring Foreign", [("block", BLOCK), ("spring", SPRING)])
    fa, fs = add(other, fslug, "block"), add(other, fslug, "spring", at=[60, 0, 0])
    with appmod.db() as con:
        p, fp = appmod.project_row(con, slug), appmod.project_row(con, fslug)
    return {"slug": slug, "pid": p["id"], "uid": p["owner_id"], "a": a, "b": b, "s": s,
            "top": f"{a}:face:{face(admin, vid, 5, 1)}", "bottom": f"{b}:face:{face(admin, vid, 0, -1)}",
            "fpid": fp["id"], "fslug": fslug, "fa": fa, "fs": fs}


def listed(pid):
    return {i["instance"]: i for i in json.loads(ok(pid, "assembly_list"))["instances"]}


def height(line):
    return line["bbox"]["max"][2] - line["bbox"]["min"][2]


def mcp(own, name, **args):
    from server import mcp_server
    return mcp_server.TOOLS[name]["fn"](mcp_server.Call(own["uid"], {"project": own["slug"], **args}, {}))


def test_spring_set_is_a_non_strict_tool():
    from server import designer
    tool, = [t for t in designer.TOOLS if t["name"] == "spring_set"]
    assert not tool.get("strict") and tool["input_schema"]["additionalProperties"] is False
    n, optional, unions, bad = strict_usage(designer.TOOLS)
    assert n <= 20 and optional <= 24 and unions <= 16 and not bad


def test_spring_set_modes(own):
    pid, s = own["pid"], own["s"]
    out = ok(pid, "spring_set", instance=s, length=22)
    assert out.startswith(f"spring #{s} ") and "length, gap 22," in out and "length 22 mm, compression 28 mm" in out and "[ok]" in out
    rate = listed(pid)[s]["spring"]["rate"]
    out = ok(pid, "spring_set", instance=float(s), force=rate * 10)
    assert "length 40 mm" in out, out
    out = ok(pid, "spring_set", instance=s, between_a=own["top"], between_b=own["bottom"])
    assert f"between {own['top']} and {own['bottom']}, gap 30, length 30 mm" in out, out
    out = ok(pid, "spring_set", instance=s, free=True)
    assert "none, gap 50, length 50 mm, compression 0 mm" in out, out
    assert "spring" not in listed(pid)[own["a"]]


def test_spring_set_errors(own):
    pid, s = own["pid"], own["s"]
    before = listed(pid), listed(own["fpid"])
    one = "give exactly one of"
    fails(pid, "spring_set", {"instance": s}, one)
    fails(pid, "spring_set", {"instance": s, "free": False}, one)
    fails(pid, "spring_set", {"instance": s, "length": 20, "free": True}, one)
    fails(pid, "spring_set", {"instance": s, "length": 20, "force": 1}, one)
    fails(pid, "spring_set", {"instance": s, "between_a": own["top"]}, "two references")
    fails(pid, "spring_set", {"instance": s, "lenght": 20}, "spring_set", "unknown field 'lenght'")
    fails(pid, "spring_set", {"instance": s, "length": "20"}, "spring_set", "'length'", "number", "string")
    fails(pid, "spring_set", {"instance": s, "free": "yes"}, "'free'", "boolean")
    fails(pid, "spring_set", {"instance": str(s), "length": 20}, "'instance'", "integer")
    fails(pid, "spring_set", {"length": 20}, "missing required field 'instance'")
    fails(pid, "spring_set", {"instance": s, "length": -1}, "bad value for length")
    missing = "Spring error: no such instance in this project"
    assert fails(pid, "spring_set", {"instance": own["fs"], "length": 20}) == missing
    assert fails(pid, "spring_set", {"instance": own["fa"], "free": True}) == missing
    assert fails(pid, "spring_set", {"instance": s, "between_a": own["top"], "between_b": f"{own['fa']}:face:0"}) == missing
    fails(pid, "spring_set", {"instance": own["a"], "length": 3}, "not a flexible part")
    fails(pid, "spring_set", {"instance": s, "between_a": own["top"], "between_b": f"{s}:frame:0,0,0"}, "its own seat")
    fails(pid, "spring_set", {"instance": s, "between_a": own["top"], "between_b": "nonsense"}, "bad reference")
    assert (listed(pid), listed(own["fpid"])) == before


def test_compressed_spring_in_the_assembly_tools(service, appmod, own):
    pid, s, b = own["pid"], own["s"], own["b"]
    ok(pid, "spring_set", instance=s, between_a=own["top"], between_b=own["bottom"])
    i = listed(pid)[s]
    f = i["spring"]
    assert f["mode"] == "between" and f["length"] == 30 and f["free"] == 50 and f["compression_mm"] == 20 and f["status"] == "ok"
    assert height(i) == pytest.approx(30, abs=0.1) and i["at"] == pytest.approx([0, 0, 5])
    assert f"spring 30 of 50 mm [ok]" in context(appmod, pid)

    text = fails(pid, "assembly_move", {"instance": s, "at": [1, 0, 0]}, "spring between two seats", "spring_set", "free=true")
    assert "clad " not in text and "`" not in text, text

    ok(pid, "assembly_move", instance=b, at=[0, 0, 25])                  # the seat moves: the spring follows
    i = listed(pid)[s]
    assert i["spring"]["length"] == 20 and height(i) == pytest.approx(20, abs=0.1) and i["at"] == pytest.approx([0, 0, 5])

    mesh = service.get(f"/api/versions/{insts(service, own['slug'])[s]['version_id']}/mesh").json()
    ends = [x["id"] for x in mesh["faces"] if x["type"] == "PLANE"]
    m = json.loads(ok(pid, "measure_assembly", refs=[f"{s}:face:{ends[0]}", f"{s}:face:{ends[1]}"]))
    assert 18 < abs(m["delta"][2]) <= 20, m                             # the two end caps: 20 mm long, not 50

    res = json.loads(ok(pid, "assembly_check"))
    assert res["ok"] is True and res["springs"] == [] and res["interferences"] == [], res
    # MCP and the designer: the same function, the same result
    for name in ("assembly_list", "assembly_check"):
        assert json.loads(mcp(own, name)) == json.loads(ok(pid, name))
    assert listed(pid)[s]["spring"]["length"] == 20

    ok(pid, "assembly_move", instance=b, at=[0, 0, 10])                  # 5 mm gap, below the solid length
    res = json.loads(ok(pid, "assembly_check"))
    hit, = res["springs"]
    assert res["ok"] is False and hit["instance"] == s and hit["status"] == "solid" and hit["gap"] == 5
    assert hit["min"] == pytest.approx(MIN) and "does NOT fit" in hit["note"]
    assert json.loads(mcp(own, "assembly_check")) == res
    assert "spring 7.6 of 50 mm [solid]" in context(appmod, pid)

    ok(pid, "assembly_remove", instance=b)
    f = listed(pid)[s]["spring"]
    assert f["status"] == "broken" and "no longer exists" in f["note"], f
    res = json.loads(ok(pid, "assembly_check"))
    assert res["ok"] is False and res["springs"][0]["status"] == "broken", res
    assert "[broken]" in context(appmod, pid)


def test_build_part_reports_flex(own):
    pid = own["fpid"]
    out = json.loads(ok(pid, "build_part", part="spring", code=SPRING.replace("coils=8.5", "coils=9"), message="m"))
    assert out["flex"]["free"] == 50 and out["flex"]["min"] == pytest.approx(0.8 * 10) and out["flex"]["rate"] > 0
    assert f"spring #{own['fs']} " in out["springs"]
    out = json.loads(ok(pid, "build_part", part="block", code=BOX, message="m"))
    assert "flex" not in out


def test_shortened_check_keeps_the_springs(monkeypatch):
    from server import asmtools
    springs_ = [{"instance": i, "name": "Spring", "status": "solid", "note": "does NOT fit", "gap": 5, "length": 7.6,
                 "min": 7.6, "max": 50} for i in range(10)]
    res = {"ok": False, "instances": 300, "failed": [], "mates": [], "floating": [], "springs": springs_,
           "interferences": [{"a": i, "b": i + 1, "a_name": "Bracket " * 4, "b_name": "Plate " * 4, "volume_mm3": i + 1,
                              "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}} for i in range(300)]}
    monkeypatch.setattr(asmtools, "_call", lambda *a, **k: res)
    out = asmtools.check(None, None, {}, limit=3000)
    short = json.loads(out)
    assert len(out) <= 3000 and short["springs"] == springs_ and short["omitted"]["springs"] == 0
    assert short["omitted"]["interferences"] > 0 and short["totals"]["springs"] == 10
    assert out.index('"springs":[') < out.index('"interferences":[')


def test_mcp_overview_shows_the_spring(own):
    ok(own["pid"], "spring_set", instance=own["s"], length=22)
    spring = {i["instance"]: i for i in json.loads(mcp(own, "project_overview"))["instances"]}[own["s"]]["spring"]
    assert spring == {"length": 22, "free": 50, "status": "ok"}


def test_one_assembly_event_from_mcp(own, monkeypatch):
    from server import activity, springs
    events = []
    monkeypatch.setattr(springs, "schedule", lambda *a: None)           # the background build publishes its own event
    monkeypatch.setattr(activity, "publish", lambda pid, t, d: events.append((pid, t)))
    out = mcp(own, "spring_set", instance=own["s"], length=25)
    assert "length 25 mm" in out
    assert events.count((own["pid"], "assembly")) == 1, events
    from server import mcp_server
    with pytest.raises(mcp_server.Fail):
        mcp(own, "spring_set", instance=own["fs"], length=25)
    assert events.count((own["pid"], "assembly")) == 1 and not [e for e in events if e[0] == own["fpid"]]


def test_one_assembly_event_from_the_designer_loop(appmod, setup, monkeypatch):  # noqa: F811
    from server import activity, designer, springs
    u, run, holder = setup
    events, seen = [], {}
    real = activity.publish
    monkeypatch.setattr(springs, "schedule", lambda *a: None)
    monkeypatch.setattr(activity, "publish", lambda pid, t, d: (events.append(t), real(pid, t, d))[1])
    args = {"instance": 0, "length": 20}
    real_call = designer.call_model

    def call(client, model, messages):
        if len(client.calls) == 2:                                      # the instance exists now
            with appmod.db() as con:
                args["instance"] = con.execute("SELECT MAX(id) FROM instances").fetchone()[0]
            seen["before"] = events.count("assembly")
        if len(client.calls) == 3:
            seen["after"] = events.count("assembly")
        return real_call(client, model, messages)

    monkeypatch.setattr(designer, "call_model", call)
    run([tool_msg("build_part", {"part": "spring", "code": SPRING, "message": "spring"}, tid="t1"),
         tool_msg("assembly_add", {"part": "spring", "at": [0, 0, 0]}, tid="t2"),
         tool_msg("spring_set", args, tid="t3"),
         text_msg("Set.")])
    result = holder["client"].calls[-1]["messages"][-1]["content"][0]
    assert not result.get("is_error") and "length 20 mm" in str(result["content"]), result
    assert seen["after"] - seen["before"] == 1 and events.count("assembly") == 2, (seen, events)


def test_deleting_a_seats_part_breaks_the_spring(service):
    """The next instance may reuse the id of a deleted seat: the spring must not sit on it."""
    slug = new_project(service, "Spring Del Part", [("spring", SPRING), ("block", BLOCK), ("lid", BLOCK)])
    s, b, lid = add(service, slug, "spring"), add(service, slug, "block"), add(service, slug, "lid", at=[0, 0, 35])
    got = insts(service, slug)
    seats = [f"{b}:face:{face(service, got[b]['version_id'], 5, 1)}", f"{lid}:face:{face(service, got[lid]['version_id'], 0, -1)}"]
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    ok(pid, "spring_set", instance=s, between_a=seats[0], between_b=seats[1])
    fails(pid, "mate_add", {"type": "fastened", "a": f"{s}:frame:0,0,0", "b": seats[0]}, "spring between two seats", "spring_set free=true")
    assert service.delete(f"/api/projects/{slug}/parts/lid").status_code == 204
    before = insts(service, slug)[s]["flex"]
    assert before["status"] == "broken" and "no longer exists" in before["note"]
    add(service, slug, "block", at=[80, 0, 3])
    service.patch(f"/api/projects/{slug}/assembly/instances/{b}", json={"at": [0, 0, 0.5]})
    after = insts(service, slug)[s]["flex"]
    assert after["status"] == "broken" and after["length"] == before["length"]
