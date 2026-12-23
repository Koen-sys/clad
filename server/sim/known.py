"""Which stiffness values are known and which are guesses (contract 20, user decision 2026-12-23: an improvement that only helps when a
guessed stiffness is right does not count).

A value is KNOWN only when the user gave it: their words in user_ok contain the number, or they typed it in the window. What an agent
writes as `basis` ("datasheet", "measured") is a claim: until the user gives the value it counts as a guess, and calling an existing
guess known is refused. Table sim_known: one row per value of one connection, with the user's words. It survives new baselines."""
import json
import re
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_known(project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE, key TEXT NOT NULL,
  text TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(project_id, key));
"""
GIVEN = "given by the user"
FREE = "a free direction"
RATE = "spring rate"
WORDS = ("estim", "guess", "assum", "unknown", "typical", "default", "approx")
TURNING = ("rot", "drive_rot", "tilt")
WHATS = {"fixed": ("x", "y", "z"), "joint": ("trans", "rot", "drive", "drive_rot"), "link": ("axial", "lateral", "tilt")}


def is_claim(basis):
    """The basis says where the value comes from, and not that it is an estimate."""
    b = str(basis or "").strip().lower()
    return bool(b) and not any(w in b for w in WORDS)


def is_guess(source):
    """source: what annotate() wrote."""
    return not (str(source or "").endswith(GIVEN) or source in (FREE, RATE))


def _stiffness(bc):
    s = bc["stiffness"]
    return dict(zip("xyz", s)) if isinstance(s, (list, tuple)) else {"all": s}


def items(cfg):
    """[{id, kind, name, values: {what: number}, basis}] of every connection with a stiffness in a study config."""
    label = {b["id"]: f"inst:{b['instance']}" if b.get("instance") is not None else f"part:{b['part']}" for b in cfg["bodies"]}
    out = [{"id": f"fixed:{label.get(bc['body'])}", "kind": "fixed", "ref": bc["id"], "name": f"support '{bc['name']}'", "values": _stiffness(bc),
            "basis": bc.get("basis")} for bc in cfg["bcs"] if bc["kind"] == "fixed" and bc.get("stiffness")]
    out += [{"id": f"joint:{mid}", "kind": "joint", "ref": str(mid), "name": f"mate {mid}", "basis": j.get("basis"),
             "values": {k: j[k] for k in WHATS["joint"] if j.get(k) is not None}} for mid, j in cfg["vib"]["joints"].items()]
    out += [{"id": f"link:{ln['name']}", "kind": "link", "ref": ln["id"], "name": f"link '{ln['name']}'", "basis": ln.get("basis"),
             "values": {k: ln[k] for k in WHATS["link"] if ln.get(k) is not None}} for ln in cfg["vib"]["links"]]
    return out


def _free(what, value, values):
    """A direction that is meant to slide: under 1 % of the connection's stiffest direction."""
    top = max([v for k, v in values.items() if k not in TURNING], default=0)
    return what not in TURNING and value < 0.01 * top


def _key(item, what, value):
    return f"{item['id']}|{'' if item['kind'] == 'fixed' else what}|{value:g}"


def numbers(text):
    """The numbers in the user's words, also as '40.000', '40,000', '40 000', '4e4' and in kN/mm or N/um (x 1000)."""
    text = re.sub(r"(?<=\d)[ .,'](?=\d{3}(?!\d))", "", str(text or ""))
    out = set()
    for m in re.finditer(r"(\d+(?:[.,]\d+)?(?:e[+]?\d+)?)\s*(kn/mm|n/(?:um|µm|μm))?", text.lower()):
        v = float(m.group(1).replace(",", "."))
        out.add(v * 1000 if m.group(2) else v)
    return out


def load(con, pid):
    return {r["key"]: {"text": r["text"], "created": r["created"]} for r in con.execute("SELECT * FROM sim_known WHERE project_id=?", (pid,))}


def confirm(con, pid, old, cfg, user_ok="", by_user=False):
    """Records what the user gave and refuses a guess that an agent calls known. -> True when user_ok gave at least one value.
    ValueError(text) for a relabelled guess."""
    have, said, used, wrong = load(con, pid), numbers(user_ok), False, []
    before = {}
    for x in items(old) if old else []:
        before.setdefault(x["id"], []).append(x)
    for x in items(cfg):
        if not is_claim(x["basis"]):
            continue
        same = [o for o in before.get(x["id"], []) if o["values"] == x["values"]]
        typed = by_user and not any(o["basis"] == x["basis"] for o in same)
        for what, v in x["values"].items():
            key = _key(x, what, v)
            if key in have or _free(what, v, x["values"]):
                continue
            given = any(abs(v - n) <= 1e-6 * v for n in said)
            if typed or given:
                have[key] = 1
                used |= given and not typed
                con.execute("INSERT OR REPLACE INTO sim_known(project_id, key, text, created) VALUES(?,?,?,?)",
                            (pid, key, "typed in the window" if typed else " ".join(str(user_ok).split())[:300], time.time()))
            elif not by_user and same and not any(is_claim(o["basis"]) for o in same):
                wrong.append(f"{x['name']} {what if what != 'all' else ''} {v:g}".replace("  ", " "))
    if wrong:
        raise ValueError("A guessed stiffness cannot be called known without the user, nothing was changed: " + "; ".join(wrong[:6])
                         + ". Ask the user for the value (datasheet or measurement) and send their own words with the number in it: "
                           'sim_setup vibration user_ok "the datasheet says 7000 N/mm" (CLI --user-ok "...").')
    return used


def source(have, x, what, value):
    """Where one value comes from, as shown everywhere."""
    if _free(what, value, x["values"]):
        return FREE
    basis = str(x["basis"] or "").replace(GIVEN, "").strip(" ,")
    if not is_claim(basis):
        return basis or "no source given: a guess"
    return f"{basis}, {GIVEN}" if _key(x, what, value) in have else f"{basis}, not confirmed by the user: counts as a guess"


def annotate(con, pid, cfg, bcs, joints, links):
    """Writes the sources into a run's snapshot: bcs[].basis, joints[].springs[].basis, links[].sources."""
    have = load(con, pid)
    by = {(x["kind"], x["ref"]): x for x in items(cfg)}
    for bc in bcs:
        if x := by.get(("fixed", bc["id"])) if bc.get("stiffness") else None:
            all_ = [source(have, x, w, v) for w, v in x["values"].items()]
            bc["basis"] = next((s for s in all_ if is_guess(s)), next((s for s in all_ if s != FREE), FREE))
    for j in joints:
        for s in j["springs"]:
            if x := by.get(("joint", str(s["mate"]))):
                s["basis"] = source(have, x, s["kind"], s["k"])
    for ln in links:
        x = by[("link", ln["id"])]
        rate = "axial" not in x["values"]                      # from the geometry of a spring part
        full = {"axial": ln["axial"], **x["values"]}
        x = {**x, "values": full}
        ln["sources"] = {"axial": RATE if rate else source(have, x, "axial", ln["axial"]),
                         "lateral": source(have, x, "lateral", ln["lateral"]) if ln["lateral_given"] else "not given, taken equal to axial: a guess",
                         "tilt": source(have, x, "tilt", ln["tilt"]) if ln["tilt"] else ""}


def overview(con, pid, cfg):
    """For the window and sim show: [{name, value: '40000 N/mm', source, state: known|guess, said}], the same value and source once."""
    have, out = load(con, pid), {}
    for x in items(cfg):
        for what, v in x["values"].items():
            s = source(have, x, what, v)
            if s == FREE:
                continue
            text = f"{v:g} {'N mm/rad' if what in TURNING else 'N/mm'}"
            said = (have.get(_key(x, what, v)) or {}).get("text") if s.endswith(GIVEN) else None
            row = out.setdefault((text, s, said), {"value": text, "source": s, "state": "guess" if is_guess(s) else "known", "said": said, "names": []})
            if x["name"] not in row["names"]:
                row["names"].append(x["name"])
    return [{**r, "names": r["names"][:3] + ([f"{len(r['names']) - 3} more"] if len(r["names"]) > 3 else [])} for r in out.values()]


def scaled(snap, groups, factor):
    """The snapshot with the stiffness of these connections (kind, id, what as in vibdeck's groups) times factor."""
    snap, which = json.loads(json.dumps(snap)), {(k, str(i), w) for k, i, w in groups}
    for bc in snap["bcs"]:
        if bc.get("stiffness") and ("support", str(bc["id"]), "stiffness") in which:
            s = bc["stiffness"]
            bc["stiffness"] = [v * factor for v in s] if isinstance(s, list) else s * factor
    for j in snap.get("joints") or []:
        for s in j["springs"]:
            if ("joint", str(s["mate"]), s["kind"]) in which:
                s["k"] *= factor
    for ln in snap["vib"]["links"]:
        for what in WHATS["link"]:
            if ("link", str(ln["id"]), what) in which:
                ln[what] *= factor
    return snap
