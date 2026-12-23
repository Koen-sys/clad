"""Run queue and pipeline of generative design: prepare, optimise and smooth (server.gen.worker, sandboxed), check
(server.gen.check, sandboxed), auto_adjust laps, results.

One heavy solve at a time server-wide (server/heavy.py, shared with simulations); waiting runs stay `queued`.
Statuses: queued, preparing, optimizing, smoothing, checking, done, failed, cancelled. Cancel kills the sandbox scope.

Run dir data/projects/<pid>/gens/<study>/runs/<n>/: input job.json, faces.json, design.npz, region_<k>.npz (removed at the
end); kept: result.stl, result.npz, density.npz, preview.bin, results.json, case_<i>.bin. While auto_adjust tries another
volume fraction the best lap so far is parked in best/.
"""
import json
import logging
import queue
import re
import shutil
import threading
import time
from pathlib import Path

import numpy as np

from .. import heavy, sandbox
from . import store
from .check import UNRELIABLE

log = logging.getLogger("clad.gen")
KEEP = ("result.stl", "result.npz", "density.npz", "preview.bin", "results.json")        # plus case_<i>.bin and sections/
CLEARLY_STRONGER = 1.25                 # full design space / lap 1 safety factor that justifies one lap at FRAC_MAX
THIN_STEP = 1.25                 # how much fuller the next lap is when a shape was too thin to check
MAX_LAPS = 3
FRAC_MAX = 0.9
WRITE_EVERY = 1.0                       # seconds between progress writes to the database
HISTORY = 300


class Cancelled(Exception):
    pass


class RunError(Exception):
    pass


def keep_file(name):
    return name in KEEP or (name.startswith("case_") and name.endswith(".bin"))


def next_fraction(points, target):
    """points: (volume fraction, safety factor) measured with ONE check method, the full design space being (1.0, its factor).
    -> the fraction to try next: where the straight line between the fullest failing and the leanest passing point reaches the
    target (plus 5 %), or None when there is no such pair. Points without a safety factor (too thin to check) are left out."""
    points = [p for p in points if p[1] is not None]
    failing = [p for p in points if p[1] < target]
    passing = [p for p in points if failing and p[1] >= target and p[0] > max(failing)[0]]
    if not passing:
        return None
    lo, hi = max(failing), min(passing)
    f = lo[0] + min(1.0, (1.05 * target - lo[1]) / (hi[1] - lo[1])) * (hi[0] - lo[0])
    return round(min(FRAC_MAX, max(lo[0] + 0.05, f)), 4)


def is_lost(warning):
    """A warning that something the user marked is missing from the shape: said first, so that a cut-short summary keeps it."""
    return any(x in warning for x in (" held: ", " holds nothing", "dropped as a loose island"))


def thin_warnings(chk, settings, material):
    """What a run says about thin places: no safety factor, and walls a printer cannot make."""
    out = []
    if chk.get("reliable") is False:
        out.append(UNRELIABLE)
    wall, at = chk.get("min_wall_mm"), chk.get("min_wall_point")
    nozzle = float(settings.get("nozzle") or 0.4)
    if material.get("printed") and wall is not None and round(wall, 2) < 2 * nozzle:      # at the precision it is said in
        out.append(f"Thinnest wall {wall:.2f} mm at ({', '.join(f'{x:g}' for x in at)}) is below what a {nozzle:g} mm nozzle "
                   f"prints reliably (two lines, {2 * nozzle:g} mm).")
    return out


def worker_env(threads):
    n = str(threads)
    return {"CLAD_GEN_THREADS": n, "OPENBLAS_NUM_THREADS": n, "OMP_NUM_THREADS": n, "MKL_NUM_THREADS": n}


def run_worker(stage, rdir, ctl=None, on_line=None, timeout=None, mem_mb=None):
    """One sandboxed stage of server.gen.worker. Raises RunError with a readable message (Cancelled when ctl was cancelled)."""
    lim = store.limits()
    lim["timeout_s"], lim["mem_mb"] = timeout or lim["timeout_s"], mem_mb or lim["mem_mb"]

    def line(ln):
        if on_line:
            on_line(ln)

    res = sandbox.run(["server.gen.worker", stage, str(rdir)], rw_dir=rdir, timeout=lim["timeout_s"], mem_mb=lim["mem_mb"],
                      ctl=ctl, on_line=line, env=worker_env(lim["threads"]))
    if ctl is not None and ctl.cancelled:
        raise Cancelled()
    if res.timed_out:
        raise RunError(f"the {stage} step took longer than {lim['timeout_s']} s: use a coarser quality.")
    if res.sandbox_error:
        raise RunError(res.sandbox_error)
    if res.returncode != 0:
        err = [ln[7:] for ln in res.stdout.splitlines() if ln.startswith("ERROR: ")]
        if err:
            raise RunError(err[-1])
        if res.returncode in (-9, 137) or "MemoryError" in res.stderr:
            raise RunError(f"ran out of memory, use a coarser quality (limit {lim['mem_mb']} MB).")
        raise RunError(f"the {stage} step failed: " + (res.stderr.strip().splitlines() or ["?"])[-1][:300])
    return res


class Runner:
    def __init__(self, m):
        self.m = m
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.current = None            # (run id, Control)
        self.cancel_flags = set()
        self.thread = None

    # -------------------------------------------------------------- public
    def startup(self):
        """Runs that were in flight when the server stopped cannot continue: mark them failed."""
        with self.m.db() as con:
            con.execute("UPDATE gen_runs SET status='failed', error='interrupted: the server restarted', finished=? "
                        "WHERE status NOT IN ('done','failed','cancelled')", (time.time(),))

    def submit(self, run_id):
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name="clad-gen")
                self.thread.start()
        self.q.put(run_id)

    def cancel(self, run_id):
        with self.m.db() as con:
            r = con.execute("SELECT status FROM gen_runs WHERE id=?", (run_id,)).fetchone()
            if not r or r["status"] in store.FINAL:
                return False
            cur = con.execute("UPDATE gen_runs SET status='cancelled', finished=?, error='cancelled' WHERE id=? AND status='queued'",
                              (time.time(), run_id))
            if cur.rowcount:
                return True
        with self.lock:
            self.cancel_flags.add(run_id)
            cur = self.current
        if cur and cur[0] == run_id:
            cur[1].cancel()
        return True

    def cancel_flag(self, run_id):
        """Stop a run without touching the database (the caller is deleting its rows inside a transaction)."""
        with self.lock:
            self.cancel_flags.add(run_id)
            cur = self.current
        if cur and cur[0] == run_id:
            cur[1].cancel()

    # -------------------------------------------------------------- worker
    def _not_queued(self, run_id):
        with self.m.db() as con:
            r = con.execute("SELECT status FROM gen_runs WHERE id=?", (run_id,)).fetchone()
        return not r or r["status"] != "queued"

    def _loop(self):
        while True:
            run_id = self.q.get()
            try:
                with heavy.slot(lambda: self._not_queued(run_id)) as ok:
                    if ok:
                        self._execute(run_id)
            except Exception:
                log.exception("generative run %s crashed", run_id)
                try:
                    with self.m.db() as con:
                        con.execute("UPDATE gen_runs SET status='failed', error='internal error (see the server log)', finished=? "
                                    "WHERE id=? AND status NOT IN ('done','failed','cancelled')", (time.time(), run_id))
                except Exception:
                    log.exception("could not mark generative run %s as failed", run_id)
            finally:
                with self.lock:
                    self.current = None
                    self.cancel_flags.discard(run_id)

    def _set(self, run_id, **cols):
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.m.db() as con:
            con.execute(f"UPDATE gen_runs SET {sets} WHERE id=?", (*cols.values(), run_id))

    def _execute(self, run_id):
        ctl = sandbox.Control()
        with self.lock:
            self.current = (run_id, ctl)
        t0 = time.time()
        with self.m.db() as con:                                   # claim it: a cancel may be racing us
            if not con.execute("UPDATE gen_runs SET status='preparing', started=? WHERE id=? AND status='queued'",
                               (t0, run_id)).rowcount:
                return
            r = con.execute("SELECT * FROM gen_runs WHERE id=?", (run_id,)).fetchone()
        job = Job(self, r, ctl, t0)
        try:
            summary = job.pipeline()
            sf = summary["safety_factor"]
            job.say(f"Done: {summary['mass_g']:g} g, safety factor {'none (too thin to check)' if sf is None else sf} "
                    f"({summary['method']} check)")
            self._cleanup(job.rdir)
            job.finish("done", summary=summary)
            self._prune(r["study_id"])
        except Cancelled:
            job.say("Cancelled.")
            self._cleanup(job.rdir)
            job.finish("cancelled", error="cancelled")
        except RunError as ex:
            job.say(f"Failed: {ex}")
            self._cleanup(job.rdir)
            job.finish("failed", error=str(ex))
        except Exception as ex:
            log.exception("generative run %s failed", run_id)
            job.say(f"Failed: internal error: {type(ex).__name__}: {ex}")
            self._cleanup(job.rdir)
            job.finish("failed", error=f"internal error: {type(ex).__name__}: {str(ex)[:200]}")
        finally:
            self._drop_orphans(r)

    def _drop_orphans(self, r):
        """The study (or project) was deleted while the run was going: remove what the run wrote after that."""
        with self.m.db() as con:
            alive = con.execute("SELECT 1 FROM gen_studies WHERE id=? AND project_id=?", (r["study_id"], r["project_id"])).fetchone()
            run = con.execute("SELECT 1 FROM gen_runs WHERE id=? AND study_id=?", (r["id"], r["study_id"])).fetchone()
        if not alive:
            store.remove_study_files(self.m, r["project_id"], r["study_id"])
        elif not run:
            shutil.rmtree(store.run_dir(self.m, r["project_id"], r["study_id"], r["n"]), ignore_errors=True)

    @staticmethod
    def _cleanup(rdir):
        if not rdir.is_dir():
            return
        for f in rdir.iterdir():
            if keep_file(f.name) and f.is_file() and not f.is_symlink():
                continue
            if f.name == "sections" and f.is_dir() and not f.is_symlink():
                continue
            try:
                shutil.rmtree(f) if f.is_dir() and not f.is_symlink() else f.unlink()
            except OSError:
                pass

    def _prune(self, sid):
        with self.m.db() as con:
            rows = con.execute("SELECT id, n, project_id, kind, status FROM gen_runs WHERE study_id=? AND status IN "
                               "('done','failed','cancelled') ORDER BY n DESC", (sid,)).fetchall()
            last = next((r for r in rows if r["kind"] == "design" and r["status"] == "done"), None)     # never prune it
            old = rows[store.MAX_RUNS_KEPT:]
            if last is not None and any(r["id"] == last["id"] for r in old):
                old = [rows[store.MAX_RUNS_KEPT - 1]] + [r for r in old if r["id"] != last["id"]]
            for r in old:
                shutil.rmtree(store.run_dir(self.m, r["project_id"], sid, r["n"]), ignore_errors=True)
                con.execute("DELETE FROM gen_runs WHERE id=?", (r["id"],))


class Job:
    """One run being executed."""

    def __init__(self, runner, row, ctl, t0):
        self.runner, self.m, self.row, self.ctl, self.t0 = runner, runner.m, row, ctl, t0
        self.id = row["id"]
        self.snap = json.loads(row["snapshot"])
        self.rdir = store.run_dir(self.m, row["project_id"], row["study_id"], row["n"])
        self.lines, self.timings = [], {}
        self.progress = {"stage": "preparing", "iteration": 0, "max_iter": self.snap["settings"]["max_iter"], "compliance": [],
                         "volume": None, "change": None, "lap": 1, "eta_s": None}
        self.status, self.written, self.iter_t0 = "preparing", 0.0, None

    def say(self, msg):
        self.lines.append(msg)

    def check_cancel(self):
        with self.runner.lock:
            if self.id in self.runner.cancel_flags:
                self.ctl.cancel()
        if self.ctl.cancelled:
            raise Cancelled()

    def write(self, force=False):
        if not force and time.time() - self.written < WRITE_EVERY:
            return
        self.written = time.time()
        self.runner._set(self.id, status=self.status, progress=json.dumps(self.progress), log="\n".join(self.lines)[-30000:])

    def stage(self, name):
        if name in ("preparing", "optimizing", "smoothing", "checking") and name != self.status:
            self.status = self.progress["stage"] = name
            if name != "optimizing":
                self.progress["eta_s"] = None
            self.write(force=True)

    def on_line(self, ln):
        if not ln.startswith("P "):
            if ln.strip() and not ln.startswith("ERROR: "):
                self.say(ln[:500])
            return
        try:
            d = json.loads(ln[2:])
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        self.stage(d.get("stage") or self.status)
        pr = self.progress
        for k in ("iteration", "max_iter", "volume", "change"):
            if isinstance(d.get(k), (int, float)):
                pr[k] = d[k]
        c = d.get("compliance")
        if isinstance(c, list):
            c = sum(x for x in c if isinstance(x, (int, float)))
        if isinstance(c, (int, float)) and np.isfinite(c):
            pr["compliance"] = (pr["compliance"] + [float(f"{c:.5g}")])[-HISTORY:]
        it = d.get("iteration")
        if isinstance(it, int) and self.status == "optimizing":
            now = time.time()
            if self.iter_t0 is None or it <= self.iter_t0[0]:
                self.iter_t0 = (it, now)
            elif pr["max_iter"]:                        # an upper bound: the optimiser may converge earlier
                per = (now - self.iter_t0[1]) / (it - self.iter_t0[0])
                pr["eta_s"] = int(round(per * max(pr["max_iter"] - it, 0)))
        self.write()

    # ------------------------------------------------------------------ input files
    def version(self, vid, what):
        with self.m.db() as con:
            v = con.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
        if not v or v["pruned"]:
            raise RunError(f"the part version of {what} no longer exists")
        return self.m.vdir_row(v)

    def mesh_of(self, vid, what):
        try:
            return json.loads((self.version(vid, what) / "mesh.json").read_text())
        except (OSError, ValueError):
            raise RunError(f"the mesh of {what} cannot be read: build the part again") from None

    def write_input(self):
        self.rdir.mkdir(parents=True, exist_ok=True)
        snap = self.snap
        mesh = self.mesh_of(snap["design"]["version_id"], snap["design"]["part_name"])
        V, T, F = store.mesh_arrays(mesh)
        np.savez(self.rdir / "design.npz", V=V, T=T, F=F)
        (self.rdir / "faces.json").write_text(json.dumps(mesh["faces"]))
        regions = []
        for k, r in enumerate(snap["regions"]):
            item = {x: r[x] for x in ("id", "name", "kind", "source")}
            if r["source"] == "part":
                rv, rt, rf = store.mesh_arrays(self.mesh_of(r["version_id"], r["name"]))
                np.savez(self.rdir / f"region_{k}.npz", V=rv, T=rt, F=rf)
                item["file"] = f"region_{k}.npz"
            else:
                item["faces"] = r["faces"]
                for x in ("thickness", "clearance", "length"):
                    if x in r:
                        item[x] = r[x]
            regions.append(item)
        lim = store.limits()
        self.job = {"design": "design.npz", "faces": "faces.json", "regions": regions,
                    "supports": [{x: s[x] for x in ("id", "name", "faces")} for s in snap["supports"]], "cases": snap["cases"],
                    "material": snap["material"], "settings": snap["settings"],
                    "target_cells": store.QUALITY[snap["settings"]["quality"]], "max_cells": lim["max_cells"],
                    "mem_mb": lim["mem_mb"], "threads": lim["threads"]}

    # ------------------------------------------------------------------ pipeline
    def lap(self, lap, fraction, start):
        """One optimise + smooth + check at a volume fraction (None: the study's own target). -> (prep, check summary, (V, T, F))"""
        from . import check
        job = dict(self.job)
        if fraction is not None:
            job["settings"] = {**job["settings"], "target": {"mode": "fraction", "fraction": fraction, "mass_g": None}}
        if start:
            job["start"] = "density.npz"
        (self.rdir / "job.json").write_text(json.dumps(job))
        self.progress.update(lap=lap, iteration=0, compliance=[], volume=None, change=None, eta_s=None)
        self.iter_t0 = None
        self.stage("preparing")
        self.write(force=True)
        self.check_cancel()
        ts = time.time()
        run_worker("optimize", self.rdir, ctl=self.ctl, on_line=self.on_line)
        self.timings[f"optimize_s{'' if lap == 1 else lap}"] = round(time.time() - ts, 2)
        try:
            prep = sandbox.read_json(self.rdir / "prep.json")
            with np.load(self.rdir / "result.npz") as z:
                V, T, F = z["V"], z["T"], z["F"]
        except (OSError, ValueError, KeyError) as ex:
            raise RunError(f"the optimiser left no usable result ({type(ex).__name__})") from None
        self.stage("checking")
        self.check_cancel()
        ts = time.time()
        summ = check.run_check(self.rdir, job, V, T, F, prefer="ccx", ctl=self.ctl, log=self.say)
        self.timings[f"check_s{'' if lap == 1 else lap}"] = round(time.time() - ts, 2)
        self.check_cancel()
        return prep, summ, (V, T, F)

    def _park(self, lap):
        """Keep a copy of this lap's result files: a later lap overwrites them."""
        d = self.rdir / f"lap{lap}"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        for f in self.rdir.iterdir():
            if keep_file(f.name) and f.is_file() and not f.is_symlink():
                shutil.copyfile(f, d / f.name)

    def _restore(self, lap):
        d = self.rdir / f"lap{lap}"
        for f in self.rdir.iterdir():
            if keep_file(f.name):
                f.unlink()
        for f in d.iterdir():
            f.replace(self.rdir / f.name)
        d.rmdir()

    def body(self, rdir, request, job, prefer="ccx"):
        """Run the body stage in rdir and check what it built. -> check summary (and (V, T, F) stay in rdir/body.npz)."""
        from . import check
        (rdir / "job.json").write_text(json.dumps(job))
        (rdir / "body.json").write_text(json.dumps(request))
        run_worker("body", rdir, ctl=self.ctl, on_line=self.on_line)
        try:
            with np.load(rdir / "body.npz") as z:
                V, T, F = z["V"], z["T"], z["F"]
        except (OSError, ValueError, KeyError):
            raise RunError("the body to check could not be built") from None
        self.stage("checking")
        self.check_cancel()
        return check.run_check(rdir, job, V, T, F, prefer=prefer, ctl=self.ctl, log=self.say)

    def _subdir(self, name):
        """A scratch dir holding what a check needs, so that it does not touch the run's own result files."""
        d = self.rdir / name
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        for f in self.rdir.iterdir():
            if f.is_file() and (f.name in ("design.npz", "faces.json", "prep.json") or f.name.startswith("region_")):
                shutil.copyfile(f, d / f.name)
        return d

    def full_design(self, prefer):
        """The check on the whole design space (minus keep-outs): no shape inside it can be much stronger. prefer: the method the
        shape it is compared with was checked with. None if it fails."""
        ts = time.time()
        d = self._subdir("full")
        try:
            self.say("Checking the full design space: can the target be reached at all?")
            return self.body(d, {"source": "full"}, self.job, prefer=prefer)
        except RunError as ex:
            self.say(f"The full design space could not be checked ({ex}).")
            return None
        finally:
            shutil.rmtree(d, ignore_errors=True)
            self.timings["full_check_s"] = round(self.timings.get("full_check_s", 0) + time.time() - ts, 2)

    def voxel_again(self, shape, prep=None):
        """The voxel check of a body (V, T, F) that was checked with CalculiX, for comparisons only. None if it fails."""
        from . import check
        ts = time.time()
        d = self._subdir("compare")
        try:
            if prep is not None:
                (d / "prep.json").write_text(json.dumps(prep))
            self.say("Voxel check as well, to compare like with like.")
            self.stage("checking")
            return check.run_check(d, self.job, *shape, prefer="voxel", ctl=self.ctl, log=self.say).get("safety_factor")
        except RunError as ex:
            self.say(f"The voxel check for the comparison failed ({ex}).")
            return None
        finally:
            shutil.rmtree(d, ignore_errors=True)
            self.timings["compare_s"] = round(self.timings.get("compare_s", 0) + time.time() - ts, 2)

    def sf_by(self, rec, method):
        """The safety factor of a lap's shape by `method` (only voxel can be computed afterwards)."""
        if method not in rec["sf"] and method == "voxel":
            rec["sf"]["voxel"] = self.voxel_again(rec["shape"], rec["prep"])
        return rec["sf"].get(method)

    def pipeline(self):
        snap, st = self.snap, self.snap["settings"]
        if self.row["kind"] == "verify":
            return self.verify()
        self.say(f"Run {self.row['n']}: {snap['design']['part_name']} v{snap['design']['version_num']}, {st['quality']} quality, "
                 f"{len(snap['cases'])} load case{'s' if len(snap['cases']) > 1 else ''}")
        self.write_input()
        target = st["safety_factor"]
        fraction, records, laps = None, [], []
        full, full_sf, last_lap, failed = None, {}, False, False       # full_sf: {method: safety factor of the full design space}
        for lap in range(1, MAX_LAPS + 1):
            try:
                prep, summ, shape = self.lap(lap, fraction, start=lap > 1)
            except RunError as ex:
                if not records:
                    raise
                self.say(f"Lap {lap} failed ({ex}): keeping the best earlier lap.")
                failed = True
                break
            sf, method, frac = summ.get("safety_factor"), summ.get("method"), prep.get("volfrac")
            laps.append({"lap": lap, "volume_fraction": frac, "safety_factor": sf, "method": method, "mass_g": summ.get("mass_g"),
                         "iterations": prep.get("iterations"), "converged": prep.get("converged")})
            records.append({"lap": lap, "prep": prep, "check": summ, "shape": shape, "method": method, "sf": {method: sf}})
            ok = sf is not None and sf >= target                  # no safety factor (too thin to check): not met
            more = not (ok or not st["auto_adjust"] or last_lap or lap == MAX_LAPS or frac is None or frac >= FRAC_MAX - 1e-6)
            if more:
                self._park(lap)
            if lap == 1 and not ok and st["auto_adjust"]:
                full = self.full_design(method)
                if full and full.get("safety_factor") is not None:
                    full_sf[full["method"]] = full["safety_factor"]
                elif full:
                    self.say("The full design space has parts too thin for this check: whether the target can be reached is unknown.")
            if not more:
                break
            fraction = None
            if full_sf:
                # one method for everything that is compared: the full check's, unless the laps and it differ (then voxel)
                method = full["method"] if {r["method"] for r in records} == {full["method"]} else "voxel"
                if method not in full_sf:
                    again = self.full_design("voxel")
                    full_sf["voxel"] = again and again.get("safety_factor")
                top = full_sf[method]
                if top is not None and top < target:
                    first = self.sf_by(records[0], method)
                    if first is not None and top < CLEARLY_STRONGER * first:
                        break
                    fraction, last_lap = FRAC_MAX, True
                    self.say(f"The target is out of reach, but a fuller shape is clearly stronger: one last lap at {FRAC_MAX:g}.")
                    continue
                if top is not None:
                    fraction = next_fraction([(x["volume_fraction"], self.sf_by(r, method)) for x, r in zip(laps, records)]
                                             + [(1.0, top)], target)
                    if fraction is not None and fraction <= frac:
                        fraction = None
            if fraction is None:
                step = THIN_STEP if sf is None else min(1.6, max(1.15, (target / max(sf, 1e-6)) ** 0.7))
                fraction = round(min(FRAC_MAX, frac * step), 4)
            why = "There is no safety factor (parts too thin to check)" if sf is None else f"Safety factor {sf:g} is below {target:g}"
            self.say(f"{why}: trying a volume fraction of {fraction:g}.")

        methods = {r["method"] for r in records}
        common = methods.pop() if len(methods) == 1 else "voxel"
        notes = []
        if len({r["method"] for r in records}) > 1:
            notes.append("The laps were not all checked with the same method (CalculiX and voxel): they are ranked by the voxel "
                         "check of each.")

        def score(rec):                     # meets the target (lightest), then misses it (strongest), then unknown (fullest)
            v = self.sf_by(rec, common)
            if v is None:                   # too thin to check, or the comparison check failed
                return (0, rec["check"].get("mass_g") or 0)
            if v >= target:
                return (2, -(rec["check"].get("mass_g") or 0))
            return (1, v)

        best = max(records, key=score) if len(records) > 1 else records[0]
        if failed or best is not records[-1]:                  # a later lap overwrote (or half wrote) the files
            self._restore(best["lap"])
        return self.summary(best, laps, full, notes)

    def verify(self):
        """Check a re-modelled part (part.npz, written when the run was started) with this study's supports and loads."""
        v = self.snap["verify"]
        self.say(f"Run {self.row['n']}: check of {v['part_name']} v{v['version_num']}")
        self.write_input()
        self.stage("preparing")
        self.write(force=True)
        self.check_cancel()
        chk = self.body(self.rdir, {"source": "part", "file": "part.npz"}, self.job)
        self.check_cancel()
        with self.m.db() as con:
            r = con.execute("SELECT n, summary FROM gen_runs WHERE study_id=? AND kind='design' AND status='done' "
                            "ORDER BY n DESC LIMIT 1", (self.row["study_id"],)).fetchone()
        design_run = comparison = None
        if r:
            other = json.loads(r["summary"])
            design_run = {"n": r["n"], **{k: other.get(k) for k in ("mass_g", "safety_factor", "meets_target", "method")}}
            comparison = self.compare(chk, design_run)
        self.check_cancel()
        return self.finish_summary(chk, {
            "kind": "verify", "verify": v, "cells": None, "cell_mm": chk.get("check_cell_mm"), "laps": [], "best_lap": None,
            "design_run": design_run, "comparison": comparison, "warnings": [], "print_notes": []})

    def compare(self, chk, design_run):
        """Safety factors of the checked part and of the design run by ONE method -> {method, design_run, this, recomputed}."""
        mine, theirs, method = chk.get("safety_factor"), design_run["safety_factor"], chk.get("method")
        if method == design_run["method"]:
            return {"method": method, "design_run": theirs, "this": mine, "recomputed": False}
        if method != "voxel":
            with np.load(self.rdir / "body.npz") as z:
                mine = self.voxel_again((z["V"], z["T"], z["F"]))
        if design_run["method"] != "voxel":
            path = store.run_dir(self.m, self.row["project_id"], self.row["study_id"], design_run["n"]) / "result.npz"
            theirs = None
            if path.is_file() and not path.is_symlink():
                with np.load(path) as z:
                    theirs = self.voxel_again((z["V"], z["T"], z["F"]))
        return {"method": "voxel", "design_run": theirs, "this": mine, "recomputed": True}

    def summary(self, best, laps, full=None, notes=()):
        snap, st, prep, chk = self.snap, self.snap["settings"], best["prep"], best["check"]
        warnings = list(snap.get("warnings") or []) + list(prep.get("warnings") or [])
        full_sf = full and full.get("safety_factor")
        note = None
        if full_sf is not None and full_sf < st["safety_factor"]:
            name = next((c["name"] for c in full["cases"] if c["id"] == full.get("worst_case")), "?")
            note = (f"Even the full design space only reaches safety factor {full_sf:.2f} for load case {name}: make the design "
                    "space larger, use a stronger material or lower the load.")
            warnings.insert(0, note)
        if st["print_dir"]:
            prints = [f"Shaped to print along {st['print_dir']} with overhangs up to 45 degrees; keep regions and pads are not checked."]
        else:
            prints = ["No build direction was set: expect supports when printing."]
        return self.finish_summary(chk, {
            "kind": "design", "cells": prep.get("cells"), "cell_mm": prep.get("cell_mm"),
            "min_member_mm": prep.get("min_member") or st["min_member"], "pad_mm": prep.get("pad"),
            "iterations": prep.get("iterations"), "converged": prep.get("converged"), "laps": laps, "best_lap": best["lap"],
            "full_design_safety_factor": full_sf, "full_design_method": full.get("method") if full_sf is not None else None,
            "full_design_note": note, "warnings": warnings, "print_notes": prints, "notes": list(chk.get("notes") or []) + list(notes)})

    def finish_summary(self, chk, extra):
        """The check's summary plus what every run reports; written into results.json."""
        snap, st, mat = self.snap, self.snap["settings"], self.snap["material"]
        full = snap["design"]["volume"] * mat["density"] / 1000.0
        mass, sf = chk.get("mass_g"), chk.get("safety_factor")
        self.timings["total_s"] = round(time.time() - self.t0, 2)
        summary = {**chk, "safety_target": st["safety_factor"], "meets_target": sf is not None and sf >= st["safety_factor"],
                   "design_mass_g": round(full, 2), "saving_pct": round(100 * (1 - mass / full), 1) if mass and full else None,
                   "volume_fraction": round(chk["volume_mm3"] / snap["design"]["volume"], 4) if chk.get("volume_mm3") else None,
                   "notes": list(chk.get("notes") or []), "material": mat.get("name"), "printed": mat.get("printed"),
                   "knockdown": mat.get("knockdown"),
                   "strength_mpa": round(mat["strength"] * (mat["knockdown"] if mat.get("printed") else 1.0), 3),
                   "timings": self.timings, **extra}
        warnings, notes = list(summary.get("warnings") or []) + thin_warnings(chk, st, mat), []
        for n in summary["notes"]:                   # the check's own finding that a support holds nothing is a warning too
            found = re.match(r"Support ('.*') holds nothing", n)
            if not found:
                notes.append(n)
            elif not any(f"support {found[1]} is " in w for w in warnings):
                warnings.append(n)
        summary["warnings"] = sorted(warnings, key=lambda w: not is_lost(w))         # lost supports and pads first
        summary["notes"] = [n for n in notes if n not in summary["warnings"]]       # said once
        path = self.rdir / "results.json"
        data = sandbox.read_json(path) if path.is_file() else {}
        path.unlink(missing_ok=True)
        path.write_text(json.dumps({**data, "summary": summary}))
        return summary

    def finish(self, status, error=None, summary=None):
        self.timings["total_s"] = round(time.time() - self.t0, 2)
        cols = {"status": status, "finished": time.time(), "error": error, "timings": json.dumps(self.timings),
                "log": "\n".join(self.lines)[-30000:], "progress": json.dumps({**self.progress, "stage": status, "eta_s": None})}
        if summary is not None:
            cols["summary"] = json.dumps(summary)
        self.runner._set(self.id, **cols)

