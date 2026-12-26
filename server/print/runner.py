"""The queue of print jobs: orient the parts, put them on plates, slice every quality option, pick one.

One job runs at a time inside server/heavy.py's slot; its slices run at most CLAD_SLICE_PARALLEL at once. A revision
(the review's `clad print set`) re-runs a ready job with `pending` config: the job stays ready with its old result until
the new one is complete, and keeps the old one when it fails. Slices are cached by content (geometry, positions,
settings, slicer version), so choosing another option or re-running with one change costs only what changed."""
import json
import logging
import queue
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .. import auth, heavy, springs
from . import orient, profiles, recipe, slicer, store
from .store import PrintError

log = logging.getLogger("clad.print")
MAX_RESUMES = 1
UNPRINTABLE = "Some areas would print in the air"


BIG_PART = 120.0        # mm: tree supports of parts beyond this take minutes to calculate


class OnePlateError(PrintError):
    """The pieces of a one-bed job do not all fit on it."""


def support_kind(objs):
    if any(o["big"] and o["needs_support"] for o in objs) or all(o["big"] for o in objs):
        return "normal"
    return "normal" if all(o["kind"] == "normal" for o in objs) else "tree"


def support_tuning(objs):
    """(sparse, bed_only) for a plate with supports: a sparser base where the supports are large, from the bed only
    when nothing needs one that would stand on a part."""
    need = [o for o in objs if o["needs_support"]]
    return any(o["sparse"] for o in need), bool(need) and len(need) == len(objs) and all(o["bed_only"] for o in need)


SUPPORT_SHARE = 0.25    # warn when more of the filament than this is support
SUPPORT_GAP = 15.0      # mm between parts that have supports: they spread beyond the part


def duration(s):
    h, m = divmod(int(round(s / 60)), 60)
    return f"{h} h {m} min" if h else f"{m} min"


class Runner:
    def __init__(self, m):
        self.m = m
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.current = None                 # (job id, slicer.Controls)
        self.thread = None
        self.resumable = []

    # -------------------------------------------------------------- public
    def startup(self):
        """Jobs in flight when the server stopped start again once (their slices are cached); then they fail."""
        with self.m.db() as con:
            con.execute("UPDATE print_jobs SET pending=NULL, progress=NULL WHERE status='ready' AND pending IS NOT NULL")
            for r in con.execute("SELECT id, config FROM print_jobs WHERE status IN ('queued','slicing')").fetchall():
                cfg = json.loads(r["config"])
                cfg["resumes"] = cfg.get("resumes", 0) + 1
                if cfg["resumes"] <= MAX_RESUMES:
                    con.execute("UPDATE print_jobs SET status='queued', config=?, progress=NULL WHERE id=?",
                                (json.dumps(cfg), r["id"]))
                    self.resumable.append(r["id"])
                else:
                    con.execute("UPDATE print_jobs SET status='failed', progress=NULL, finished=?, "
                                "error='interrupted: the server restarted. Prepare again.' WHERE id=?", (time.time(), r["id"]))

    def resume(self):
        ids, self.resumable = self.resumable, []
        for i in ids:
            self.submit(i)

    def submit(self, jid):
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name="clad-print")
                self.thread.start()
        self.q.put(jid)

    def cancel(self, jid):
        """-> True when something was stopped: the job itself, or a running revision of a ready job."""
        with self.m.db() as con:
            done = con.execute("UPDATE print_jobs SET status='cancelled', error='cancelled', progress=NULL, finished=? "
                               "WHERE id=? AND status IN ('queued','slicing')", (time.time(), jid)).rowcount
            done += con.execute("UPDATE print_jobs SET pending=NULL, progress=NULL WHERE id=? AND pending IS NOT NULL",
                                (jid,)).rowcount
        with self.lock:
            cur = self.current
        if cur and cur[0] == jid:
            cur[1].cancel()
        return bool(done)

    # -------------------------------------------------------------- worker
    def _loop(self):
        while True:
            jid = self.q.get()
            try:
                self._job(jid)
            except Exception:
                log.exception("print job %s crashed", jid)

    def _row(self, jid):
        with self.m.db() as con:
            return con.execute("SELECT * FROM print_jobs WHERE id=?", (jid,)).fetchone()

    def _wanted(self, jid):
        r = self._row(jid)
        return r is not None and (r["status"] in store.ACTIVE or (r["status"] == "ready" and r["pending"] is not None))

    def _job(self, jid):
        with heavy.slot(lambda: not self._wanted(jid)) as ok:
            if not ok:
                return
            r = self._row(jid)
            if r is None or not self._wanted(jid):
                return
            revision = r["status"] == "ready"
            cfg = json.loads(r["pending"] if revision else r["config"])
            pid = r["project_id"]
            ctls = slicer.Controls()
            with self.lock:
                self.current = (jid, ctls)
            if not revision:
                with self.m.db() as con:
                    if not con.execute("UPDATE print_jobs SET status='slicing' WHERE id=? AND status IN ('queued','slicing')",
                                       (jid,)).rowcount:
                        return
            jdir = store.job_dir(self.m, pid, jid)
            old_run = json.loads(r["result"] or "{}").get("run")
            run = f"run-{int(time.time() * 1000)}"
            t0 = time.time()
            timings = {"queued_s": round(t0 - (r["review_at"] if revision and r["review_at"] else r["created"]), 2)}
            if not revision and jdir.is_dir():                   # what an interrupted run left behind
                shutil.rmtree(jdir, ignore_errors=True)
            try:
                result = self.pipeline(pid, cfg, jdir / run, ctls, lambda **p: self._progress(jid, p),
                                       None if revision else (lambda res: self._publish(jid, res)), timings)
                timings["total_s"] = round(time.time() - t0, 2)
                result.update(run=run, timings=timings)
                log.info("print job %s: waited %.1f s, orient %s s, slices %s s, files %s s, total %s s", jid,
                         timings["queued_s"], timings.get("orient_s"), timings.get("slice_s"), timings.get("export_s"),
                         timings["total_s"])
                if self._finish(jid, cfg, result, revision) and old_run:
                    shutil.rmtree(jdir / old_run, ignore_errors=True)
                elif not self._wanted(jid) and self._row(jid) is not None and self._row(jid)["status"] != "ready":
                    shutil.rmtree(jdir / run, ignore_errors=True)
            except slicer.Cancelled:
                shutil.rmtree(jdir / run, ignore_errors=True)
            except (PrintError, recipe.RecipeError, slicer.SliceError, springs.FlexError) as ex:
                shutil.rmtree(jdir / run, ignore_errors=True)
                self._fail(jid, str(ex), revision, isinstance(ex, OnePlateError))
            except Exception as ex:
                log.exception("print job %s failed", jid)
                shutil.rmtree(jdir / run, ignore_errors=True)
                self._fail(jid, f"internal error: {type(ex).__name__}: {str(ex)[:200]}", revision)
            finally:
                with self.lock:
                    self.current = None
                if self._row(jid) is None:                       # deleted while running: leave nothing
                    store.remove_job_files(self.m, pid, jid)
                else:
                    store.prune(self.m, pid)

    def _progress(self, jid, p):
        with self.m.db() as con:
            con.execute("UPDATE print_jobs SET progress=? WHERE id=? AND (status='slicing' OR pending IS NOT NULL)",
                        (json.dumps(p), jid))

    def _publish(self, jid, result):
        """The options sliced so far, shown while the rest are still slicing (no file until the job is ready)."""
        with self.m.db() as con:
            con.execute("UPDATE print_jobs SET result=? WHERE id=? AND status='slicing'", (json.dumps(result), jid))

    def _finish(self, jid, cfg, result, revision):
        now = time.time()
        with self.m.db() as con:
            if revision:
                return con.execute("UPDATE print_jobs SET config=?, pending=NULL, result=?, progress=NULL, error=NULL, "
                                   "printer=?, finished=?, review_at=? WHERE id=? AND pending IS NOT NULL",
                                   (json.dumps(cfg), json.dumps(result), cfg["printer"], now, now, jid)).rowcount
            p = con.execute("SELECT p.owner_id FROM projects p JOIN print_jobs j ON j.project_id=p.id WHERE j.id=?",
                            (jid,)).fetchone()
            review = bool(cfg.get("review", True) and p and auth.is_host(con, p)        # only the host session reviews
                          and self.m.presence_json()["connected"])
            return con.execute("UPDATE print_jobs SET status='ready', result=?, progress=NULL, error=NULL, finished=?, "
                               "review=?, review_at=? WHERE id=? AND status='slicing'",
                               (json.dumps(result), now, "waiting" if review else "none", now, jid)).rowcount

    def _fail(self, jid, error, revision, one_plate=False):
        with self.m.db() as con:
            if revision:                                        # the old result stays
                con.execute("UPDATE print_jobs SET pending=NULL, progress=NULL, error=? WHERE id=? AND pending IS NOT NULL",
                            (error[:600], jid))
            else:
                con.execute("UPDATE print_jobs SET status='failed', error=?, progress=NULL, finished=?, result=? "
                            "WHERE id=? AND status='slicing'",
                            (error[:600], time.time(), json.dumps({"one_plate_failed": True}) if one_plate else None, jid))

    # -------------------------------------------------------------- the pipeline
    def _mesh(self, x):
        import trimesh
        with self.m.db() as con:
            v = con.execute("SELECT * FROM versions WHERE id=?", (x["version_id"],)).fetchone()
        if not v or v["pruned"]:
            raise PrintError(f"the version of {x['name']} is gone: prepare again", 409)
        vd = self.m.vdir_row(v)
        if x.get("flex") is not None:
            vd = springs.ensure(vd, x["flex"])
        stl = vd / "part.stl"
        if not stl.is_file():
            raise PrintError(f"{x['name']} has no mesh: build that part again", 409)
        mesh = trimesh.load(stl, force="mesh")
        if not len(mesh.faces) or not np.isfinite(mesh.vertices).all():
            raise PrintError(f"{x['name']} has an empty or broken mesh: build that part again", 409)
        return mesh

    def pipeline(self, pid, cfg, rdir, ctls, progress, publish=None, timings=None):
        timings = {} if timings is None else timings
        timings.setdefault("slices", [])
        t_start = time.time()
        ok, msg, version = profiles.slicer_status()
        if not ok:
            raise PrintError(msg, 503)
        presets = profiles.presets()
        model = presets.machines().get(cfg["printer"])
        if not model or cfg["nozzle"] not in model["nozzles"]:
            raise PrintError("this printer and nozzle are not known to the installed slicer")
        machine_name = model["nozzles"][cfg["nozzle"]]
        machine = presets.flat("machine", machine_name)
        filaments = presets.filaments(machine_name)
        options, reference = recipe.layer_options(presets, machine_name, cfg["nozzle"])
        overrides = cfg.get("overrides") or {}
        rdir.mkdir(parents=True, exist_ok=True)
        stl_dir = rdir / "stl"
        stl_dir.mkdir()

        # ---- orientation
        progress(done=0, total=0, text="Choosing how each part lies")
        problems, orientations, groups = [], {}, {}
        items = [x for x in cfg["parts"] if x["qty"] > 0]
        if sum(x["qty"] for x in items) > store.MAX_PARTS:
            raise PrintError(f"more than {store.MAX_PARTS} pieces at once: print in smaller lots")
        cache_dir = store.prints_dir(self.m, pid) / "cache"
        one_plate, pieces_asked = bool(cfg.get("one_plate")), sum(x["qty"] for x in items)
        no_bed = OnePlateError(("This piece does not fit" if pieces_asked == 1 else
                                f"These {pieces_asked} pieces do not fit together")
                               + f" on one bed of the {cfg['printer']}.")
        problems += [{"part": "", "text": f"{n} has no shape yet, so it is not on the bed."} for n in cfg.get("unprintable") or []]
        options = recipe.drop_twin(presets, options, reference)
        used, inflight, lock = set(), {}, threading.Lock()
        area = orient.usable_area(machine)

        def cached_slice(spec, hashes):
            """One plate -> (parsed plate, was it cached). Cached by content."""
            h = slicer.cache_key(spec, hashes, version)
            entry = cache_dir / h
            with lock:
                used.add(h)
                same = inflight.setdefault(h, threading.Lock())
            with same:
                try:
                    return json.loads((entry / "plate.json").read_text()), True
                except (OSError, ValueError):
                    work = rdir / f"work-{h}"
                    plate = slicer.run(spec, stl_dir, work, ctls)[0]
                    entry.mkdir(parents=True, exist_ok=True)
                    (entry / "plate.json").write_text(json.dumps(plate))
                    shutil.rmtree(work, ignore_errors=True)
                    return plate, False

        found = []
        for x in items:
            if ctls.cancelled:
                raise slicer.Cancelled()
            fil = filaments.get(x["material"])
            if not fil:
                problems.append({"part": x["part"], "text": f"{x['material']} is not available for this printer and nozzle."})
                continue
            mesh = self._mesh(x)
            cands = orient.candidates(mesh.vertices, mesh.faces, model["bed"])
            want = (cfg.get("orient") or {}).get(x["part"])
            c = next((c for c in cands if c["n"] == want), None) if want else None
            if want and (c is None or not c["fits"]):
                raise PrintError(f"{x['part']} has no orientation {want} that fits the bed")
            found.append({"x": x, "mesh": mesh, "cands": cands, "want": c, "fil": fil, "measured": []})

        # ---- where supports are large the slicer decides: the part alone, quick settings, in the best few poses
        def trial(part, c, kind):
            packed, _ = orient.pack([(0, *c["size"][:2], 0)], area)
            if not packed or ctls.cancelled:
                return None
            it = packed[0][0]
            stl = f"t{part['i']}-{c['n']}{'r' if it['rot90'] else ''}.stl"
            with lock:
                if not (stl_dir / stl).is_file():
                    mesh = part["mesh"].copy()
                    mesh.apply_transform(orient.matrix(c, 0, 0, it["rot90"]))
                    mesh.export(stl_dir / stl)
            proc, _ = recipe.build(presets, reference, reference, standard=True, support=kind, brim=False,
                                   overrides=overrides, sparse=c["terms"]["support_cm3"] >= orient.SPARSE_CM3,
                                   bed_only=c["needs_support"] and c["terms"]["support_on_part_mm2"] == 0)
            spec = {"machine": machine, "process": proc, "filament": presets.flat("filament", part["fil"]["preset"]),
                    "bed": recipe.material_info(presets, part["fil"]["preset"])["bed"],
                    "plates": [[{"stl": stl, "x": it["x"], "y": it["y"]}]]}
            try:
                t = time.time()
                plate, cached = cached_slice(spec, {stl: slicer.file_hash(stl_dir / stl)})
            except slicer.SliceError as err:
                log.info("print trial of %s pose %s failed: %s", part["x"]["part"], c["n"], err)
                return None
            timings["trials"].append({"part": part["x"]["part"], "pose": c["n"], "support": kind,
                                      "s": round(time.time() - t, 2), "cached": cached})
            unsupported = "support" in plate["warning"].lower() and not recipe.truthy(profiles.first(proc.get("enable_support")))
            return None if unsupported else {"filament_g": plate["filament_g"], "support_g": plate["filament_support_g"],
                                             "time_s": plate["time_s"], "support": kind}

        timings["trials"] = []
        t_trial = time.time()
        asked = []
        for i, part in enumerate(found):
            part["i"] = i
            first_choice = part["want"] or part["cands"][0]
            if (not recipe.truthy(overrides.get("enable_support", "1")) or not first_choice["fits"]
                    or not first_choice["needs_support"] or first_choice["terms"]["support_cm3"] < orient.TRIAL_CM3):
                continue
            big = max(first_choice["size"]) > BIG_PART
            asked += [(part, c, "normal" if big else "tree")
                      for c in orient.trial_poses(part["cands"], part["want"] and part["want"]["n"])]
        if asked:
            n = [0]

            def run_trial(a):
                got = trial(*a)
                with lock:
                    n[0] += 1
                    progress(done=n[0], total=len(asked), text=f"Trying how the parts lie ({n[0]} of {len(asked)})")
                return got

            with ThreadPoolExecutor(slicer.parallel()) as ex:
                for (part, c, _), got in zip(asked, ex.map(run_trial, asked)):
                    if got:
                        part["measured"].append((c, got))
                # small parts: would normal supports do better than tree supports in the chosen pose?
                extra = []
                for part in found:
                    if part["measured"]:
                        c = part["want"] or orient.choose(part["measured"])
                        if max(c["size"]) <= BIG_PART and any(x is c for x, _ in part["measured"]):
                            extra.append((part, c, "normal"))
                for (part, c, _), got in zip(extra, ex.map(lambda a: trial(*a), extra)):
                    k = next(i for i, (x, _) in enumerate(part["measured"]) if x is c)
                    if got and orient.cost(got) < orient.cost(part["measured"][k][1]):
                        part["measured"][k] = (c, got)
            if ctls.cancelled:
                raise slicer.Cancelled()
        timings["trial_s"] = round(time.time() - t_trial, 2)

        for part in found:
            x, cands, measured = part["x"], part["cands"], part["measured"]
            c = part["want"] or (orient.choose(measured) if measured else cands[0])
            got = {id(q): m for q, m in measured}
            orientations[x["part"]] = {"chosen": c["n"], "candidates": [
                {k: q[k] for k in ("n", "down", "modelled", "fits", "terms", "needs_support")} |
                {"size": [round(s, 1) for s in q["size"]], "score": round(q["score"], 3),
                 "measured": got.get(id(q))} for q in cands]}
            if not c["fits"]:
                problems.append({"part": x["part"], "text": f"{x['name']} does not fit on this printer "
                                 f"({' x '.join(f'{s:.0f}' for s in c['size'])} mm)."})
                continue
            groups.setdefault(x["material"], []).append(
                {"x": x, "mesh": part["mesh"], "c": c, "reason": orient.reason(c, cands, measured), "fil": part["fil"],
                 "kind": got.get(id(c), {}).get("support")})
        if one_plate and sum(g["x"]["qty"] for members in groups.values() for g in members) < pieces_asked:
            raise no_bed
        if not groups:
            raise PrintError("Nothing can be printed: " + " ".join(p["text"] for p in problems)[:500] if problems
                             else "Nothing to print: every part is left out or has quantity 0.")

        timings["orient_s"] = round(time.time() - t_start - timings["trial_s"], 2)

        # ---- plates per material
        jobs, warnings = [], []

        def layout(gi, members, pieces, gap):
            """pieces [(member index, copy)] on as few plates as they fit -> ([[object]], [pieces too big])."""
            if gap is None:                                     # one piece per plate
                packed = [orient.pack([(p, *members[p[0]]["c"]["size"][:2], 0)], area) for p in pieces]
                packed = [pl for plates, _ in packed for pl in plates], [k for _, big in packed for k in big]
            else:
                packed = orient.pack([(p, *members[p[0]]["c"]["size"][:2], gap) for p in pieces], area)
            out = []
            for pl in packed[0]:
                objs = []
                for it in pl:
                    i, copy = it["key"]
                    g = members[i]
                    stl = f"m{gi}-p{i}{'r' if it['rot90'] else ''}.stl"
                    if not (stl_dir / stl).is_file():
                        mesh = g["mesh"].copy()
                        mesh.apply_transform(orient.matrix(g["c"], 0, 0, it["rot90"]))
                        mesh.export(stl_dir / stl)
                    M = orient.matrix(g["c"], it["x"], it["y"], it["rot90"])
                    moved = g["mesh"].vertices @ M[:3, :3].T + M[:3, 3]
                    lo, hi = moved.min(axis=0), moved.max(axis=0)
                    objs.append({"stl": stl, "x": it["x"], "y": it["y"], "piece": (i, copy),
                                 "needs_support": g["c"]["needs_support"], "big": max(g["c"]["size"]) > BIG_PART,
                                 "kind": g["kind"], "sparse": g["c"]["terms"]["support_cm3"] >= orient.SPARSE_CM3,
                                 "bed_only": g["c"]["terms"]["support_on_part_mm2"] == 0,
                                 "info": {"part": g["x"]["part"], "name": g["x"]["name"], "copy": copy,
                                          "matrix": [[round(float(v), 6) for v in row] for row in M],
                                          "bbox": {"min": [round(float(v), 2) for v in lo],
                                                   "max": [round(float(v), 2) for v in hi],
                                                   "size": [round(float(v), 2) for v in hi - lo]},
                                          "reason": g["reason"]}})
                out.append(objs)
            return out, packed[1]

        def one_bed(gi, members, pieces, gaps):
            """All pieces on one plate with the first gap that allows it -> (objects, gap), or None."""
            for gap in gaps:
                plates, too_big = layout(gi, members, pieces, gap)
                if len(plates) == 1 and not too_big:
                    return plates[0], gap
            return None

        for gi, (material, members) in enumerate(sorted(groups.items())):
            fil = members[0]["fil"]
            info = recipe.material_info(presets, fil["preset"])
            warnings += recipe.material_warnings(info, material, cfg["printer"], model["enclosed"])
            narrow = [g["x"]["name"] for g in members if g["c"]["tall"] or g["c"]["small_foot"]]
            brim = bool(narrow) or info["warps"]
            brim_why = (f"Holds {', '.join(narrow[:3])} down: tall on a small footprint." if narrow else
                        f"{info['type']} tends to lift at the corners." if info["warps"] else "")
            forced = overrides.get("enable_support")
            placed, flags, unfit, used_gap = [], [], set(), None
            splits = [False, True] if forced is None else [None]
            if one_plate:                                       # no split: everything together, roomiest gap that fits
                splits = []
                on = recipe.truthy(forced) if forced is not None else any(g["c"]["needs_support"] for g in members)
                got = one_bed(gi, members, [(i, k) for i, g in enumerate(members) for k in range(g["x"]["qty"])],
                              ([SUPPORT_GAP] if on else []) + ([orient.BRIM_GAP] if brim else []) + [orient.GAP])
                if not got:
                    raise no_bed
                placed, flags, used_gap = [got[0]], [support_kind(got[0]) if on else False], got[1]
            # parts that need supports get plates of their own: supports on one plate must not slow and mark the others
            for split in splits:
                pieces = [(i, k) for i, g in enumerate(members)
                          if split is None or g["c"]["needs_support"] == split for k in range(g["x"]["qty"])]
                gap = SUPPORT_GAP if split else orient.BRIM_GAP if brim else orient.GAP
                plates, too_big = layout(gi, members, pieces, gap)
                unfit.update(k[0] for k in too_big)
                for objs in plates:
                    on = recipe.truthy(forced) if split is None else split
                    placed.append(objs)
                    flags.append(support_kind(objs) if on else False)
            for i in sorted(unfit):
                problems.append({"part": members[i]["x"]["part"],
                                 "text": f"{members[i]['x']['name']} does not fit beside the excluded corner of the bed."})
            if not placed:
                continue
            jobs.append({"material": {"key": material, "name": material, "type": info["type"]}, "preset": fil["preset"],
                         "bed": info["bed"], "plates": placed, "support": flags, "brim": brim, "brim_why": brim_why,
                         "parts": sorted({g["x"]["part"] for g in members}), "gi": gi, "members": members, "gap": used_gap})
        if not jobs:
            raise PrintError("Nothing fits on the bed. " + " ".join(p["text"] for p in problems)[:500])

        # ---- slicing: one run per plate, identical plates once
        done, total = [0], [1]
        preset_of = {key: name for key, _, name, _ in options}
        order = recipe.slice_order(options, cfg["nozzle"])
        results, failed, inflight, hashes = {}, {}, {}, {}

        def hash_of(stl):
            if stl not in hashes:
                hashes[stl] = slicer.file_hash(stl_dir / stl)
            return hashes[stl]

        def tick():
            with lock:
                done[0] += 1
                n = min(done[0], total[0])
                progress(done=n, total=total[0], text=f"Slicing ({n} of {total[0]})")

        def spec_of(key, ji, plates, support):
            job = jobs[ji]
            tune = [support_tuning(pl) for pl in plates]
            proc, changed = recipe.build(presets, preset_of[key], reference, standard=key == "standard",
                                         support=support, brim=job["brim"], overrides=overrides,
                                         sparse=bool(support) and any(t[0] for t in tune),
                                         bed_only=bool(support) and all(t[1] for t in tune))
            return proc, changed, {
                "machine": machine, "process": proc, "filament": presets.flat("filament", job["preset"]),
                "bed": job["bed"], "plates": [[{k: o[k] for k in ("stl", "x", "y")} for o in pl] for pl in plates]}

        def slice_one(key, ji, objs, support):
            """One plate at one quality -> the parsed plate (cached by content). Raises SliceError."""
            proc, _, spec = spec_of(key, ji, [objs], support)
            t = time.time()
            plate, cached = cached_slice(spec, {o["stl"]: hash_of(o["stl"]) for o in objs})
            timings["slices"].append({"option": key, "parts": len(objs), "support": support,
                                      "s": round(time.time() - t, 2), "cached": cached})
            tick()
            return plate

        def slice_plate(key, ji, k):
            if key in failed:                                   # one plate of this option failed: skip its others
                return None
            try:
                return slice_one(key, ji, jobs[ji]["plates"][k], jobs[ji]["support"][k])
            except slicer.SliceError as err:
                failed[key] = str(err)
                return None

        def mark_supports(ji, objs, asked):
            """One bed with supports: which pieces get them in the downloaded project. The ones the geometry says, and
            those the slicer asks for when sliced alone; when the plate needs them (`asked`) and none shows, all."""
            found_any = any(o["needs_support"] for o in objs)
            alone = {}                                          # part -> one piece of it that the geometry let off
            for o in objs:
                if not o["needs_support"]:
                    alone.setdefault(o["info"]["part"], o)
            for part, o in alone.items():
                try:
                    plate = slice_one("standard", ji, [o], False)
                except slicer.SliceError:
                    continue
                if "support" in plate["warning"].lower():
                    found_any = True
                    for x in objs:
                        x["needs_support"] |= x["info"]["part"] == part
            if asked and not found_any:
                for x in objs:
                    x["needs_support"] = True

        def reference_pass():
            """The reference slice of every plate. It also shows where supports are needed after all, and where they
            (or a brim) reach a neighbouring part: such plates are packed again with more room, then one part each."""
            # room: 0 as first packed, 1 packed with room for supports, 2 one part per plate
            todo = [(ji, objs, job["support"][k], 1 if job["support"][k] else 0)
                    for ji, job in enumerate(jobs) for k, objs in enumerate(job["plates"])]
            final = [[] for _ in jobs]
            total[0] = len(todo) * len(options)
            if one_plate and "enable_support" not in overrides:
                for ji, objs, support, _ in todo:
                    if support:
                        mark_supports(ji, objs, False)

            def attempt(x):
                try:
                    return slice_one("standard", x[0], x[1], x[2]), None
                except slicer.SliceError as err:
                    return None, str(err)

            while todo:                             # ends: the room only grows, a single part is never packed again
                again = []
                for (ji, objs, support, room), (plate, error) in zip(todo, list(ex.map(attempt, todo))):
                    needs = bool(plate and not support and "enable_support" not in overrides
                                 and "support" in plate["warning"].lower())
                    clash = bool(error and "conflict" in error.lower())
                    if one_plate and (needs or clash and len(objs) > 1):     # stays one plate: supports on, or more room
                        job = jobs[ji]
                        more = [g for g in (orient.GAP, orient.BRIM_GAP, SUPPORT_GAP) if g > job["gap"]]
                        if needs:
                            more = [SUPPORT_GAP] * (SUPPORT_GAP > job["gap"])
                            mark_supports(ji, objs, True)
                        got = one_bed(job["gi"], job["members"], [o["piece"] for o in objs], more)
                        if got:
                            asked_for = {o["piece"] for o in objs if o["needs_support"]}
                            objs, job["gap"] = got
                            for o in objs:
                                o["needs_support"] = o["piece"] in asked_for
                        elif clash:
                            raise no_bed
                        again.append((ji, objs, support_kind(objs) if needs or support == "tree" else support, room))
                    elif needs and len(objs) == 1:
                        again.append((ji, objs, support_kind(objs) if needs else support, 2))
                    elif needs or (clash and len(objs) > 1):
                        room = 1 if needs and room < 1 else room + 1
                        plates, _ = layout(jobs[ji]["gi"], jobs[ji]["members"], [o["piece"] for o in objs],
                                           SUPPORT_GAP if room == 1 else None)
                        again += [(ji, new, support_kind(new) if needs or support == "tree" else support, room)
                                  for new in plates]
                    else:
                        if error:
                            failed["standard"] = error
                        final[ji].append((objs, support, plate))
                todo = again
            for ji, job in enumerate(jobs):
                job["plates"] = [f[0] for f in final[ji]]
                job["support"] = [f[1] for f in final[ji]]
                results.update({("standard", ji, k): f[2] for k, f in enumerate(final[ji])})

        def assemble(keys):
            """The answer for the options sliced so far."""
            good = [o for o in options if o[0] in keys]
            opts, sums = [], {}
            for key, height, _, label in good:
                plates = [results[(key, ji, k)] for ji, k in plate_list]
                sums[key] = (sum(p["time_s"] for p in plates), round(sum(p["filament_g"] for p in plates), 1))
                opts.append({"key": key, "layer_height": height, "label": label, "time_s": sums[key][0],
                             "filament_g": sums[key][1]})
            recommended = recipe.recommend(opts)
            for o in opts:
                o["recommended"] = o["key"] == recommended
            variants = {}
            for key, height, _, _ in good:
                plates, mats, warns, n = [], [], [], 0
                for ji, job in enumerate(jobs):
                    parsed = [results[(key, ji, k)] for k in range(len(job["plates"]))]
                    for k, (pl, p) in enumerate(zip(job["plates"], parsed)):
                        n += 1
                        support = job["support"][k]
                        proc, _, _ = spec_of(key, ji, [pl], support)
                        settings = recipe.explain(
                            proc, height=height, support=support, brim=job["brim"], brim_why=job["brim_why"],
                            support_parts=sorted({o["info"]["name"] for o in pl if o["needs_support"]}),
                            overrides=overrides, option_key=key, recommended=recommended)
                        pw = []
                        low = p["warning"].lower()
                        if p["warning"]:
                            if "support" in low and not recipe.truthy(profiles.first(proc.get("enable_support"))):
                                pw.append(f"{UNPRINTABLE} without supports.")
                            elif "support" not in low:
                                pw.append(p["warning"])
                        warns += [f"Plate {n}: {w}" for w in pw]
                        infos = [o["info"] for o in pl]
                        if support:                             # the slicer can ask for supports the geometry missed
                            infos = [o["info"] if one_plate and not o["needs_support"] else
                                     {**o["info"], "reason": o["info"]["reason"].replace("no supports", "the slicer asks for supports")}
                                     for o in pl]
                        plates.append({"n": n, "material": job["material"], "time_s": p["time_s"],
                                       "filament_g": p["filament_g"], "filament_m": p["filament_m"],
                                       "filament_support_g": p["filament_support_g"],
                                       "objects": infos, "settings": settings, "warnings": pw})
                    mats.append({**job["material"], "time_s": sum(p["time_s"] for p in parsed),
                                 "filament_g": round(sum(p["filament_g"] for p in parsed), 1),
                                 "filament_m": round(sum(p["filament_m"] for p in parsed), 2),
                                 "filament_support_g": round(sum(p["filament_support_g"] for p in parsed), 1)})
                totals = {"time_s": sums[key][0], "filament_g": sums[key][1],
                          "filament_m": round(sum(x["filament_m"] for x in mats), 2), "plates": len(plates),
                          "filament_support_g": round(sum(x["filament_support_g"] for x in mats), 1), "materials": mats}
                if totals["filament_support_g"] > SUPPORT_SHARE * totals["filament_g"]:
                    warns.insert(0, f"About {totals['filament_support_g']:.0f} g of this is supports.")
                variants[key] = {"plates": plates, "totals": totals, "warnings": warns,
                                 "summary": f"{len(plates)} plate{'s' * (len(plates) != 1)}, "
                                            f"{duration(totals['time_s'])}, {totals['filament_g']:.0f} g. {height:g} mm layers."}
            chosen = cfg.get("option") if cfg.get("option") in variants else recommended
            more = list(warnings)
            for key, why in failed.items():
                more.append(f"The {key} option could not be sliced ({why}).")
            if len(jobs) > 1:
                more.append("Each material has its own file: change the filament between them.")
            return {"options": opts, "chosen": chosen, "variants": variants, "problems": problems,
                    "warnings": list(dict.fromkeys(more)), "bed": model["bed"], "enclosed": model["enclosed"],
                    "materials": [{**j["material"], "parts": j["parts"]} for j in jobs], "orientations": orientations,
                    "cache": sorted(used), "slicer": version}

        progress(done=0, total=1, text="Slicing")
        t_slice = time.time()
        with ThreadPoolExecutor(slicer.parallel()) as ex:
            reference_pass()
            plate_list = [(ji, k) for ji, j in enumerate(jobs) for k in range(len(j["plates"]))]
            total[0] = len(options) * len(plate_list)
            done[0] = len(plate_list)
            futures = {key: [(x, ex.submit(slice_plate, key, *x)) for x in plate_list] for key in order if key != "standard"}
            sliced = [] if "standard" in failed else ["standard"]
            for key, fs in futures.items():
                for x, f in fs:
                    results[(key, *x)] = f.result()
                if ctls.cancelled:
                    raise slicer.Cancelled()
                if key not in failed:
                    sliced.append(key)
                    if publish and key != order[-1]:            # a usable answer early; the other heights follow
                        publish(assemble(sliced))
            if ctls.cancelled:
                raise slicer.Cancelled()
            if not sliced:
                raise slicer.SliceError("Slicing failed: " + next(iter(failed.values())))
            timings["slice_s"] = round(time.time() - t_slice, 2)

            # ---- the project files: all plates of a material, not sliced
            def export(key, ji):
                job = jobs[ji]
                flags = job["support"]
                kind = next((f for f in ("tree", "normal") if f in flags), False)
                proc, changed, spec = spec_of(key, ji, job["plates"], kind)
                per_object = []
                if len(set(flags)) > 1 and "enable_support" not in overrides:
                    proc["enable_support"] = "0"                # off in general, on for the parts of those plates
                    changed = [c for c in changed if c != "enable_support"]
                    per_object = [f"{f}(auto)" if f else None for pl, f in zip(job["plates"], flags) for _ in pl]
                elif one_plate and kind and "enable_support" not in overrides \
                        and not all(o["needs_support"] for o in job["plates"][0]):
                    proc["enable_support"] = "0"                # one bed: only for the pieces that need them
                    changed = [c for c in changed if c != "enable_support"]
                    per_object = [f"{kind}(auto)" if o["needs_support"] else None for o in job["plates"][0]]
                work = rdir / f"work-{key}-{ji}"
                slicer.run(spec, stl_dir, work, ctls, slice_it=False)
                odir = rdir / key
                odir.mkdir(exist_ok=True)
                names = [o["info"]["name"] for pl in job["plates"] for o in pl]
                slicer.finish_3mf(work / slicer.OUT, odir / f"m{ji}.3mf", names, changed, per_object)
                shutil.rmtree(work, ignore_errors=True)

            t_export = time.time()
            progress(done=total[0], total=total[0], text="Writing the project file")
            exports = [(key, ex.submit(export, key, ji)) for key in sliced for ji in range(len(jobs))]
            for key, f in exports:
                try:
                    f.result()
                except slicer.SliceError as err:
                    failed[key] = str(err)
                    if key in sliced:
                        sliced.remove(key)
            timings["export_s"] = round(time.time() - t_export, 2)
        if ctls.cancelled:
            raise slicer.Cancelled()
        if not sliced:
            raise slicer.SliceError("Slicing failed: " + next(iter(failed.values())))
        answer = assemble(sliced)
        shutil.rmtree(stl_dir, ignore_errors=True)
        for d in rdir.glob("work-*"):
            shutil.rmtree(d, ignore_errors=True)
        return answer
