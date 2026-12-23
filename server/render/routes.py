"""REST routes of renders (contract 21). register(app, m) with m = the server.app module.
  GET /api/render-status
  GET/POST /api/projects/{ref}/renders          list / create {part?, view?, size? | width, height, look, explode?, samples?}
  GET /api/projects/{ref}/renders/estimate      same settings as create, as query parameters -> {seconds, ...}
  GET/DELETE /api/projects/{ref}/renders/{id}   POST .../{id}/cancel    GET .../{id}/file    GET .../{id}/poster (clips)
  GET /api/projects/{ref}/renders/motion        ?mates=43,51&together=&frames=64 -> the poses of a "motion" clip for the preview
  A clip: create with clip = {type: spin|explode|motion|cut, seconds?, fps?, format?: mp4|gif, mates?: [ids], together?}.
  GET /api/projects/{ref}/render-materials      PUT {part, preset, color?}
Everything lives under /api/projects/{ref}/, so server/auth.py answers 404 to other users."""
import json
import time

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import agent, encode, estimate, motion, scene, store
from . import clip as clips          # the estimate route has a parameter called clip
from .runner import Runner, engine_status
from .store import RenderError

RUNNER = None


class RenderIn(BaseModel):
    part: str | None = None
    view: str | dict | None = None
    size: str | None = None
    width: int | None = None
    height: int | None = None
    look: str | None = None
    explode: float | None = None
    quality: str | None = None
    samples: int | None = None
    cut: str | dict | None = None
    clip: str | dict | None = None


class MaterialIn(BaseModel):
    part: str | int
    preset: str | None = None
    color: str | None = None


def forget_project(m, pid):
    """A project is being deleted: stop its renders (rows go by ON DELETE CASCADE, files with the project dir)."""
    with m.db() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM renders WHERE project_id=? AND status NOT IN "
                                         "('done','failed','cancelled')", (pid,))]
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

    def row_of(con, ref, rid):
        p = m.project_row(con, ref)
        r = con.execute("SELECT * FROM renders WHERE id=? AND project_id=?", (rid, p["id"])).fetchone() \
            if 0 < rid < 2 ** 62 else None
        if not r:
            raise HTTPException(404, "no such render in this project")
        return p, r

    @app.get("/api/render-status")
    def render_status():
        ok, msg = engine_status()
        exe, emsg = encode.ffmpeg()
        clips = {"types": list(store.CLIP_TYPES), "mp4": exe is not None, "gif": True,
                 "message": "" if exe else emsg, "qualities": dict(store.CLIP_QUALITIES), "size": list(store.CLIP_SIZE),
                 "max_frames": store.MAX_FRAMES, "gif_width": store.GIF_WIDTH}
        return {"available": ok, "message": msg, "clips": clips, "limits": store.limits(), "looks": list(store.LOOKS),
                "qualities": dict(store.QUALITIES), "views": list(store.VIEWS), "sizes": {k: list(v) for k, v in store.SIZES.items()},
                "presets": {k: v[3] for k, v in store.PRESETS.items()}}

    @app.get("/api/projects/{ref}/renders")
    def list_renders(ref: str):
        with m.db() as con:
            p = m.project_row(con, ref)
            rows = con.execute("SELECT * FROM renders WHERE project_id=? ORDER BY id DESC", (p["id"],)).fetchall()
        return [store.render_json(r) for r in rows]

    @app.post("/api/projects/{ref}/renders", status_code=201)
    def create_render(ref: str, body: RenderIn):
        ok, msg = engine_status()
        with m.db() as con:
            p = m.project_row(con, ref)
            if not ok:
                raise HTTPException(503, msg)
            try:
                cfg = store.normalize(body.model_dump())
                parts = con.execute("SELECT * FROM parts WHERE project_id=?", (p["id"],)).fetchall()
                if cfg["part"]:
                    hit = next((x for x in parts if x["slug"] == cfg["part"] or str(x["id"]) == cfg["part"]), None)
                    if hit is None:
                        raise RenderError(f"no part {cfg['part']!r} in this project. Parts: "
                                          + (", ".join(x["slug"] for x in parts) or "none"), 404)
                    cfg["part"] = hit["slug"]
                elif not parts:
                    raise RenderError("this project has no parts to render", 409)
                clip_cfg = cfg.get("clip")
                if clip_cfg:
                    if clip_cfg["format"] == "mp4" and encode.ffmpeg()[0] is None:
                        raise RenderError(encode.ffmpeg()[1], 503)
                    if clip_cfg["type"] == "motion":            # say now which mates cannot move
                        motion.choose(motion.read(con, p["id"])[1], clip_cfg["mates"])
                n = con.execute("SELECT COUNT(*) FROM renders WHERE project_id=? AND status NOT IN "
                                "('done','failed','cancelled')", (p["id"],)).fetchone()[0]
                if n >= store.MAX_QUEUED:
                    raise RenderError(f"{n} renders of this project are already waiting: cancel some or wait", 429)
            except RenderError as ex:
                raise HTTPException(ex.status, str(ex)) from None
            rid = con.execute("INSERT INTO renders(project_id, kind, config, status, created) VALUES(?,?,?,?,?)",
                              (p["id"], "clip" if clip_cfg else "still", json.dumps(cfg), "queued", time.time())).lastrowid
            out = store.render_json(con.execute("SELECT * FROM renders WHERE id=?", (rid,)).fetchone())
        RUNNER.submit(rid)
        return out

    @app.get("/api/projects/{ref}/renders/estimate")        # before .../{rid}
    def estimate_render(ref: str, part: str | None = None, view: str | None = None, size: str | None = None,
                        width: int | None = None, height: int | None = None, look: str | None = None,
                        explode: float | None = None, quality: str | None = None, samples: int | None = None,
                        clip: str | None = None, seconds: float | None = None, fps: int | None = None,
                        format: str | None = None, mates: str | None = None, together: bool = False,
                        cut: str | None = None):
        clip_body = None if not clip else {"type": clip, "seconds": seconds, "fps": fps, "format": format,
                                           "mates": mates, "together": together}
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                cfg = store.normalize({"part": part, "view": view, "size": size, "width": width, "height": height,
                                       "look": look, "explode": explode, "quality": quality, "samples": samples,
                                       "clip": clip_body, "cut": cut})
                triangles, glass = estimate.scene_facts(con, p, cfg, scene.part_materials(con, p))
            except RenderError as ex:
                raise HTTPException(ex.status, str(ex)) from None
            extra = {}
            if cfg.get("clip"):
                chosen = []
                if cfg["clip"]["type"] == "motion":
                    try:
                        chosen = motion.choose(motion.read(con, p["id"])[1], cfg["clip"]["mates"])
                    except RenderError as ex:
                        raise HTTPException(ex.status, str(ex)) from None
                secs, n, rendered = estimate.clip_seconds(con, cfg, triangles, clips.different(cfg, chosen))
                extra = {"frames": cfg["clip"]["frames"], "rendered": rendered}
            else:
                secs, n = estimate.seconds(con, cfg, triangles, glass)
        from .. import heavy
        return {"seconds": secs, "measured_renders": n, "samples": cfg["samples"], "triangles": triangles,
                "waiting": heavy.busy(), **extra}

    @app.get("/api/projects/{ref}/renders/motion")          # before .../{rid}
    def motion_preview(ref: str, mates: str | None = None, together: bool = False, frames: int = 0):
        """Read only. {moves: {mate id: [instance ids it moves]}} for every mate a clip can move; with mates and frames also
        {order: [pose of frame k], poses: [{instance id: 16 numbers, row by row}]}, as clip.py would render them."""
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                ids = store.parse_clip({"type": "motion", "mates": mates or None}, {})["mates"]
                return motion.preview(con, p["id"], ids, together, max(0, min(frames, store.MAX_FRAMES)))
            except RenderError as ex:
                raise HTTPException(ex.status, str(ex)) from None

    @app.get("/api/projects/{ref}/renders/{rid}")
    def get_render(ref: str, rid: int):
        with m.db() as con:
            return store.render_json(row_of(con, ref, rid)[1])

    @app.post("/api/projects/{ref}/renders/{rid}/cancel")
    def cancel_render(ref: str, rid: int):
        with m.db() as con:
            row_of(con, ref, rid)
        return {"cancelled": RUNNER.cancel(rid)}

    @app.delete("/api/projects/{ref}/renders/{rid}", status_code=204)
    def delete_render(ref: str, rid: int):
        with m.db() as con:
            p, _ = row_of(con, ref, rid)
        RUNNER.cancel(rid)
        with m.db() as con:
            con.execute("DELETE FROM renders WHERE id=?", (rid,))
        store.remove_run_files(m, p["id"], rid)          # a running job also removes what it writes after this
        return Response(status_code=204)

    def send(ref, rid, pick):
        with m.db() as con:
            p, r = row_of(con, ref, rid)
        files = store.files_of(r)
        if r["status"] != "done" or not files:
            raise HTTPException(409, f"render {rid} has no image (status {r['status']})")
        name = pick(files)
        media = {"render.png": "image/png", "poster.png": "image/png", "clip.mp4": "video/mp4", "clip.gif": "image/gif"}
        if name not in media or name not in files:
            raise HTTPException(404, "this render has no such file")
        d = store.run_dir(m, p["id"], rid)
        f = d / name
        if d.is_symlink() or f.is_symlink() or not f.is_file():
            raise HTTPException(404, "the image is gone: render again")
        kind = "-poster" if name == "poster.png" else ""
        # FileResponse answers Range requests (video seeking)
        return FileResponse(f, media_type=media[name], filename=f"{p['slug']}-render-{rid}{kind}{f.suffix}",
                            content_disposition_type="inline", headers={"Cache-Control": "no-store"})

    @app.get("/api/projects/{ref}/renders/{rid}/file")
    def render_file(ref: str, rid: int):
        return send(ref, rid, lambda files: files[0])

    @app.get("/api/projects/{ref}/renders/{rid}/poster")
    def render_poster(ref: str, rid: int):
        return send(ref, rid, lambda files: "poster.png" if "poster.png" in files else files[0])

    @app.get("/api/projects/{ref}/render-materials")
    def get_materials(ref: str):
        with m.db() as con:
            return scene.part_materials(con, m.project_row(con, ref))

    @app.put("/api/projects/{ref}/render-materials")
    def put_material(ref: str, body: MaterialIn):
        with m.db() as con:
            p = m.project_row(con, ref)
            try:
                return agent.set_material(con, p, body.part, body.preset, body.color)
            except RenderError as ex:
                raise HTTPException(ex.status, str(ex)) from None
