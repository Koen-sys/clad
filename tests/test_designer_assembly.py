"""The built-in designer's assembly tools, the input check in run_tool and the API's limits on strict tools."""
import json

import pytest

from conftest import BOX, new_user, text_msg, tool_msg
from test_designer import chat, setup  # noqa: F401  (fixture)

ASM = ["assembly_list", "assembly_add", "assembly_move", "assembly_remove", "assembly_check", "measure_assembly"]


# ---------------------------------------------------------------- limits over all strict tools of one request
def strict_usage(tools):
    """-> (strict tools, optional parameters, union-typed parameters, unsupported things) over the strict tools."""
    optional = unions = 0
    bad = []

    def walk(s, where):
        nonlocal optional, unions
        for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
                  "maxItems", "uniqueItems", "contains", "maxContains", "minContains", "oneOf", "not", "$ref"):
            if k in s:
                bad.append(f"{where}: {k}")
        if s.get("minItems", 0) not in (0, 1):
            bad.append(f"{where}: minItems {s['minItems']}")
        if (s.get("type") == "object" or "properties" in s) and s.get("additionalProperties") is not False:
            bad.append(f"{where}: additionalProperties")
        elif s.get("type") == "object" and not s.get("properties"):
            bad.append(f"{where}: object without listed keys")            # the model could only return {}
        for name, sub in s.get("properties", {}).items():
            optional += name not in s.get("required", [])
            unions += "anyOf" in sub or isinstance(sub.get("type"), list)
            walk(sub, f"{where}.{name}")
        for sub in [s.get("items"), s.get("additionalProperties"), *s.get("anyOf", []), *s.get("allOf", [])]:
            if isinstance(sub, dict):
                walk(sub, f"{where}[]")

    strict = [t for t in tools if t.get("strict")]
    for t in strict:
        walk(t["input_schema"], t["name"])
    return len(strict), optional, unions, bad


def test_strict_tools_stay_within_the_api_limits():
    from server import designer
    n, optional, unions, bad = strict_usage(designer.TOOLS)
    assert n <= 20 and optional <= 24 and unions <= 16 and not bad, (n, optional, unions, bad)


def test_limit_helper_flags_over_limit_lists():
    obj = lambda props, **kw: {"type": "object", "additionalProperties": False, "properties": props, **kw}   # noqa: E731
    many = [{"name": f"t{i}", "strict": True, "input_schema": obj(
        {"a": {"type": ["string", "null"]}, "b": {"type": "array", "items": obj({"c": {"type": "string"}})}})} for i in range(21)]
    n, optional, unions, _ = strict_usage(many)
    assert n == 21 and optional == 63 and unions == 21
    groups = {"name": "set_part_groups", "strict": True, "input_schema": obj(
        {"groups": {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}}}, required=["groups"])}
    assert strict_usage([groups])[3] == ["set_part_groups.groups: additionalProperties"]
    free = {"name": "f", "strict": True, "input_schema": obj({"m": obj({})}, required=["m"])}
    assert strict_usage([free])[3] == ["f.m: object without listed keys"]
    vec = obj({"at": {"type": "array", "items": {"type": "number", "minimum": 0}, "minItems": 3, "maxItems": 3}})
    assert len(strict_usage([{"name": "v", "strict": True, "input_schema": vec}])[3]) == 3
    assert strict_usage([{"name": "v", "input_schema": vec}]) == (0, 0, 0, [])


# ---------------------------------------------------------------- the tools
def make(user, name):
    """A project with the built parts 'post' and 'base' -> (slug, id)."""
    r = user.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    slug, pid = r.json()["slug"], r.json()["id"]
    for part in ("post", "base"):
        r = user.post(f"/api/projects/{slug}/parts", json={"name": part})
        assert r.status_code == 201, r.text
        r = user.post(f"/api/projects/{slug}/versions?part={part}", json={"source": BOX, "message": "v1"})
        assert r.status_code == 201, r.text
    return slug, pid


@pytest.fixture(scope="module")
def two(appmod, admin):
    return make(admin, "Asm Tools"), make(new_user(appmod, "asmother@example.com"), "Asm Foreign")


def ok(pid, tool, /, **inp):
    from server import designer
    out, err = designer.run_tool(pid, tool, inp)
    assert not err, out
    return out


def fails(pid, tool, inp, *needles):
    from server import designer
    out, err = designer.run_tool(pid, tool, inp)
    assert err and len(out) < 600, out
    for n in needles:
        assert n in out, out
    return out


def context(appmod, pid):
    from server import designer
    with appmod.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return designer.build_first_message(con, p, [], [])[-1]["text"]


def test_assembly_tools_and_errors(appmod, two):
    (_, pid), (_, other) = two
    assert "\nASSEMBLY: no instances." in context(appmod, pid)
    a = json.loads(ok(pid, "assembly_add", part="base"))
    b = json.loads(ok(pid, "assembly_add", part="post", name="Pin", at=[0, 0, 20], rot=[0, 0, 90]))
    assert b["name"] == "Pin" and b["at"] == [0, 0, 20] and b["rot"] == [0, 0, 90] and b["bbox"]
    foreign = json.loads(ok(other, "assembly_add", part="base"))["instance"]
    listed = json.loads(ok(pid, "assembly_list"))["instances"]
    assert [i["instance"] for i in listed] == [a["instance"], b["instance"]]
    assert f"- #{b['instance']} 'Pin' part post at [0, 0, 20] rot [0, 0, 90]\n" in context(appmod, pid)

    moved = json.loads(ok(pid, "assembly_move", instance=float(b["instance"]), at=[40, 0, 0], name="Peg"))     # 3.0 is an integer
    assert moved["at"] == [40, 0, 0] and moved["name"] == "Peg"
    assert json.loads(ok(pid, "assembly_move", instance=b["instance"], name="Rod"))["name"] == "Rod"
    assert json.loads(ok(pid, "assembly_check"))["ok"] is True
    m = json.loads(ok(pid, "measure_assembly", refs=[f"{a['instance']}:face:0", f"{b['instance']}:face:0"]))
    assert "distance" in json.dumps(m)
    ok(pid, "measure_assembly", refs=[f"{a['instance']}:face:0"])

    for name, extra in (("assembly_move", {"at": [1, 2, 3]}), ("assembly_remove", {})):
        fails(pid, name, {"instance": foreign, **extra}, f"instance {foreign} not found")
    fails(pid, "measure_assembly", {"refs": [f"{foreign}:face:0"]}, f"instance {foreign} not found")
    fails(pid, "assembly_add", {"part": "nope"}, "nope")
    with appmod.db() as con:
        foreign_part = con.execute("SELECT id FROM parts WHERE project_id=?", (other,)).fetchone()[0]
    fails(pid, "assembly_add", {"part": str(foreign_part)}, "not found")
    fails(pid, "measure_assembly", {"refs": ["face:0"]}, "bad ref", "INSTANCE:face:6")
    fails(pid, "measure_assembly", {"refs": []}, "measure_assembly", "'refs'", "1 to 2 items")
    fails(pid, "assembly_add", {"part": "base", "at": [1, 2]}, "assembly_add", "'at'", "exactly 3 items")
    fails(pid, "assembly_add", {"part": "base", "rot": [1, 2, "x"]}, "'rot.2'", "number", "string")
    fails(pid, "assembly_add", {}, "missing required field 'part'")
    fails(pid, "assembly_move", {"instance": "1"}, "'instance'", "integer")
    fails(pid, "assembly_move", {"instance": b["instance"]}, "nothing to change")
    fails(pid, "assembly_move", {"instance": b["instance"], "name": "  "}, "nothing to change")
    fails(pid, "assembly_list", {"project": "x"}, "assembly_list", "unknown field 'project'")

    ok(pid, "mate_add", type="fastened", a=f"{a['instance']}:face:0", b=f"{b['instance']}:face:0")
    fails(pid, "assembly_move", {"instance": b["instance"], "at": [0, 0, 0]}, "positioned by mates", "mate_update", "instance_ground")
    text = context(appmod, pid)
    assert f"- #{a['instance']} " in text and "mated, grounded" in text
    assert ok(pid, "assembly_remove", instance=b["instance"]) == f"removed instance {b['instance']}"
    assert len(json.loads(ok(pid, "assembly_list"))["instances"]) == 1
    assert len(json.loads(ok(other, "assembly_list"))["instances"]) == 1
    # system notices of these routes are not input for a run
    from server import designer
    with appmod.db() as con:
        assert con.execute("SELECT COUNT(*) FROM messages WHERE project_id=? AND author='system' AND read_by_claude=0",
                           (pid,)).fetchone()[0]
        assert designer._pending(con, pid) == ([], [])


def test_input_check_covers_the_other_tools(two):
    (_, pid), _ = two
    fails(pid, "sim_setup", {"type": "thermal"}, "'type'", "one of static, modal")
    fails(pid, "sim_setup", {"materials": [{"body": "all"}]}, "missing required field 'material' in 'materials.0'")
    fails(pid, "set_part_groups", {"groups": {"A": "base"}}, "'groups.A'", "array")
    fails(pid, "library_add", {"slug": "x", "at": [1]}, "exactly 3 items")
    fails(pid, "measure", {"part": "base"}, "measure: missing required field 'refs'")
    fails(pid, "mate_remove", {"id": True}, "integer", "boolean")
    fails(pid, "mate_list", None, "mate_list", "object")
    fails(pid, "no_such_tool", {}, "unknown tool")


def test_new_part_reports_its_instance_and_context_is_capped(appmod, admin, monkeypatch):
    from server import designer
    slug, pid = make(admin, "Asm Cap")
    out = json.loads(ok(pid, "build_part", part="loose", code=BOX, message="m"))
    assert "instance" not in out                                    # no assembly yet
    ok(pid, "assembly_add", part="base")
    out = json.loads(ok(pid, "build_part", part="extra", code=BOX, message="m"))
    listed = json.loads(ok(pid, "assembly_list"))["instances"]
    assert out["instance"] == next(i["instance"] for i in listed if i["part"] == "extra")
    assert "instance" not in json.loads(ok(pid, "build_part", part="extra", code=BOX, message="again"))
    bad, err = designer.run_tool(pid, "build_part", {"part": "broken", "code": "from build123d import *\npart = Box(1, 1, nope)\n",
                                                     "message": "m"})
    assert err and bad.startswith("Build FAILED. (The new part has assembly instance #")
    monkeypatch.setattr(designer, "MAX_CONTEXT_INSTANCES", 2)
    text = context(appmod, pid)
    assert "ASSEMBLY (3 instances):" in text and "... 1 more: call assembly_list" in text


def test_long_check_results_keep_the_important_part(monkeypatch):
    from server import asmtools
    res = {"ok": False, "instances": 300, "pairs_total": 900, "pairs_checked": 900,
           "interferences": [{"a": i, "b": i + 1, "a_name": "Bracket " * 4, "b_name": "Plate " * 4, "volume_mm3": i + 1,
                              "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}} for i in range(300)],
           "floating": [{"instance": i, "name": "Loose"} for i in range(200)],
           "failed": [{"instance": 7, "name": "x", "part": "x", "problem": "part has no successful build"}],
           "mates": [{"mate": 3, "name": "", "status": "broken", "note": "face lost"}]}
    monkeypatch.setattr(asmtools, "_call", lambda *a, **k: res)
    out = asmtools.check(None, None, {}, limit=8000)
    short = json.loads(out)
    assert 6000 < len(out) <= 8000 and short["ok"] is False and short["failed"] == res["failed"] and short["mates"] == res["mates"]
    assert short["interferences"][0]["volume_mm3"] == 300 and short["totals"]["interferences"] == 300
    assert short["omitted"]["interferences"] == 300 - len(short["interferences"])
    assert json.loads(asmtools.check(None, None, {})) == res        # MCP keeps the full result


# ---------------------------------------------------------------- a whole run, and MCP
def test_designer_run_builds_and_assembles(appmod, setup, monkeypatch):  # noqa: F811
    from server import activity, designer
    u, run, holder = setup
    events = []
    real = activity.publish
    monkeypatch.setattr(activity, "publish", lambda pid, t, d: (events.append(t), real(pid, t, d))[1])

    def ids():                                                      # instance ids are known only during the run
        with appmod.db() as con:
            return [r[0] for r in con.execute("SELECT id FROM instances ORDER BY id DESC LIMIT 2")][::-1]

    mate = {"type": "fastened", "a": "", "b": ""}
    real_call = designer.call_model

    def call(client, model, messages):
        if len(client.calls) == 4:
            a, b = ids()
            mate.update(a=f"{a}:face:0", b=f"{b}:face:0")
        return real_call(client, model, messages)

    monkeypatch.setattr(designer, "call_model", call)
    p = run([tool_msg("build_part", {"part": "base", "code": BOX, "message": "base"}, tid="t1"),
             tool_msg("build_part", {"part": "post", "code": BOX, "message": "post"}, tid="t2"),
             tool_msg("assembly_add", {"part": "base", "at": [0, 0, 0]}, tid="t3"),
             tool_msg("assembly_add", {"part": "post", "at": [40, 0, 0]}, tid="t4"),
             tool_msg("mate_add", mate, tid="t5"),
             tool_msg("assembly_check", {}, tid="t6"),
             text_msg("Assembled.")])
    results = [m["content"][0] for m in holder["client"].calls[-1]["messages"] if m["role"] == "user"
               and isinstance(m["content"][0], dict) and m["content"][0].get("type") == "tool_result"]
    assert len(results) == 6 and not [r for r in results if r.get("is_error")], results
    assert json.loads(results[-1]["content"])["ok"] is True
    assert [m["text"] for m in chat(u, p["slug"]) if m["author"] == "claude"] == ["Assembled."]
    assert events.count("assembly") == 3 and "project" not in events


def test_mcp_shares_the_functions(appmod, two, monkeypatch):
    from server import activity, asmtools, auth, designer, mcp_server
    (_, pid), _ = two
    names = [t["name"] for t in designer.TOOLS]
    assert all(names.count(n) == 1 for n in ASM)
    for n in ASM:
        assert mcp_server.TOOLS[n]["fn"] is getattr(mcp_server, f"t_{n}")            # not replaced by the designer loop
        assert "project" in mcp_server.TOOLS[n]["schema"]["required"]
    with appmod.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    call = mcp_server.Call(p["owner_id"], {"project": p["slug"], "instance": 1, "refs": [], "part": "base"}, {})
    events = []
    monkeypatch.setattr(activity, "publish", lambda pid_, t, d: events.append(t))
    for n, fn in (("assembly_list", "list_instances"), ("assembly_add", "add"), ("assembly_move", "move"),
                  ("assembly_remove", "remove"), ("assembly_check", "check"), ("measure_assembly", "measure")):
        monkeypatch.setattr(asmtools, fn, lambda *a, _n=n, **k: f"shared {_n}")
        inp = {"assembly_add": {"part": "base"}, "assembly_move": {"instance": 1, "name": "n"},
               "assembly_remove": {"instance": 1}, "measure_assembly": {"refs": ["1:face:0"]}}.get(n, {})
        assert designer.run_tool(pid, n, inp) == (f"shared {n}", False)
        assert mcp_server.TOOLS[n]["fn"](call) == f"shared {n}"
    assert events == ["assembly"] * 3                               # MCP publishes once per change, run_tool not at all
    assert auth.CURRENT.get() is None
