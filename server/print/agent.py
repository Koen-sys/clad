"""The print review for Claude: the `print` event that wakes `clad wait`, the compact text of a job, and applying a
change (`clad print set`)."""
import json
import time

from . import recipe, store
from .store import PrintError


def pending_events(con, pid, host_sql):
    """One event per ready job waiting for review; each is delivered once. `host_sql`: auth.host_sql("p")."""
    q = ("SELECT j.id, j.printer, j.result, j.review_at, p.slug FROM print_jobs j JOIN projects p ON p.id=j.project_id "
         f"WHERE j.review='waiting' AND j.review_seen=0 AND j.status='ready' AND {host_sql}"
         + (" AND j.project_id=?" if pid else "") + " ORDER BY j.id")
    out = []
    for r in con.execute(q, (pid,) if pid else ()).fetchall():
        con.execute("UPDATE print_jobs SET review_seen=1 WHERE id=?", (r["id"],))
        if time.time() - (r["review_at"] or 0) > store.REVIEW_TTL:
            continue
        res = json.loads(r["result"] or "{}")
        summary = ((res.get("variants") or {}).get(res.get("chosen")) or {}).get("summary", "")
        out.append({"type": "print", "project": r["slug"], "id": r["id"],
                    "text": f"review print job {r['id']} ({r['printer']}: {summary}) -> clad print show {r['slug']} {r['id']}",
                    "images": []})
    return out


def brief(con, p, r):
    j = store.job_json(con, p, r)
    res = json.loads(r["result"] or "{}")
    cfg = json.loads(r["config"])
    lines = [f"print job {j['id']} [{p['slug']}]: {j['status']}, {j['printer']} {j['nozzle']} nozzle, "
             f"review {j['review']}" + (", re-slicing" if j["revising"] else "")]
    if cfg.get("one_plate"):
        lines.append("one plate: the user wants all of it on one bed")
    if j["error"]:
        lines.append(f"error: {j['error']}")
    if not res:
        return "\n".join(lines) + "\n"
    if j["parts_changed"]:
        lines.append("the parts have changed since this job was prepared")
    lines.append("parts:")
    for x in cfg["parts"]:
        o = res.get("orientations", {}).get(x["part"])
        if not o:
            lines.append(f"  {x['part']} x{x['qty']} {x['material']}: not placed")
            continue
        cur = next(c for c in o["candidates"] if c["n"] == o["chosen"])
        lines.append(f"  {x['part']} x{x['qty']} {x['material']}, {' x '.join(f'{s:g}' for s in cur['size'])} mm")
        shown = [cur] + [c for c in o["candidates"] if c is not cur and c["fits"]][:3]
        for c in shown:
            t = c["terms"]
            lines.append(f"    orient {c['n']}{' (chosen)' if c is cur else ''}{' (modelled)' if c['modelled'] else ''}: "
                         f"score {c['score']}, stairs {t['stair_mm2']:g}, support {t['support_mm2']:g} mm2 / "
                         f"{t.get('support_cm3', 0):g} cm3 under it, "
                         f"contact {t['contact_mm2']:g} mm2, height {t['height_mm']:g} mm, down {c['down']}")
            m = c.get("measured")
            if m:
                lines.append(f"      measured alone at 0.20: {m['filament_g']:g} g ({m['support_g']:g} g {m['support']} "
                             f"support), {m['time_s'] / 3600:.2f} h")
    lines.append("options:")
    for o in j["options"]:
        mark = " <- chosen" if o["key"] == j["chosen"] else ""
        lines.append(f"  {o['key']:8} {o['time_s'] / 3600:.2f} h {o['filament_g']:g} g"
                     + (" (recommended)" if o["recommended"] else "") + mark)
    if j["plates"]:
        lines.append("settings: " + "; ".join(f"{s['label']} {s['value']}" for s in j["plates"][0]["settings"]))
        for pl in j["plates"]:
            names = ", ".join(sorted({o["part"] for o in pl["objects"]}))
            lines.append(f"  plate {pl['n']} {pl['material']['key']}: {pl['time_s'] / 3600:.2f} h {pl['filament_g']:g} g: {names}")
    if cfg.get("overrides"):
        lines.append(f"changed: {json.dumps(cfg['overrides'])}")
    for x in j["problems"]:
        lines.append(f"problem: {x['text']}")
    for w in j["warnings"]:
        lines.append(f"warning: {w}")
    lines.append(f"change: clad print set {p['slug']} {j['id']} [--part S --orient N] [--material M] [--layer 0.12] "
                 f"[--set key=value] --why \"...\"; finish: clad print done {p['slug']} {j['id']} \"one or two sentences\"")
    return "\n".join(lines) + "\n"


def apply_change(presets, cfg, res, body):
    """-> the new config. Raises PrintError / RecipeError."""
    cfg = json.loads(json.dumps(cfg))
    part, orient, material, layer, sets = (body.get(k) for k in ("part", "orient", "material", "layer", "set"))
    names = {x["part"] for x in cfg["parts"]}
    if part is not None and part not in names:
        raise PrintError(f"no part {str(part)[:60]!r} in this job. Parts: {', '.join(sorted(names))}", 404)
    changed = False
    if orient is not None:
        if part is None:
            raise PrintError("--orient needs --part")
        cands = res.get("orientations", {}).get(part, {}).get("candidates", [])
        if not any(c["n"] == orient and c["fits"] for c in cands):
            raise PrintError(f"{part} has no orientation {orient} that fits")
        cfg.setdefault("orient", {})[part] = orient
        changed = True
    if material is not None:
        model = presets.machines()[cfg["printer"]]
        if material not in presets.filaments(model["nozzles"][cfg["nozzle"]]):
            raise PrintError(f"no material {str(material)[:60]!r} for this printer")
        for x in cfg["parts"]:
            if part is None or x["part"] == part:
                x["material"] = material
        changed = True
    if sets:
        cfg["overrides"] = {**cfg.get("overrides", {}), **recipe.check_overrides(sets)}
        changed = True
    if layer is not None:
        key = "standard" if str(layer) == "standard" else None
        if key is None:
            try:
                key = f"{float(layer):g}"
            except ValueError:
                raise PrintError("--layer is a height in mm or 'standard'") from None
        if not any(o["key"] == key for o in res.get("options", [])):
            raise PrintError(f"no option {key}. Options: {', '.join(o['key'] for o in res.get('options', []))}")
        cfg["option"] = key
        changed = True
    if not changed:
        raise PrintError("nothing to change")
    if cfg.get("one_plate") and len({x["material"] for x in cfg["parts"]}) > 1:
        raise PrintError("this job is one bed, so one material: change the material of every part")
    if body.get("why"):
        cfg.setdefault("why", []).append(str(body["why"])[:300])
    cfg.pop("resumes", None)
    return cfg
