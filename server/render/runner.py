"""Queue and pipeline of renders: prepare the job dir (server side), render (server.render.worker, sandboxed), tone map
(server.render.tone, sandboxed). One heavy job at a time server-wide (server/heavy.py, shared with simulations and
generative design); waiting renders stay `queued`. Statuses: queued, preparing, rendering, done, failed, cancelled.
Cancel marks the row and kills the sandbox scope.

A clip (server/render/clip.py) is made in turns: one prepares it, each further one renders about 60 s of frames (cutter,
worker, tone), the last one encodes. Between the turns the heavy slot is free and waiting stills of this queue go first.
Finished frames stay on disk as PNG: a crash costs at most the current turn, which is tried once more. After a server
restart a clip goes on from its frames (the plan is kept in the database, at most MAX_RESUMES times)."""
import importlib.metadata
import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import stat
import statistics
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .. import heavy, sandbox
from . import clip, encode, scene, store
from .store import RenderError

log = logging.getLogger("clad.render")
INSTALL = "uv pip install --python .venv/bin/python --no-deps pyluxcore==2.11.2"
MAX_RESUMES = 2
BATCH, BATCH_CUT = 40, 10          # frames handed to one worker at most (their raw files, trimmed meshes: disk)
DISK_SPARE = 500 << 20


def engine_status():
    """(usable, message). Only looks: the engine itself is only loaded inside the sandboxed worker."""
    try:
        if importlib.util.find_spec("pyluxcore") is None:
            raise importlib.metadata.PackageNotFoundError
        version = importlib.metadata.version("pyluxcore")
    except (importlib.metadata.PackageNotFoundError, ImportError, ValueError):
        return False, f"Renders need the engine LuxCore (pyluxcore), which is not installed. Install it with: {INSTALL}"
    if not version.startswith("2.11."):
        return False, f"Renders need pyluxcore 2.11, found {version}. Install it with: {INSTALL}"
    return True, f"LuxCore {version}"


class Cancelled(Exception):
    pass


def chunk_seconds():
    return store.env_int("CLAD_RENDER_CHUNK_S", 60)


@contextmanager
def test_lock(gone):
    """For test servers on a shared machine: CLAD_RENDER_TEST_LOCK=<file> is flock()ed around every turn, so other
    heavy work gets in between the chunks. Yields False when gone() became true while waiting."""
    path = os.environ.get("CLAD_RENDER_TEST_LOCK")
    if not path:
        yield True
        return
    import fcntl
    with open(path, "a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if gone():
                    yield False
                    return
                time.sleep(0.5)
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _regular(path, limit):
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit


def check_frames(rdir, frames):
    """frames: [(file name, shape)] the worker must have written -> None, or what is wrong. The files are untrusted."""
    for name, shape in frames:
        path = rdir / name
        if not _regular(path, int(np.prod(shape)) * 4 + 4096):
            return f"{name} is missing"
        try:
            a = np.load(path, mmap_mode="r", allow_pickle=False)
            if a.shape != shape or a.dtype != np.float32:
                return f"{name} has the wrong size"
            if not all(np.isfinite(a[y:y + 64]).all() for y in range(0, shape[0], 64)):
                return f"{name} holds invalid values"
        except (OSError, ValueError, EOFError):
            return f"{name} cannot be read"
    return None


def check_png(path, width, height):
    """-> None when path is a whole PNG of that size."""
    if not _regular(path, width * height * 5 + 65536):
        return "the image is missing"
    try:
        with open(path, "rb") as f:
            head = f.read(24)
            f.seek(-12, 2)
            tail = f.read()
    except OSError:                                  # shorter than a PNG can be
        return "the image is not whole"
    size = (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"))
    if head[:8] != b"\x89PNG\r\n\x1a\n" or tail[4:8] != b"IEND" or size != (width, height):
        return "the image is not whole"
    return None


class Runner:
    def __init__(self, m):
        self.m = m
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.current = None            # (render id, Control)
        self.thread = None
        # the sandboxed stages (tests replace the worker by a fake one, readable through ro_paths)
        self.modules = {"worker": "server.render.worker", "tone": "server.render.tone",
                        "cutter": "server.render.cutter", "gif": "server.render.encode"}
        self.ro_paths, self.env = (), {}
        self.resumable = []

    # -------------------------------------------------------------- public
    def startup(self):
        """Stills in flight when the server stopped are marked failed, clips wait for resume(); job files and orphan
        dirs are removed."""
        with self.m.db() as con:
            for r in con.execute("SELECT id, stats FROM renders WHERE kind='clip' AND status NOT IN "
                                 "('done','failed','cancelled')").fetchall():
                state = json.loads(r["stats"] or "{}")
                state["resumes"] = state.get("resumes", 0) + 1
                if state["resumes"] <= MAX_RESUMES:
                    con.execute("UPDATE renders SET status='queued', stats=?, progress=NULL WHERE id=?",
                                (json.dumps(state), r["id"]))
                    self.resumable.append(r["id"])
            keep_q = ",".join("?" * len(self.resumable))
            con.execute("UPDATE renders SET status='failed', error='interrupted: the server restarted, render again', "
                        f"finished=?, stats=NULL WHERE status NOT IN ('done','failed','cancelled') AND id NOT IN ({keep_q})",
                        (time.time(), *self.resumable))
            keep = {(r["project_id"], r["id"]): r["status"] for r in con.execute("SELECT id, project_id, status FROM renders")}
        for d in (self.m.DATA / "projects").glob("*/renders/*"):
            try:
                key = (int(d.parts[-3]), int(d.name))
            except ValueError:
                continue
            if d.is_symlink() or not d.is_dir():
                continue
            if keep.get(key) not in ("done", "queued"):
                store.remove_run_files(self.m, *key)

    def resume(self):
        """After the leftover sandboxes of the old process are gone (app startup): go on with the interrupted clips."""
        ids, self.resumable = self.resumable, []
        for rid in ids:
            self.submit(rid)

    def submit(self, rid):
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name="clad-render")
                self.thread.start()
        self.q.put(rid)

    def cancel(self, rid):
        """-> True when this call cancelled it."""
        with self.m.db() as con:
            done = con.execute("UPDATE renders SET status='cancelled', error='cancelled', finished=? "
                               "WHERE id=? AND status NOT IN ('done','failed','cancelled')", (time.time(), rid)).rowcount
        with self.lock:
            cur = self.current
        if cur and cur[0] == rid:
            cur[1].cancel()
        return bool(done)

    # -------------------------------------------------------------- worker
    def _status(self, rid):
        with self.m.db() as con:
            r = con.execute("SELECT status FROM renders WHERE id=?", (rid,)).fetchone()
        return r["status"] if r else None

    def _kind(self, rid):
        with self.m.db() as con:
            r = con.execute("SELECT kind FROM renders WHERE id=?", (rid,)).fetchone()
        return r["kind"] if r else None

    def _loop(self):
        stills, clips, active = deque(), deque(), None
        while True:
            try:
                if not (stills or clips or active):
                    rid = self.q.get()
                    (clips if self._kind(rid) == "clip" else stills).append(rid)
                while not self.q.empty():
                    rid = self.q.get()
                    (clips if self._kind(rid) == "clip" else stills).append(rid)
                if stills:                                  # a still is short: it goes between a clip's turns
                    self._still(stills.popleft())
                elif active:
                    if next(active, "end") == "end":
                        active = None
                elif clips:
                    active = self._clip_steps(clips.popleft())
            except Exception:
                log.exception("the render queue hit an error")
                active = None
                time.sleep(1)

    def _still(self, rid):
        def gone():
            return self._status(rid) != "queued"
        try:
            with heavy.slot(gone) as ok:
                if ok:
                    with test_lock(gone) as ok:
                        if ok:
                            self._execute(rid)
        except Exception:
            log.exception("render %s crashed", rid)
            try:
                self._finish(rid, "failed", error="internal error (see the server log)")
            except Exception:
                log.exception("could not mark render %s as failed", rid)
        finally:
            with self.lock:
                self.current = None

    def _set(self, rid, **cols):
        """Only while the render is still running: a cancel wins."""
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.m.db() as con:
            return con.execute(f"UPDATE renders SET {sets} WHERE id=? AND status NOT IN ('done','failed','cancelled')",
                               (*cols.values(), rid)).rowcount

    def _finish(self, rid, status, error=None, files=None, stats=None):
        return self._set(rid, status=status, error=error, files=json.dumps(files) if files else None,
                         stats=json.dumps(stats) if stats else None, progress=None, finished=time.time())

    def _execute(self, rid):
        ctl = sandbox.Control()
        with self.lock:
            self.current = (rid, ctl)
        t0 = time.time()
        with self.m.db() as con:                                   # claim it: a cancel may be racing us
            if not con.execute("UPDATE renders SET status='preparing', started=? WHERE id=? AND status='queued'",
                               (t0, rid)).rowcount:
                return
            r = con.execute("SELECT * FROM renders WHERE id=?", (rid,)).fetchone()
        pid = r["project_id"]
        rdir = store.run_dir(self.m, pid, rid)
        try:
            files, stats = self._pipeline(r, rdir, ctl, t0)
            self._cleanup(rdir, files)
            if self._finish(rid, "done", files=files, stats=stats):
                self._prune(pid)
        except Cancelled:
            self._cleanup(rdir, ())
        except RenderError as ex:
            self._cleanup(rdir, ())
            self._finish(rid, "failed", error=str(ex))
        except Exception as ex:
            log.exception("render %s failed", rid)
            self._cleanup(rdir, ())
            self._finish(rid, "failed", error=f"internal error: {type(ex).__name__}: {str(ex)[:200]}")
        finally:
            with self.m.db() as con:                      # deleted (project or render) while running: leave nothing
                row = con.execute("SELECT status FROM renders WHERE id=? AND project_id=?", (rid, pid)).fetchone()
            if not row or row["status"] != "done":
                store.remove_run_files(self.m, pid, rid)

    def _check(self, rid, ctl):
        if ctl.cancelled or self._status(rid) in (None, "cancelled"):
            raise Cancelled()

    def _pipeline(self, r, rdir, ctl, t0):
        rid, cfg = r["id"], json.loads(r["config"])
        ok, msg = engine_status()
        if not ok:
            raise RenderError(msg)
        self._set(rid, progress=json.dumps({"stage": "preparing"}))
        info = scene.prepare(self.m, r["project_id"], cfg, rdir, check_cancel=lambda: self._check(rid, ctl))
        prepare_s = time.time() - t0
        self._check(rid, ctl)
        lim = store.limits()
        uncapped, cut_peak = [], [0]
        if cfg.get("cut"):
            self._set(rid, progress=json.dumps({"stage": "cutting"}))
            cut_peak[0] = self._cut(rdir, ctl, lim, uncapped)
            self._check(rid, ctl)
        self._set(rid, status="rendering", progress=json.dumps({"stage": "rendering", "sample": 0, "samples": cfg["samples"]}))

        def on_line(ln):
            if not ln.startswith("P "):
                return
            try:
                d = json.loads(ln[2:])
                d = {k: d[k] for k in ("frame", "frames", "sample", "samples", "stage") if k in d}
            except (ValueError, TypeError):
                return
            self._set(rid, progress=json.dumps({"stage": "rendering", **d}))

        W, H, alpha = cfg["width"], cfg["height"], cfg["look"] == "transparent"
        floor = info.pop("floor")
        frames = [(f"frame_{n:04d}.npy", (H, W, 4 if alpha else 3)) for n in range(1)]           # step 2: more frames
        if alpha and floor:
            frames += [(f"frame_{n:04d}_shadow.npy", (max(H // 2, 32), max(W // 2, 32))) for n in range(1)]
        timing = {}
        peak = self._run("worker", rdir, ctl, lim, on_line, timing, lambda: check_frames(rdir, frames))
        self._check(rid, ctl)
        peak = max(peak, self._run("tone", rdir, ctl, lim, on_line, {}, lambda: check_png(rdir / "render.png", W, H)))
        if uncapped:
            info["uncapped"] = uncapped
        peak = max(peak, cut_peak[0])
        stats = {"seconds": round(time.time() - t0, 1), "prepare_s": round(prepare_s, 1), "peak_mb": peak,
                 "bytes": (rdir / "render.png").stat().st_size, **info, **timing}
        return ["render.png"], stats

    def _cut(self, rdir, ctl, lim, uncapped):
        """The cutter stage -> its peak MB; names of parts that could not be capped are added to `uncapped`."""
        def on_line(ln):
            if ln.startswith("N "):
                try:
                    uncapped.extend(str(x)[:100] for x in json.loads(ln[2:]) if str(x)[:100] not in uncapped)
                except (ValueError, TypeError):
                    pass
        (rdir / "cut.json").unlink(missing_ok=True)
        return self._run("cutter", rdir, ctl, lim, on_line, {},
                         lambda: None if _regular(rdir / "cut.json", 1 << 24) else "the cut shapes are missing")

    # -------------------------------------------------------------- clips
    def _clip_steps(self, rid):
        """A generator: one heavy turn per next(). Yields strings only to hand the queue back."""
        ctl = sandbox.Control()

        def gone():
            return ctl.cancelled or self._status(rid) in (None, "done", "failed", "cancelled")
        with self.m.db() as con:
            r = con.execute("SELECT * FROM renders WHERE id=? AND status='queued'", (rid,)).fetchone()
        if not r:
            return
        pid = r["project_id"]
        rdir = store.run_dir(self.m, pid, rid)

        @contextmanager
        def turn():
            with heavy.slot(gone) as ok:
                if not ok:
                    raise Cancelled()
                with test_lock(gone) as ok:
                    if not ok:
                        raise Cancelled()
                    with self.lock:
                        self.current = (rid, ctl)
                    try:
                        self._check(rid, ctl)
                        yield
                    finally:
                        with self.lock:
                            self.current = None
        try:
            yield from self._clip(r, rdir, ctl, turn)
        except Cancelled:
            pass
        except RenderError as ex:
            self._finish(rid, "failed", error=str(ex))
        except Exception as ex:
            log.exception("render %s failed", rid)
            self._finish(rid, "failed", error=f"internal error: {type(ex).__name__}: {str(ex)[:200]}")
        finally:
            with self.m.db() as con:
                row = con.execute("SELECT status FROM renders WHERE id=? AND project_id=?", (rid, pid)).fetchone()
            if not row or row["status"] in ("failed", "cancelled"):     # not when the server is just going down
                store.remove_run_files(self.m, pid, rid)

    def _clip(self, r, rdir, ctl, turn):
        rid, cfg = r["id"], json.loads(r["config"])
        pid, fmt, N = r["project_id"], cfg["clip"]["format"], cfg["clip"]["frames"]
        lim = store.limits()
        state = json.loads(r["stats"] or "{}")
        W, H = cfg["width"], cfg["height"]

        def save():
            self._set(rid, stats=json.dumps(state))
        if "plan" not in state or not (rdir / "job.json").is_file():
            with turn():
                t0 = time.time()
                ok, msg = engine_status()
                if not ok:
                    raise RenderError(msg)
                if fmt == "mp4" and encode.ffmpeg()[0] is None:
                    raise RenderError(encode.ffmpeg()[1])
                self._set(rid, status="preparing", started=r["started"] or t0, progress=json.dumps({"stage": "preparing"}))
                self._cleanup(rdir, ())
                state["plan"] = clip.plan(self.m, pid, cfg, rdir, check_cancel=lambda: self._check(rid, ctl),
                                          progress=lambda d: self._set(rid, progress=json.dumps(d)))
                need = state["plan"]["unique"] * W * H * 2 + DISK_SPARE
                if shutil.disk_usage(rdir).free < need:
                    raise RenderError(f"not enough disk space for the frames of this clip: about {need >> 20} MB are needed")
                state.update(spent=time.time() - t0, frame_s=[], chunks=0, peak_mb=0, uncapped=[],
                             sample_s=0, work=0, denoise_s=0, denoise_px=0)
                save()
            yield "prepared"
        plan = state["plan"]
        unique, failures = plan["unique"], 0

        def missing():
            return [u for u in range(unique) if check_png(rdir / f"frame_{u:04d}.png", W, H) is not None]
        todo = missing()
        while todo:
            with turn():
                t0 = time.time()
                self._set(rid, status="rendering", started=r["started"] or t0)
                try:
                    self._chunk(rid, rdir, ctl, lim, cfg, state, todo)
                    failures = 0
                except RenderError as ex:
                    failures += 1
                    if failures >= 2:
                        raise
                    log.warning("render %s: a chunk failed, trying once more: %s", rid, ex)
                finally:
                    state["spent"] += time.time() - t0
                    save()
                left = missing()
                if len(left) >= len(todo) and not failures:
                    raise RenderError("the renderer made no frame. Render again")
                todo = left
            yield "chunk"
        with turn():
            t0 = time.time()
            self._set(rid, status="rendering", progress=json.dumps({"stage": "encoding", "frame": unique, "frames": unique,
                                                                     "clip_frames": N}))
            name, peak = self._encode(rdir, ctl, lim, cfg, plan)
            self._check(rid, ctl)
            files = [name, "poster.png"]
            self._cleanup(rdir, files)
            frame_s = state["frame_s"]
            stats = {**plan["info"], "seconds": round(state["spent"] + time.time() - t0, 1),
                     "peak_mb": max(peak, state["peak_mb"]), "bytes": (rdir / name).stat().st_size, "frames": N,
                     "rendered": unique, "fps": cfg["clip"]["fps"], "chunks": state["chunks"],
                     "encode_s": round(time.time() - t0, 1),
                     "frame_s": round(statistics.median(frame_s), 3) if frame_s else None,
                     **{k: round(state[k], 3) for k in ("sample_s", "work", "denoise_s", "denoise_px")}}
            if state["uncapped"]:
                stats["uncapped"] = state["uncapped"]
            if self._finish(rid, "done", files=files, stats=stats):
                self._prune(pid)

    def _chunk(self, rid, rdir, ctl, lim, cfg, state, todo):
        """Render some of the missing frames (about chunk_seconds() of them) into frame_<n>.png."""
        unique, N = state["plan"]["unique"], cfg["clip"]["frames"]
        cut = cfg.get("cut")
        batch = todo[:BATCH_CUT if cut else BATCH]
        for f in rdir.glob("frame_*.npy*"):
            f.unlink()
        (rdir / "chunk.json").write_text(json.dumps({"frames": batch, "budget_s": chunk_seconds()}))
        done = unique - len(todo)

        def report(extra=None):
            times = state["frame_s"]
            eta = round((unique - done) * statistics.median(times[-20:]) + 3) if times else None
            self._set(rid, progress=json.dumps({"stage": "rendering", "frame": done, "frames": unique, "clip_frames": N,
                                                "eta_s": eta, **(extra or {})}))
        if cut:
            report({"stage": "cutting"})
            state["peak_mb"] = max(state["peak_mb"], self._cut(rdir, ctl, lim, state["uncapped"]))
            self._check(rid, ctl)
        report()
        ended, timing = [False], {}

        def on_line(ln):
            nonlocal done
            if ln == "END":
                ended[0] = True
            elif ln.startswith("F "):
                try:
                    state["frame_s"].append(float(ln.split()[2]))
                except (ValueError, IndexError):
                    return
                done = min(done + 1, unique)
                report()

        def complete():
            if ended[0] or all((rdir / f"frame_{n:04d}.npy").is_file() for n in batch):
                return None
            return "the frames of this chunk are not all there"
        try:
            state["peak_mb"] = max(state["peak_mb"], self._run("worker", rdir, ctl, lim, on_line, timing, complete))
        finally:
            state["chunks"] += 1
            for k, v in timing.items():
                if k in ("sample_s", "work", "denoise_s", "denoise_px"):
                    state[k] += v
            if not ctl.cancelled:                  # keep what is whole, also after a crash
                good = []
                for n in batch:
                    path = rdir / f"frame_{n:04d}.npy"
                    if check_frames(rdir, [(path.name, (cfg["height"], cfg["width"], 3))]) is None:
                        good.append(n)
                    elif path.is_symlink() or path.exists():
                        path.unlink()
                if good:
                    for n in good:                 # a damaged PNG of an earlier try is written again
                        (rdir / f"frame_{n:04d}.png").unlink(missing_ok=True)
                    state["peak_mb"] = max(state["peak_mb"], self._run(
                        "tone", rdir, ctl, lim, lambda ln: None, {},
                        lambda: next((p for n in good if (p := check_png(rdir / f"frame_{n:04d}.png", cfg["width"],
                                                                          cfg["height"]))), None)))

    def _encode(self, rdir, ctl, lim, cfg, plan):
        """frame_<n>.png in the plan's order -> clip.mp4 | clip.gif and poster.png. -> (file name, peak MB)"""
        clip_cfg = cfg["clip"]
        for k, u in enumerate(plan["order"]):
            seq = rdir / f"seq_{k:04d}.png"
            seq.unlink(missing_ok=True)
            os.link(rdir / f"frame_{u:04d}.png", seq)
        peak = 0
        if clip_cfg["format"] == "gif":
            name = "clip.gif"
            (rdir / name).unlink(missing_ok=True)
            (rdir / "encode.json").write_text(json.dumps({"fps": clip_cfg["fps"], "frames": len(plan["order"])}))
            peak = self._run("gif", rdir, ctl, lim, lambda ln: None, {}, lambda: encode.check_gif(rdir / name))
        else:
            name = "clip.mp4"
            exe, msg = encode.ffmpeg()
            if exe is None:
                raise RenderError(msg)
            (rdir / "clip.mp4.tmp").unlink(missing_ok=True)
            res = sandbox.run(["ffmpeg"], rw_dir=rdir, timeout=lim["timeout_s"], mem_mb=lim["mem_mb"],
                              cpu_pct=lim["threads"] * 100, cpu_s=(lim["timeout_s"] + 30) * lim["threads"], ctl=ctl,
                              exec_cmd=encode.mp4_command(exe, clip_cfg["fps"], lim["threads"]),
                              exec_paths=[str(Path(exe).parent)])
            if ctl.cancelled:
                raise Cancelled()
            if res.sandbox_error:
                raise RenderError(res.sandbox_error)
            written = re.findall(r"frame=\s*(\d+)", res.stderr)
            problem = encode.check_mp4(rdir / "clip.mp4.tmp")
            if res.returncode != 0 or problem or not written or int(written[-1]) != len(plan["order"]):
                tail = (res.stderr.strip().splitlines() or ["no message"])[-1][:300]
                raise RenderError(f"ffmpeg could not write the video ({problem or 'code %s' % res.returncode}): {tail}")
            os.replace(rdir / "clip.mp4.tmp", rdir / name)
        poster = rdir / "poster.png"
        poster.unlink(missing_ok=True)
        os.link(rdir / f"frame_{plan['poster']:04d}.png", poster)
        return name, peak

    def _run(self, stage, rdir, ctl, lim, on_line, timing, check):
        """One sandboxed stage -> its peak memory in MB (0 when unknown). check() -> None when every output of the stage
        is there and whole, else what is wrong. Complete outputs count whatever the exit code (LuxCore can segfault while
        shutting down), but never after a cancel, a timeout or running out of memory."""
        n = str(lim["threads"])
        peak = [0]

        def line(ln):
            if ln.startswith("PEAK "):
                peak[0] = int(ln[5:]) if ln[5:].isdigit() else peak[0]
            elif ln.startswith("T "):
                try:
                    d = json.loads(ln[2:])
                    timing.update({k: round(float(d[k]), 3) for k in ("sample_s", "denoise_s", "work", "denoise_px")})
                except (ValueError, TypeError, KeyError):
                    pass
            else:
                on_line(ln)

        res = sandbox.run([self.modules[stage], str(rdir)], rw_dir=rdir, timeout=lim["timeout_s"], mem_mb=lim["mem_mb"],
                          cpu_pct=lim["threads"] * 100, cpu_s=(lim["timeout_s"] + 30) * lim["threads"], ctl=ctl, on_line=line,
                          ro_paths=self.ro_paths, env={"OMP_NUM_THREADS": n, "OPENBLAS_NUM_THREADS": n, **self.env})
        if ctl.cancelled:
            raise Cancelled()
        if res.timed_out:
            raise RenderError(f"rendering took longer than {lim['timeout_s']} s: use a smaller size or a lower quality, "
                              "or raise CLAD_RENDER_TIMEOUT")
        if res.sandbox_error:
            raise RenderError(res.sandbox_error)
        err = [ln[7:] for ln in res.stdout.splitlines() if ln.startswith("ERROR: ")]
        if res.returncode in (-9, 137) or any("out of memory" in e for e in err) or (
                res.returncode != 0 and ("MemoryError" in res.stderr or "bad_alloc" in res.stderr)):
            raise RenderError(f"ran out of memory (limit {lim['mem_mb']} MB): render a smaller size, "
                              "or raise CLAD_RENDER_MEM_MB")
        problem = check()
        if problem is None:
            if res.returncode != 0:
                log.warning("render stage %s ended with code %s after writing everything: the image is used", stage,
                            res.returncode)
            return peak[0]
        if err:
            raise RenderError(err[-1])
        if res.returncode != 0:
            tail = (res.stderr.strip().splitlines() or ["no message"])[-1][:300]
            how = f"crashed (signal {-res.returncode})" if res.returncode < 0 else f"stopped (code {res.returncode})"
            raise RenderError(f"the renderer {how} before the image was complete ({problem}): {tail}. Render again")
        raise RenderError(f"the renderer finished but {problem}. Render again")

    @staticmethod
    def _cleanup(rdir, keep):
        if not rdir.is_dir():
            return
        for f in rdir.iterdir():
            if f.name in keep and f.is_file() and not f.is_symlink():
                continue
            try:
                shutil.rmtree(f) if f.is_dir() and not f.is_symlink() else f.unlink()
            except OSError:
                pass

    def _prune(self, pid):
        """Keep the newest N done renders per project, and the newest N failed or cancelled ones."""
        kept = store.limits()["kept"]
        with self.m.db() as con:
            gone = []
            for cond in ("status='done'", "status IN ('failed','cancelled')"):
                gone += [r["id"] for r in con.execute(f"SELECT id FROM renders WHERE project_id=? AND {cond} ORDER BY id DESC "
                                                      "LIMIT -1 OFFSET ?", (pid, kept))]
            for rid in gone:
                con.execute("DELETE FROM renders WHERE id=?", (rid,))
        for rid in gone:
            store.remove_run_files(self.m, pid, rid)
