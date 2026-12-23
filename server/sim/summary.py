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
    if stype == "vibration":
        return vibration_text(head, summary, snap, detail)
    lines = [head] + ["note: " + n for n in snap.get("notes") or []]
    if summary.get("spring_note"):
        lines.append("note: " + summary["spring_note"])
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


def weak_lines(s):
    """["stiffen: ...", "lighten: ..."] of a vibration summary."""
    ws = s.get("weak_spots")
    if not ws:
        return []
    parts = []
    for x in ws["strain"]:
        txt = f"{x['share'] * 100:.0f}% {x['label']}"
        if x["kind"] == "body" and x.get("face") is not None:
            txt += f" (face:{x['face']}, {_g(x['stress_mpa'])} MPa)"
        elif x["kind"] != "body":
            k = x["k"] if isinstance(x["k"], list) else [x["k"]]
            unit = "Nmm/rad" if x["what"] in ("rot", "drive_rot", "tilt") else "N/um"
            val = "/".join(_g(v if unit == "Nmm/rad" else v / 1000) for v in k)
            txt += f" ({val} {unit}{', ' + x['basis'] if x.get('basis') else ''})"
        parts.append(txt)
    return ["stiffen: " + "; ".join(parts), "lighten: " + "; ".join(f"{x['share'] * 100:.0f}% {x['label']}" for x in ws["kinetic"])]


GLUED = "touching parts count as glued; screwed joints are softer"
CHANGES = {"stiffness": "stiffness +20%", "mass": "mass +10%", "attached mass": "attached mass +10%"}


def effect_line(s, limit=420):
    """The predicted effects of small changes as one block, the most useful part or joint first; None for runs without them."""
    fx = s.get("effects")
    if not fx or not fx.get("items"):
        return None
    margin = fx["metric"] == "margin"
    on = f"effect on {'the margin of ' if margin else ''}{fx['output']}{' (highest peak)' if fx['metric'] == 'peak' else ''}: "
    useful = (lambda x: -x["effect"]) if margin else (lambda x: x["effect"])
    groups = {}
    for x in fx["items"]:
        groups.setdefault((x["kind"], x["id"]), []).append(x)
    if max(abs(x["effect"]) for x in fx["items"]) < 0.5:
        return on + "no single change of +20% stiffness or +10% mass moves it by more than 0.5"
    out = []
    for xs in sorted(groups.values(), key=lambda g: min(map(useful, g))):
        xs = sorted(xs, key=useful)
        txt = f"{xs[0]['label']} " + ", ".join(
            f"{CHANGES[x['change']]}: {round(x['effect'], 1) + 0:+.1f}{' points' if margin else '%'}" for x in xs)
        if out and len(on) + len(" | ".join([*out, txt])) > limit:
            break
        out.append(txt)
    return on + " | ".join(out)


def strained_line(s):
    """Where the most deforming energy sits: a face to thicken, or a joint / link / support."""
    ws = s.get("weak_spots")
    if not ws or not ws["strain"]:
        return None
    x = ws["strain"][0]
    if x["kind"] == "body":
        face = f" face:{x['face']} ({_g(x['stress_mpa'])} MPa)" if x.get("face") is not None else ""
        return f"most strained: {x['label']}{face}"
    k = x["k"] if isinstance(x["k"], list) else [x["k"]]
    unit = "Nmm/rad" if x["what"] in ("rot", "drive_rot", "tilt") else "N/um"
    val = "/".join(_g(v if unit == "Nmm/rad" else v / 1000) for v in k)
    return f"most strained: {x['label']} ({val} {unit}{', ' + x['basis'] if x.get('basis') else ''})"


def _xyz(v, sep):
    """x/y/z amplitudes; what is under 1% of the largest is 0."""
    return sep.join(f"{x:.2g}" if x >= 0.01 * max(v) else "0" for x in v)


def guess_line(s):
    """How the judged value moves when a guessed stiffness is lower or higher; None when nothing is guessed."""
    fx = s.get("effects") or {}
    cases = fx.get("guess")
    if not cases:
        return None
    v0, unit = fx["value"], "%" if fx["metric"] == "margin" else " um"
    top = max(cases, key=lambda x: abs(x["value"] - v0))
    lo, hi = min(x["value"] for x in cases), max(x["value"] for x in cases)
    if max(hi - v0, v0 - lo) < 0.05 * max(v0, 1e-9):
        return f"guessed stiffness 40% lower or 60% higher hardly moves {fx['output']} ({_g(lo)}-{_g(hi)}{unit})"
    return (f"depends on guessed stiffness: {fx['output']} {_g(v0)}{unit} becomes {_g(lo)}-{_g(hi)}{unit} with the guesses 40% lower or 60% higher; "
            f"most by {top['label']} {'lower' if top['factor'] < 1 else 'higher'} ({_g(top['value'])}{unit})")


def direction_line(s):
    """'tool moves mostly along x: 7.1 / 0.6 / 2 um (x/y/z); mode 2: inst:3 arm x, inst:2 column x'"""
    res = s.get("results") or []
    r = next((r for r in res if r["id"] == s.get("primary")), res[0] if res else None)
    if not r or not r.get("xyz_um"):
        return None
    v = r["xyz_um"]
    a, b = sorted(range(3), key=lambda i: -v[i])[:2]
    along = f"mostly along {'xyz'[a]}" if v[a] > 1.5 * v[b] else f"along {'xyz'[a]} and {'xyz'[b]}"
    out = f"{r['name']} moves {along}: {_xyz(v, ' / ')} um (x/y/z)"
    ws = s.get("weak_spots") or {}
    if ws.get("motion"):
        out += f"; mode {ws['mode']}: " + ", ".join(f"{x['label']} {x['axis']}" for x in ws["motion"])
    return out


def advice_lines(s):
    """What a reader needs to choose the next change. Runs from before the predicted effects: their weak spots."""
    if not s.get("effects"):
        return weak_lines(s)
    return [x for x in (s.get("regime_note"), effect_line(s), strained_line(s), direction_line(s)) if x]


def vibration_text(head, s, snap, detail=False, limit=1600):
    """Contract 20 section 6. The header, the locked-mate warning and the main result are never cut; further lines are added while
    they fit (detail: all of them)."""
    from .vibration import locked_line
    z = s.get("damping") or {}
    damp = f"{z['min'] * 100:.2g}" + (f"-{z['max'] * 100:.2g}" if f"{z['max'] * 100:.2g}" != f"{z['min'] * 100:.2g}" else "")
    head += f" {_g(s['range'][0])}-{_g(s['range'][1], 4)} Hz, damping {damp}% ({'given' if z.get('mode') == 'explicit' else 'estimate'})"
    res = s.get("results") or []
    first = next((r for r in res if r["id"] == s.get("primary")), res[0] if res else None)
    margins = [m for m in s.get("margins") or [] if m.get("margin_pct") is not None]

    def line(r):
        pk, out = r["peak"], f"{r['name']}: "
        if r.get("speeds"):
            w = max(r["speeds"], key=lambda x: x["amp_um"])
            out += f"{_g(w['amp_um'])} um at {w['rpm']:.0f} rpm ({_g(w['freq'], 4)} Hz), "
        if pk.get("edge"):
            out += f"highest {_g(pk['amp_um'])} um at {_g(pk['freq'], 4)} Hz, the end of the range"
        else:
            out += f"peak {_g(pk['amp_um'])} um at {_g(pk['freq'], 4)} Hz (mode {pk['mode']})"
        if pk.get("transmissibility") is not None:
            out += f", transmissibility {_g(pk['transmissibility'])}"
        if r is not first and r.get("xyz_um"):
            out += f", x/y/z {_xyz(r['xyz_um'], '/')} um"
        return out
    main = line(first) if first else "no points to watch"
    weak = min((m["weak"] for m in s.get("margins") or [] if m.get("weak")), key=lambda x: x["margin_pct"], default=None)
    if margins:
        m = min(margins, key=lambda x: x["margin_pct"])
        main += f"; {m['margin_pct']:.0f}% from {'the nearest excited ' if weak else ''}resonance ({_g(m['mode_freq'])} Hz)" \
            + (f" ({m['speed']})" if len(margins) > 1 else "") + (": TOO CLOSE" if m["too_close"] else "")
    if weak:
        main += f"; weak mode at {_g(weak['freq'])} Hz, {weak['margin_pct']:.0f}% away"
    must = [head, main]
    locked = locked_line((s.get("joints") or {}).get("mates"))
    if locked:
        must.append(locked)

    other = [w for w in s.get("warnings") or [] if "counts as locked" not in w]
    must += ["warning: " + w for w in other]                                   # warnings are never cut
    if any(not c.get("joint") for c in snap.get("contacts") or []):
        must.append("caveat: " + GLUED)
    if guess_line(s):
        must.append(guess_line(s))
    extra = advice_lines(s)
    st = s.get("stress") or {}
    if st:
        sf, at = st["safety_factor"], st.get("safety_factor_speed")
        if at is not None:                  # the running speed counts; the peak is only shown when it is clearly worse
            sf = f"{at} at running speed" + (f" ({sf} at the peak)" if sf is not None and sf < 0.9 * at else "")
        extra.append(f"stress: {_g(st['worst_speed']['value'])} MPa at worst speed, {_g(st['peak']['value'])} MPa at peak; safety "
                     f"factor {sf} (static strength, fatigue not checked)")
    extra += [line(r) for r in res if first is None or r["id"] != first["id"]]
    extra += ["note: " + n for n in snap.get("notes") or []]
    if s.get("spring_note"):
        extra.append("note: " + s["spring_note"])
    mass = s.get("mass") or {}
    n = len(s.get("estimates") or [])
    extra.append(f"mass {_g(mass.get('total_kg', 0))} kg; {n} estimated value{'' if n == 1 else 's'}")
    if detail:
        extra.append("modes Hz (* = this load excites it): " + ", ".join(f"{m['n']}: {_g(m['freq'], 4)}{'*' if m.get('excited') else ''}" for m in s.get("modes") or []))
        extra += ["estimate: " + e for e in s.get("estimates") or []]
        return "\n".join(must + extra)[:limit * 3]
    room = limit - len("\n".join(must))
    out = list(must)
    for x in extra:
        if len(x) + 1 <= room:
            out.append(x)
            room -= len(x) + 1
    return "\n".join(out)
