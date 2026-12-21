"""Compact, LLM-friendly text of a run (about 1,200 characters by default) and the one-line study descriptions.
The hotspots name the Clad face (`face:12`) and the body (`inst:3 Arm` or `part:bracket`) so an agent can edit exactly that
geometry and `measure` it."""


def body_label(b):
    """b: a snapshot body."""
    if b.get("instance") is not None:
        return f"inst:{b['instance']} {b.get('instance_name') or b['part_name']}"
    return f"part:{b['part']}"


def _k(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(int(n))


def _g(x, d=3):
    return f"{x:.{d}g}"


NAMES = {"slider": "slider", "revolute": "hinge", "cylindrical": "cylindrical joint", "planar": "planar joint", "ball": "ball joint",
         "fastened": "fastened joint"}


def joints_line(summary):
    """'joints: 2 sliders free, 1 hinge locked; ...' from the run summary, or None."""
    j = (summary or {}).get("joints") or {}
    ms = [m for m in j.get("mates", []) if m.get("effect")]
    if not ms:
        return None
    cnt = {}
    for m in ms:
        if m["type"] == "fastened":
            continue
        state = "free" if m["effect"] == "joint" else {"locked": "locked", "at_limit": "at its limit (locked)"}.get(m["treatment"], "bonded")
        cnt[(m["type"], state)] = cnt.get((m["type"], state), 0) + 1
    if not cnt:
        return None
    txt = ", ".join(f"{n} {NAMES.get(t, t)}{'s' if n > 1 else ''} {st}" for (t, st), n in sorted(cnt.items()))
    if j.get("pinned"):
        txt += f"; {j['pinned']} free joint motion{'s' if j['pinned'] > 1 else ''} pinned in the solve (unloaded, results unaffected)"
    notes = sorted({m["note"] for m in ms if m.get("note")})
    return "joints: " + txt + ("".join(f" [{n}]" for n in notes))


def compact(name, sid, brief, summary, snap, detail=False, limit=1200):
    """brief: run_brief dict; summary: the run summary (or None); snap: the run snapshot."""
    bodies = snap["bodies"]
    stype = (snap.get("study") or {}).get("type", "static")
    head = f"Study {sid} '{name}' run {brief['n']} {brief['status']} ({stype}, {len(bodies)} bod{'y' if len(bodies) == 1 else 'ies'}"
    if not summary:
        err = f": {brief['error']}" if brief.get("error") else ""
        return head + f"){err}"
    mesh = summary.get("mesh", {})
    tm = summary.get("timings") or {}
    head += f", {snap['mesh']['level']} mesh {_k(mesh.get('elements', 0))} elements, {_g(tm.get('total_s', 0), 2)} s"
    if mesh.get("mode") == "tie":
        head += ", tied contacts"
    if tm.get("mesh_cached"):
        head += ", mesh cached"
    head += ")"
    lines = [head]
    if stype == "modal":
        modes = summary.get("modes") or []
        lines.append("modes Hz: " + ", ".join(f"{m['n']}: {_g(m['freq'], 4)}" for m in modes)
                     + (f" ({summary['rigid_note']})" if summary.get("rigid_note") else ""))
        if summary.get("eff_mass_cumulative"):
            lines.append("effective mass captured x/y/z: " + "/".join(f"{c * 100:.0f}%" for c in summary["eff_mass_cumulative"])
                         + (" (low: more modes needed for loads in that direction)" if min(summary["eff_mass_cumulative"][:3]) < 0.6 else ""))
        jl = joints_line(summary)
        if jl:
            lines.append(jl)
        lines.append(f"mesh {mesh.get('element_size') and _g(mesh['element_size'], 2)} mm elements; frequencies assume rigid fixtures and "
                     f"{'bonded parts (free joints keep their free motion)' if jl else 'bonded joints'}")
        if detail:
            lines.append("bodies: " + ", ".join(f"{b['name']} ({b['material']})" for b in summary.get("bodies", [])))
        return "\n".join(lines)[:limit * (3 if detail else 1)]
    mv, md, rc = summary["max_vm"], summary["max_disp"], summary.get("reaction")
    row = f"max von Mises {_g(mv['value'])} MPa; max displacement {_g(md['value'])} mm"
    if rc:
        row += f"; reaction {_g(sum(x * x for x in rc['sum']) ** 0.5)} N vs applied {_g(sum(x * x for x in rc['applied']) ** 0.5)} N"
        if rc.get("error_pct") is not None:
            row += f" ({rc['error_pct']}% off{'' if rc['error_pct'] < 1 else ', CHECK fixtures/loads'})"
    lines.append(row)
    sf, w = summary.get("safety_factor"), summary.get("weakest") or {}
    wlabel = next((body_label(b) for b in bodies if b["id"] == w.get("body")), w.get("name", "?"))
    note = "approx, FDM anisotropic" if summary.get("printed") else "vs yield"
    lines.append(f"weakest {wlabel} ({w.get('material')}): safety factor {sf if sf is not None else 'n/a'} ({note}, strength "
                 f"{_g(summary['strength_mpa'])} MPa after knock-down)")
    hs = summary.get("hotspots") or []
    if hs:
        parts = []
        for i, h in enumerate(hs, 1):
            b = next((x for x in bodies if x["id"] == h["body"]), bodies[0])
            fc = f"face:{h['face']}" if h.get("face", -1) >= 0 else "face:?"
            parts.append(f"{i}) {_g(h['value'])} MPa {fc}{' ' + h['face_type'] if h.get('face_type') else ''} on {body_label(b)} "
                         f"at {h['point']} [{h['where']}]")
        lines.append("hotspots: " + "; ".join(parts))
    q = summary.get("quality") or {}
    jl = joints_line(summary)
    if jl:
        lines.append(jl)
    lines.append(f"quality: {_g(mesh.get('element_size') or 0, 2)} mm elements, {_k(mesh.get('elements', 0))} elem; {q.get('hint', '')}")
    if mesh.get("fallback"):
        lines.append("note: " + mesh["fallback"])
    if detail:
        for p in summary.get("bodies", []):
            b = next((x for x in bodies if x["id"] == p["id"]), bodies[0])
            lines.append(f"- {body_label(b)} {p['material']}: vm {_g(p['max_vm']['value'])} MPa"
                         f"{' at face:' + str(p['max_vm']['face']) if p['max_vm'].get('face') is not None else ''} "
                         f"{p['max_vm']['point']}, disp {_g(p['max_disp']['value'])} mm, SF {p['safety_factor']}")
    out = "\n".join(lines)
    if not detail and len(out) > limit:
        out = out[:limit - 3] + "..."
    return out
