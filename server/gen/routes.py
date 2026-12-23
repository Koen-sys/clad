"""REST routes of generative design (contract 19, section 7). register(app, m) with m = the server.app module.
  GET /api/gen-status
  GET/POST /api/projects/{ref}/gens            list / create a study; POST .../gens/setup  one-call setup {spec}
  GET/PATCH/DELETE /api/gens/{id}              POST /api/gens/{id}/duplicate | /run
  GET /api/gens/{id}/runs[/{n}]                POST .../runs/{n}/cancel, DELETE .../runs/{n}
  GET /api/gens/{id}/runs/{n}/preview | /stl | /results | /case/{i}
  GET /api/gens/{id}/brief?run=&detail=
  GET /api/gens/{id}/runs/{n}/sections?axis=z&at=5,10 | &count=8
  POST /api/gens/{id}/verify {part, version?, version_num?}   a run of kind "verify": the check on a re-modelled part
Authorization: /api/projects/... by project owner, /api/gens/{id}/... by server.auth.authorize (404 for others)."""
import hashlib
import json
import math
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import agent, store
from .engines import get_engine
from .runner import Cancelled, RunError, Runner, run_worker

RUNNER = None
QUICK = threading.Semaphore(2)          # sections and face matching: small sandboxed jobs, not behind the solve queue
MAX_CUTS = 50
CACHED_CUTS = 20


class StudyIn(BaseModel):
    name: str | None = None
    part: str | None = None
    config: dict | None = None


class StudyPatch(BaseModel):
    name: str | None = None
    design: dict | None = None
    regions: list | None = None
    supports: list | None = None
    cases: list | None = None
    settings: dict | None = None


class VerifyIn(BaseModel):
    part: str
    version: int | str | None = None      # version id or "latest"
    version_num: int | None = None


class SetupIn(BaseModel):
    spec: dict


def study_context(m, con, sid):
    row = con.execute("SELECT * FROM gen_studies WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "generative study not found")
    p = con.execute("SELECT * FROM projects WHERE id=?", (row["project_id"],)).fetchone()
    return p, row


def run_row(con, sid, n):
    r = con.execute("SELECT * FROM gen_runs WHERE study_id=? AND n=?", (sid, n)).fetchone()
    if not r:
        raise HTTPException(404, "run not found")
    return r


def _cancel_study(con, sid):
    for r in con.execute("SELECT id FROM gen_runs WHERE study_id=? AND status NOT IN ('done','failed','cancelled')", (sid,)).fetchall():
        if RUNNER:
            RUNNER.cancel(r["id"])


def forget_part(m, con, p, part_slug):
    """A part is being deleted: studies whose design space it is go too; region references to it stay and show as a problem."""
    for r in con.execute("SELECT * FROM gen_studies WHERE project_id=?", (p["id"],)).fetchall():
        if store.load_config(r["config"])["design"]["part"] == part_slug:
            for run in con.execute("SELECT id FROM gen_runs WHERE study_id=? AND status NOT IN ('done','failed','cancelled')", (r["id"],)).fetchall():
                if RUNNER:                             # a queued run's row goes with the delete below; a running one is told to stop
                    RUNNER.cancel_flag(run["id"])
            con.execute("DELETE FROM gen_studies WHERE id=?", (r["id"],))
            store.remove_study_files(m, p["id"], r["id"])


def forget_project(m, pid):
    """A project is being deleted: stop its runs (rows go by ON DELETE CASCADE, files with the project dir)."""
    with m.db() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM gen_runs WHERE project_id=? AND status NOT IN ('done','failed','cancelled')",
                                         (pid,))]
    for i in ids:
        if RUNNER:
            RUNNER.cancel(i)


def quick(stage, work):
    """A short sandboxed job in the scratch dir `work`. Raises HTTPException with the worker's message."""
    with QUICK:
        try:
            run_worker(stage, work, timeout=120, mem_mb=min(1536, store.limits()["mem_mb"]))
        except (RunError, Cancelled) as ex:
            raise HTTPException(409, str(ex)) from None


def match_part(m, sid, pid, snap, body):
    """Find the study's supported and loaded faces on the part to verify. -> (verify info, V, T). Raises HTTPException."""
    with m.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        ver = body.version
        try:
            if body.version_num is not None:
                part = m.part_row(con, p, body.part)
                v = con.execute("SELECT id FROM versions WHERE part_id=? AND num=?", (part["id"], body.version_num)).fetchone()
                if not v:
                    raise HTTPException(400, f"part {body.part} has no version {body.version_num}")
                ver = v["id"]
            part, v = store.resolve_body_version(m, con, p, {"part": body.part, "version": ver or "latest"})
            V, T, _ = store.mesh_arrays(store.load_mesh(m, v))
            dv = con.execute("SELECT * FROM versions WHERE id=?", (snap["design"]["version_id"],)).fetchone()
            dmesh = store.load_mesh(m, dv)
        except (store.SimError, ValueError, OSError) as ex:
            raise HTTPException(409, str(ex)) from None
    items = [{"name": s["name"], "faces": s["faces"]} for s in snap["supports"]]
    items += [{"name": f"{ld['name']} ({c['name']})", "faces": ld["faces"]} for c in snap["cases"] for ld in c["loads"]
              if ld["kind"] != "weight"]
    base = store.gens_dir(m, pid, sid)
    base.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="match-", dir=base))
    try:
        dV, dT, dF = store.mesh_arrays(dmesh)
        np.savez(work / "design.npz", V=dV, T=dT, F=dF)
        np.savez(work / "part.npz", V=V, T=T)
        (work / "faces.json").write_text(json.dumps(dmesh["faces"]))
        (work / "match.json").write_text(json.dumps({"design": "design.npz", "faces": "faces.json", "part": "part.npz",
                                                     "items": items}))
        quick("match", work)
        found = json.loads((work / "matched.json").read_text())
    finally:
        shutil.rmtree(work, ignore_errors=True)
    bad = [f"{x['name']}, design face {x['face']}: " + ("not found" if x["covered"] < 0.01 else
           f"only {x['covered'] * 100:.0f}% of its area is there") for x in found if x["covered"] < 0.5]
    if bad:
        raise HTTPException(409, f"{part['name']} v{v['num']} does not keep the interfaces of the design space (it must be "
                                 "modelled in the same coordinates): " + "; ".join(bad[:8]))
    return {"part": part["slug"], "part_name": part["name"], "version_id": v["id"], "version_num": v["num"]}, V, T


def start_run(m, sid, verify=None):
    """Snapshot the study and queue a run (verify: a VerifyIn, to check a re-modelled part instead). Raises HTTPException."""
    with m.db() as con:
        p, row = study_context(m, con, sid)
        cfg = store.load_config(row["config"])
        try:
            snap, moved = store.make_snapshot(m, con, p, row, cfg)
        except store.SimError as ex:
            raise HTTPException(409, str(ex)) from None
        except Exception as ex:
            if isinstance(ex, HTTPException):
                raise
            raise HTTPException(409, f"the study cannot be prepared: {ex}") from None
        if moved:                                     # faces moved with the rebuilt geometry: keep the new anchors
            store.apply_moved(cfg, moved, snap["design"]["version_id"])
            con.execute("UPDATE gen_studies SET config=? WHERE id=?", (json.dumps(cfg), sid))
    mesh = None
    if verify is not None:                            # the matching runs sandboxed: no database connection is held meanwhile
        snap["verify"], V, T = match_part(m, sid, p["id"], snap, verify)
        mesh = (V, T)
    with m.db() as con:
        study_context(m, con, sid)
        n = (con.execute("SELECT MAX(n) FROM gen_runs WHERE study_id=?", (sid,)).fetchone()[0] or 0) + 1
        cur = con.execute("INSERT INTO gen_runs(study_id, project_id, n, status, snapshot, created, kind) VALUES(?,?,?,?,?,?,?)",
                          (sid, p["id"], n, "queued", json.dumps(snap), time.time(), "design" if verify is None else "verify"))
        run_id = cur.lastrowid
        rdir = store.run_dir(m, p["id"], sid, n)
        shutil.rmtree(rdir, ignore_errors=True)       # a deleted run of the same number
        if mesh is not None:
            rdir.mkdir(parents=True)
            np.savez(rdir / "part.npz", V=mesh[0], T=mesh[1])
        out = store.run_brief(con.execute("SELECT * FROM gen_runs WHERE id=?", (run_id,)).fetchone())
    RUNNER.submit(run_id)
    return out


def create_study(m, con, p, cfg_in, name=None):
    try:
        cfg = store.normalize(m, con, p, cfg_in)
    except store.SimError as ex:
        raise HTTPException(400, str(ex)) from None
    part = m.part_row(con, p, cfg["design"]["part"])
    name = (name or "").strip()[:80] or f"{part['name']} generative"
    now = time.time()
    cur = con.execute("INSERT INTO gen_studies(project_id, name, config, created, updated) VALUES(?,?,?,?,?)",
                      (p["id"], name, json.dumps(cfg), now, now))
    return con.execute("SELECT * FROM gen_studies WHERE id=?", (cur.lastrowid,)).fetchone()


def stl_name(slug, study):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", study).strip("-.")[:60] or "study"
    return f"{slug}-{safe}.stl"


def register(app, m):
    global RUNNER
    with m.db() as con:
        store.migrate(con)
    RUNNER = Runner(m)
    RUNNER.startup()

    @app.get("/api/gen-status")
    def gen_status():
        from ..sim.solvers import available
        try:
            e = get_engine()
            ok, msg = e.available()
            engine = {"name": e.name, "label": e.label, "available": ok, "message": msg, "caps": dict(e.caps)}
        except ImportError as ex:
            engine = {"name": "simp", "label": "simp", "available": False, "message": str(ex), "caps": {}}
        ccx, ccx_msg = available()
        return {"engine": engine, "limits": store.limits(), "ccx_available": ccx, "ccx_message": ccx_msg}

    @app.get("/api/projects/{ref}/gens")
    def list_gens(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            rows = con.execute("SELECT * FROM gen_studies WHERE project_id=? ORDER BY updated DESC", (p["id"],)).fetchall()
            return [store.study_json(m, con, p, r, full=False) for r in rows]

    @app.post("/api/projects/{ref}/gens", status_code=201)
    def create_gen(ref: str, body: StudyIn):
        with m.db() as con:
            p = m.project_row(con, ref)
            cfg_in = body.config or store.default_config(m.part_row(con, p, body.part)["slug"])
            row = create_study(m, con, p, cfg_in, body.name)
            return store.study_json(m, con, p, row)

    @app.post("/api/projects/{ref}/gens/setup")
    def setup_gen(ref: str, body: SetupIn):
        """Create or update a whole study in one call (what `clad gen new|set` uses)."""
        with m.db() as con:
            p = m.project_row(con, ref)
        text, err = agent.setup(m, p["id"], body.spec)
        if err:
            raise HTTPException(400, text)
        return {"text": text, "result": json.loads(text)}

    @app.get("/api/gens/{sid}")
    def get_gen(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            return store.study_json(m, con, p, row)

    @app.patch("/api/gens/{sid}")
    def patch_gen(sid: int, body: StudyPatch):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            old = store.load_config(row["config"])
            incoming = {k: v for k, v in body.model_dump().items() if k != "name" and v is not None}
            cfg = old
            if incoming:
                try:
                    cfg = store.normalize(m, con, p, {**old, **incoming}, old=store.load_config(row["config"]))
                except store.SimError as ex:
                    raise HTTPException(400, str(ex)) from None
            name = (body.name.strip()[:80] if body.name is not None else row["name"]) or row["name"]
            con.execute("UPDATE gen_studies SET name=?, config=?, updated=? WHERE id=?", (name, json.dumps(cfg), time.time(), sid))
            return store.study_json(m, con, p, con.execute("SELECT * FROM gen_studies WHERE id=?", (sid,)).fetchone())

    @app.post("/api/gens/{sid}/duplicate", status_code=201)
    def duplicate_gen(sid: int):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            now = time.time()
            cur = con.execute("INSERT INTO gen_studies(project_id, name, config, created, updated) VALUES(?,?,?,?,?)",
                              (p["id"], f"{row['name']} (copy)"[:80], row["config"], now, now))
            return store.study_json(m, con, p, con.execute("SELECT * FROM gen_studies WHERE id=?", (cur.lastrowid,)).fetchone())

    @app.delete("/api/gens/{sid}", status_code=204)
    def delete_gen(sid: int):
        with m.db() as con:
            p, _ = study_context(m, con, sid)
            _cancel_study(con, sid)
        with m.db() as con:
            con.execute("DELETE FROM gen_studies WHERE id=?", (sid,))
        store.remove_study_files(m, p["id"], sid)
        return Response(status_code=204)

    @app.post("/api/gens/{sid}/run", status_code=202)
    def run_gen(sid: int):
        return start_run(m, sid)

    @app.get("/api/gens/{sid}/runs")
    def list_runs(sid: int):
        with m.db() as con:
            study_context(m, con, sid)
            return [store.run_brief(r) for r in con.execute("SELECT * FROM gen_runs WHERE study_id=? ORDER BY n DESC", (sid,))]

    @app.get("/api/gens/{sid}/runs/{n}")
    def get_run(sid: int, n: int):
        with m.db() as con:
            study_context(m, con, sid)
            r = run_row(con, sid, n)
            out = store.run_brief(r)
            out["log"] = r["log"]
            out["summary"] = json.loads(r["summary"]) if r["summary"] else None
            out["snapshot"] = json.loads(r["snapshot"])
            return out

    @app.post("/api/gens/{sid}/runs/{n}/cancel")
    def cancel_run(sid: int, n: int):
        with m.db() as con:
            study_context(m, con, sid)
            r = run_row(con, sid, n)
        return {"cancelled": RUNNER.cancel(r["id"])}

    @app.delete("/api/gens/{sid}/runs/{n}", status_code=204)
    def delete_run(sid: int, n: int):
        with m.db() as con:
            p, _ = study_context(m, con, sid)
            r = run_row(con, sid, n)
            if r["status"] not in store.FINAL:
                raise HTTPException(409, "cancel the run first")
            con.execute("DELETE FROM gen_runs WHERE id=?", (r["id"],))
        shutil.rmtree(store.run_dir(m, p["id"], sid, n), ignore_errors=True)
        return Response(status_code=204)

    def _file(sid, n, name, any_status=False):
        with m.db() as con:
            p, row = study_context(m, con, sid)
            r = run_row(con, sid, n)
        if r["status"] != "done" and not any_status:
            raise HTTPException(409, f"run {n} has no results (status {r['status']})")
        d = store.run_dir(m, p["id"], sid, n)
        f = d / name
        if d.is_symlink() or f.is_symlink() or not f.is_file():
            raise HTTPException(404, "no preview yet" if any_status else "results are gone")
        return f, p, row

    @app.get("/api/gens/{sid}/runs/{n}/preview")
    def get_preview(sid: int, n: int):
        return FileResponse(_file(sid, n, "preview.bin", any_status=True)[0], media_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/gens/{sid}/runs/{n}/stl")
    def get_stl(sid: int, n: int):
        f, p, row = _file(sid, n, "result.stl")
        return FileResponse(f, media_type="model/stl", filename=stl_name(p["slug"], row["name"]))

    @app.get("/api/gens/{sid}/runs/{n}/results")
    def get_results(sid: int, n: int):
        return FileResponse(_file(sid, n, "results.json")[0], media_type="application/json")

    @app.get("/api/gens/{sid}/runs/{n}/case/{i}")
    def get_case(sid: int, n: int, i: int):
        if not 0 <= i < store.MAX_CASES:
            raise HTTPException(404, "no such load case")
        return FileResponse(_file(sid, n, f"case_{i}.bin")[0], media_type="application/octet-stream")

    @app.get("/api/gens/{sid}/brief")
    def brief(sid: int, run: int | None = None, detail: bool = False):
        with m.db() as con:
            p, _ = study_context(m, con, sid)
        text, err = agent.results_text(m, p["id"], str(sid), run=run, detail=detail)
        return {"text": text, "error": err}

    @app.get("/api/gens/{sid}/runs/{n}/sections")
    def sections(sid: int, n: int, axis: str = "z", at: str | None = None, count: int = 8):
        """Closed outlines of the run's shape across `axis`, at the positions `at` (comma separated) or `count` even cuts."""
        src = _file(sid, n, "result.npz")[0]
        axis = axis.lower()
        if axis not in ("x", "y", "z"):
            raise HTTPException(400, "axis must be x, y or z")
        cuts = None
        if at:
            try:
                cuts = [float(x) for x in at.split(",") if x.strip()]
            except ValueError:
                cuts = []
            if not cuts or len(cuts) > MAX_CUTS or not all(math.isfinite(x) for x in cuts):
                raise HTTPException(400, f"at must be 1 to {MAX_CUTS} positions in mm, separated by commas")
        elif not 1 <= count <= MAX_CUTS:
            raise HTTPException(400, f"count must be 1 to {MAX_CUTS}")
        req = json.dumps({"axis": axis, "at": cuts, "count": None if cuts else count}, sort_keys=True)
        cache = src.parent / "sections"
        hit = cache / (hashlib.sha1(req.encode()).hexdigest()[:16] + ".json")
        if hit.is_file() and not hit.is_symlink():
            return FileResponse(hit, media_type="application/json")
        work = Path(tempfile.mkdtemp(prefix="cut-", dir=src.parent))
        try:
            shutil.copyfile(src, work / "result.npz")
            (work / "request.json").write_text(req)
            quick("sections", work)
            out = work / "sections.json"
            if out.is_symlink() or not out.is_file():
                raise HTTPException(409, "the sections could not be cut")
            cache.mkdir(exist_ok=True)
            out.replace(hit)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        for old in sorted(cache.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[CACHED_CUTS:]:
            old.unlink(missing_ok=True)
        return FileResponse(hit, media_type="application/json")

    @app.post("/api/gens/{sid}/verify", status_code=202)
    def verify(sid: int, body: VerifyIn):
        return start_run(m, sid, verify=body)
