"""Run queue and pipeline: mesh (gmsh, sandboxed) -> solve (solver, sandboxed) -> post -> results.

One simulation at a time server-wide (the rest wait as `queued`). Statuses: queued, meshing, solving, post, done, failed,
cancelled. Cancel kills the sandbox scope of the running stage."""
import hashlib
import json
import logging
import os
import queue
import shutil
import threading
import time
from pathlib import Path

import numpy as np

from .. import sandbox
from . import post, store
from .solvers import Cancelled, SolverError, get_solver

log = logging.getLogger("clad.sim")
MEM_MB = int(os.environ.get("CLAD_SIM_MEM_MB", "3072"))
TIMEOUT = int(os.environ.get("CLAD_SIM_TIMEOUT", "600"))
MAX_DOF = int(os.environ.get("CLAD_SIM_MAX_DOF", "400000"))
KEEP = ("results.json", "surface.bin", "modes.bin")
CACHE_KEEP = 2
NOISE = ("CalculiX", "***", "You are using", "The numbers below", "number of", "   ")


class Runner:
    def __init__(self, m):
        self.m = m
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.current = None            # (study id, run n, Control or None)
        self.cancel_flags = set()
        self.thread = None

    # -------------------------------------------------------------- public
    def startup(self):
        """Runs that were in flight when the server stopped cannot continue: mark them failed."""
        with self.m.db() as con:
            con.execute("UPDATE sim_runs SET status='failed', error='interrupted: the server restarted', finished=? "
                        "WHERE status NOT IN ('done','failed','cancelled')", (time.time(),))

    def submit(self, run_id):
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name="clad-sim")
                self.thread.start()
        self.q.put(run_id)

    def cancel(self, run_id):
        with self.m.db() as con:
            r = con.execute("SELECT * FROM sim_runs WHERE id=?", (run_id,)).fetchone()
            if not r or r["status"] in store.FINAL:
                return False
            if r["status"] == "queued":
                con.execute("UPDATE sim_runs SET status='cancelled', finished=?, error='cancelled' WHERE id=?",
                            (time.time(), run_id))
                return True
        with self.lock:
            self.cancel_flags.add(run_id)
            cur = self.current
        if cur and cur[0] == run_id and cur[1] is not None:
            cur[1].cancel()
        return True

    def queue_position(self, run_id):
        return None

    # -------------------------------------------------------------- worker
    def _loop(self):
        while True:
            run_id = self.q.get()
            try:
                self._execute(run_id)
            except Exception:
                log.exception("simulation run %s crashed", run_id)
                self._finish(run_id, "failed", error="internal error (see the server log)")

    def _set(self, run_id, **cols):
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.m.db() as con:
            con.execute(f"UPDATE sim_runs SET {sets} WHERE id=?", (*cols.values(), run_id))

    def _finish(self, run_id, status, error=None, summary=None, timings=None, logtext=None):
        cols = {"status": status, "finished": time.time(), "error": error}
        if summary is not None:
            cols["summary"] = json.dumps(summary)
        if timings is not None:
            cols["timings"] = json.dumps(timings)
        if logtext is not None:
            cols["log"] = logtext[-30000:]
        self._set(run_id, **cols)
        with self.lock:
            self.current = None
            self.cancel_flags.discard(run_id)

    def _execute(self, run_id):
        m = self.m
        with m.db() as con:
            r = con.execute("SELECT * FROM sim_runs WHERE id=?", (run_id,)).fetchone()
        if not r or r["status"] != "queued":
            return                                        # cancelled while queued (or deleted)
        snap = json.loads(r["snapshot"])
        pid, sid, n = r["project_id"], r["study_id"], r["n"]
        rdir = store.run_dir(m, pid, sid, n)
        rdir.mkdir(parents=True, exist_ok=True)
        lines, t0, timings = [], time.time(), {}

        def say(msg):
            lines.append(msg)

        def flush():
            self._set(run_id, log="\n".join(lines)[-30000:])

        def check_cancel():
            with self.lock:
                if run_id in self.cancel_flags:
                    raise Cancelled()

        ctl = sandbox.Control()
        with self.lock:
            self.current = (run_id, ctl)
        self._set(run_id, status="meshing", started=t0)
        try:
            solver = get_solver()
            ok, msg = solver.available()
            if not ok:
                raise SolverError(msg)
            bodies = snap["bodies"]
            stype = (snap.get("study") or {}).get("type", "static")
            say(f"Run {n}: {stype}, " + ", ".join(f"{b['part_name']} v{b['version_num']}" for b in bodies[:6])
                + (f" and {len(bodies) - 6} more" if len(bodies) > 6 else ""))
            face_info, vds = {}, {}
            for i, b in enumerate(bodies):
                with m.db() as con:
                    v = con.execute("SELECT * FROM versions WHERE id=?", (b["version_id"],)).fetchone()
                if not v or v["pruned"]:
                    raise SolverError(f"the part version of {b['part_name']} no longer exists")
                vd = m.vdir_row(v)
                face_info[i] = json.loads((vd / "mesh.json").read_text())["faces"]
                vds[i] = vd
            key = self.mesh_key(snap)
            cdir = store.cache_dir(m, pid, sid) / key
            ts = time.time()
            if (cdir / "mesh.npz").is_file() and (cdir / "mesh_info.json").is_file():
                for f in ("mesh.npz", "mesh_info.json"):
                    shutil.copyfile(cdir / f, rdir / f)
                os.utime(cdir)
                say("Mesh reused from the cache (geometry and mesh settings unchanged).")
                timings["mesh_s"], timings["mesh_cached"] = 0.0, True
            else:
                jb = []
                for i, b in enumerate(bodies):
                    m.ensure_brep(vds[i])
                    shutil.copyfile(vds[i] / "part.brep", rdir / f"b{i}.brep")
                    (rdir / f"b{i}_faces.json").write_text(json.dumps(face_info[i]))
                    jb.append({"id": b["id"], "brep": f"b{i}.brep", "faces": f"b{i}_faces.json", "geom": b["geom"],
                               "matrix": b.get("matrix") if b.get("instance") is not None else None})
                (rdir / "job.json").write_text(json.dumps({
                    "bodies": jb, "contacts": snap.get("contacts", []), "level": snap["mesh"]["level"], "size": snap["mesh"]["size"],
                    "mode": "fragment" if (snap.get("contact_cfg") or {}).get("fragment", True) else "tie", "max_dof": MAX_DOF,
                    "groups": snap.get("groups")}))
                flush()
                check_cancel()
                res = sandbox.run(["server.sim.mesher", str(rdir)], rw_dir=rdir, timeout=min(TIMEOUT, 300), mem_mb=MEM_MB,
                                  ctl=ctl, on_line=say)
                if ctl.cancelled:
                    raise Cancelled()
                timings["mesh_s"] = round(time.time() - ts, 2)
                if res.timed_out:
                    raise SolverError("meshing took too long. Use a coarser mesh or a larger element size.")
                if res.sandbox_error:
                    raise SolverError(res.sandbox_error)
                if res.returncode != 0 or not (rdir / "mesh.npz").is_file():
                    err = [ln[7:] for ln in res.stdout.splitlines() if ln.startswith("ERROR: ")]
                    raise SolverError(err[-1] if err else "meshing failed: " + (res.stderr.strip().splitlines() or ["?"])[-1][:300])
                self._store_cache(cdir, rdir)
            info = json.loads((rdir / "mesh_info.json").read_text())
            arr = np.load(rdir / "mesh.npz")
            mesh = {k: arr[k] for k in arr.files}
            mesh["element_size"] = min(b["element_size"] for b in info["bodies"])
            mesh["info"] = info
            tie = info.get("mode") == "tie"
            self._validate_mesh(mesh)
            bad = [c["name"] for c in snap["bcs"] if c["kind"] != "gravity"
                   and not (np.isin(mesh["tri_face"], c["faces"]) & (mesh["tri_body"] == c["body"])).any()]
            if bad:
                raise SolverError("these have no faces on the mesh (too small for this element size, or not matched to "
                                  "the geometry): " + ", ".join(bad) + ". Use a finer mesh or pick the faces again.")
            self._check_face_areas(mesh, snap, face_info)
            flush()
            check_cancel()
            self._set(run_id, status="solving")
            ts = time.time()

            def on_solver(ln):
                s = ln.strip()
                if s and ("equations" in s or "ERROR" in s or "WARNING" in s or s.startswith("Job finished")
                          or s.startswith("Total CalculiX")):
                    say(s)
            if stype == "modal":
                fields = solver.modal(rdir, mesh, snap, ctl=ctl, timeout=TIMEOUT, mem_mb=MEM_MB, log=on_solver, tie=tie)
            else:
                fields = solver.static(rdir, mesh, snap, ctl=ctl, timeout=TIMEOUT, mem_mb=MEM_MB, log=on_solver, tie=tie)
            timings["solve_s"] = round(time.time() - ts, 2)
            check_cancel()
            self._set(run_id, status="post")
            ts = time.time()
            timings["total_s"] = round(time.time() - t0, 2)
            if stype == "modal":
                from .solvers.ccx import rigid_count
                summary = post.process_modal(rdir, mesh, fields, snap, timings, solver.name, rigid_count(snap), (snap.get("mech") or {}).get("mech", 0))
            else:
                summary = post.process(rdir, mesh, fields, snap, timings, solver.name, face_info)
            timings["post_s"] = round(time.time() - ts, 2)
            timings["total_s"] = round(time.time() - t0, 2)
            summary["timings"] = timings
            (rdir / "results.json").write_text(json.dumps({**json.loads((rdir / "results.json").read_text()), "summary": summary}))
            if stype == "modal":
                say("Done: " + ", ".join(f"{x['freq']:.4g} Hz" for x in summary["modes"][:6]))
            else:
                say(f"Done: max von Mises {summary['max_vm']['value']:.4g} MPa, max displacement "
                    f"{summary['max_disp']['value']:.4g} mm, safety factor {summary['safety_factor']}")
            self._cleanup(rdir)
            self._finish(run_id, "done", summary=summary, timings=timings, logtext="\n".join(lines))
            self._prune(sid)
        except Cancelled:
            say("Cancelled.")
            self._cleanup(rdir)
            self._finish(run_id, "cancelled", error="cancelled", timings=timings, logtext="\n".join(lines))
        except SolverError as ex:
            say(f"Failed: {ex}")
            self._cleanup(rdir)
            self._finish(run_id, "failed", error=str(ex), timings=timings, logtext="\n".join(lines))

    @staticmethod
    def _validate_mesh(mesh):
        nn = len(mesh["nodes"])
        for k, w in (("tets", 10), ("tri6", 6)):
            a = mesh[k]
            if a.ndim != 2 or a.shape[1] != w or a.size == 0 or a.min() < 0 or a.max() >= nn:
                raise SolverError("the mesher returned an invalid mesh")
        if not np.isfinite(mesh["nodes"]).all():
            raise SolverError("the mesher returned invalid coordinates")

    @staticmethod
    def mesh_key(snap):
        """Cache key of a mesh: geometry (versions + placement), mesh settings, contact settings. Loads and materials are not in it."""
        payload = {"g": snap.get("geometry_key"), "mesh": snap["mesh"], "cc": snap.get("contact_cfg"),
                   "contacts": sorted(c["id"] for c in snap.get("contacts") or []), "v": 4,
                   "groups": snap.get("groups"), "jc": sorted(c["id"] for c in snap.get("contacts") or [] if c.get("joint")),
                   "bodies": [[b["id"], b["version_id"]] for b in snap["bodies"]]}
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]

    @staticmethod
    def _store_cache(cdir, rdir):
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            for f in ("mesh.npz", "mesh_info.json"):
                shutil.copyfile(rdir / f, cdir / f)
            others = sorted((d for d in cdir.parent.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
            for d in others[CACHE_KEEP:]:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    @staticmethod
    def _check_face_areas(mesh, snap, face_info):
        """The mesh surfaces were matched to Clad faces by geometry: double-check the area of every face a BC uses."""
        p = mesh["nodes"][mesh["tri6"]]
        area = sum(0.5 * np.linalg.norm(np.cross(p[:, b] - p[:, a], p[:, c] - p[:, a]), axis=1)
                   for a, b, c in post.SUB.tolist())
        for bc in snap["bcs"]:
            for fid in bc["faces"]:
                want = face_info[bc["body"]][fid]["area"]
                got = float(area[(mesh["tri_face"] == fid) & (mesh["tri_body"] == bc["body"])].sum())
                if want > 0 and abs(got - want) / want > 0.06:
                    raise SolverError(f"{bc['name']}: face #{fid} could not be matched reliably to the mesh (area {got:.1f} vs "
                                      f"{want:.1f} mm2). Try another element size.")

    @staticmethod
    def _cleanup(rdir):
        """Keep only the result files and the log of the run: input, mesh and solver files are large and re-creatable."""
        for f in Path(rdir).iterdir():
            if f.name in KEEP:
                continue
            try:
                shutil.rmtree(f) if f.is_dir() and not f.is_symlink() else f.unlink()
            except OSError:
                pass

    def _prune(self, sid):
        with self.m.db() as con:
            rows = con.execute("SELECT id, n, project_id FROM sim_runs WHERE study_id=? ORDER BY n DESC", (sid,)).fetchall()
            for r in rows[store.MAX_RUNS_KEPT:]:
                shutil.rmtree(store.run_dir(self.m, r["project_id"], sid, r["n"]), ignore_errors=True)
                con.execute("DELETE FROM sim_runs WHERE id=?", (r["id"],))
