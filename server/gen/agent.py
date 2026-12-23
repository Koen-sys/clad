"""Generative design for Claude: one call sets a whole study up (`clad gen new|set` and POST .../gens/setup use it), and the
compact text of a run.

setup(m, project id, spec): spec = {study?, name?, part?, material?, fix: ["face:6,7"], cases: [{name, weight?, loads:
[{kind: force|pressure|torque|mass|weight, text}]}], keep: ["part:slug" | "face:3 4mm"], keepout: ["part:slug" |
"face:8 clearance 2 length 20"], fraction, mass_g, safety_factor, min_member, print_dir, quality}. Only what is given
changes; fix, cases, keep and keepout each replace all of their kind. Faces: face:6, face:6,7, comment:5, message:7,
resolved on the current version of the design part.
"""
import json
import re
import time

from fastapi import HTTPException

from .. import anchors
from ..sim import agent as sim_agent
from ..sim import materials
from . import store
from .runner import is_lost

BRIEF_LIMIT = 1200

AgentError = sim_agent.AgentError


# ---------------------------------------------------------------------- finding things
def find_study(con, pid, ref):
    rows = con.execute("SELECT * FROM gen_studies WHERE project_id=? ORDER BY id", (pid,)).fetchall()
    ref = str(ref or "").strip()
    listing = ", ".join(f"{r['id']}={r['name']}" for r in rows) or "none"
    hit = [r for r in rows if str(r["id"]) == ref] or [r for r in rows if r["name"].lower() == ref.lower()]
    if len(hit) != 1:
        raise AgentError(f"no unique generative study {ref!r}. Studies: {listing}")
    return hit[0]


class Faces:
    """Resolves the face words of one target text on the current version of the design part."""

    def __init__(self, m, con, p, part, version):
        self.m, self.con, self.p, self.part, self.version = m, con, p, part, version
        self.mesh = store.load_mesh(m, version)

    def _selection(self, kind, num):
        con, pid = self.con, self.p["id"]
        if kind == "comment":
            c = con.execute("SELECT * FROM comments WHERE id=? AND project_id=?", (num, pid)).fetchone()
            if not c:
                raise AgentError(f"no comment #{num} in this project")
            v = con.execute("SELECT * FROM versions WHERE id=?", (c["version_id"],)).fetchone()
            vid = v["id"]
            if v["part_id"] == self.part["id"] and vid != self.version["id"]:
                cj = self.m.comment_json(con, c, version_id=self.version["id"])
                if cj["match"] == "lost":
                    raise AgentError(f"comment #{num}: its geometry no longer exists")
                sels = cj["selections"]
                if cj["match"] != "not-yet":            # the server already re-matched it to this version
                    vid = self.version["id"]
                    v = self.version
            else:
                sels = json.loads(c["selections"])
        else:
            r = con.execute("SELECT * FROM messages WHERE id=? AND project_id=?", (num, pid)).fetchone()
            if not r:
                raise AgentError(f"no message #{num} in this project")
            sels, vid = json.loads(r["selections"]), r["version_id"]
            v = con.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone() if vid else None
        if not sels:
            raise AgentError(f"{kind} #{num} has no selection")
        if not v or v["part_id"] != self.part["id"]:
            raise AgentError(f"{kind} #{num} points at another part than the design part {self.part['slug']}")
        out = []
        for s in sels:
            if s.get("kind") not in ("face", "point"):
                raise AgentError(f"{kind} #{num} selects a {s.get('kind')}: supports and loads need faces")
            if vid != self.version["id"]:
                s, state = anchors.rematch(dict(s), self.mesh)
                if state in ("weak", "lost"):
                    raise AgentError(f"{kind} #{num}: its face no longer matches the geometry ({state})")
            out.append(int(s["id"]))
        return out

    def parse(self, tokens, what):
        """Takes the face words out of a token list. -> (face ids, the other tokens)"""
        ids, rest = [], []
        for t in tokens:
            tl = t.lower().strip(",")
            mm = re.fullmatch(r"(comment|message)[:#]#?(\d+)", tl)
            if mm:
                ids += self._selection(mm.group(1), int(mm.group(2)))
            elif tl.startswith(("face:", "faces:")):
                if not re.fullmatch(r"(faces?:\d+|\d+)(,(faces?:)?\d+)*", tl):
                    raise AgentError(f"{what}: cannot read {t!r}: use face:6 or face:6,7")
                ids += [int(x) for x in re.findall(r"\d+", tl)]
            else:
                rest.append(t)
        ids = sorted(set(ids))
        if not ids:
            raise AgentError(f"{what}: say which faces (face:N, face:N,M, comment:N)")
        n = len(self.mesh["faces"])
        if ids[-1] >= n:
            raise AgentError(f"{what}: face {ids[-1]} does not exist on {self.part['slug']} v{self.version['num']} (faces 0..{n - 1})")
        return ids, rest


# ---------------------------------------------------------------------- parsing loads and regions
NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _value(tokens, units, what):
    """The first token 'NUMBER[unit]' -> (number in the first unit, remaining tokens). units: {suffix: factor}; "" = bare."""
    for i, t in enumerate(tokens):
        mm = re.fullmatch(rf"({NUM})\s*([A-Za-z·.]*)", t)
        if mm and mm.group(2).lower() in units:
            return float(mm.group(1)) * units[mm.group(2).lower()], tokens[:i] + tokens[i + 1:]
    raise AgentError(f"{what}: give a value in {next(k for k in units if k)}")


def _xyz(text, what):
    try:
        v = [float(x) for x in re.split(r"[,\s]+", str(text).strip("[]() "))]
    except ValueError:
        v = []
    if len(v) != 3:
        raise AgentError(f"{what}: give three numbers x,y,z")
    return v


def _axis_direction(text, what):
    d = sim_agent.parse_direction(text)
    if d["mode"] != "vector":
        raise AgentError(f"{what}: give a direction like -Z or 0,1,0")
    return d["vec"]


def _keyword(tokens, word):
    """['a', word, 'v', 'b'] -> ('v', ['a', 'b'])"""
    low = [t.lower() for t in tokens]
    if word not in low:
        return None, tokens
    i = low.index(word)
    if i + 1 >= len(tokens):
        raise AgentError(f"{word!r} needs a value after it")
    return tokens[i + 1], tokens[:i] + tokens[i + 2:]


def parse_load(faces, kind, text):
    what = f"--{kind} {text!r}"
    toks = str(text or "").split()
    ld = {"kind": kind}
    if kind == "weight":
        ld["dir"] = _axis_direction(" ".join(toks) or "-z", what)
        return ld
    ld["face_ids"], toks = faces.parse(toks, what)
    ld["version_id"] = faces.version["id"]
    if kind == "force":
        ld["magnitude"], toks = _value(toks, {"": 1, "n": 1, "kn": 1000}, what)
        ld["dir"] = sim_agent.parse_direction(" ".join(toks) or "push")
        toks = []
    elif kind == "pressure":
        ld["magnitude"], toks = _value(toks, {"": 1, "mpa": 1, "kpa": 0.001, "bar": 0.1}, what)
    elif kind == "torque":
        ld["magnitude"], toks = _value(toks, {"": 1, "nm": 1, "n·m": 1, "n.m": 1, "nmm": 0.001}, what)
        axis, toks = _keyword(toks, "axis")
        ld["axis"] = {"mode": "auto"} if axis in (None, "auto") else \
            {"mode": "vector", "vec": _axis_direction(axis, what) if re.fullmatch(r"[-+]?[xyzXYZ]", axis) else _xyz(axis, what)}
    elif kind == "mass":
        at, toks = _keyword(toks, "at")
        if at is None:
            raise AgentError(f"{what}: say where the centre of gravity is: 'at x,y,z'")
        ld["point"] = _xyz(at, what)
        ld["kg"], toks = _value(toks, {"kg": 1, "g": 0.001}, what)
        if toks:
            ld["dir"], toks = _axis_direction(" ".join(toks), what), []
    if toks:
        raise AgentError(f"{what}: cannot read {' '.join(toks)!r}")
    return ld


def parse_region(m, con, faces, kind, text):
    what = f"--{kind} {text!r}"
    toks = str(text or "").split()
    if len(toks) == 1 and toks[0].lower().startswith("part:"):
        slug = toks[0][5:]
        part = m.part_row(con, faces.p, slug)
        return {"kind": kind, "source": "part", "part": part["slug"], "version": "latest", "name": f"{kind} {part['name']}"}
    ids, toks = faces.parse(toks, what)
    r = {"kind": kind, "source": "faces", "face_ids": ids, "version_id": faces.version["id"],
         "name": f"{kind} face {','.join(map(str, ids))}"}
    if kind == "keep":
        if toks:
            r["thickness"], toks = _value(toks, {"": 1, "mm": 1}, what)
    else:
        for word in ("clearance", "length"):
            v, toks = _keyword(toks, word)
            if v is not None:
                r[word], _ = _value([v], {"": 1, "mm": 1}, what)
    if toks:
        raise AgentError(f"{what}: cannot read {' '.join(toks)!r}")
    return r


# ---------------------------------------------------------------------- setup
def setup(m, pid, inp):
    """Create or update a whole study. -> (text, is_error). Never raises."""
    try:
        return _setup(m, pid, inp or {}), False
    except (AgentError, store.SimError) as ex:
        return str(ex), True
    except HTTPException as ex:
        return str(ex.detail), True
    except (TypeError, ValueError, KeyError, AttributeError) as ex:
        return f"the setup cannot be read: {type(ex).__name__}: {ex}", True


def _setup(m, pid, inp):
    known = {"study", "name", "part", "material", "fix", "cases", "keep", "keepout", "fraction", "mass_g", "safety_factor",
             "min_member", "print_dir", "quality"}
    unknown = sorted(set(inp) - known)
    if unknown:
        raise AgentError(f"unknown setup key {', '.join(unknown)}")
    with m.db() as con:
        p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        name = str(inp.get("name") or "").strip()[:80]
        row = None
        if inp.get("study"):
            row = find_study(con, pid, inp["study"])
        elif name:
            row = next((r for r in con.execute("SELECT * FROM gen_studies WHERE project_id=?", (pid,)).fetchall()
                        if r["name"].lower() == name.lower()), None)
        old = store.load_config(row["config"]) if row else None
        slug = inp.get("part") or (old and old["design"]["part"])
        if not slug:
            parts = m.part_rows(con, pid)
            if len(parts) != 1:
                raise AgentError("which part is the design space? --part SLUG (parts: " + ", ".join(x["slug"] for x in parts) + ")")
            slug = parts[0]["slug"]
        design = {"part": slug, "version": old["design"]["version"] if old and old["design"]["part"] == slug else "latest"}
        part, ver = store.resolve_body_version(m, con, p, design)
        design["part"] = part["slug"]
        faces = Faces(m, con, p, part, ver)
        cfg = {"design": design}

        def kept(items):
            return [{k: v for k, v in x.items() if k != "faces"} for x in items]

        if inp.get("fix") is not None:
            cfg["supports"] = []
            for i, text in enumerate(inp["fix"]):
                ids, rest = faces.parse(str(text).replace(",face", " face").split(), f"--fix {text!r}")
                if rest:
                    raise AgentError(f"--fix {text!r}: cannot read {' '.join(rest)!r}")
                cfg["supports"].append({"id": f"s{i + 1}", "name": f"Support {i + 1}", "face_ids": ids, "version_id": ver["id"]})
        elif old:
            cfg["supports"] = kept(old["supports"])
        if inp.get("cases") is not None:
            cfg["cases"], n = [], 0
            for i, c in enumerate(inp["cases"]):
                loads = []
                for ld in c.get("loads") or []:
                    n += 1
                    item = parse_load(faces, ld["kind"], ld.get("text"))
                    loads.append({**item, "id": f"l{n}", "name": f"{item['kind'].capitalize()} {n}"})
                weight = c.get("weight")
                cfg["cases"].append({"id": f"c{i + 1}", "name": c.get("name") or f"Load case {i + 1}",
                                     "weight": 1.0 if weight is None else weight, "loads": loads})
        elif old:
            cfg["cases"] = [{**c, "loads": kept(c["loads"])} for c in old["cases"]]
        regions = kept(old["regions"]) if old else []
        for key, kind in (("keep", "keep"), ("keepout", "keepout")):
            if inp.get(key) is not None:
                regions = [r for r in regions if r["kind"] != kind]
                start = 1
                used = {r["id"] for r in regions}
                for text in inp[key]:
                    while f"r{start}" in used:
                        start += 1
                    used.add(f"r{start}")
                    regions.append({**parse_region(m, con, faces, kind, text), "id": f"r{start}"})
        cfg["regions"] = regions
        st = {}
        if inp.get("material"):
            key = sim_agent._material_key(inp["material"])
            st["material"] = {"key": key, **({"knockdown": materials.KNOCKDOWN_DEFAULT} if materials.MATERIALS[key]["printed"] else {})}
        if inp.get("fraction") is not None and inp.get("mass_g") is not None:
            raise AgentError("give --fraction or --mass-target, not both")
        if inp.get("fraction") is not None:
            st["target"] = {"mode": "fraction", "fraction": inp["fraction"], "mass_g": None}
        if inp.get("mass_g") is not None:
            st["target"] = {"mode": "mass", "fraction": 0.3, "mass_g": inp["mass_g"]}
        for k in ("safety_factor", "min_member", "print_dir", "quality"):
            if inp.get(k) is not None:
                st[k] = inp[k]
        cfg["settings"] = st
        cfg = store.normalize(m, con, p, cfg, old=old)
        now = time.time()
        if row:
            con.execute("UPDATE gen_studies SET name=?, config=?, updated=? WHERE id=?",
                        (name or row["name"], json.dumps(cfg), now, row["id"]))
            sid = row["id"]
        else:
            sid = con.execute("INSERT INTO gen_studies(project_id, name, config, created, updated) VALUES(?,?,?,?,?)",
                              (pid, name or f"{part['name']} generative", json.dumps(cfg), now, now)).lastrowid
        row = con.execute("SELECT * FROM gen_studies WHERE id=?", (sid,)).fetchone()
        return describe(m, con, p, row, created=old is None)


def load_text(ld):
    d = ld.get("dir")
    if ld["kind"] == "force":
        how = d["mode"].replace("normal_in", "push").replace("normal_out", "pull") if d["mode"] != "vector" else _vec_text(d["vec"])
        return f"force {ld['magnitude']:g}N {how}"
    if ld["kind"] == "pressure":
        return f"pressure {ld['magnitude']:g}MPa"
    if ld["kind"] == "torque":
        ax = ld.get("axis") or {}
        return f"torque {ld['magnitude']:g}Nm" + (f" axis {_vec_text(ax['vec'])}" if ax.get("mode") == "vector" else "")
    if ld["kind"] == "mass":
        return f"mass {ld['kg']:g}kg at {','.join(f'{x:g}' for x in ld['point'])}"
    return f"own weight {_vec_text(d)}" + (f" x{ld['g']:g}g" if ld.get("g", 1) != 1 else "")


def _vec_text(v):
    big = [i for i in range(3) if abs(v[i]) > 1e-9]
    if len(big) == 1:
        return ("-" if v[big[0]] < 0 else "+") + "XYZ"[big[0]]
    return ",".join(f"{x:g}" for x in v)


def describe(m, con, p, row, created=False):
    """The compact answer of a setup: resolved faces, size estimate, problems."""
    s = store.study_json(m, con, p, row, full=False)
    cfg, info = s["config"], s["design_info"]
    mesh = None
    if info:
        mesh = store.load_mesh(m, con.execute("SELECT * FROM versions WHERE id=?", (info["version_id"],)).fetchone())

    def where(it):
        if it.get("source") == "part":
            return f"part:{it['part']}"
        out = []
        for fid in it.get("face_ids_now") or []:
            f = mesh["faces"][fid] if mesh else None
            out.append(f"face:{fid} {f['type'].lower()} {f['area']:.0f}mm2" if f else f"face:{fid}")
        return ", ".join(out) + (f" [{it['status']}]" if it.get("status") not in (None, "exact") else "")

    st = cfg["settings"]
    target = (f"{st['target']['mass_g']:g} g" if st["target"]["mode"] == "mass" else f"{st['target']['fraction']:.0%} of the volume")
    out = {"study": row["id"], "name": row["name"], "created": created,
           "design": f"{info['part']} v{info['version_num']}" if info else cfg["design"]["part"],
           "material": materials.resolve(st["material"])["name"],
           "regions": [f"{r['kind']} {where(r)}" + (f" {r['thickness']:g}mm" if "thickness" in r else "")
                       + (f" clearance {r['clearance']:g} length {r['length']:g}" if "clearance" in r else "") for r in cfg["regions"]],
           "supports": [f"{x['name']}: {where(x)}" for x in cfg["supports"]],
           "cases": [f"{c['name']} (weight {c['weight']:g}): " + ("; ".join(
               load_text(ld) + (f" on {where(ld)}" if ld["kind"] != "weight" else "") for ld in c["loads"]) or "no loads")
               for c in cfg["cases"]],
           "settings": f"target {target}, safety factor {st['safety_factor']:g}, {st['quality']} quality"
                       + (f", print {st['print_dir']}" if st["print_dir"] else "") + ("" if st["auto_adjust"] else ", no auto adjust")}
    est = s["estimate"]
    if est:
        out["size"] = (f"~{est['cells']} cells of {est['cell_mm']:.2f} mm, ~{est['memory_mb']} MB, "
                       f"smallest member {est['min_member_mm']:.2f} mm")
    out["problems"], out["warnings"] = s["problems"], s["warnings"]
    out["ready"] = not out["problems"]
    return json.dumps({k: v for k, v in out.items() if v not in (None, [], "")}, separators=(",", ":"))


# ---------------------------------------------------------------------- results
def results_text(m, pid, ref, run=None, detail=False):
    """The compact summary of the latest finished run (or run N). -> (text, is_error)"""
    try:
        with m.db() as con:
            row = find_study(con, pid, ref)
            q = "SELECT * FROM gen_runs WHERE study_id=? AND n=?" if run else \
                "SELECT * FROM gen_runs WHERE study_id=? AND kind='design' ORDER BY n DESC LIMIT 1"
            r = con.execute(q, (row["id"], run) if run else (row["id"],)).fetchone()
            if not r:
                return (f"study {row['id']} '{row['name']}': no run {run}" if run else
                        f"study {row['id']} '{row['name']}' has no runs yet"), True
            if r["status"] not in store.FINAL:
                return f"run {r['n']} of study {row['id']} is {r['status']}: ask again in a moment", False
            if r["status"] != "done":
                head = f"Study {row['id']} '{row['name']}' run {r['n']} {r['status']}: {r['error']}"
                done = None if run else con.execute("SELECT * FROM gen_runs WHERE study_id=? AND status='done' AND kind='design' "
                                                    "ORDER BY n DESC LIMIT 1", (row["id"],)).fetchone()
                if done:
                    head += "\nlast good run:\n" + compact(row, done, detail)
                return head[:BRIEF_LIMIT], True
            return compact(row, r, detail), False
    except AgentError as ex:
        return str(ex), True


def sf_text(sf):
    return "none (too thin to check)" if sf is None else sf


def compact(row, r, detail=False):
    s, snap = json.loads(r["summary"]), json.loads(r["snapshot"])
    d, st = snap["design"], snap["settings"]
    names = {c["id"]: c["name"] for c in s["cases"]}
    sf, v, took = s.get("safety_factor"), s.get("verify"), (s.get("timings") or {}).get("total_s", 0)
    head = f"Study {row['id']} '{row['name']}' run {r['n']} done ("
    head += (f"CHECK of re-modelled {v['part']} v{v['version_num']} with this study's supports and loads, {took:.0f} s)" if v else
             f"{d['part']} v{d['version_num']}, {st['quality']}, {s.get('cells')} cells of {s.get('cell_mm') or 0:.2f} mm, {took:.0f} s)")
    lines = [head,
             f"mass {s['mass_g']:g} g of {s.get('design_mass_g'):g} g design space ({s.get('saving_pct')}% saved), "
             f"volume {s['volume_mm3'] / 1000:.3g} cm3 ({s.get('material')})",
             f"safety factor {sf_text(sf)} (target {s['safety_target']:g}: {'met' if s['meets_target'] else 'NOT MET'}), worst case "
             f"'{names.get(s.get('worst_case'), '?')}', strength {s.get('strength_mpa'):g} MPa"]
    lines += [f"warning: {w}" for w in s.get("warnings") or [] if is_lost(w)]       # before anything the length limit may cut
    other = s.get("design_run")
    if v and other:
        dm = f"{(s['mass_g'] / other['mass_g'] - 1) * 100:+.0f}%" if other.get("mass_g") else "?"
        lines.append(f"design run {other['n']}: mass {other['mass_g']:g} g, safety factor {sf_text(other['safety_factor'])} -> this part: "
                     f"mass {s['mass_g']:g} g ({dm}), safety factor {sf_text(sf)}")
        c = s.get("comparison") or {}
        if c.get("recomputed"):
            lines.append(f"the two were reported by different methods ({other['method']} / {s.get('method')}); both by the {c['method']} "
                         f"check: design run safety factor {sf_text(c['design_run'])}, this part {sf_text(c['this'])}")
    elif v:
        lines.append("no finished design run to compare with")
    if s.get("full_design_safety_factor") is not None:
        lines.append(s.get("full_design_note") or f"full design space: safety factor {s['full_design_safety_factor']}")
    for c in s["cases"]:
        h = (c.get("hotspots") or [{}])[0]
        at = ",".join(f"{x:g}" for x in h.get("point", []))
        where = {"support": "at a support", "load": "at a load face", "surface": "on the open surface",
                 "inside": "inside the body", "inside, at a closed cavity": "inside, at a closed cavity"}.get(h.get("where"), "")
        if h.get("face") is not None:
            where += f" (design face:{h['face']})"
        lines.append(f"- {c['name']}: max {c['max_vm']['value']:.3g} MPa {where} [{at}], deflection {c['max_disp']['value']:.3g} mm, "
                     f"SF {sf_text(c['safety_factor'])}, reaction error {c['reaction']['error_pct']:g}%")
        if detail:
            for h in (c.get("hotspots") or [])[1:]:
                lines.append(f"    also {h['value']:.3g} MPa at [{','.join(f'{x:g}' for x in h['point'])}] ({h['where']})")
    if len(s.get("laps") or []) > 1:
        lines.append("laps: " + ", ".join(f"{x['lap']}: fraction {x['volume_fraction']:.2f} SF {sf_text(x['safety_factor'])}"
                                          for x in s["laps"]) + f"; kept lap {s['best_lap']}")
    lines.append(("APPROXIMATE (voxel check)" if s.get("approximate") else f"checked with {s.get('method')}")
                 + ("; FDM parts are anisotropic" if s.get("printed") else ""))
    cav = s.get("cavities") or {}
    if cav.get("count"):
        lines.append(f"warning: {cav['count']} closed cavit{'y' if cav['count'] == 1 else 'ies'} ({cav['volume_mm3']:g} mm3): "
                     "trapped powder/resin, supports cannot be removed")
    lines += [f"warning: {w}" for w in s.get("warnings") or []
              if w != s.get("full_design_note") and not is_lost(w)]
    lines += s.get("print_notes") or []
    if detail:
        lines += s.get("notes") or []
    return "\n".join(lines)[:BRIEF_LIMIT * (3 if detail else 1)]
