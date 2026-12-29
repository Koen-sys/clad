"""REST routes of the print window (contract 23). register(app, m) with m = the server.app module.
  GET /api/print-status, GET /api/print-materials?printer=&nozzle=
  /api/projects/{ref}/prints/setup (GET, PUT), /api/projects/{ref}/prints (GET, POST),
  .../prints/{id} (GET), POST .../choose, .../cancel, GET .../mesh/{part}, .../file
  .../prints/{id}/share (POST) -> one-time link GET /dl/{token}/{name}.3mf (no login: Bambu Studio fetches it, contract 40)
  agent only (the review): GET .../brief, POST .../set, .../review
Everything with project data lives under /api/projects/{ref}/, so server/auth.py answers 404 to other users."""
import json
import os
import re
import time
import zipfile
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from . import agent, profiles, recipe, share, store
from .runner import Runner
from .store import PrintError

RUNNER = None
MAX_ACTIVE = 3


class SetupIn(BaseModel):
    parts: list


class JobIn(BaseModel):
    part: str | None = None
    printer: str
    nozzle: str = "0.4"
    materials_confirmed: bool = False
    review: bool = True              # `clad print` says false: Claude does not review its own jobs
    instances: Any = None            # a selection in the assembly (store.selected_instances checks it)
    one_plate: bool = False          # everything on one bed, or fail
    quantities: dict | None = None   # {part slug: n}, with instances only


class ChooseIn(BaseModel):
    option: str


class ReviseIn(BaseModel):
    part: str | None = None
    orient: int | None = None
    material: str | None = None
    layer: str | float | None = None
    set: dict | None = None
    why: str = ""


class ReviewIn(BaseModel):
    note: str = ""


def forget_project(m, pid):
    """A project is being deleted: stop its print jobs (rows go by ON DELETE CASCADE, files with the project dir)."""
    with m.db() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM print_jobs WHERE project_id=? AND (status IN "
                                         "('queued','slicing') OR pending IS NOT NULL)", (pid,))]
    for i in ids:
        if RUNNER:
            RUNNER.cancel(i)


def forget_part(m, pid, part_id):
    """A part is being deleted: stop the print jobs of that part alone (the caller removes their rows and files)."""
    with m.db() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM print_jobs WHERE project_id=? AND part_id=? AND (status IN "
                                         "('queued','slicing') OR pending IS NOT NULL)", (pid, part_id))]
    for i in ids:
        if RUNNER:
            RUNNER.cancel(i)


def register(app, m):
    global RUNNER
    with m.db() as con:
        store.migrate(con)
    RUNNER = Runner(m)
    RUNNER.startup()
    app.router.on_startup.append(RUNNER.resume)     # after the app's sweep of leftover sandboxes

    def fail(ex):
        return HTTPException(ex.status if isinstance(ex, PrintError) else 400, str(ex))

    def need_slicer():
        ok, msg, version = profiles.slicer_status()
        if not ok:
            raise HTTPException(503, msg)
        return profiles.presets()

    def machine_of(presets, printer, nozzle):
        model = presets.machines().get(printer)
        if not model or nozzle not in model["nozzles"]:
            raise HTTPException(400, "unknown printer or nozzle")
        return model["nozzles"][nozzle]

    def known_materials():
        return profiles.presets().material_ids()

    def row_of(con, ref, jid):
        p = m.project_row(con, ref)
        r = con.execute("SELECT * FROM print_jobs WHERE id=? AND project_id=?", (jid, p["id"])).fetchone() \
            if 0 < jid < 2 ** 62 else None
        if not r:
            raise HTTPException(404, "no such print job in this project")
        return p, r

    def answer(ref, jid):
        with m.db() as con:
            p, r = row_of(con, ref, jid)
            return store.job_json(con, p, r)

    # ------------------------------------------------------------ printers and materials
    @app.get("/api/print-status")
    def print_status():
        ok, msg, version = profiles.slicer_status()
        out = {"ok": ok, "message": msg, "version": version, "printers": [], "materials": []}
        if not ok:
            return out
        try:
            presets = profiles.presets()
            out["printers"] = [{"model": k, "nozzles": sorted(v["nozzles"], key=float), "bed": v["bed"],
                                "enclosed": v["enclosed"]} for k, v in presets.machines().items()]
            with m.db() as con:
                used = set()
                for r in con.execute("SELECT result FROM print_jobs WHERE status='ready'"):
                    used.update(x.get("key") for x in json.loads(r["result"] or "{}").get("materials", []))
            out["materials"] = [{"key": k, "name": k, "printed": k in used} for k in sorted(presets.material_ids())]
        except (OSError, KeyError, ValueError) as ex:
            out.update(ok=False, message=f"The slicer's presets cannot be read ({type(ex).__name__}). "
                                         "Run tools/install_slicer.sh again.")
        return out

    @app.get("/api/print-materials")
    def print_materials(printer: str, nozzle: str = "0.4"):
        presets = need_slicer()
        fil = presets.filaments(machine_of(presets, printer, nozzle))
        return sorted(({"type": v["type"], "name": v["name"], "id": v["id"]} for v in fil.values()),
                      key=lambda x: (x["type"], not x["name"].startswith("Bambu"), x["name"]))

    # ------------------------------------------------------------ setup
    def inst_ids(inst, part):
        """?inst=12,13 -> [12, 13]"""
        if inst is None:
            return None
        if part is not None:
            raise PrintError("ask for a part or for components, not both")
        ids = inst.split(",")
        if len(ids) > store.MAX_INSTANCES or not all(re.fullmatch(r"[0-9]{1,18}", i) for i in ids):
            raise PrintError(f"inst must be 1 to {store.MAX_INSTANCES} component ids")
        return [int(i) for i in ids]

    def setup_answer(con, p, part, ids=None):
        rows = store.setup_parts(con, p, part, ids)
        return {"parts": [store.public_part(x) for x in rows]}

    @app.get("/api/projects/{ref}/prints/setup")
    def get_setup(ref: str, part: str | None = None, inst: str | None = None):
        with m.db() as con:
            try:
                return setup_answer(con, m.project_row(con, ref), part, inst_ids(inst, part))
            except PrintError as ex:
                raise fail(ex) from None

    @app.put("/api/projects/{ref}/prints/setup")
    def put_setup(ref: str, body: SetupIn, part: str | None = None, inst: str | None = None):
        need_slicer()
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                ids = inst_ids(inst, part)
                store.save_prefs(con, p, body.parts, known_materials(), part, ids)
                return setup_answer(con, p, part, ids)
            except PrintError as ex:
                raise fail(ex) from None

    # ------------------------------------------------------------ jobs
    @app.get("/api/projects/{ref}/prints")
    def list_jobs(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            rows = con.execute("SELECT * FROM print_jobs WHERE project_id=? ORDER BY id DESC", (p["id"],)).fetchall()
            return [store.job_json(con, p, r) for r in rows]

    @app.post("/api/projects/{ref}/prints", status_code=201)
    def create_job(ref: str, body: JobIn):
        if body.materials_confirmed is not True:
            raise HTTPException(400, "confirm the materials first")
        presets = need_slicer()
        machine = machine_of(presets, body.printer, body.nozzle)
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                if body.instances is not None and body.part is not None:
                    raise PrintError("ask for a part or for components, not both")
                rows = store.setup_parts(con, p, body.part, body.instances)
            except PrintError as ex:
                raise fail(ex) from None
            if body.quantities is not None:
                if body.instances is None:
                    raise HTTPException(400, "quantities go with instances")
                names = {x["part"] for x in rows}
                for k, n in body.quantities.items():
                    if k not in names:
                        raise HTTPException(404, f"no part {k[:60]!r} among these components")
                    if type(n) is not int or not 0 <= n <= store.MAX_PARTS:
                        raise HTTPException(400, f"quantity must be 0 to {store.MAX_PARTS}")
                rows = [{**x, "qty": body.quantities.get(x["part"], x["qty"])} for x in rows]
            items = [x for x in rows if x["include"] and x["qty"] > 0]
            if not items:
                raise HTTPException(400, "nothing to print: every part is left out or has quantity 0")
            missing = [x["name"] for x in items if not x["material"]]
            if missing:
                raise HTTPException(400, "no material chosen for: " + ", ".join(missing[:8]))
            here = presets.filaments(machine)
            bad = sorted({x["material"] for x in items if x["material"] not in here})
            if bad:
                raise HTTPException(400, f"not available for the {body.printer} with a {body.nozzle} nozzle: " + ", ".join(bad))
            if sum(x["qty"] for x in items) > store.MAX_PARTS:
                raise HTTPException(400, f"more than {store.MAX_PARTS} pieces at once: print in smaller lots")
            if body.one_plate and len({x["material"] for x in items}) > 1:
                raise HTTPException(400, "one bed means one material: choose a single material")
            busy = con.execute("SELECT COUNT(*) FROM print_jobs WHERE project_id=? AND status IN ('queued','slicing')",
                               (p["id"],)).fetchone()[0]
            if busy >= MAX_ACTIVE:
                raise HTTPException(429, "this project already has print jobs running: cancel one or wait")
            part_id = items[0]["part_id"] if body.part else None
            cfg = {"part": items[0]["part"] if body.part else None, "printer": body.printer, "nozzle": body.nozzle,
                   "parts": [{k: x[k] for k in ("part", "part_id", "name", "qty", "material", "version_id", "num", "flex")}
                             for x in items], "review": body.review}
            if body.instances is not None:
                cfg["instances"] = body.instances
            if body.one_plate:
                cfg["one_plate"] = True
                cfg["unprintable"] = [x["name"] for x in rows if x["version_id"] is None] if body.instances else []
            jid = con.execute("INSERT INTO print_jobs(project_id, part_id, status, printer, nozzle, config, created) "
                              "VALUES(?,?,'queued',?,?,?,?)",
                              (p["id"], part_id, body.printer, body.nozzle, json.dumps(cfg), time.time())).lastrowid
        store.prune(m, p["id"])
        RUNNER.submit(jid)
        return answer(ref, jid)

    @app.get("/api/projects/{ref}/prints/{jid}")
    def get_job(ref: str, jid: int):
        return answer(ref, jid)

    @app.post("/api/projects/{ref}/prints/{jid}/choose")
    def choose(ref: str, jid: int, body: ChooseIn):
        with m.db() as con:
            _, r = row_of(con, ref, jid)
            res = json.loads(r["result"] or "{}")
            if r["status"] != "ready":
                raise HTTPException(409, "the job is not ready")
            if body.option not in res.get("variants", {}):
                raise HTTPException(400, "no such option")
            res["chosen"] = body.option                  # every option is sliced already
            cfg = json.loads(r["config"])
            cfg["option"] = body.option
            con.execute("UPDATE print_jobs SET result=?, config=? WHERE id=?", (json.dumps(res), json.dumps(cfg), jid))
        return answer(ref, jid)

    @app.post("/api/projects/{ref}/prints/{jid}/cancel")
    def cancel(ref: str, jid: int):
        with m.db() as con:
            row_of(con, ref, jid)
        return {"cancelled": RUNNER.cancel(jid)}

    @app.get("/api/projects/{ref}/prints/{jid}/mesh/{part}")
    def mesh(ref: str, jid: int, part: str):
        with m.db() as con:
            _, r = row_of(con, ref, jid)
            cfg = json.loads(r["config"])
            x = next((x for x in cfg["parts"] if x["part"] == part), None)
            v = con.execute("SELECT * FROM versions WHERE id=?", (x["version_id"],)).fetchone() if x else None
        if not v:
            raise HTTPException(404, "no mesh of this part")
        d = m.vdir_row(v)
        if x.get("flex") is not None:
            from .. import springs
            try:
                d = springs.ensure(d, x["flex"])
            except springs.FlexError as ex:
                raise HTTPException(409, str(ex)) from None
        f = d / "part.stl"
        if f.is_symlink() or not f.is_file():
            raise HTTPException(404, "the mesh is gone: prepare again")
        return FileResponse(f, media_type="model/stl", headers={"Cache-Control": "no-store"})

    def ready_files(ref, jid):
        """-> (job answer, result, folder of the chosen option, one .3mf per material) of a ready job."""
        with m.db() as con:
            p, r = row_of(con, ref, jid)
            out = store.job_json(con, p, r)
        res = json.loads(r["result"] or "{}")
        if r["status"] != "ready" or not res.get("run"):
            raise HTTPException(409, f"there is no file yet (status {r['status']})")
        d = store.job_dir(m, p["id"], jid) / res["run"] / res["chosen"]
        mats = res["materials"]
        files = [d / f"m{i}.3mf" for i in range(len(mats))]
        if d.is_symlink() or not all(f.is_file() and not f.is_symlink() for f in files):
            raise HTTPException(409, "the file is gone: prepare again")
        return out, res, d, files

    @app.get("/api/projects/{ref}/prints/{jid}/file")
    def project_file(ref: str, jid: int):
        out, res, d, files = ready_files(ref, jid)
        mats = res["materials"]
        headers = {"Cache-Control": "no-store"}
        if len(files) == 1:
            return FileResponse(files[0], media_type="model/3mf", filename=out["file"]["name"], headers=headers)
        z = d / "print.zip"
        if not z.is_file():
            tmp = d / f"print.zip.{os.getpid()}.{time.monotonic_ns()}"
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as out_zip:
                for mat, f in zip(mats, files):
                    safe = re.sub(r"[^A-Za-z0-9]+", "-", mat["key"]).strip("-")
                    out_zip.write(f, f"{out['file']['name'][:-len('-print.zip')]}-{safe}.3mf")
            os.replace(tmp, z)
        return FileResponse(z, media_type="application/zip", filename=out["file"]["name"], headers=headers)

    @app.post("/api/projects/{ref}/prints/{jid}/share")
    def share_file(ref: str, jid: int):
        out, _, _, files = ready_files(ref, jid)
        if len(files) != 1:
            raise HTTPException(409, "several materials: download the zip")
        name = out["file"]["name"]
        return {"path": f"/dl/{share.create(files[0], name)}/{name}"}

    @app.api_route("/dl/{token}/{name}", methods=["GET", "HEAD"])      # public: outside /api, the token is the key
    def shared_file(token: str, name: str, request: Request):
        f = share.take(token, name, use=request.method == "GET")
        if not f or f.is_symlink() or not f.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(f, media_type="model/3mf", filename=name, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------ Claude's review (agent only)
    @app.get("/api/projects/{ref}/prints/{jid}/brief", response_class=PlainTextResponse)
    def brief(ref: str, jid: int, request: Request):
        m.require_agent(request)
        with m.db() as con:
            p, r = row_of(con, ref, jid)
            if r["review"] == "waiting":
                con.execute("UPDATE print_jobs SET review_at=?, review_seen=1 WHERE id=?", (time.time(), jid))
            return agent.brief(con, p, r)

    @app.post("/api/projects/{ref}/prints/{jid}/set")
    def revise(ref: str, jid: int, body: ReviseIn, request: Request):
        m.require_agent(request)
        presets = need_slicer()
        with m.db() as con:
            p, r = row_of(con, ref, jid)
            if r["status"] != "ready":
                raise HTTPException(409, "only a ready job can be changed")
            if r["pending"]:
                raise HTTPException(409, "a change is being sliced already: wait for it")
            try:
                cfg = agent.apply_change(presets, json.loads(r["config"]), json.loads(r["result"]), body.model_dump())
            except (PrintError, recipe.RecipeError) as ex:
                raise fail(ex) from None
            review_at = time.time() if r["review"] == "waiting" else r["review_at"]
            con.execute("UPDATE print_jobs SET pending=?, error=NULL, review_at=? WHERE id=?",
                        (json.dumps(cfg), review_at, jid))
        RUNNER.submit(jid)
        return answer(ref, jid)

    @app.post("/api/projects/{ref}/prints/{jid}/review")
    def review(ref: str, jid: int, body: ReviewIn, request: Request):
        m.require_agent(request)
        note = " ".join(body.note.split())[:400]
        with m.db() as con:
            _, r = row_of(con, ref, jid)
            if r["status"] != "ready":
                raise HTTPException(409, "the job is not ready")
            con.execute("UPDATE print_jobs SET review='done', review_note=? WHERE id=?", (note or None, jid))
        return answer(ref, jid)
