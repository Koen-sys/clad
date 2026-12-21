"""Contract 12, section C: simulations for the Claude agents. The designer's tool functions run against real solves;
the CLI mirrors them; the agent usability test counts tool calls and summary sizes on a demo assembly."""
import json
import os
import subprocess
import sys

import pytest

from conftest import ROOT
from test_sim import build, needs_solver
from test_sim_assembly import add_inst, add_part, block, faces_of, new_project

pytestmark = needs_solver
NOTE = {}


def demo(admin, name="Agent Demo"):
    """A base plate with a post on it and a cap: three parts, three instances, two user comments."""
    slug = new_project(admin, name)
    vb = add_part(admin, slug, "base", "from build123d import *\npart = Box(80, 40, 6, align=(Align.MIN, Align.CENTER, Align.MIN))\n")
    vp = add_part(admin, slug, "post", "from build123d import *\npart = Box(8, 8, 40, align=(Align.MIN, Align.CENTER, Align.MIN))\n")
    vc = add_part(admin, slug, "cap", "from build123d import *\npart = Box(20, 8, 4, align=(Align.MIN, Align.CENTER, Align.MIN))\n")
    ib = add_inst(admin, slug, "base", (0, 0, 0), "Base")
    ip = add_inst(admin, slug, "post", (60, 0, 6), "Post")
    ic = add_inst(admin, slug, "cap", (54, 0, 46), "Cap")
    fb, fp, fc = faces_of(admin, vb), faces_of(admin, vp), faces_of(admin, vc)
    find = lambda faces, axis, val, sgn: [f["id"] for f in faces if abs(f["center"][axis] - val) < 1e-6 and f["normal"][axis] * sgn > 0.9][0]   # noqa: E731
    wall = find(fb, 0, 0, -1)                         # the -x end face of the base
    push = find(fc, 0, 0, -1)                         # the -x end face of the cap
    c1 = admin.post(f"/api/projects/{slug}/comments", json={"version_id": vb, "text": "this end is bolted to the wall",
                                                           "selections": [{"kind": "face", "id": wall}], "instance_id": ib}).json()["id"]
    c2 = admin.post(f"/api/projects/{slug}/comments", json={"version_id": vc, "text": "someone pushes here with 20 N",
                                                           "selections": [{"kind": "face", "id": push}], "instance_id": ic}).json()["id"]
    pid = admin.get(f"/api/projects/{slug}").json()["id"]
    return {"slug": slug, "pid": pid, "ib": ib, "ip": ip, "ic": ic, "vb": vb, "vp": vp, "vc": vc, "c1": c1, "c2": c2,
            "wall": wall, "push": push}


def test_agent_usability_setup_run_results_change_rerun(appmod, admin, capsys):
    from server import designer
    d = demo(admin)
    calls, sizes = 0, []

    def call(tool_name, **inp):
        nonlocal calls
        calls += 1
        text, err = designer.run_tool(d["pid"], tool_name, inp)
        sizes.append((tool_name, len(text)))
        return text, err

    # 1. one call sets everything up, reusing what the user pointed at
    text, err = call("sim_setup", name="Cap push", type="static", bodies=["assembly"], materials=[{"body": "all", "material": "PLA"}],
                     fixtures=[{"on": f"comment:{d['c1']}"}], loads=[{"kind": "force", "on": f"comment:{d['c2']}", "value": 20,
                                                                       "direction": "push"}], mesh="coarse")
    assert not err, text
    setup = json.loads(text)
    assert setup.get("ready") is True, setup
    assert len(setup["bodies"]) == 3 and any("face:%d plane" % d["wall"] in b for b in setup["bcs"]), setup
    assert "bonded face pairs" in setup["contacts"] and "elements" in setup["size"]
    # 2. run and read in the same call
    text, err = call("sim_run", study="Cap push")
    assert not err, text
    assert "safety factor" in text and "hotspots:" in text and "face:" in text and len(text) <= 1250, text
    first = text
    # 3. the hotspot names a face on a body: measure it (what the model would do next)
    # 4. change the geometry (thicker post) and 5. re-run
    new_post = "from build123d import *\npart = Box(14, 14, 40, align=(Align.MIN, Align.CENTER, Align.MIN))\n"
    text, err = call("build_part", part="post", code=new_post, message="stiffer post")
    assert not err, text
    text, err = call("sim_run", study="Cap push")
    assert not err, text
    assert "safety factor" in text
    # the results of a run are always readable again
    text2, err = call("sim_results", study="Cap push", detail=True)
    assert not err and "inst:" in text2 and "- inst:" in text2
    ms = lambda t: float(t.split("max displacement ")[1].split(" mm")[0])             # noqa: E731
    assert ms(text) < ms(first)                                                       # the thicker post is stiffer
    out = (f"\nAGENT USABILITY: {calls} tool calls (setup, run, rebuild, re-run, detail); result sizes (chars): "
           + ", ".join(f"{n}={s}" for n, s in sizes) + f"\nFIRST RESULT:\n{first}\nAFTER THE CHANGE:\n{text}")
    with capsys.disabled():
        print(out)


def test_setup_errors_are_short_and_helpful(appmod, admin):
    from server import designer
    d = demo(admin, "Agent Errors")
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x"})
    assert err and "which bodies" in t and "Base" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "face:5"}]})
    assert err and "which body" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "inst:%d" % d["ib"]}]})
    assert err and "whole part cannot be a fixture" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "inst:%d face:%d" % (d["ib"], d["wall"])}],
                                                       "loads": [{"kind": "force", "on": "inst:%d" % d["ic"], "value": 5}]})
    assert err and "acts on faces" in t and "gravity" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["inst:9999"]})
    assert err and "no instance 9999" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["assembly"], "materials": [{"body": "all", "material": "gold"}]})
    assert err and "unknown material" in t
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "x", "bodies": ["assembly"], "fixtures": [{"on": "comment:99999"}]})
    assert err and "no comment #99999" in t
    t, err = designer.run_tool(d["pid"], "sim_run", {"study": "nope"})
    assert err and "no unique study" in t


def test_setup_from_message_selection_gravity_on_part_and_update(appmod, admin):
    from server import designer
    d = demo(admin, "Agent Message")
    m = admin.post(f"/api/projects/{d['slug']}/messages", json={
        "text": "fix here", "version_id": d["vb"], "selections": [{"kind": "face", "id": d["wall"], "instance": d["ib"]}]}).json()
    t, err = designer.run_tool(d["pid"], "sim_setup", {
        "name": "msg", "bodies": ["assembly"], "fixtures": [{"on": f"message #{m['id']}"}],
        "loads": [{"kind": "gravity", "on": f"inst:{d['ic']}", "value": 1}, {"kind": "gravity", "direction": "-z"}]})
    assert not err, t
    r = json.loads(t)
    assert r["ready"] and any(x.startswith("gravity on inst:%d" % d["ic"]) for x in r["bcs"])
    sid = r["study"]
    # updating by name keeps the study (same id) and replaces only what was given
    t, err = designer.run_tool(d["pid"], "sim_setup", {"name": "msg", "mesh": "medium", "type": "modal", "modes": 3})
    r2 = json.loads(t)
    assert not err and r2["study"] == sid and r2["type"] == "modal" and r2["modal"] == "3 modes" and "note" in r2
    s = admin.get(f"/api/sims/{sid}").json()
    assert s["mesh"]["level"] == "medium" and len(s["bcs"]) == 2 and s["modal"]["modes"] == 3
    t, err = designer.run_tool(d["pid"], "sim_results", {"study": ""})
    assert not err and "msg" in t


def test_one_live_run_per_user_and_wait_limits(appmod, admin):
    from server.sim import agent
    d = demo(admin, "Agent Queue")
    t, err = agent.setup(appmod, d["pid"], {"name": "q", "bodies": ["assembly"], "fixtures": [{"on": f"comment:{d['c1']}"}],
                                           "loads": [{"kind": "force", "on": f"comment:{d['c2']}", "value": 20}], "mesh": "coarse"})
    assert not err
    sid = json.loads(t)["study"]
    # a run already queued by the same user blocks a second agent run
    r = admin.post(f"/api/sims/{sid}/run")
    assert r.status_code == 202
    t, err = agent.run_and_wait(appmod, d["pid"], str(sid))
    assert err and "only one at a time" in t
    # wait=1 s on an already running study returns the "still running" hint from the second call
    from test_sim import wait_run
    wait_run(admin, sid, r.json()["n"])
    t, err = agent.run_and_wait(appmod, d["pid"], str(sid), wait_s=1)
    assert "still running" in t or "safety factor" in t
    t, err = agent.results_text(appmod, d["pid"], str(sid))
    assert "safety factor" in t or "still" in t


# ---------------------------------------------------------------- CLI
@pytest.fixture(scope="module")
def cli_server(appmod, admin):
    """A real server process on a free port (the CLI talks HTTP to it); same data dir as the tests."""
    import time
    import urllib.request
    from test_accounts import _free_port
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--port", str(port), "--host", "127.0.0.1"],
                            cwd=ROOT, env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(150):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield port
    proc.terminate()
    proc.wait(15)


def _cli_env(port):
    e = {**os.environ, "CLAD_URL": f"http://127.0.0.1:{port}"}
    e.pop("CLAD_TOKEN", None)
    return e


def clad(port, *args):
    return subprocess.run([sys.executable, str(ROOT / "bin/clad"), *args], capture_output=True, text=True, env=_cli_env(port), timeout=240)


def test_cli_new_set_run_results(cli_server, admin):
    d = demo(admin, "Agent Cli")
    r = clad(cli_server, "sim", "new", d["slug"], "--name", "cli study", "--type", "static", "--bodies", "assembly",
             "--material", "all=PLA", "--fix", f"comment:{d['c1']}", "--force", f"comment:{d['c2']} 20N push", "--mesh", "coarse")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "cli study" in r.stdout and "ready" in r.stdout.lower()
    r = clad(cli_server, "sim", "run", d["slug"], "cli study", "--wait")
    assert r.returncode == 0 and "safety factor" in r.stdout and "hotspots:" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "results", d["slug"], "cli study")
    assert r.returncode == 0 and "hotspots:" in r.stdout and len(r.stdout) < 1300
    j = json.loads(clad(cli_server, "sim", "results", d["slug"], "cli study", "--json").stdout)
    assert j["summary"]["hotspots"] and j["summary"]["bodies"]
    r = clad(cli_server, "sim", "set", d["slug"], "cli study", "--type", "modal", "--modes", "3")
    assert r.returncode == 0 and "modal" in r.stdout
    r = clad(cli_server, "sim", "run", d["slug"], "cli study", "--wait")
    assert r.returncode == 0 and "modes Hz" in r.stdout, r.stdout + r.stderr
    r = clad(cli_server, "sim", "new", d["slug"], "--bodies", "inst:99999")
    assert r.returncode != 0 and "no instance" in (r.stdout + r.stderr)
    r = clad(cli_server, "sim", "list", d["slug"])
    assert "cli study" in r.stdout and "modal" in r.stdout
