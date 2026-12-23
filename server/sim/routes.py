"""REST routes for simulations. register(app, m) with m = the server.app module (db, project_row, ...).
  GET/POST  /api/projects/{ref}/sims                 list / create a study
  GET/PATCH/DELETE /api/sims/{id}                    one study (PATCH replaces name and/or config parts)
  POST      /api/sims/{id}/duplicate | /run | /improve {note, revert, wait}
  GET       /api/sims/{id}/rounds                    the improvement loop (server/sim/improve.py)
  GET       /api/sims/{id}/runs[/{n}[/log|/results|/surface]]  POST /api/sims/{id}/runs/{n}/cancel, DELETE .../runs/{n}
  GET       /api/sim-materials, /api/sim-status
Authorization: /api/projects/... by project owner, /api/sims/{id}/... by server.auth.authorize (404 for others)."""
import json
import shutil
import time

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from .. import auth
from . import agent, improve, known, materials, store, vibration
from .runner import Runner
from .solvers import available

RUNNER = None


class StudyIn(BaseModel):
    name: str | None = None
    part: str | None = None
    type: str = "static"
    config: dict | None = None


class StudyPatch(BaseModel):
    name: str | None = None
    type: str | None = None
    bodies: list | None = None
    bcs: list | None = None
    gravity: dict | None = None
    mesh: dict | None = None
    contacts: dict | None = None
    modal: dict | None = None
    mates: dict | None = None
    vib: dict | None = None


class SetupIn(BaseModel):
    spec: dict


class ImproveIn(BaseModel):
    note: str = ""
    revert: bool = False
    wait: int = 0                      # seconds to wait for the round (0: return at once and poll /rounds)


def by_user():
    """True for a logged-in person (the sim window); agents come with service access or their own tools."""
    who = auth.CURRENT.get()
    return bool(who) and not who.get("service") and not who.get("mcp")


def guard_goal(m, con, p, old, cfg):
    """A goal (or what it is measured on) written through REST: the same gate as sim_setup; a logged-in user may set anything."""
    goal = cfg["vib"].get("goal")
    if goal and goal != (old and old["vib"].get("goal")):
        if not improve.ENABLED:
            raise store.SimError(improve.OFF)
        cfg["vib"]["goal"] = goal = improve.check_goal(con, p, cfg, goal)
    try:
        known.confirm(con, p["id"], old, cfg, by_user=by_user())
    except ValueError as ex:
        raise store.SimError(str(ex)) from None
    improve.authorize(m, con, p, old, cfg, by_user=by_user())


def study_context(m, con, sid):
    row = con.execute("SELECT * FROM sim_studies WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "simulation not found")
    p = con.execute("SELECT * FROM projects WHERE id=?", (row["project_id"],)).fetchone()
    return p, row


def run_row(con, sid, n):
    r = con.execute("SELECT * FROM sim_runs WHERE study_id=? AND n=?", (sid, n)).fetchone()
    if not r:
        raise HTTPException(404, "run not found")
    return r


def project_sims(m, con, p):
    return [store.study_json(m, con, p, r, full=False)
            for r in con.execute("SELECT * FROM sim_studies WHERE project_id=? ORDER BY updated DESC", (p["id"],))]


def forget_part(m, con, p, part_slug):
    """A part is being deleted: studies on it go too (rows and files)."""
    for r in con.execute("SELECT * FROM sim_studies WHERE project_id=?", (p["id"],)).fetchall():
        cfg = json.loads(r["config"])
        if any(b.get("part") == part_slug for b in cfg["bodies"]):
            # only running ones: cancelling a queued one writes, and waits for the lock this transaction holds
            for run in con.execute("SELECT id FROM sim_runs WHERE study_id=? AND status!='queued'", (r["id"],)).fetchall():
                if RUNNER:
                    RUNNER.cancel(run["id"])
            con.execute("DELETE FROM sim_studies WHERE id=?", (r["id"],))
            store.remove_study_files(m, p["id"], r["id"])


def start_run(m, sid, keep_mesh=False):
    """Snapshot the study and queue a run (shared by the route and the designer tool). Raises HTTPException."""
    ok, msg = available()
    if not ok:
        raise HTTPException(503, msg)
    with m.db() as con:
        p, row = study_context(m, con, sid)
        cfg = store.load_config(row["config"])
        try:
            snap, remapped = store.make_snapshot(m, con, p, row, cfg)
        except store.SimError as ex:
            raise HTTPException(409, str(ex)) from None
        except Exception as ex:
            if isinstance(ex, HTTPException):
                raise
            raise HTTPException(409, f"the study cannot be prepared: {ex}") from None
        if remapped:                                    # faces moved with the rebuilt geometry: keep the new anchors
            by_id = dict(remapped)
            body_ver = {b["id"]: sb["version_id"] for b, sb in zip(cfg["bodies"], snap["bodies"])}
            for bc in cfg["bcs"]:
                if bc["id"] in by_id:
                    bc["faces"], bc["version_id"] = by_id[bc["id"]], body_ver.get(bc["body"], bc.get("version_id"))
            vibration.remap(cfg, by_id, body_ver)
            con.execute("UPDATE sim_studies SET config=? WHERE id=?", (json.dumps(cfg), sid))
        if keep_mesh:
            snap["keep_mesh"] = True
        run_id, out = _queue(con, sid, p["id"], snap)
    RUNNER.submit(run_id)
    return out


def _queue(con, sid, pid, snap):
    n = (con.execute("SELECT MAX(n) FROM sim_runs WHERE study_id=?", (sid,)).fetchone()[0] or 0) + 1
    cur = con.execute("INSERT INTO sim_runs(study_id, project_id, n, status, snapshot, created) VALUES(?,?,?,?,?,?)",
                      (sid, pid, n, "queued", json.dumps(snap), time.time()))
    return cur.lastrowid, store.run_brief(con.execute("SELECT * FROM sim_runs WHERE id=?", (cur.lastrowid,)).fetchone())


def start_check(m, sid, of, groups, factor):
    """Run `of` once more on its own mesh, with the stiffness of some connections (groups: [[kind, id, what]]) times factor."""
    with m.db() as con:
        r = con.execute("SELECT * FROM sim_runs WHERE study_id=? AND n=?", (sid, of)).fetchone()
        if not r:
            raise HTTPException(409, "the run to check is gone")
        snap = known.scaled(json.loads(r["snapshot"]), groups, factor)
        snap["check_of"] = of
        snap.pop("keep_mesh", None)
        run_id, out = _queue(con, sid, r["project_id"], snap)
    RUNNER.submit(run_id)
    return out


def drop_check(m, sid, n):
    """A check run is only there for its number: it does not stay in the list of runs."""
    with m.db() as con:
        r = con.execute("SELECT * FROM sim_runs WHERE study_id=? AND n=?", (sid, n)).fetchone()
        if r and json.loads(r["snapshot"]).get("check_of"):
            con.execute("DELETE FROM sim_runs WHERE id=?", (r["id"],))
            shutil.rmtree(store.run_dir(m, r["project_id"], sid, n), ignore_errors=True)


def register(app, m):
    global RUNNER
    with m.db() as con:
        store.migrate(con)
        improve.migrate(con)
        con.executescript(known.SCHEMA)
        improve.startup(con)
    RUNNER = Runner(m)
    RUNNER.startup()

    @app.get("/api/sim-materials")
    def get_materials():
        return {"materials": materials.table(), "knockdown_default": materials.KNOCKDOWN_DEFAULT}

    @app.get("/api/sim-status")
    def sim_status():
        ok, msg = available()
        return {"solver_available": ok, "message": msg, "mem_mb": __import__("server.sim.runner", fromlist=["x"]).MEM_MB}

    @app.get("/api/projects/{ref}/sims")
    def list_sims(ref: str):
        with m.db() as con:
            return project_sims(m, con, m.project_row(con, ref))

    @app.post("/api/projects/{ref}/sims", status_code=201)
    def create_sim(ref: str, body: StudyIn):
        if body.type not in store.TYPES:
            raise HTTPException(400, f"study type must be one of {', '.join(store.TYPES)}")
        with m.db() as con:
            p = m.project_row(con, ref)
            if body.config:
                cfg_in = body.config
            else:
                part = m.part_row(con, p, body.part)           # None -> the first part
                cfg_in = store.default_config(part["slug"])
            try:
                cfg = store.normalize(m, con, p, cfg_in)
                guard_goal(m, con, p, None, cfg)
            except store.SimError as ex:
                raise HTTPException(400, str(ex)) from None
            part = m.part_row(con, p, cfg["bodies"][0]["part"])
            name = (body.name or "").strip()[:80] or f"{part['name']} study"
            now = time.time()
            cur = con.execute("INSERT INTO sim_studies(project_id, name, type, config, created, updated) VALUES(?,?,?,?,?,?)",
                              (p["id"], name, body.type, json.dumps(cfg), now, now))
            return store.study_json(m, con, p, con.execute("SELECT * FROM sim_studies WHERE id=?", (cur.lastrowid,)).fetchone())

    @app.get("/api/sims/{sid}")
    def get_sim(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            return store.study_json(m, con, p, row)

    @app.patch("/api/sims/{sid}")
    def patch_sim(sid: int, body: StudyPatch):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            cfg = store.load_config(row["config"])
            incoming = {k: v for k, v in body.model_dump().items()
                        if k in ("bodies", "bcs", "gravity", "mesh", "contacts", "modal", "mates", "vib") and v is not None}
            stype = body.type or row["type"]
            if stype not in store.TYPES:
                raise HTTPException(400, f"study type must be one of {', '.join(store.TYPES)}")
            try:
                if incoming:
                    old = cfg
                    cfg = store.normalize(m, con, p, {**cfg, **incoming}, old=cfg)
                    guard_goal(m, con, p, old, cfg)
            except store.SimError as ex:
                raise HTTPException(400, str(ex)) from None
            name = (body.name.strip()[:80] if body.name is not None else row["name"]) or row["name"]
            con.execute("UPDATE sim_studies SET name=?, type=?, config=?, updated=? WHERE id=?",
                        (name, stype, json.dumps(cfg), time.time(), sid))
            return store.study_json(m, con, p, con.execute("SELECT * FROM sim_studies WHERE id=?", (sid,)).fetchone())

    @app.post("/api/sims/{sid}/improve")
    def improve_sim(sid: int, body: ImproveIn):
        """One round of the improvement loop (or the one already running); revert: write the best round's part.py files."""
        with m.db() as con:
            p, _ = study_context(m, con, sid)
        if not improve.ENABLED:
            raise HTTPException(403, improve.OFF)
        if body.revert:
            text, err = improve.revert(m, p["id"], str(sid))
            out = {"text": text, "error": err, "running": False, "n": None}
        else:
            out = improve.step(m, p["id"], str(sid), body.note, wait_s=max(0, min(body.wait, 240)))
        if out["error"]:
            raise HTTPException(409, out["text"])
        return {k: out[k] for k in ("running", "n", "text")}

    @app.get("/api/sims/{sid}/rounds")
    def rounds(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            if not improve.ENABLED:
                raise HTTPException(403, improve.OFF)
            return improve.rounds_json(m, con, p, row)

    @app.post("/api/sims/{sid}/duplicate", status_code=201)
    def duplicate_sim(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            now = time.time()
            cur = con.execute("INSERT INTO sim_studies(project_id, name, type, config, created, updated) VALUES(?,?,?,?,?,?)",
                              (p["id"], f"{row['name']} (copy)"[:80], row["type"], row["config"], now, now))
            return store.study_json(m, con, p, con.execute("SELECT * FROM sim_studies WHERE id=?", (cur.lastrowid,)).fetchone())

    @app.delete("/api/sims/{sid}", status_code=204)
    def delete_sim(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            # queued ones go with their rows: cancelling one writes, and this open read would block that write
            for r in con.execute("SELECT id FROM sim_runs WHERE study_id=? AND status NOT IN ('done','failed','cancelled','queued')",
                                 (sid,)).fetchall():
                RUNNER.cancel(r["id"])
            con.execute("DELETE FROM sim_studies WHERE id=?", (sid,))
        store.remove_study_files(m, p["id"], sid)
        return Response(status_code=204)

    @app.post("/api/sims/{sid}/run", status_code=202)
    def run_sim(sid: int):
        return start_run(m, sid)

    @app.get("/api/sims/{sid}/runs")
    def list_runs(sid: int):
        with m.db() as con:
            study_context(m, con, sid)
            return [store.run_brief(r) for r in con.execute("SELECT * FROM sim_runs WHERE study_id=? ORDER BY n DESC", (sid,))]

    @app.get("/api/sims/{sid}/runs/{n}")
    def get_run(sid: int, n: int):
        with m.db() as con:
            study_context(m, con, sid)
            r = run_row(con, sid, n)
            out = store.run_brief(r)
            out["log"] = r["log"]
            out["summary"] = json.loads(r["summary"]) if r["summary"] else None
            snap = json.loads(r["snapshot"])
            out["snapshot"] = {"bodies": snap["bodies"], "bcs": snap["bcs"], "gravity": snap["gravity"], "mesh": snap["mesh"]}
            return out

    @app.post("/api/sims/{sid}/runs/{n}/cancel")
    def cancel_run(sid: int, n: int):
        with m.db() as con:
            study_context(m, con, sid)
            r = run_row(con, sid, n)
        return {"cancelled": RUNNER.cancel(r["id"])}

    @app.delete("/api/sims/{sid}/runs/{n}", status_code=204)
    def delete_run(sid: int, n: int):
        with m.db() as con:
            p, _ = study_context(m, con, sid)
            r = run_row(con, sid, n)
            if r["status"] not in store.FINAL:
                raise HTTPException(409, "cancel the run first")
            con.execute("DELETE FROM sim_runs WHERE id=?", (r["id"],))
        import shutil
        shutil.rmtree(store.run_dir(m, p["id"], sid, n), ignore_errors=True)
        return Response(status_code=204)

    def _result_file(sid, n, name):
        with m.db() as con:
            p, _ = study_context(m, con, sid)
            r = run_row(con, sid, n)
        if r["status"] != "done":
            raise HTTPException(409, f"run {n} has no results (status {r['status']})")
        f = store.run_dir(m, p["id"], sid, n) / name
        if f.is_symlink() or not f.is_file():
            raise HTTPException(404, "results are gone")
        return f

    @app.get("/api/sims/{sid}/runs/{n}/results")
    def get_results(sid: int, n: int):
        return FileResponse(_result_file(sid, n, "results.json"), media_type="application/json")

    @app.get("/api/sims/{sid}/runs/{n}/modes")
    def get_modes(sid: int, n: int):
        return FileResponse(_result_file(sid, n, "modes.bin"), media_type="application/octet-stream")

    @app.get("/api/sims/{sid}/runs/{n}/vib")
    def get_vib(sid: int, n: int):
        return FileResponse(_result_file(sid, n, "vib.json"), media_type="application/json")

    @app.get("/api/sims/{sid}/runs/{n}/vib.bin")
    def get_vib_bin(sid: int, n: int):
        return FileResponse(_result_file(sid, n, "vib.bin"), media_type="application/octet-stream")

    @app.get("/api/sims/{sid}/brief")
    def brief(sid: int, run: int | None = None, detail: bool = False):
        """The compact text summary of a run (what the Claude agents read)."""
        with m.db() as con:
            p, row = study_context(m, con, sid)
        text, err = agent.results_text(m, p["id"], str(sid), run=run, detail=detail)
        return {"text": text, "error": err}

    @app.post("/api/projects/{ref}/sims/setup")
    def setup_sim(ref: str, body: SetupIn):
        """Create or update a whole study in one call (the same function as the designer's sim_setup tool)."""
        with m.db() as con:
            p = m.project_row(con, ref)
        text, err = agent.setup(m, p["id"], body.spec)
        if err:
            raise HTTPException(400, text)
        return {"text": text, "result": json.loads(text)}

    @app.get("/api/sims/{sid}/runs/{n}/surface")
    def get_surface(sid: int, n: int):
        return FileResponse(_result_file(sid, n, "surface.bin"), media_type="application/octet-stream")


def tool_sim_results(m, pid, ref, run=None, detail=False):
    """designer tool sim_results(study) -> (text, is_error). Read-only. Kept for compatibility: see agent.results_text."""
    if not str(ref or "").strip():
        with m.db() as con:
            rows = con.execute("SELECT id, name, type FROM sim_studies WHERE project_id=? ORDER BY id", (pid,)).fetchall()
        return "\n".join(f"{r['id']}: {r['name']} ({r['type']})" for r in rows) or "no simulation studies", False
    return agent.results_text(m, pid, ref, run=run, detail=detail)
