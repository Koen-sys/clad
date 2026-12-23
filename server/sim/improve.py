"""The design improvement loop (contract 20 section 7): one round per call. A round runs the vibration study and the linked static
study, checks the assembly, compares with the baseline and the best round and gives one verdict. It never edits or builds a part
(revert only writes the stored part.py of the best round into the work dir).

goal (cfg.vib.goal): {metric: at_speed|peak|margin|stress, output (watched name), target, static_study (study id),
  parts: [slugs that may change], limits: {mass_pct, sf_min, static_disp_pct, size_pct}, max_rounds, min_gain_pct}
max_rounds counts DESIGN rounds: not the first baseline, nor a round that only measures a changed setup again (same geometry).
Failed solves count.

Table sim_rounds: one row per round, `data` = everything a later round compares with. A series shares its baseline round (`base`);
changing loads, speeds, goal or outputs starts a new one (load key + the faces picked, matched across rebuilds).

Table sim_guard: one row per PROJECT, what the user has allowed: {parts, confirmed (bought ones), limits, max_rounds, goal (metric,
output, target, min_gain_pct), watch (the faces the goal's output means), used (design rounds), geo (geometry of the last round),
ref (the first baseline: mass, size, static bending, frozen parts, setup), ok (the user's words)}. It survives a deleted or copied study
and a rewritten goal. An agent can only tighten it; loosening, adding a part or more rounds needs user_ok (the user's words),
which also starts a new count and reference. ref["push"] = {"refs": {holding key: [um per N in x, y, z at the first design]}, "seen":
{geometry: [movement as a factor of the first design's]}}: see push_factor. A logged-in user editing the goal sets it directly."""
import hashlib
import json
import math
import logging
import os
import re
import shutil
import threading
import time

from fastapi import HTTPException

from .. import anchors
from . import agent, known, multibody, store, summary as summ, vibdeck, vibration, vibspec
from .store import SimError

log = logging.getLogger("clad.sim")
ENABLED = os.environ.get("CLAD_SIM_IMPROVE", "1").strip().lower() not in ("0", "off", "no", "false")      # read once, at start
OFF = "the improvement loop is switched off on this server (CLAD_SIM_IMPROVE=0); vibration studies work as usual"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_rounds(
  id INTEGER PRIMARY KEY, study_id INTEGER NOT NULL REFERENCES sim_studies(id) ON DELETE CASCADE, project_id INTEGER NOT NULL,
  n INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', verdict TEXT NOT NULL DEFAULT '', base INTEGER,
  data TEXT NOT NULL DEFAULT '{}', answer TEXT NOT NULL DEFAULT '', seen INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
  UNIQUE(study_id, n));
CREATE TABLE IF NOT EXISTS sim_guard(project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE, data TEXT NOT NULL);
"""
METRICS = {"at_speed": "um", "peak": "um", "margin": "%", "stress": "MPa"}
UNITS = {"at_speed": "um", "peak": "um", "margin": "%", "stress": "mpa"}
LIMITS = ("mass_pct", "sf_min", "static_disp_pct", "size_pct")
DEFAULT_LIMITS = {"mass_pct": 10.0, "sf_min": 2.0, "static_disp_pct": 10.0, "size_pct": 0.0}
BOUGHT = ("library", "imported")
TOL = 0.05                                  # mm (and degrees): outer size and the placement of frozen parts
MAX_ROUNDS, MIN_GAIN = 8, 5.0
SHOWN = ("objective", "unit", "amp_um", "peak_um", "margin_pct", "sf", "mass_kg", "static_sf", "static_disp", "push_pct", "size")
ON_PATH = 0.001                             # a part that takes this share of the deforming energy is loaded by the push check
ESTIMATE_LINE = "estimated stiffness values: these numbers compare designs, they do not predict real amplitudes"
GOAL_EXAMPLE = '"at_speed tool-bed 15um", "peak tool 20um", "margin 25%" or "stress 5MPa"'
ANSWER_LIMIT = 1500


def migrate(con):
    con.executescript(SCHEMA)


def startup(con):
    """Rounds that were in flight when the server stopped cannot continue."""
    con.execute("UPDATE sim_rounds SET status='done', verdict='failed: interrupted: the server restarted', "
                "answer='failed: interrupted: the server restarted' WHERE status='running'")


# ---------------------------------------------------------------------- goal
def parse_goal(con, p, old, inp):
    """Merge the goal settings of a setup call (strings) into the stored goal dict. -> dict | None"""
    if "goal" in inp and inp["goal"] in (None, "", "none"):
        return None
    goal = dict(old or {})
    env = guard(con, p["id"])
    inherited = env["limits"] if env else DEFAULT_LIMITS
    if inp.get("goal") is not None:
        g = inp["goal"]
        if isinstance(g, dict):
            goal.update(g)
        else:
            toks = str(g).split()
            metric = toks.pop(0).lower() if toks else ""
            if metric not in METRICS:
                raise SimError(f"goal {g!r}: start with at_speed, peak, margin or stress, e.g. {GOAL_EXAMPLE}")
            target = None
            if toks:
                value = toks[-1].lower().removesuffix(UNITS[metric])
                try:
                    target = float(value)
                    toks.pop()
                except ValueError:
                    pass
            goal.update(metric=metric, output=" ".join(toks) or None, target=target)
    elif not goal:
        if any(inp.get(k) is not None for k in vibspec.GOAL_KEYS):
            raise SimError(f"give the goal too, e.g. goal {GOAL_EXAMPLE}")
        return None
    if inp.get("parts") is not None:
        goal["parts"] = [x for t in vibspec.as_list(inp["parts"]) for x in re.split(r"[,\s]+", str(t)) if x]
    if inp.get("limits") is not None:
        limits = dict(goal.get("limits", inherited))
        items = inp["limits"]
        if not isinstance(items, dict):
            items = dict(t.partition("=")[::2] for x in vibspec.as_list(items) for t in str(x).split())
        for k, v in items.items():
            if k not in LIMITS:
                raise SimError(f"unknown limit {k!r}. Write e.g. \"mass_pct=10 sf_min=2 static_disp_pct=10 size_pct=0\" (k=none "
                               "removes one). Parts that may change go in `parts`, everything else is frozen.")
            if v in (None, "", "none"):
                limits.pop(k, None)
            else:
                limits[k] = vibspec.number(v, f"limit {k}", f"{k}=10")
        goal["limits"] = limits
    goal.setdefault("limits", dict(inherited))
    if inp.get("static_study") is not None:
        ref = str(inp["static_study"]).strip()
        if ref in ("", "none"):
            goal["static_study"] = None
        else:
            try:
                goal["static_study"] = agent.find_study(con, p["id"], ref)["id"]
            except agent.AgentError as ex:
                raise SimError(f"static_study: {ex}") from None
    for k, default in (("max_rounds", MAX_ROUNDS), ("min_gain_pct", MIN_GAIN)):
        if k == "max_rounds" and env:
            default = env["max_rounds"]
        goal[k] = vibspec.number(inp[k], k, f"{k} {default:g}") if inp.get(k) is not None else goal.get(k, default)
    goal["max_rounds"] = max(1, int(goal["max_rounds"]))
    goal.setdefault("static_study", None)
    return goal


def check_goal(con, p, cfg, goal):
    """The goal against the study as it is now. -> a complete goal; SimError says what to change."""
    if not goal:
        raise SimError(f"the study has no goal: set one with sim_setup vibration goal {GOAL_EXAMPLE}")
    metric = goal.get("metric")
    if metric not in METRICS:
        raise SimError(f"goal metric must be one of {', '.join(METRICS)}")
    vib = cfg["vib"]
    names = [o["name"] for o in vib["outputs"]] + [r["name"] for r in vib["relative"]]
    out = goal.get("output")
    if (metric in ("at_speed", "peak") or out) and out not in names:
        raise SimError(f"goal: {'name the point to judge' if not out else f'nothing is called {out!r}'}. Watched: "
                       f"{', '.join(names) or 'nothing (add watch)'}. Write e.g. \"{metric} {names[-1] if names else 'tool'} 15um\"")
    if metric in ("at_speed", "margin") and not vib["speeds"]:
        raise SimError(f'goal {metric} needs running speeds: add speeds ["spindle 8000-12000"], or use goal "peak ..."')
    limits = {k: v for k, v in goal.get("limits", DEFAULT_LIMITS).items() if k in LIMITS}
    have = [r[0] for r in con.execute("SELECT slug FROM parts WHERE project_id=? ORDER BY idx, id", (p["id"],))]
    parts = goal.get("parts")
    if not parts:
        raise SimError("goal: name the parts that may change (only those the user's request names; every other part is frozen), "
                       f'e.g. parts "{have[0] if have else "gantry"}". Parts: {", ".join(have)}')
    for slug in parts:
        if slug not in have:
            raise SimError(f"goal parts: no part {slug!r}. Parts: {', '.join(have)}")
    sid = goal.get("static_study")
    if sid is not None:
        row = con.execute("SELECT * FROM sim_studies WHERE id=? AND project_id=?", (sid, p["id"])).fetchone()
        if row and row["type"] != "static":
            raise SimError(f"static_study: study {sid} '{row['name']}' is {row['type']}, not static")
        sid = row["id"] if row else None                          # deleted: its limits are reported as not checked
    target = goal.get("target")
    return {"metric": metric, "output": out, "target": None if target is None else float(target), "static_study": sid,
            "parts": sorted(set(parts)), "limits": limits, "max_rounds": int(goal.get("max_rounds") or MAX_ROUNDS),
            "min_gain_pct": float(goal.get("min_gain_pct", MIN_GAIN))}


# ---------------------------------------------------------------------- what the user has allowed
def guard(con, pid):
    r = con.execute("SELECT data FROM sim_guard WHERE project_id=?", (pid,)).fetchone()
    return json.loads(r["data"]) if r else None


def save_guard(con, pid, g):
    con.execute("INSERT INTO sim_guard(project_id, data) VALUES(?,?) ON CONFLICT(project_id) DO UPDATE SET data=excluded.data",
                (pid, json.dumps(g)))


def _stricter(key, a, b):
    """The stricter of two limit values (None = no limit)."""
    if a is None or b is None:
        return b if a is None else a
    return max(a, b) if key == "sf_min" else min(a, b)


def _bought(con, pid, parts):
    return [r["slug"] for r in con.execute("SELECT slug, kind FROM parts WHERE project_id=?", (pid,))
            if r["kind"] in BOUGHT and r["slug"] in parts]


def watch_of(cfg, goal):
    """The faces the goal's output stands for: {"0": {body, version, faces}, "1": .. for a relative pair} (None: no output)."""
    vib, name = cfg["vib"], goal.get("output")
    outputs = {o["id"]: o for o in vib["outputs"]}
    rel = next((r for r in vib["relative"] if r["name"] == name), None)
    items = [outputs.get(rel["a"]), outputs.get(rel["b"])] if rel else [o for o in vib["outputs"] if o["name"] == name][:1]
    if not items or None in items:
        return None
    label = {b["id"]: f"inst:{b['instance']}" if b.get("instance") is not None else f"part:{b['part']}" for b in cfg["bodies"]}
    return {str(i): {"body": label.get(o["body"]), "version": o["version_id"], "faces": o["faces"]} for i, o in enumerate(items)}


def _easier(metric, a, b):
    """Is target a easier to reach than target b?"""
    return a < b if metric == "margin" else a > b


def authorize(m, con, p, old_cfg, cfg, user_ok="", by_user=False):
    """The one gate for every change of a goal or of what it measures (sim_setup, PATCH, create): updates the project's guard.
    old_cfg: the study's config before (None: new), cfg: what it gets. SimError when an agent (not by_user) loosens something
    without the user's words."""
    user_ok = " ".join(str(user_ok or "").split())[:400]
    old = old_cfg and old_cfg["vib"].get("goal")
    new = cfg["vib"].get("goal")
    if not new:
        return
    watch, old_watch = watch_of(cfg, new), old and watch_of(old_cfg, old)
    if new == old and watch == old_watch and not user_ok:
        return
    changed = watch != old_watch
    watch = watch and place(store.anchor_status(m, con, p, cfg)[0], watch)
    pid, g = p["id"], guard(con, p["id"])
    env = g or {"parts": None, "confirmed": [], "limits": dict(DEFAULT_LIMITS), "max_rounds": MAX_ROUNDS, "used": 0, "ref": None,
                "ok": [], "goal": None, "watch": None, "geo": None}
    lim, parts = new.get("limits", DEFAULT_LIMITS), list(new.get("parts") or [])
    rounds = int(new.get("max_rounds") or MAX_ROUNDS)
    gain = float(new.get("min_gain_pct", MIN_GAIN))
    differs = lambda get: old is None or get(old) != get(new)                                       # noqa: E731
    loosened = []
    for k in LIMITS:
        value, was = lim.get(k), env["limits"].get(k)
        if was is not None and _stricter(k, value, was) != value and differs(lambda x: x.get("limits", {}).get(k)):
            loosened.append(f"{k} {'removed' if value is None else f'{was:g} -> {value:g}'}")
    if rounds > env["max_rounds"] and differs(lambda x: x.get("max_rounds")):
        loosened.append(f"max_rounds {env['max_rounds']} -> {rounds}")
    was, metric, target = env["goal"], new["metric"], new.get("target")
    if was:
        if metric != was["metric"]:
            if differs(lambda x: x.get("metric")):
                loosened.append(f"metric {was['metric']} -> {metric}")
        else:
            if new.get("output") != was["output"]:
                if differs(lambda x: x.get("output")):
                    loosened.append(f"judged point {was['output']} -> {new.get('output')}")
            elif watch and env["watch"] and changed and not same_faces(m, con, env["watch"], watch):
                loosened.append(f"what '{new['output']}' is measured on changed")
            if target is not None and (was["target"] is None or _easier(metric, target, was["target"])) \
                    and differs(lambda x: x.get("target")):
                loosened.append(f"target {'none' if was['target'] is None else format(was['target'], 'g')} -> {target:g} "
                                f"{METRICS[metric]}")
        if gain < was["min_gain_pct"] and differs(lambda x: x.get("min_gain_pct")):
            loosened.append(f"min_gain_pct {was['min_gain_pct']:g} -> {gain:g}")
    if env["parts"] is not None:
        added = [s for s in parts if s not in env["parts"] and s not in ((old or {}).get("parts") or [])]
        if added:
            loosened.append("adds part " + ", ".join(added))
    bought = _bought(con, pid, parts)
    unconfirmed = [s for s in bought if s not in env["confirmed"]]
    if unconfirmed:
        loosened.append("lets a bought component change: " + ", ".join(unconfirmed))
    free = by_user or bool(user_ok)
    if loosened and not free:
        raise SimError("This needs the user's ok, nothing was changed: " + "; ".join(loosened) + ". Ask them; when they agree, "
                       'send their own words: sim_setup vibration user_ok "..." (CLI --user-ok "...").')
    asked = {"metric": metric, "output": new.get("output"), "target": target, "min_gain_pct": gain}
    if free or not was:
        env.update(goal=asked, watch=watch)
    else:                                                    # nothing was loosened: keep the strictest asked so far
        targets = [t for t in (target, was["target"]) if t is not None]
        env["goal"] = {**asked, "target": (max if metric == "margin" else min)(targets) if targets else None,
                       "min_gain_pct": max(gain, was["min_gain_pct"])}
        env["watch"] = env["watch"] or watch
    if free:
        env.update(parts=parts, confirmed=bought, limits={k: v for k, v in lim.items() if v is not None}, max_rounds=rounds)
        if user_ok:                                          # a fresh count and a new reference
            env.update(used=0, ref=None, geo=None)
            env["ok"] = (env["ok"] + [{"text": user_ok, "what": "; ".join(loosened) or "more rounds", "created": time.time()}])[-20:]
    else:
        env.update(parts=parts if env["parts"] is None else [s for s in env["parts"] if s in parts],
                   confirmed=[s for s in env["confirmed"] if s in parts],
                   limits={k: v for k in LIMITS if (v := _stricter(k, lim.get(k), env["limits"].get(k))) is not None},
                   max_rounds=min(rounds, env["max_rounds"]))
    save_guard(con, pid, env)


def effective(m, con, p, cfg, goal):
    """The study's goal, never looser than the project's guard."""
    if guard(con, p["id"]) is None:
        authorize(m, con, p, None, {**cfg, "vib": {**cfg["vib"], "goal": goal}})
    g = guard(con, p["id"])
    bought = _bought(con, p["id"], goal["parts"])
    was, target, gain = g["goal"], goal["target"], goal["min_gain_pct"]
    if was["metric"] == goal["metric"]:
        if target is not None:
            target = None if was["target"] is None else was["target"] if _easier(goal["metric"], target, was["target"]) else target
        gain = max(gain, was["min_gain_pct"])
    return {**goal, "target": target, "min_gain_pct": gain,
            "parts": [s for s in goal["parts"] if s in (g["parts"] or []) and (s not in bought or s in g["confirmed"])],
            "limits": {k: v for k in LIMITS if (v := _stricter(k, goal["limits"].get(k), g["limits"].get(k))) is not None},
            "max_rounds": min(goal["max_rounds"], g["max_rounds"])}


# ---------------------------------------------------------------------- the setup against the first baseline's
def setup_of(cfg):
    """(what drives and holds the machine, as text per item; {item: the faces of each load}) of a vibration study."""
    vib = cfg["vib"]
    label = {b["id"]: f"inst:{b['instance']}" if b.get("instance") is not None else f"part:{b['part']}" for b in cfg["bodies"]}
    vec = lambda x: x if isinstance(x, str) else "[" + ",".join(f"{v:g}" for v in x) + "]"           # noqa: E731
    keys = lambda d, names: " ".join(f"{k}={d[k]:g}" for k in names if d.get(k) is not None)        # noqa: E731
    out = {"damping": "auto" if vib["damping"] is None else f"{vib['damping']:g}",
           "speeds": ", ".join(f"{x['name']} {x['min_rpm']:g}-{x['max_rpm']:g} rpm orders " + ",".join(f"{o:g}" for o in x["orders"])
                               for x in vib["speeds"]) or "none"}
    if vib["base"]:
        out["base shaking"] = f"{vib['base']['value']:g}{vib['base']['unit']} along {vec(vib['base']['axis'])}"
    loads = {}
    for bc in cfg["bcs"]:
        value = "rigid" if bc["kind"] == "fixed" and not bc.get("stiffness") else " ".join(
            f"{k} {vec(bc[k]) if isinstance(bc[k], (list, str)) else format(bc[k], 'g')}"
            for k in ("magnitude", "stiffness", "dir", "axis", "cog", "phase", "damping")
            if bc.get(k) is not None and not isinstance(bc[k], dict) and not (k == "phase" and not bc[k]))
        item = f"{'fixture' if bc['kind'] == 'fixed' else bc['kind']} on {label.get(bc['body'])}"
        loads.setdefault(item, []).append((value, {"body": label.get(bc["body"]), "version": bc.get("version_id"),
                                                   "faces": bc.get("faces") or []}))
    faces = {}
    for item, values in loads.items():
        values.sort(key=lambda x: (x[0], sorted(f["id"] for f in x[1]["faces"])))
        out[item] = ", ".join(v for v, _ in values)
        faces[item] = {str(i): f for i, (_, f) in enumerate(values) if f["faces"] and f["version"]}
    for mid, j in vib["joints"].items():
        out[f"joint stiffness of mate {mid}"] = keys(j, ("trans", "rot", "drive", "drive_rot", "damping"))
    for mid, how in (cfg.get("mates") or {}).items():
        out[f"mate {mid}"] = how
    for ln in vib["links"]:
        out[f"link {ln['name']}"] = keys(ln, ("axial", "lateral", "tilt", "damping")) \
            + (f" spring {ln['spring']}" if ln.get("spring") is not None else "")
    return out, faces


def setup_changes(m, con, p, cfg):
    """["damping 0.02 -> 0.05", ..]: how the study's setup differs from the one of the project's first baseline."""
    g = guard(con, p["id"])
    ref = g and g["ref"]
    if not ref or "setup" not in ref:
        return []
    now, faces = setup_of(cfg)
    bodies = store.anchor_status(m, con, p, cfg)[0]
    for x in faces.values():
        place(bodies, x)
    was = ref["setup"]
    out = [f"{k} {was.get(k, 'none')} -> {now.get(k, 'none')}" for k in [*was, *(k for k in now if k not in was)]
           if was.get(k) != now.get(k)]
    out += [f"{k} is on other faces" for k, f in ref["load_faces"].items()
            if was.get(k) == now.get(k) and not same_faces(m, con, f, faces.get(k) or {})]
    return out


def changes_line(changes, limit=300):
    """One line naming the changes ("" = none)."""
    if not changes:
        return ""
    line = "setup changed since the start: " + changes[0][:limit]
    for i, x in enumerate(changes[1:], 1):
        if len(line) + len(x) + 2 > limit:
            return f"{line}; and {len(changes) - i} more"
        line += "; " + x
    return line


def standing(m, pid, ref):
    """(warning about moving mates that count as locked, line naming setup changes since the start), as the study stands now:
    part of every answer ("" = none)."""
    try:
        with m.db() as con:
            p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            row = agent.find_study(con, pid, ref)
            if row["type"] != "vibration":
                return "", ""
            cfg = store.load_config(row["config"])
            dg = store.diagnose(m, con, p, "vibration", cfg)
            changed = changes_line(setup_changes(m, con, p, cfg))
        return vibration.locked_line(dg.get("mates")) or "", changed
    except (agent.AgentError, SimError, HTTPException):
        return "", ""


def with_lines(text, fixed, limit=None):
    """text with the `fixed` lines below its first; other lines are dropped from the end to stay within limit, never these."""
    fixed = [x for x in fixed if x]
    if not fixed:
        return text
    first, *rest = text.split("\n")
    rest = [x for x in rest if x not in fixed]
    while limit and rest and len("\n".join([first, *fixed, *rest])) > limit:
        rest.pop()
    return "\n".join([first, *fixed, *rest])


def goal_line(goal):
    t = "" if goal["target"] is None else f" {'>=' if goal['metric'] == 'margin' else '<='} {goal['target']:g} {METRICS[goal['metric']]}"
    return f"{goal['metric']} {goal['output'] or ''}".strip() + t


# ---------------------------------------------------------------------- what a round sees
def _hash(x):
    return hashlib.sha1(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _label(b):
    return f"inst:{b['instance']['id']}" if b["instance"] else f"part:{b['part']['slug']}"


def _study_state(m, con, p, cfg, prefix):
    """(load payload, design payload, {key: face intent}, bad anchor names) of one study."""
    bodies, status = store.anchor_status(m, con, p, cfg)
    label = {b["id"]: _label(b) for b in bodies}
    by_id = {b["id"]: b for b in bodies}
    vib = cfg["vib"] if prefix == "vib" else {**vibration.default_vib()}
    loads = [{k: bc.get(k) for k in ("kind", "magnitude", "dir", "phase", "stiffness", "cog", "axis")} | {"body": label.get(bc["body"])}
             for bc in cfg["bcs"]]
    faces, bad = {}, []
    items = list(cfg["bcs"]) + [f for f in vibration.face_sets(cfg if prefix == "vib" else {}) if f["kind"] == "output"]
    links = []
    for i, x in enumerate(items):
        st, new = status.get(x["id"], ("lost", None))
        if st in ("weak", "lost"):
            bad.append(f"{x.get('name') or x['id']}: face anchor {st}")
        elif x["faces"]:
            faces[f"{prefix}:{x['id'] if x['kind'] != 'output' else 'out:' + x['ref']['name']}"] = {
                "body": label[x["body"]], "version": by_id[x["body"]]["version"]["id"], "faces": new or x["faces"]}
    for f in vibration.face_sets(cfg if prefix == "vib" else {}):
        if f["kind"] == "link":
            st, new = status.get(f["id"], ("lost", None))
            if st in ("weak", "lost"):
                bad.append(f"{f['name']}: face anchor {st}")
            links.append([f["id"], [s["id"] for s in new or f["faces"]]])
    place(bodies, faces)
    outputs = {o["id"]: o["name"] for o in vib["outputs"]}
    load = {"bcs": sorted(loads, key=_hash), "gravity": cfg["gravity"] if prefix == "static" else None,
            **({"speeds": vib["speeds"], "base": vib["base"], "damping": vib["damping"], "range": [vib["fmin"], vib["fmax"]],
                "outputs": sorted([o["name"], label.get(o["body"])] for o in vib["outputs"]),
                "relative": sorted([r["name"], outputs[r["a"]], outputs[r["b"]]] for r in vib["relative"])} if prefix == "vib" else {})}
    design = {"bodies": [[label[b["id"]], b["version"]["id"], [round(float(x), 5) for x in b["matrix"].reshape(-1)],
                          b.get("flex_length"), b["cfg"].get("material")] for b in bodies],
              "mesh": cfg["mesh"], "contacts": cfg["contacts"], "mates": cfg.get("mates"), "modes": vib["modes"],
              "joints": vib["joints"], "links": [{k: v for k, v in ln.items() if k not in ("a", "b")} for ln in vib["links"]],
              "link_faces": links}
    return load, design, faces, bad


def _versions(m, con, p):
    """({part slug: latest version num}, {part slug: hash of its source}, [(slug, time of a failed build newer than it)])"""
    nums, src, failed = {}, {}, []
    for pt in m.part_rows(con, p["id"]):
        v = m.latest_version(con, pt["id"])
        if v:
            nums[pt["slug"]] = v["num"]
            src[pt["slug"]] = _hash([v["source"], json.loads(v["stats"] or "{}").get("library")]) if v["source"] else f"v{v['num']}"
        fail = m.part_dir(p["id"], pt["id"]) / "last_failed"
        if fail.exists() and (not v or fail.stat().st_mtime > m.vdir_row(v).stat().st_mtime):
            failed.append([pt["slug"], round(fail.stat().st_mtime, 2)])
    return nums, src, failed


def state(m, con, p, cfg, goal):
    """Everything about the current design that can be known without solving."""
    load, design, faces, bad = _study_state(m, con, p, cfg, "vib")
    if goal["static_study"] is not None:
        row = con.execute("SELECT config FROM sim_studies WHERE id=?", (goal["static_study"],)).fetchone()
        s_load, s_design, s_faces, s_bad = _study_state(m, con, p, store.load_config(row["config"]), "static")
        load["static"], design["static"] = s_load, s_design
        faces.update(s_faces)
        bad += ["static study: " + x for x in s_bad]
    load["goal"] = {k: goal[k] for k in ("metric", "output", "target", "static_study", "parts", "limits")}
    nums, src, failed = _versions(m, con, p)
    study_parts = {b["part"] for b in cfg["bodies"]}
    picked = sorted((k, sorted(s["id"] for s in x["faces"])) for k, x in faces.items())
    placed = {str(r["id"]): [r["slug"], *(round(r[k], 4) for k in ("tx", "ty", "tz", "rx", "ry", "rz"))]
              for r in con.execute("SELECT i.*, pt.slug FROM instances i JOIN parts pt ON pt.id=i.part_id WHERE i.project_id=?",
                                   (p["id"],))}                                                 # also parts outside the study
    materials_of = {f"{prefix}:{x[0]}": x[4] for prefix, d in (("vib", design), ("static", design.get("static") or {}))
                    for x in d.get("bodies") or []}
    setup, load_faces = setup_of(cfg)
    bodies = store.anchor_status(m, con, p, cfg)[0]
    for x in load_faces.values():
        place(bodies, x)
    geo = _hash([src, placed, {k: x for k, x in materials_of.items() if k.startswith("vib:")}])
    return {"geo": geo, "sources": src, "hold_key": holding_key(cfg, goal), "setup": setup, "load_faces": load_faces, "load_key": _hash(load), "design_key": _hash([design, nums, failed, load, picked, placed]), "faces": faces, "bad_anchors": bad,
            "versions": nums, "failed_builds": failed, "study_failed": [s for s, _ in failed if s in study_parts],
            "design": design, "placed": placed, "materials": materials_of,
            "static_key": _hash(load["static"]) if "static" in load else None}


def place(bodies, items):
    """Adds to each face intent where its faces are in the machine: "at" = [[centre, normal | None], ..] in world coordinates and the
    size of the body. A part that is turned over or moved keeps its own coordinates, so those alone cannot tell where a load is."""
    by = {_label(b): b for b in bodies}
    for x in items.values():
        b = by.get(x["body"])
        if b is None or not all((f.get("geom") or {}).get("center") for f in x["faces"]):
            continue
        M, at = b["matrix"], []
        for f in x["faces"]:
            g = f["geom"]
            n = M[:3, :3] @ g["normal"] if g.get("type") == "PLANE" and g.get("normal") else None
            at.append([[round(float(v), 3) for v in M[:3, :3] @ g["center"] + M[:3, 3]],
                       None if n is None else [round(float(v), 4) for v in n]])
        x.update(at=at, diag=round(math.sqrt(sum(d * d for d in multibody.body_geom(b)["dims"])), 3))
    return items


def moved_away(a, b, far=0.25, cos=0.85):
    """Did the faces of one intent end up somewhere else in the machine (turned over 30 degrees, or a quarter of the part's size away)?
    None: unknown (stored before positions were)."""
    if not a.get("at") or not b.get("at"):
        return None
    reach = far * min(a["diag"], b["diag"])

    def near(x, y):
        return math.dist(x[0], y[0]) <= reach and (x[1] is None) == (y[1] is None) and \
            (x[1] is None or sum(u * v for u, v in zip(x[1], y[1])) >= cos)
    return len(a["at"]) != len(b["at"]) or not all(any(near(x, y) for y in b["at"]) for x in a["at"]) \
        or not all(any(near(x, y) for x in a["at"]) for y in b["at"])


def jumped(m, con, base, now):
    """The intents that a rebuild or a move took to another place although nobody picked other faces."""
    return [k for k, b in base.items() if k in now and moved_away(b, now[k]) and same_faces(m, con, {k: b}, {k: now[k]}, places=False)]


def same_faces(m, con, base, now, places=True):
    """Are the loaded and watched faces still the ones of the baseline? Faces renumbered by a rebuild are matched; the same place in the
    machine picked again (after turning a part over) is the same, another place is not."""
    if set(base) != set(now):
        return False
    if places:
        there = {k: moved_away(b, now[k]) for k, b in base.items()}
        if any(there.values()):
            return False
        rest = [k for k, b in base.items() if b["body"] != now[k]["body"] or there[k] is None or moved_away(b, now[k], 0.1, 0.98)]
        base, now = {k: base[k] for k in rest}, {k: now[k] for k in rest}
    for key, b in base.items():
        cur = now[key]
        ids = sorted(f["id"] for f in cur["faces"])
        if b["body"] != cur["body"]:
            return False
        if b["version"] != cur["version"]:
            v = con.execute("SELECT * FROM versions WHERE id=?", (cur["version"],)).fetchone()
            mesh = store.load_mesh(m, v)
            matched = [anchors.rematch(dict(s), mesh) for s in b["faces"]]
            if any(st == "lost" for _, st in matched) or sorted(s["id"] for s, _ in matched) != ids:
                return False
        elif sorted(f["id"] for f in b["faces"]) != ids:
            return False
    return True


def assembly_state(m, con, p, cfg):
    """{"interference": {"a-b": [mm3, names]}, "broken": [text], "size": [x, y, z]} (check parts None when it could not run)."""
    from .. import assembly, mates
    out = {"interference": None, "broken": None, "size": None}
    boxes = [i["bbox"] for i in assembly.assembly_json(con, p)["instances"]]
    if not boxes:
        for b in cfg["bodies"]:
            v = m.latest_version(con, m.part_row(con, p, b["part"])["id"])
            boxes.append(assembly.compute_geom(m.vdir_row(v)))
    box = assembly.union_bbox(boxes)
    if box:
        out["size"] = [round(box["max"][k] - box["min"][k], 2) for k in range(3)]
    for attempt in range(60):
        try:
            res = assembly.run_check(con, p)
            break
        except assembly.CheckBusy:
            time.sleep(1.0)
        except assembly.CheckError:
            return out
    else:
        return out
    out["interference"] = {f"{h['a']}-{h['b']}": [h.get("volume_mm3"), f"{h['a_name']}/{h['b_name']}"] for h in res["interferences"]}
    out["broken"] = [f"mate {x['mate']} broken" for x in mates.problems(mates.load(con, p["id"])[1]) if x["status"] != "ok"] \
        + [f"spring {s['name']} {s['status']}" for s in res.get("springs") or [] if s["status"] in ("solid", "misaligned", "broken")]
    return out


# ---------------------------------------------------------------------- numbers and verdict
def metrics_of(goal, s, static, asm):
    """The round's metrics from the vibration summary, the static summary (or None) and the assembly state."""
    res = next((r for r in s["results"] if r["name"] == goal["output"]), None) \
        or next(r for r in s["results"] if r["id"] == s["primary"])
    margins = [x["margin_pct"] for x in s["margins"] if x["margin_pct"] is not None]
    st = s["stress"]
    out = {"amp_um": max((x["amp_um"] for x in res["speeds"]), default=None), "peak_um": res["peak"]["amp_um"],
           "margin_pct": min(margins) if margins else (100.0 if s["margins"] else None),
           "sf": st["safety_factor_speed"] if res["speeds"] else st["safety_factor"],
           "mass_kg": s["mass"]["total_kg"], "static_sf": static and static.get("safety_factor"),
           "static_disp": static and static["max_disp"]["value"], "size": asm["size"], "unit": METRICS[goal["metric"]]}
    out["objective"] = {"at_speed": out["amp_um"], "peak": out["peak_um"], "margin": out["margin_pct"],
                        "stress": (st["worst_speed"] if res["speeds"] else st["peak"])["value"]}[goal["metric"]]
    return out


def gain_pct(metric, value, ref):
    """How much better value is than ref, in % of ref (negative: worse)."""
    d = value - ref if metric == "margin" else ref - value
    return d / max(abs(ref), 5.0 if metric == "margin" else 1e-9) * 100


def over(value, ref, limit_pct):
    """(value, the most allowed, the change in %) as text, with enough digits to tell them apart near the limit."""
    most, pct = ref * (1 + limit_pct / 100), (value / ref - 1) * 100
    d = next((d for d in (3, 4, 5) if f"{value:.{d}g}" != f"{most:.{d}g}"), 6)
    return f"{value:.{d}g}", f"{most:.{d}g}", f"{pct:+.1f}%" if pct - limit_pct < 1 else f"{pct:+.0f}%"


def compare(m, con, goal, ref, cur, is_ref):
    """(violated, already in the reference, not checked) of a round against the reference (the first baseline; is_ref: this
    round is it)."""
    lim, B, C = goal["limits"], ref["metrics"], cur["metrics"]
    violated, already, unchecked = [], [], []
    more = lambda c, b, pct: c > b * (1 + pct / 100) * (1 + 1e-6)                                    # noqa: E731
    if lim.get("mass_pct") is not None and more(cur["body_kg"], ref["body_kg"], lim["mass_pct"]):    # the parts, not attached masses
        now, most, pct = over(cur["body_kg"], ref["body_kg"], lim["mass_pct"])
        violated.append(f"mass of the parts {now} kg, {pct} (limit +{lim['mass_pct']:g}%: at most {most} kg of parts; the attached "
                        "--mass does not count)")
    if lim.get("size_pct") is not None:
        if not (C["size"] and B["size"]):
            unchecked.append("outer size")
        else:
            for axis, c, b in zip("xyz", C["size"], B["size"]):
                if abs(c - b) > b * lim["size_pct"] / 100 + TOL:
                    violated.append(f"size {axis} {c:g} mm, was {b:g} (limit {lim['size_pct']:g}%)")
    static_changed = ref["static_key"] is not None and not is_ref and (
        cur["static_key"] != ref["static_key"]
        or not same_faces(m, con, *({k: v for k, v in x["faces"].items() if k.startswith("static:")} for x in (ref, cur))))
    if lim.get("static_disp_pct") is not None:
        if static_changed:
            violated.append("the static study's loads or fixtures changed (or it was removed): static bending cannot be compared")
        elif C["static_disp"] is None or B["static_disp"] is None:
            unchecked.append("bending under the real loads (no static study)")
        elif cur.get("not_static"):
            unchecked.append(f"strength of {', '.join(cur['not_static'])} under the static loads (not in the static study)")
        if not static_changed and C["static_disp"] is not None and B["static_disp"] is not None \
                and more(C["static_disp"], B["static_disp"], lim["static_disp_pct"]):
            now, most, pct = over(C["static_disp"], B["static_disp"], lim["static_disp_pct"])
            violated.append(f"static displacement {now} mm, {pct} (limit +{lim['static_disp_pct']:g}%: at most {most} mm)")
    floor = lim.get("sf_min")
    for key, name in (("sf", "safety factor"), ("static_sf", "static safety factor")):
        if floor is None:
            continue
        c, b = C[key], B[key]
        if c is None:
            unchecked.append(f"{name}{' (no static study)' if key == 'static_sf' else ''}")
        elif c < floor:
            if is_ref or b is not None and b < floor and c >= b * 0.98:
                already.append(f"{name} {c:.3g} below {floor:g}")
            elif b is not None and b < floor:
                violated.append(f"{name} {c:.3g}, below the baseline's {b:.3g} (limit {floor:g})")
            else:
                violated.append(f"{name} {c:.3g} (limit {floor:g})")
    if not is_ref:
        violated += frozen_changes(goal["parts"], ref, cur)
    if cur["interference"] is None or ref["interference"] is None:
        unchecked.append("interference and mates (the assembly check did not finish)")
    else:
        for key, (vol, names) in cur["interference"].items():
            old = ref["interference"].get(key)
            size = "" if vol is None else f" {vol:g} mm3"
            if is_ref or (old and not (vol and old[0] and vol > old[0] * 1.1 + 5)):
                already.append(f"interference {names}{size}")
            else:
                violated.append(f"{'interference grew' if old else 'new interference'} {names}{size}")
        for x in cur["broken"]:
            (already if is_ref or x in ref["broken"] else violated).append(x)
    violated += [f"lost contact {a} - {b}" for a, b in ref["contacts"] if [a, b] not in cur["contacts"]]
    for slug in cur["failed_builds"]:
        (already if is_ref or slug in ref["failed_builds"] else violated).append(f"last build of {slug} failed")
    return violated, already, unchecked


def holding_key(cfg, goal):
    """What the push check pushes against and where: supports, joints, links and the judged point."""
    items = {k: v for k, v in setup_of(cfg)[0].items() if k.startswith(("fixture", "joint stiffness", "mate ", "link "))}
    return _hash([items, goal["output"]])


def push_factor(ref, cur, is_ref):
    """How much further the judged point gives way under the push than at the start: [x, y, z] as factors (1 = the same), None when
    that is unknown. Softer or stiffer supports and joints are no design change: after such a change the reference follows from a
    geometry that was measured both ways, so that a stiffer (guessed) joint cannot hide a weaker part."""
    book, now = ref.setdefault("push", {"refs": {}, "seen": {}}), cur.get("push_um")
    if is_ref:
        book["seen"][cur["geo"]] = [1.0, 1.0, 1.0]
    if not now:
        return None
    key, geo = cur["hold_key"], cur["geo"]
    if key not in book["refs"]:
        if geo not in book["seen"]:
            return None
        book["refs"][key] = [n / f for n, f in zip(now, book["seen"][geo])]
    book["seen"][geo] = [n / max(r, 1e-12) for n, r in zip(now, book["refs"][key])]
    return book["seen"][geo]


def changed_parts(ref, cur):
    """The parts whose shape, material or place differs from the start."""
    key = "sources" if ref.get("sources") else "versions"
    out = {s for s, v in cur[key].items() if ref[key].get(s) != v}
    for a, b in ((ref["placed"], cur["placed"]), (cur["placed"], ref["placed"])):
        out |= {x[0] for i, x in a.items() if b.get(i) != x}
    for k in set(ref["materials"]) | set(cur["materials"]):
        if ref["materials"].get(k) != cur["materials"].get(k):
            _, kind, rid = k.split(":", 2)
            out.add(rid if kind == "part" else ((cur["placed"].get(rid) or ref["placed"].get(rid)) or [None])[0])
    return sorted(out - {None})


def bending(goal, ref, cur, is_ref):
    """(limits broken, why the bending limit could not be checked) by the push check; it writes metrics.push_pct (the worst direction).
    A changed part is checked when the push loads it, or when it is in the linked static study; the way to the judged point is checked
    by the push, or by a static study that holds the judged parts too."""
    limit = goal["limits"].get("static_disp_pct")
    factor = push_factor(ref, cur, is_ref)
    if factor:
        i = max(range(3), key=lambda k: factor[k])
        cur["metrics"]["push_pct"], cur["push_axis"] = round((factor[i] - 1) * 100, 2), "xyz"[i]
    if limit is None or is_ref:
        return [], []
    broken = []
    if factor and max(factor) > (1 + limit / 100) * (1 + 1e-6):
        broken.append(f"{goal['output'] or 'the judged point'} gives way {(max(factor) - 1) * 100:.3g}% more under a push along {cur['push_axis']} "
                      f"(limit +{limit:g}%)")
    changed = changed_parts(ref, cur)
    if not changed:
        return broken, []
    static_only = ref["metrics"]["static_disp"] is None
    static = set(cur["static_parts"]) if cur["metrics"]["static_disp"] is not None and ref["metrics"]["static_disp"] is not None else set()
    if not factor:
        missing = [s for s in [*changed, *cur["judged_parts"]] if s not in static]
        if not missing:
            return broken, []
        if static_only and cur["metrics"]["static_disp"] is not None:
            why = "the static study was linked after the parts changed: build the start's parts again and measure them once with it"
        elif cur.get("push_um"):
            why = "supports, joints or links changed together with the parts, so the push cannot be compared: measure one of the two changes alone"
        elif cur.get("push_free"):
            why = "no push check while something can move freely: lock that joint for this study"
        else:
            why = "the start has no push check"
        return broken, [f"bending ({why}; or put {', '.join(dict.fromkeys(missing))} in the static study)"]
    loose = [s for s in changed if s not in static and max(cur["push_share"].get(s, 0.0), ref.get("push_share", {}).get(s, 0.0)) < ON_PATH]
    return broken, [f"bending of {', '.join(loose)} (the push at {goal['output'] or 'the judged point'} does not load it: put it in the static "
                    "study with its real load)"] if loose else []


CLEAR, SURE = 25.0, 3.0                      # %: a predicted gain this far from zero needs no solve; the least margin after solves


def robust(goal, base, cur, solve, only_target=False):
    """Does the design stay better than the baseline when the guessed stiffnesses are 40 % lower or 60 % higher, and does it still reach
    the target then? The quick prediction decides what is clear; close calls are solved: first all guesses together and the weakest single
    value, then every other case whose predicted gain is not clearly above the error seen so far.
    solve(who, case) -> the real value, who = "base" | "now"; Failed when that cannot be solved.
    -> {"gain", "ok", "target_ok", "worst": [gain, label, factor, value, was], "ask": label, "solved": number of cases, "why"} or None (no guesses)."""
    metric, target = goal["metric"], goal["target"]
    was = {(x["label"], x["factor"]): x for x in (base.get("guess") or {}).get("cases") or []}
    cases = (cur.get("guess") or {}).get("cases") or []
    v0, b0 = cur["metrics"]["objective"], base["metrics"]["objective"]
    out = {"gain": round(gain_pct(metric, v0, b0), 1), "ok": True, "target_ok": True, "worst": None, "ask": None, "solved": 0, "why": ""}
    if not cases:
        return None
    predicted = (base.get("guess") or {}).get("predicted") and cur["guess"].get("predicted")
    rows = []
    for x in cases:
        b = was.get((x["label"], x["factor"])) or {**x, "value": None}      # a value that was no guess (or another one) at the start
        known_ = predicted and b["value"] is not None
        rows.append({"x": x, "b": b, "now": x["value"] if known_ else None, "was": b["value"], "real": False,
                     "gain": gain_pct(metric, x["value"], b["value"]) if known_ else None})
    reach = lambda v: target is None or (v >= target if metric == "margin" else v <= target)                     # noqa: E731
    off = lambda v: abs(v - target) / max(abs(target), 5.0 if metric == "margin" else 1e-9) * 100                  # noqa: E731
    err, met = [0.0, 0.0], target is not None and reach(v0)

    def real(r):
        now, before = solve("now", r["x"]), solve("base", r["b"])
        g = gain_pct(metric, now, before)
        if r["gain"] is not None:
            err[0] = max(err[0], abs(g - r["gain"]))
            err[1] = max(err[1], abs(now - r["now"]) / max(abs(now), 5.0 if metric == "margin" else 1e-9) * 100)
        r.update(now=now, was=before, gain=g, real=True)
        out["solved"] += 1
        return r

    def weakest(which):
        return min(which, key=lambda r: (r["gain"] is not None, r["gain"] or 0.0))
    try:
        blind = any(r["gain"] is None for r in rows)
        if only_target or not blind and weakest(rows)["gain"] < -CLEAR:
            pass                                                                    # clearly worse: no solve needed
        else:
            single = [r for r in rows if r["x"]["label"] != "all guessed values"]
            if blind or weakest(rows)["gain"] <= CLEAR:
                for r in sorted((r for r in rows if r not in single), key=lambda r: r["gain"] if r["gain"] is not None else 0.0) or single:
                    if real(r)["gain"] <= 0:
                        break
                else:
                    if (r := weakest(single)) and not r["real"]:
                        real(r)
            while all(r["gain"] is None or not r["real"] or r["gain"] > 0 for r in rows):        # the rest, the weakest first
                left = [r for r in rows if not r["real"] and (r["gain"] is None or r["gain"] <= (max(SURE, 2 * err[0]) if out["solved"] else CLEAR))]
                if not left:
                    break
                real(weakest(left))
        out["ok"] = only_target or all(r["gain"] is not None and r["gain"] > 0 for r in rows)
        if out["ok"] and met:
            while True:
                if any(r["real"] and not reach(r["now"]) for r in rows):
                    break
                sure = max(SURE, 2 * err[1]) if out["solved"] else CLEAR
                if any(not r["real"] and r["now"] is not None and not reach(r["now"]) and off(r["now"]) > sure for r in rows):
                    break
                left = [r for r in rows if not r["real"] and (r["now"] is None or off(r["now"]) <= sure)]
                if not left:
                    break
                real(min(left, key=lambda r: -1.0 if r["now"] is None else off(r["now"])))
            out["target_ok"] = all(r["now"] is not None and reach(r["now"]) for r in rows)
            out["ok"] = only_target or all(r["gain"] is not None and r["gain"] > 0 for r in rows)      # with what these solves showed
    except Failed as ex:
        out.update(ok=False, target_ok=False, why=f"a close call could not be confirmed with a real solve: {ex}"[:250])
    seen = [r for r in rows if r["gain"] is not None]
    if seen:
        worst = weakest(seen)
        out["worst"] = [round(worst["gain"], 1), worst["x"]["label"], worst["x"]["factor"], worst["now"], worst["was"], worst["real"]]
        single = [r for r in seen if r["x"]["label"] != "all guessed values"] or seen
        miss = out["ok"] and not out["target_ok"]
        key = (lambda r: r["now"] * (1 if metric == "margin" else -1)) if miss else (lambda r: r["gain"])
        out["ask"], far = min(single, key=key)["x"]["label"], min(seen, key=key)
        fine = (lambda r: reach(r["now"])) if miss else (lambda r: r["gain"] > 0)
        less, before = far["x"].get("without") or {}, far["b"].get("without") or {}
        if less and all(fine(r) for r in single) and (miss or all(k in before for k in less)):      # only several together turn it: the one that, once known, helps most
            left = {k: (v * (1 if metric == "margin" else -1) if miss else gain_pct(metric, v, before[k])) for k, v in less.items()}
            out["ask"] = max(left, key=left.get)
            out["ask_enough"] = reach(less[out["ask"]]) if miss else left[out["ask"]] > 0
        if miss:
            out["miss"] = [far["now"], far["x"]["label"], far["x"]["factor"], far["real"]]
    return out


def _shift(label, factor):
    return f"{label} {abs(factor - 1) * 100:.0f}% {'lower' if factor < 1 else 'higher'}"


def guess_lines(goal, g):
    """What the answer says about the guessed stiffnesses, the most important first."""
    unit, out = METRICS[goal["metric"]], []
    if not g["ok"]:
        if g["why"]:
            out.append(f"NOT ACCEPTED, {g['why']}")
        elif g["worst"]:
            gain, label, factor, value, was, real = g["worst"]
            how = f"{-gain:.3g}% worse" if gain < 0 else "no better"
            out.append(f"NOT ACCEPTED: {g['gain']:.3g}% better than the start only if the guessed stiffness is right; {how} with {_shift(label, factor)} "
                       f"({'solved' if real else 'predicted'}: {_v(was)} -> {_v(value)} {unit})")
        if g["ask"]:
            out.append(f"it depends most on the {g['ask']}: ask the user for a datasheet or measured value of it, or find a change that helps either way"
                       + (" (that value alone may not settle it, the other guesses count too)" if g.get("ask_enough") is False else ""))
    else:
        if g["worst"]:
            out.append(f"holds when the guesses are off: still at least {g['worst'][0]:.3g}% better than the start with them 40% lower or 60% higher"
                   + (f" ({g['solved']} close case{'' if g['solved'] == 1 else 's'} solved)" if g["solved"] else ""))
        if not g["target_ok"] and g.get("miss"):
            value, label, factor, real = g["miss"]
            out.append(f"the target is only met if the guessed stiffness is right: {_v(value)} {unit} with {_shift(label, factor)}; most on the {g['ask']}")
    return out


def frozen_changes(allowed, ref, cur):
    """What changed although only the parts in `allowed` may change."""
    out = []
    for slug, v in ref["versions"].items():
        if slug not in allowed and cur["versions"].get(slug) != v:
            out.append(f"frozen part {slug} changed (v{v} -> v{cur['versions'].get(slug)})")
    for iid in sorted(set(ref["placed"]) | set(cur["placed"]), key=int):
        a, b = ref["placed"].get(iid), cur["placed"].get(iid)
        if a and b and a[0] == b[0]:
            if a[0] not in allowed and any(abs(x - y) > TOL for x, y in zip(a[1:], b[1:])):
                out.append(f"instance {iid} of frozen part {a[0]} was moved")
            continue
        for x, what in ((a, "removed"), (b, "added")):             # (a freed instance id can be taken by another part)
            if x and x[0] not in allowed:
                out.append(f"instance {iid} of frozen part {x[0]} was {what}")
    study = lambda x: {k for k in x["materials"] if k.startswith("vib:")}                           # noqa: E731
    out += [f"{k[4:]} was taken out of the study" for k in sorted(study(ref) - study(cur))]
    def slug_of(key):                              # "vib:part:slug" or "static:inst:3"
        _, kind, ref_id = key.split(":", 2)
        return ref_id if kind == "part" else (ref["placed"].get(ref_id) or [None])[0]
    changed = set()
    for k, was in ref["materials"].items():
        now = cur["materials"].get(k)
        if now is None or now == was:
            continue
        slug = slug_of(k)
        if slug not in allowed:
            changed.add(f"material of frozen part {slug} changed")
        elif (now or {}).get("knockdown", 0) > (was or {}).get("knockdown", 1):
            changed.add(f"strength knock-down of {slug} was raised")
    return out + sorted(changed)


# ---------------------------------------------------------------------- rounds
def rows_of(con, sid):
    return con.execute("SELECT * FROM sim_rounds WHERE study_id=? ORDER BY n", (sid,)).fetchall()


def current_base(rows):
    return next((r["base"] for r in reversed(rows) if r["base"] is not None), None)


def valid_rounds(rows, base):
    """The rounds of the series that count: solved, bending checked, better whatever the guesses, and without violated limits -> [(row, data)]."""
    out = [(r, json.loads(r["data"])) for r in rows if r["base"] == base and base is not None and r["status"] == "done"]
    return [(r, d) for r, d in out if d.get("metrics") and not d.get("violated") and not d.get("unverified") and not d.get("guess_only") and d["metrics"]["objective"] is not None]


def best_of(valid, metric):
    sign = -1 if metric == "margin" else 1
    return min(valid, key=lambda x: (sign * x[1]["metrics"]["objective"], x[0]["n"]), default=None)


def protected_runs(con, sid):
    """Run numbers of study sid that the baseline and best rounds (and a round in progress) refer to: never pruned."""
    keep = set()
    for r0 in con.execute("SELECT DISTINCT study_id FROM sim_rounds WHERE project_id=(SELECT project_id FROM sim_studies WHERE id=?)",
                          (sid,)).fetchall():
        rows = rows_of(con, r0["study_id"])
        base = current_base(rows)
        valid = valid_rounds(rows, base)
        best = valid and best_of(valid, valid[0][1]["goal"]["metric"])
        for r in rows:
            d = json.loads(r["data"])
            if r["n"] == base or (best and r["id"] == best[0]["id"]) or r["status"] == "running":
                if r["study_id"] == sid and d.get("run"):
                    keep.add(d["run"])
                if d.get("static_study") == sid and d.get("static_run"):
                    keep.add(d["static_run"])
    return keep


def rounds_json(m, con, p, row):
    cfg = store.load_config(row["config"])
    goal = cfg["vib"]["goal"]
    rows = rows_of(con, row["id"])
    base = current_base(rows)
    valid = valid_rounds(rows, base)
    best = valid and best_of(valid, valid[0][1]["goal"]["metric"])
    runs = {(r["study_id"], r["n"]): r["created"] for r in con.execute("SELECT * FROM sim_runs WHERE project_id=?", (p["id"],))}
    g = guard(con, p["id"])
    oks, out, since = g["ok"] if g else [], [], 0.0
    for r in rows:
        d = json.loads(r["data"])

        def link(sid, key):
            n = d.get(key)
            return n if n and runs.get((sid, n)) == d.get(key + "_created") else None
        granted = [o["text"] for o in oks if since < o["created"] <= r["created"]]    # the user's words before this round
        since = r["created"]
        out.append({**({"user_ok": "; ".join(granted)} if granted and out else {}), "n": r["n"], "note": r["note"], "verdict": r["verdict"] or "running", "violated": d.get("violated") or [],
                    "unverified": d.get("unverified") or [], "guess": d.get("guess_gain"),
                    "metrics": {k: (d.get("metrics") or {}).get(k) for k in SHOWN}, "versions": d.get("versions") or {},
                    "run": link(row["id"], "run"), "static_run": link(d.get("static_study"), "static_run"), "created": r["created"]})
    status = out[-1]["verdict"] if out else "no rounds" if goal else "no goal"
    warning = standing(m, p["id"], str(row["id"]))[0]
    most = min(goal["max_rounds"], g["max_rounds"]) if goal and g else goal["max_rounds"] if goal else MAX_ROUNDS
    used = g["used"] if g else 0
    return {"design_rounds": {"used": used, "max": most, "left": max(0, most - used)},
            "setup_changes": setup_changes(m, con, p, cfg), "goal": goal, "status": status, "baseline": base, "best": best[0]["n"] if best else None, "rounds": out,
            "warnings": [warning] if warning else [], "user_ok": oks}


# ---------------------------------------------------------------------- the answer text
def _v(x):
    return "n/a" if x is None else f"{x:.3g}"


def answer(study, n, verdict, goal, d, base_d, prev_best, best, notes, weak):
    """<= 1500 characters. base_d: the baseline round's data (or d itself), prev_best: (row n, data) before this round."""
    head = f"Round {n} of study {study['id']} '{study['name']}': {verdict}"
    first = notes[:1] if d.get("warning") else []
    must, extra = [head, *first, f"goal {goal_line(goal)}"], []
    must += notes[len(first):]
    C = d.get("metrics")
    if C:
        unit = METRICS[goal["metric"]]
        line = f"{goal['metric']} now {_v(C['objective'])} {unit}"
        if base_d is not d:
            line += f", baseline {_v(base_d['metrics']['objective'])}"
            if prev_best and C["objective"] is not None:
                ob = prev_best[1]["metrics"]["objective"]
                line += f", best before {_v(ob)} (round {prev_best[0]}): {gain_pct(goal['metric'], C['objective'], ob):+.1f}%"
        must.append(line)
        B = base_d["metrics"]
        num = lambda k, x: f"{x:.0f}" if k == "margin_pct" and x is not None else _v(x)                     # noqa: E731
        pair = lambda k: num(k, C[k]) + ("" if base_d is d or C[k] == B[k] else f" (base {num(k, B[k])})")     # noqa: E731
        items = [f"{name} {pair(k)}{u}" for k, name, u in (("peak_um", "peak", " um"), ("margin_pct", "margin", "%"),
                 ("sf", "SF", ""), ("mass_kg", "mass", " kg"), ("static_sf", "static SF", ""), ("static_disp", "static disp", " mm"))
                 if C[k] is not None]
        if C.get("push_pct") is not None and base_d is not d:
            items.append(f"gives way under a push {C['push_pct']:+.3g}% since the start (worst direction: {d['push_axis']})")
        if C["size"]:
            items.append("size " + "x".join(f"{x:g}" for x in C["size"]) + " mm")
        must.append(" | ".join(items))
    if d.get("guess_gain"):
        must += guess_lines(goal, d["guess_gain"])
    for label, key in (("violated", "violated"), ("BENDING NOT CHECKED, so this round cannot count as better", "unverified"), ("already in the baseline", "already"), ("not checked", "unchecked")):
        if d.get(key):
            must.append(f"{label}: " + "; ".join(d[key])[:400 if key == "unverified" else 260])
    reach, target = d.get("reach"), goal["target"]
    if reach and target is not None and C and verdict != "target met" and reach["metric"] == goal["metric"]:
        best_c, now = reach["best"], C["objective"]                  # clearly away: most of the gap stays open
        sign = -1 if goal["metric"] == "margin" else 1
        if sign * (best_c - target) > 0.2 * abs(target) and sign * (best_c - target) > 0.5 * sign * (now - target):
            must.append(f"the target looks out of reach within the limits by small changes: all allowed parts changed at once "
                        f"(stiffness {reach.get('stiffer_pct', 20)}% up or down, mass up to the limit) are predicted to give about {_v(best_c)} {METRICS[goal['metric']]}. "
                        "A hint, not a verdict: another kind of change may work.")
    if weak:
        extra += weak
    if d.get("versions"):
        extra.append("parts: " + ", ".join(f"{k} v{v}" for k, v in d["versions"].items()))
    tail = []
    if best:
        tail.append(f"best so far: round {best}")
    if d.get("estimated"):
        tail.append(ESTIMATE_LINE)
    if verdict == "target met":
        tail.append("stop here: the target is reached")
    elif verdict == "levelled off":
        left = d.get("left")
        tail.append(f"levelled off: the last two allowed rounds each gained under {goal['min_gain_pct']:g}%"
                    + (f"; {left} design round{'' if left == 1 else 's'} left" if left is not None else "")
                    + ", and a different kind of change may still be tried")
        tail.append("revert=true writes the best round's part.py files")
    elif verdict == "max rounds" or verdict.startswith(("rejected", "unverified", "guess-dependent", "failed")):
        tail.append("revert=true writes the best round's part.py files")
    elif d.get("metrics"):
        tail.append(f"next: change one thing in {', '.join(goal['parts'])} (other parts and attached masses under effect are the user's), build it, call again")
    out = "\n".join(must)
    room = ANSWER_LIMIT - len(out) - len("\n".join(tail)) - 1
    for x in extra:
        if len(x) + 1 <= room:
            out += "\n" + x
            room -= len(x) + 1
    return "\n".join([out, *tail])[:ANSWER_LIMIT]


# ---------------------------------------------------------------------- faces lost in a rebuild
NO_ROUND = "No round was used or created: some picked faces are not found again after a rebuild, or are in another place now."


def repick(m, con, p, row, goal, gone=None):
    """What is affected, on which body, the most likely current faces, and the command that picks them again, for the vibration
    study and the linked static study."""
    studies = [row]
    if goal["static_study"] is not None:
        studies.append(con.execute("SELECT * FROM sim_studies WHERE id=?", (goal["static_study"],)).fetchone())
    found, commands, judged = [], [], False
    watched = {x.strip() for x in (goal.get("output") or "").split("-")} | {goal.get("output")}
    for study in studies:
        cfg = store.load_config(study["config"])
        bodies, status = store.anchor_status(m, con, p, cfg)
        label = {b["id"]: _label(b) for b in bodies}
        by_id = {b["id"]: b for b in bodies}
        meshes, affected = {}, set()

        def pick(x):
            """(body label, face ids now) of one anchored item; lost or weak ones: the closest faces, and they are reported."""
            st, new = status.get(x["id"], ("lost", None))
            was = (gone or {}).get(f"{'vib' if study['type'] == 'vibration' else 'static'}:"
                                   + (f"out:{x['ref']['name']}" if x["kind"] == "output" else str(x["id"])))
            if was:                                               # the faces at the old place in the machine
                b, ids, text = by_id[x["body"]], [], []
                mesh = store.load_mesh(m, b["version"])
                for centre, normal in was["at"]:
                    def off(f):
                        q = place([b], {"x": {"body": _label(b), "faces": [{"geom": f}]}})["x"]["at"][0]
                        turned = 0 if normal is None else 9 if q[1] is None else 1 - sum(u * v for u, v in zip(q[1], normal))
                        return math.dist(q[0], centre) / was["diag"] + 2 * turned
                    f = min(mesh["faces"], key=off)
                    ids.append(str(f["id"]))
                    text.append(f"face:{f['id']} {f['type'].lower()} {f.get('area', 0):g} mm2")
                affected.add(x["kind"])
                found.append(f"- study '{study['name']}': {x.get('name') or x['id']} on {label.get(x['body'])} went along to another place in the "
                             "machine (the part was turned over or moved); at the old place is " + "; ".join(text))
                return label.get(x["body"]), ",".join(ids)
            if st not in ("weak", "lost"):
                return label.get(x["body"]), ",".join(str(f["id"]) for f in (new or x["faces"]))
            v = by_id[x["body"]]["version"]
            mesh = meshes.get(v["id"]) or meshes.setdefault(v["id"], store.load_mesh(m, v))
            diag, ids, text = anchors.model_diag(mesh), [], []
            for old in x["faces"]:
                g = old.get("geom") or {}
                f = min(mesh["faces"], key=lambda f: anchors.score_face(g, f, diag, old.get("point"))) if g else mesh["faces"][0]
                ids.append(str(f["id"]))
                text.append(f"face:{f['id']} {f['type'].lower()} {f.get('area', 0):g} mm2, was face:{old['id']}")
            affected.add(x["kind"])
            found.append(f"- study '{study['name']}': {x.get('name') or x['id']} on {label.get(x['body'])} ({st}): most likely "
                         + "; ".join(text))
            return label.get(x["body"]), ",".join(ids)
        vib = cfg["vib"] if study["type"] == "vibration" else vibration.default_vib()
        on = {x["id"]: "{} face:{}".format(*pick(x)) for x in cfg["bcs"] if x["faces"]}
        outs = {f["ref"]["name"]: "{} face:{}".format(*pick(f)) for f in vibration.face_sets(cfg if vib["outputs"] else {})
                if f["kind"] == "output"}
        judged = judged or any(status.get(f["id"], ("lost",))[0] == "lost" and f["ref"]["name"] in watched
                               for f in vibration.face_sets(cfg if vib["outputs"] else {}) if f["kind"] == "output")
        sides = {f["id"]: "{} face:{}".format(*pick({**f, "kind": "link"}))
                 for f in vibration.face_sets(cfg if vib["outputs"] else {}) if f["kind"] == "link"}
        if not affected:
            continue
        opts = []
        vec = lambda v: ",".join(f"{x:g}" for x in v)                                               # noqa: E731
        if "fixed" in affected:
            for x in (x for x in cfg["bcs"] if x["kind"] == "fixed"):
                k = x.get("stiffness")
                if not k:
                    opts.append(f'--fix "{on[x["id"]]}"')
                    continue
                extra = "".join(f" {q}={str(x[q]).replace(' ', '_')}" for q in ("damping", "basis") if x.get(q) not in (None, ""))
                opts.append(f'--soft "{on[x["id"]]} {vec(k) if isinstance(k, list) else format(k, "g")}N/mm{extra}"')
        if affected & {"force", "pressure", "unbalance", "torque", "gravity"}:
            for x in (x for x in cfg["bcs"] if x["kind"] not in ("fixed", "mass")):
                if x["kind"] == "gravity":
                    opts.append(f'--gravity "{label.get(x["body"])} {vec(x["dir"]["vec"])}"')
                    continue
                unit = {"force": "N", "pressure": "MPa", "unbalance": "gmm", "torque": "Nmm"}[x["kind"]]
                d = x.get("dir") or {}
                way = vec(x["axis"]) if x.get("axis") else vec(d["vec"]) if d.get("mode") == "vector" else \
                    {"normal_in": "push", "normal_out": "pull"}.get(d.get("mode"), "")
                opts.append(f'--{x["kind"]} "{on[x["id"]]} {x["magnitude"]:g}{unit} {way}'.rstrip()
                            + (f" phase={x['phase']:g}" if x.get("phase") else "") + '"')
            if cfg["gravity"]["on"] and study["type"] != "vibration":
                opts.append(f'--gravity "{vec(cfg["gravity"]["dir"])}"')
        if "mass" in affected:
            opts += [f'--mass "{on[x["id"]]} {x["magnitude"]:g}kg' + (f' cog {vec(x["cog"])}' if x.get("cog") else "") + '"'
                     for x in cfg["bcs"] if x["kind"] == "mass"]
        if "output" in affected:
            opts += [f'--watch "{name}={at}"' for name, at in outs.items()]
        if "link" in affected:
            for ln in vib["links"]:
                two = [sides.get(f"link:{ln['id']}:{s}") for s in ("a", "b")]
                keys = "".join(f" {q}={ln[q]:g}" for q in ("axial", "lateral", "tilt", "damping", "spring") if ln.get(q) is not None)
                keys += f" axis={vec(ln['axis'])}" if ln.get("axis") else ""
                keys += f" name={ln['name']}" + (f" basis={ln['basis']}" if ln.get("basis") else "")
                opts.append(f'--link "{two[0]} to {two[1]}{keys}"' if all(two) else f'--link "{keys.strip()}"')
        commands.append(f"clad sim set {p['slug']} {study['id']} " + " ".join(opts))
    lines = [NO_ROUND, *found, "Check the faces (clad measure), then pick them again (each command replaces the listed kind):",
             *commands]
    if judged:
        lines.append('The judged point moved to other geometry: that needs the user\'s ok (--user-ok "their words").')
    lines.append("Built-in designer: the same strings in sim_setup. Then call improve again.")
    return "\n".join(lines)


# ---------------------------------------------------------------------- one round
JOBS = {}                    # (database, study id) -> {"id", "created", "n", "owner", "done": Event, "phase"}
LOCK = threading.Lock()


class Failed(Exception):
    pass


def _alive(con, job):
    return con.execute("SELECT 1 FROM sim_rounds WHERE id=? AND created=?", (job["id"], job["created"])).fetchone()


def _solve(m, job, sid, what, check=None):
    """Run study sid (check: (run, groups, factor), see routes.start_check) and wait. -> (n, created, summary, snapshot)"""
    from . import routes
    job["phase"] = f"solving the {what} study" if not check else "checking a guessed stiffness with a real solve"
    try:
        n = (routes.start_check(m, sid, *check) if check else routes.start_run(m, sid, keep_mesh=what == "vibration"))["n"]
    except HTTPException as ex:
        raise Failed(f"{what} study: " + " ".join(str(ex.detail).split())[:300]) from None
    while True:
        with m.db() as con:
            r = con.execute("SELECT * FROM sim_runs WHERE study_id=? AND n=?", (sid, n)).fetchone()
        if not r:
            raise Failed(f"the {what} run was deleted")
        if r["status"] in store.FINAL:
            break
        time.sleep(0.3)
    if check:
        routes.drop_check(m, sid, n)
    if r["status"] != "done":
        raise Failed(f"{what} run {n} {r['status']}: {r['error']}"[:300])
    return n, r["created"], json.loads(r["summary"]), json.loads(r["snapshot"])


def _round(m, job, pid, sid, goal, st, base_n):
    """Solve and judge one round; writes the row."""
    d = {"goal": goal, "static_study": goal["static_study"], "violated": [], "already": [], "unchecked": [], "counted": job["counted"],
         **{k: st[k] for k in ("load_key", "design_key", "faces", "versions", "design", "placed", "materials", "static_key",
                               "geo", "setup", "load_faces", "sources", "hold_key")},
         "failed_builds": [s for s, _ in st["failed_builds"]], "static_parts": [], "unverified": []}
    weak, verdict, fail = [], None, None
    try:
        if st["study_failed"]:
            raise Failed(f"build of {', '.join(st['study_failed'])} failed (see the part); the old version was not measured again")
        d["run"], d["run_created"], s, snap = _solve(m, job, sid, "vibration")
        static = None
        if goal["static_study"] is not None:
            d["static_run"], d["static_run_created"], static, _ = _solve(m, job, goal["static_study"], "static")
        job["phase"] = "checking the assembly"
        with m.db() as con:
            p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            cfg = store.load_config(con.execute("SELECT config FROM sim_studies WHERE id=?", (sid,)).fetchone()["config"])
            asm = assembly_state(m, con, p, cfg)
        label = [f"inst:{b['instance']}" if b.get("instance") is not None else f"part:{b['part']}" for b in snap["bodies"]]
        d.update(metrics=metrics_of(goal, s, static, asm), interference=asm["interference"], broken=asm["broken"],
                 contacts=sorted({tuple(sorted((label[c["a"]], label[c["b"]]))) for c in snap["contacts"]}),
                 estimated=_estimated(snap), body_kg=sum(x["kg"] for x in s["mass"]["bodies"]),
                 warning=vibration.locked_line(snap.get("mate_report")) or "")
        d["contacts"] = [list(x) for x in d["contacts"]]
        weak = summ.advice_lines(s)
        if goal["static_study"] is not None:
            inside = {k.split(":", 1)[1] for k in d["materials"] if k.startswith("static:")}
            slugs = {d["placed"].get(x[5:], [None])[0] if x.startswith("inst:") else x[5:] for x in inside}
            d["not_static"], d["static_parts"] = [x for x in goal["parts"] if x not in slugs], sorted(slugs - {None})
        part_of = {b["id"]: b["part"] for b in snap["bodies"] if b.get("id")}
        push = s.get("push") or {}
        share = {}
        for bid, x in (push.get("share") or {}).items():
            share[part_of[bid]] = max(x, share.get(part_of[bid], 0.0))
        fx = s.get("effects") or {}
        d.update(push_um=push.get("um_per_n"), push_share=share, push_free=bool((snap.get("mech") or {}).get("nullity")),
                 judged_parts=[part_of[o["body"]] for o, _ in vibdeck.judged(cfg["vib"]) if o["body"] in part_of],
                 guess={"cases": fx.get("guess") or [], "predicted": fx.get("metric") == goal["metric"]})
        with m.db() as con:
            ref = (guard(con, pid) or {}).get("ref")
        if ref and ref["body_kg"]:
            weak.append(f"mass of the parts {d['body_kg']:.3g} kg, {(d['body_kg'] / ref['body_kg'] - 1) * 100:+.1f}% since the start"
                        + (f" (limit +{goal['limits']['mass_pct']:g}%)" if goal["limits"].get("mass_pct") is not None else ""))
        d["reach"] = (s.get("effects") or {}).get("reach")
        d["guess_gain"] = _guesses(m, job, pid, sid, goal, d, base_n)
    except Failed as ex:
        fail = str(ex)
    except Exception as ex:                                             # never leave a round "running"
        log.exception("improvement round of study %s crashed", sid)
        fail = f"internal error: {type(ex).__name__}"
    _finish(m, job, pid, sid, goal, d, base_n, verdict, fail, weak)


def _guesses(m, job, pid, sid, goal, d, base_n):
    """robust() for this round, with its solves; None for a baseline, a round that is no better anyway, or without guesses."""
    with m.db() as con:
        rows = rows_of(con, sid)
        ref = (guard(con, pid) or {}).get("ref")
    row = next((r for r in rows if r["n"] == base_n), None)
    base = json.loads(row["data"]) if row else None
    if d["metrics"]["objective"] is None:
        return None
    if not base:                                               # a (new) baseline: only its target can depend on a guess
        base = d
        if goal["target"] is None:
            return None
    elif gain_pct(goal["metric"], d["metrics"]["objective"], base["metrics"]["objective"]) <= 0:
        return None
    else:
        with m.db() as con:                                    # refused anyway: no solves for it
            trial = json.loads(json.dumps(d))
            broken, open_ = bending(goal, json.loads(json.dumps(ref)), trial, False) if ref else ([], [])
            if ref and (broken or open_ or compare(m, con, goal, ref, trial, False)[0]):
                return None
    stored = base.setdefault("solved", {})
    if base is d:                                              # nothing to compare with: judge the target alone
        got = robust(goal, base, d, lambda who, x: _check(m, job, sid, goal, d, x, d.setdefault("solved", {})), only_target=True)
        return got and {**got, "ok": True, "worst": None}

    def solve(who, x):
        value = _check(m, job, sid, goal, base if who == "base" else d, x, stored if who == "base" else d.setdefault("solved", {}))
        if who == "base":                                      # solved once for all rounds that follow
            with m.db() as con:
                con.execute("UPDATE sim_rounds SET data=? WHERE id=?", (json.dumps(base), row["id"]))
        return value
    return robust(goal, base, d, solve)


def _check(m, job, sid, goal, d, x, stored):
    key = _hash([x["groups"], x["factor"]])
    if key not in stored:
        s = _solve(m, job, sid, "vibration", (d["run"], x["groups"], x["factor"]))[2]
        stored[key] = metrics_of(goal, s, None, {"size": None})["objective"]
    if stored[key] is None:
        raise Failed("the goal's value is not in the results")
    return stored[key]


def _estimated(snap):
    """True when a joint, link or flexible support stiffness is a guess."""
    v = snap["vib"]
    given = list(v["joints"].values()) + v["links"] + [b for b in snap["bcs"] if b.get("stiffness")]
    return any(not x.get("basis") or "estim" in x["basis"].lower() for x in given) \
        or bool(vibration.locked_warnings(snap.get("mate_report")))


def _finish(m, job, pid, sid, goal, d, base_n, verdict, fail, weak):
    with m.db() as con:
        if not _alive(con, job):
            return
        study = con.execute("SELECT * FROM sim_studies WHERE id=?", (sid,)).fetchone()
        rows = rows_of(con, sid)
        n = job["n"]
        valid = [(r["n"], x) for r, x in valid_rounds(rows, base_n) if r["n"] != n]
        prev = None
        if valid:
            sign = -1 if goal["metric"] == "margin" else 1
            prev = min(valid, key=lambda v: (sign * v[1]["metrics"]["objective"], v[0]))
        g = guard(con, pid)
        ref = g["ref"]
        if fail and ref is not None and not d["counted"]:          # a failed solve counts, also without a new geometry
            d["counted"] = True
            g["used"] += 1
            save_guard(con, pid, g)
        used = g["used"]
        notes, base, base_d = [], base_n, d
        if fail:
            verdict = f"failed: {fail}"
            d.pop("metrics", None)                                         # whatever was measured: a failed round never counts
        elif base_n is not None:
            base_d = json.loads(next(r["data"] for r in rows if r["n"] == base_n))
        if d.get("metrics") and d["metrics"]["objective"] is None:
            verdict = verdict or "failed: the goal's value is not in the results"
            d.pop("metrics")
        if d.get("metrics"):
            is_base = base_n is None
            if is_base:
                base = n
                if any(r["base"] is not None for r in rows):
                    notes.append(f"new baseline: loads, speeds, goal or outputs changed since round {current_base(rows)}")
            first = ref is None
            d["violated"], d["already"], d["unchecked"] = compare(m, con, goal, d if first else ref, d, first)
            start = {} if first else ref
            broken, d["unverified"] = bending(goal, start, d, first)
            d["violated"] += broken
            if first and not d["push_um"] and goal["limits"].get("static_disp_pct") is not None:
                notes.append("no push check in this study" + (" (something can move freely)" if d["push_free"] else "")
                             + ": later rounds only count when the changed and the judged parts are in the linked static study")
            d["guess_only"] = bool(d.get("guess_gain")) and not d["guess_gain"]["ok"]
            if not first and is_base and d["geo"] not in ref.get("accepted", [d["geo"]]):
                d["unverified"].append("the start (loads, speeds or stiffness changed while the parts were in a state that never counted: build the start's "
                                       "or the best round's parts again, revert=true gives them, and measure that first)")
                base = None
            keep = ("metrics", "body_kg", "versions", "placed", "materials", "faces", "static_key", "interference", "broken",
                    "contacts", "failed_builds", "setup", "load_faces", "push_share", "sources")
            if first:
                g["ref"] = {**{k: d[k] for k in keep}, **start, "study": sid, "n": n}
            if not first and ref["static_key"] is None and d["static_key"] is not None and not changed_parts(ref, d):      # its reference: the start's parts
                ref.update(static_key=d["static_key"], faces={**ref["faces"], **d["faces"]})
                ref["metrics"] = {**ref["metrics"], **{k: d["metrics"][k] for k in ("static_sf", "static_disp")}}
            save_guard(con, pid, g)                     # with what the push check has learned
            obj = d["metrics"]["objective"]
            met = goal["target"] is not None and (obj >= goal["target"] if goal["metric"] == "margin" else obj <= goal["target"])
            if d["violated"]:
                verdict = "rejected: " + "; ".join(x.split(" (limit")[0] for x in d["violated"])[:200]
            elif d["unverified"]:
                verdict = "unverified: " + "; ".join(x.split(" (")[0] for x in d["unverified"])[:200] + " not checked"
            elif d["guess_only"]:
                verdict = "guess-dependent: only better if the guessed stiffness is right"
            elif met and (not d.get("guess_gain") or d["guess_gain"]["target_ok"]):
                verdict = "target met"
            elif is_base or not prev:
                verdict = "baseline"
            else:
                d["gain"] = gain_pct(goal["metric"], obj, prev[1]["metrics"]["objective"])
                earlier = [x for k, x in valid if k != base_n]
                flat = d["gain"] < goal["min_gain_pct"]
                if d["counted"] and used >= goal["max_rounds"]:
                    verdict = "max rounds"
                elif flat and earlier and earlier[-1].get("gain", goal["min_gain_pct"]) < goal["min_gain_pct"]:
                    verdict = "levelled off"
                else:
                    verdict = "no gain" if flat else "improved"
        most = goal["max_rounds"]
        left = max(0, most - used)
        d["left"] = left
        if d["counted"]:
            notes.append(f"design round {used} of {most}, {left} left" if left else f"design round {used} of {most}, the last one")
        else:
            notes.append(f"{'first baseline' if ref is None else 'changed setup only, same geometry'}: not counted, "
                         f"{left} of {most} design rounds left")
        if g["ok"]:
            notes.append(f"user ok: \"{g['ok'][-1]['text'][:90]}\"")
        if d.get("warning"):
            notes.insert(0, d["warning"])
        best = prev and prev[0]
        good = d.get("metrics") and not d["violated"] and not d["unverified"] and not d["guess_only"]
        if good:
            ref_ = g["ref"]
            ref_["accepted"] = list(dict.fromkeys([*ref_.get("accepted", []), d["geo"]]))
            save_guard(con, pid, g)
            cands = [(k, x["metrics"]["objective"]) for k, x in valid] + [(n, d["metrics"]["objective"])]
            sign = -1 if goal["metric"] == "margin" else 1
            best = min(cands, key=lambda c: (sign * c[1], c[0]))[0]
        text = answer(study, n, verdict, goal, d, base_d, prev, best, notes, weak)          # notes come first: never cut
        con.execute("UPDATE sim_rounds SET status='done', verdict=?, base=?, data=?, answer=? WHERE id=?",
                    (verdict, base, json.dumps(d), text, job["id"]))


def _work(m, job, pid, sid, *args):
    try:
        _round(m, job, pid, sid, *args)
    except Exception:
        log.exception("improvement round of study %s could not be stored", sid)
        with m.db() as con:
            con.execute("UPDATE sim_rounds SET status='done', verdict='failed: internal error', answer='failed: internal error' "
                        "WHERE id=? AND created=?", (job["id"], job["created"]))
    finally:
        with LOCK:
            if JOBS.get(job["key"]) is job:
                del JOBS[job["key"]]
        job["done"].set()


def _deliver(con, job_or_row_id, extra=""):
    r = con.execute("SELECT * FROM sim_rounds WHERE id=?", (job_or_row_id,)).fetchone()
    if not r:
        return "the study was deleted while the round ran", True
    con.execute("UPDATE sim_rounds SET seen=1 WHERE id=?", (r["id"],))
    return r["answer"] + extra, False


def _begin(m, pid, ref, note, waiting):
    """-> ((text, is_error), None, None) when there is nothing to solve, else (None, job, study id)."""
    with LOCK, m.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        row = agent.find_study(con, pid, ref)
        sid = row["id"]
        if row["type"] != "vibration":
            raise SimError(f"study {sid} '{row['name']}' is {row['type']}: improve works on a vibration study with a goal")
        key = (str(m.DB_PATH), sid)
        job = JOBS.get(key)
        if job and _alive(con, job):
            return None, job, sid
        cfg = store.load_config(row["config"])
        goal = effective(m, con, p, cfg, check_goal(con, p, cfg, cfg["vib"]["goal"]))
        g = guard(con, pid)
        st = state(m, con, p, cfg, goal)
        rows = rows_of(con, sid)
        last = rows[-1] if rows else None
        if last and last["status"] == "done" and not last["seen"] and waiting:
            changed = json.loads(last["data"]).get("design_key") != st["design_key"]
            return _deliver(con, last["id"], "\n(the design changed since this round started: call again to measure it)"
                            if changed else ""), None, sid
        if st["bad_anchors"]:                        # a rebuild lost picked faces: no round, say what to pick again
            return (repick(m, con, p, row, goal), True), None, sid
        gone = jumped(m, con, g["ref"]["faces"], st["faces"]) if g["ref"] else []
        if gone:                                     # a part was turned over or moved: its loads went along to another place
            return (repick(m, con, p, row, goal, {k: g["ref"]["faces"][k] for k in gone}), True), None, sid
        base_n = current_base(rows) if g["ref"] else None
        base_d = base_n and json.loads(next(r["data"] for r in rows if r["n"] == base_n))
        if base_d and not (base_d["load_key"] == st["load_key"] and base_d.get("hold_key") == st["hold_key"] and same_faces(m, con, base_d["faces"], st["faces"])):
            base_n = base_d = None
        if last and not last["verdict"].startswith("failed: interrupted"):
            d = json.loads(last["data"])
            retry = last["verdict"].startswith("failed") and not last["verdict"].startswith("failed: build of")
            if d.get("design_key") == st["design_key"] and not retry:
                return (f"nothing changed since round {last['n']}: change a part or the design first. That round:\n"
                        + last["answer"], False), None, sid
        counted = g["ref"] is not None and g["geo"] != st["geo"] and st["geo"] not in g["ref"].get("accepted", [])     # a new design
        if counted and g["used"] >= goal["max_rounds"]:
            best = best_of(valid_rounds(rows, current_base(rows)), goal["metric"])
            return (f"max rounds: {g['used']} of {goal['max_rounds']} design rounds used in this project, no further round"
                    + (f"; best is round {best[0]['n']} ({_v(best[1]['metrics']['objective'])} {METRICS[goal['metric']]})"
                       if best else "") + ". revert=true gives the best version. To go on, ask the user and send their words: "
                    'sim_setup vibration user_ok "..." (CLI --user-ok).', True), None, sid
        live = agent.user_has_live_run(con, pid)
        if live or any(j["owner"] == p["owner_id"] and j["key"][0] == key[0] for j in JOBS.values()):
            what = f"study {live['sid']} '{live['name']}', run {live['n']}" if live else "an improvement round"
            return (f"You already have a simulation queued or running ({what}); only one at a time per user. Call again "
                    "when it is done.", True), None, sid
        n = (last["n"] if last else 0) + 1
        now = time.time()
        cur = con.execute("INSERT INTO sim_rounds(study_id, project_id, n, status, note, base, data, seen, created) "
                          "VALUES(?,?,?,'running',?,?,?,?,?)",
                          (sid, pid, n, str(note or "")[:200], base_n, json.dumps({"versions": st["versions"], "goal": goal}),
                           0 if waiting else 1, now))
        g.update(used=g["used"] + counted, geo=st["geo"])
        save_guard(con, pid, g)
        job = {"counted": counted, "id": cur.lastrowid, "created": now, "n": n, "key": key, "owner": p["owner_id"], "done": threading.Event(),
               "phase": "starting"}
        JOBS[key] = job
    threading.Thread(target=_work, args=(m, job, pid, sid, goal, st, base_n), daemon=True, name="clad-improve").start()
    return None, job, sid


def step(m, pid, ref, note="", wait_s=None, cancelled=lambda: False, on_wait=None):
    """One round, or the one already running: wait up to wait_s. -> {"text", "error", "running", "n"}. Never raises."""
    out = _step(m, pid, ref, note, wait_s, cancelled, on_wait)
    limit = None if out["text"].startswith(NO_ROUND) else ANSWER_LIMIT                # never cut a command
    out["text"] = with_lines(out["text"], standing(m, pid, ref), limit)
    return out


def _step(m, pid, ref, note, wait_s, cancelled, on_wait):
    wait_s = agent.wait_limit() if wait_s is None else wait_s
    try:
        out, job, sid = _begin(m, pid, ref, note, wait_s > 0)
    except (agent.AgentError, SimError) as ex:
        return {"text": str(ex), "error": True, "running": False, "n": None}
    if out:
        return {"text": out[0], "error": out[1], "running": False, "n": None}
    end, last = time.time() + min(wait_s, 900), None
    while not job["done"].wait(min(1.0, max(0.0, end - time.time()))):
        if on_wait and job["phase"] != last:
            last = job["phase"]
            on_wait(last)
        if cancelled() or time.time() >= end:
            return {"text": f"round {job['n']} of study {sid} is still running ({job['phase']}): call sim_improve again (same "
                            "study) to get it; it continues on the server and no second round starts.",
                    "error": False, "running": True, "n": job["n"]}
    with m.db() as con:
        text, err = _deliver(con, job["id"]) if wait_s > 0 else ("done", False)
    return {"text": text, "error": err, "running": False, "n": job["n"]}


# ---------------------------------------------------------------------- revert
def revert(m, pid, ref, with_source=False):
    """Write the best round's part.py of every changed part into its work dir. Builds nothing. -> (text, is_error)"""
    text, err = _revert(m, pid, ref, with_source)
    return with_lines(text, standing(m, pid, ref)), err


def _revert(m, pid, ref, with_source):
    from .. import library
    try:
        with m.db() as con:
            p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            row = agent.find_study(con, pid, ref)
            rows = rows_of(con, row["id"])
            valid = valid_rounds(rows, current_base(rows))
            if not valid:
                return "nothing to revert to: no round without violated limits yet", True
            goal = valid[0][1]["goal"]
            r, d = best_of(valid, goal["metric"])
            head = (f"best is round {r['n']} ({goal['metric']} {_v(d['metrics']['objective'])} {METRICS[goal['metric']]}"
                    + (f", {r['note']}" if r["note"] else "") + ")")
            lines = [head, "its part versions: " + ", ".join(f"{k} v{v}" for k, v in d["versions"].items())]
            sources, changed = [], 0
            now, _, _ = _versions(m, con, p)
            for slug, num in d["versions"].items():
                if now.get(slug) == num:
                    continue
                changed += 1
                part = con.execute("SELECT * FROM parts WHERE project_id=? AND slug=?", (pid, slug)).fetchone()
                v = part and con.execute("SELECT * FROM versions WHERE part_id=? AND num=?", (part["id"], num)).fetchone()
                if part and part["kind"] == "library":
                    lines.append(f"{slug}: library part (read-only), v{num} -> v{now.get(slug)}: its revision cannot be reverted "
                                 "here; " + library.READONLY_MSG)
                    continue
                src = v and v["source"]
                if v and src is None and (m.vdir_row(v) / "part.py").is_file():
                    src = (m.vdir_row(v) / "part.py").read_text()
                if not src:
                    lines.append(f"{slug}: cannot revert, the source of v{num} is gone")
                    continue
                wd = m.work_dir(p["slug"], slug)
                wd.mkdir(parents=True, exist_ok=True)
                f = wd / "part.py"
                if f.is_symlink():
                    f.unlink()
                f.write_text(src)
                lines.append(f"{slug}: wrote v{num} to {f} (now v{now.get(slug)}). Build: clad build {p['slug']} {f} --part {slug} "
                             f"-m \"revert to round {r['n']}\"")
                if part["kind"] == "imported" and not (wd / "source.step").is_file():
                    old = next((x for x in sorted(m.part_dir(pid, part["id"]).glob("v*/source.step"))), None)
                    if old:
                        shutil.copyfile(old, wd / "source.step")
                    else:
                        lines.append(f"{slug}: WARNING its imported source.step is missing, the build will fail")
                if "library(" in src:
                    lines.append(f"{slug}: uses library components: a build takes their current revisions")
                sources.append(f"--- part {slug} (v{num}) ---\n{src}")
            if not changed:
                lines.append("no part changed since that round")
            added = [s for s in now if s not in d["versions"]]
            if added:
                lines.append("parts added since then stay (remove their instances if unwanted): " + ", ".join(added))
            st = state(m, con, p, store.load_config(row["config"]), goal)
            for iid in sorted(set(d["placed"]) | set(st["placed"]), key=int):
                was, cur = d["placed"].get(iid), st["placed"].get(iid)
                if was and cur and was[0] == cur[0]:
                    if any(abs(x - y) > TOL for x, y in zip(was[1:], cur[1:])):
                        lines.append(f"instance {iid} ({was[0]}) was moved since that round. Back: clad asm {p['slug']} move {iid} "
                                     f"--at={','.join(f'{x:g}' for x in was[1:4])} --rot={','.join(f'{x:g}' for x in was[4:7])}")
                    continue
                for x, what in ((was, "removed"), (cur, "added")):
                    if x:
                        lines.append(f"instance {iid} of {x[0]} was {what} since that round (not reverted)")
            other = [k for k in ("bodies", "mates", "joints", "links", "mesh") if k in st["design"]
                     and json.loads(json.dumps([x[:1] + x[2:] for x in st["design"][k]] if k == "bodies" else st["design"][k]))
                     != ([x[:1] + x[2:] for x in d["design"][k]] if k == "bodies" else d["design"][k])]
            if other:
                lines.append("also changed and NOT reverted: " + ", ".join("placement/materials" if k == "bodies" else k for k in other))
    except (agent.AgentError, SimError) as ex:
        return str(ex), True
    text = "\n".join(lines)
    if with_source and sources:
        text += "\nSources to build with build_part:\n" + "\n".join(sources)[:24000]
    return text, False
