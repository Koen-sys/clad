"""Deleting a project: rows, files, designer run, caches. Called by DELETE /api/projects/{ref} in server/app.py.
Authorization (owner or admin; resident projects admin-only; everybody else gets 404) is done by server/auth.py."""
import logging
import shutil
from pathlib import Path

from fastapi import HTTPException

from . import assembly, designer, projthumb, springs

log = logging.getLogger("clad.delete")


def _inside(path: Path, root: Path):
    """The resolved path is a strict descendant of root (no traversal, no symlink out)."""
    try:
        rp, rr = path.resolve(), root.resolve()
    except OSError:
        return False
    return rp != rr and rr in rp.parents


def delete_project(m, ref):
    """m = the server.app module. Returns None; raises 404 for an unknown project."""
    with m.db() as con:
        p = m.project_row(con, ref)
        pid, slug = p["id"], p["slug"]
    # 1. no designer run may keep writing into the project: stop it (and wait for it) before touching anything
    if not designer.cancel(pid):
        log.warning("designer run of project %s did not stop within the timeout; it is cancelled and will exit", pid)
    from .gen import routes as genroutes          # contract 19: stop generative runs before their rows and files go
    genroutes.forget_project(m, pid)
    from .render import routes as renderroutes    # contract 21: stop renders (rows cascade, files with the project dir)
    renderroutes.forget_project(m, pid)
    from .print import routes as printroutes      # contract 23: stop print jobs, likewise
    printroutes.forget_project(m, pid)
    with m.db() as con:          # stop its simulation runs, without waiting: a deleted run cleans up after itself
        runs = [r[0] for r in con.execute("SELECT id FROM sim_runs WHERE project_id=? AND status NOT IN "
                                          "('done','failed','cancelled')", (pid,))]
    for run_id in runs:
        m.simroutes.RUNNER.cancel(run_id)
    data_dir = m.DATA / "projects" / str(pid)
    work_dir = m.WORK / slug
    # 2. rows, in dependency order (comments.version_id and the version FKs have no cascade), under the build lock
    with m.build_lock:
        with m.db() as con:
            cids = [r[0] for r in con.execute("SELECT id FROM comments WHERE project_id=?", (pid,))]
            for i in range(0, len(cids), 500):
                chunk = cids[i:i + 500]
                q = ",".join("?" * len(chunk))
                con.execute(f"DELETE FROM replies WHERE comment_id IN ({q})", chunk)
                con.execute(f"DELETE FROM comment_anchors WHERE comment_id IN ({q})", chunk)
            con.execute("DELETE FROM comment_anchors WHERE version_id IN (SELECT id FROM versions WHERE project_id=?)", (pid,))
            con.execute("DELETE FROM comments WHERE project_id=?", (pid,))
            con.execute("DELETE FROM instances WHERE project_id=?", (pid,))
            con.execute("DELETE FROM versions WHERE project_id=?", (pid,))
            con.execute("DELETE FROM parts WHERE project_id=?", (pid,))
            con.execute("DELETE FROM messages WHERE project_id=?", (pid,))
            # usage totals stay correct: the run rows are kept, only detached from the project
            con.execute("UPDATE designer_runs SET project_id=NULL WHERE project_id=?", (pid,))
            con.execute("DELETE FROM projects WHERE id=?", (pid,))
        springs.forget_cache(data_dir)          # drop running and queued length builds before their files go
        projthumb.forget(data_dir)              # the same for a thumbnail render
        # 3. files (only paths that resolve strictly inside DATA/projects and WORK)
        for d, root in ((data_dir, m.DATA / "projects"), (work_dir, m.WORK)):
            if _inside(d, root):
                shutil.rmtree(d, ignore_errors=True)
            else:
                log.error("refusing to remove %s: not inside %s", d, root)
        projthumb.forget(data_dir)              # also what an older request scheduled meanwhile
    # 4. in-memory state that could outlive the rows (ids can be reused by SQLite)
    assembly.forget_project(pid, str(data_dir))
    from . import activity          # live activity: in-memory state + SSE subscribers (rows go by ON DELETE CASCADE)
    activity.forget_project(pid)
    pres = m.PRESENCE
    if pres.get("activity_project") in (slug, str(pid), pid):
        pres["activity"] = pres["activity_project"] = None
    with designer._LOCK:
        designer._STATE.pop(pid, None)
