"""The `vibration` object of sim_setup (the CLI sends the same strings) -> the `vib` block of a study's config.

  {speeds: ["spindle 8000-12000 orders=1,2"], watch: ["tool=inst:5 face:9"], relative: ["tool-bed"], mass: ["inst:4 face:8 1.2kg"],
   base: "1g z", joints: ["7 trans=30000 rot=2e8 drive=8000 damping=0.03 basis=estimate"],
   links: ["inst:2 face:4 to inst:3 face:1 axial=9000"], damping: 0.02, range: "20-600", modes: 20,
   goal/parts/limits/static_study/max_rounds/min_gain_pct/user_ok: see improve.py}
A list that is given replaces that list (joints: per mate and per value); what is not given stays. Every error says what to write."""
import re

from .store import SimError

KEYS = ("speeds", "watch", "relative", "mass", "base", "joints", "links", "damping", "range", "modes",
        "goal", "parts", "limits", "static_study", "max_rounds", "min_gain_pct", "user_ok")
GOAL_KEYS = KEYS[10:]
NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def number(text, what, example):
    try:
        return float(text)
    except (TypeError, ValueError):
        raise SimError(f"{what}: {text!r} is not a number. Write e.g. {example}") from None


def as_list(v):
    return [] if v in (None, "", "none") else [v] if isinstance(v, str) else list(v)


def keyvals(text, keys, what, example, words=("name", "basis")):
    """'a b k=v k2=v w' -> ('a b', {k: v, k2: 'v w'}). Only the keys in `words` may take several words."""
    head, out, cur = [], {}, None
    for t in str(text).split():
        k, eq, v = t.partition("=")
        if eq:
            cur = k.lower()
            if cur not in keys:
                raise SimError(f"{what}: unknown setting {k!r}. Allowed: {', '.join(keys)}. Write e.g. {example}")
            out[cur] = v.strip("\"'")
        elif cur is None:
            head.append(t)
        elif cur in words:
            out[cur] = f"{out[cur]} {t}".strip("\"'")
        else:
            raise SimError(f"{what}: {t!r} after {cur}= is not understood. Write e.g. {example}")
    return " ".join(head), out


def stiffness(v):
    """'500N/mm', 500 or '500,500,2000' -> number or [x, y, z]."""
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"(?i)\s*n/mm$", "", str(v).strip().strip("[]"))
    xs = [number(x, "fixture stiffness", '"500N/mm" or "500,500,2000"') for x in s.split(",")]
    return xs if len(xs) > 1 else xs[0]


def speed(text):
    example = '"spindle 8000-12000" or "motor 1500 orders=1,2"'
    head, kv = keyvals(text, ("orders",), "speed", example)
    mm = re.fullmatch(rf"(?:(.*?)\s+)?({NUM})(?:\s*(?:-|\.\.)\s*({NUM}))?\s*(?:rpm)?", head, re.I)
    if not mm:
        raise SimError(f"speed {text!r}: write e.g. {example} (rpm)")
    out = {"name": mm.group(1), "min_rpm": float(mm.group(2)), "max_rpm": float(mm.group(3) or mm.group(2))}
    if "orders" in kv:
        out["orders"] = [number(x, "speed orders", "orders=1,2") for x in kv["orders"].split(",")]
    return out


def base(text):
    if text in (None, "", "none"):
        return None
    mm = re.fullmatch(rf"\s*({NUM})\s*(g|mm/s2|um)\s+(\S+)\s*", str(text), re.I)
    if not mm:
        raise SimError(f'base shaking {text!r}: write the value with its unit (g, mm/s2 or um) and the axis, e.g. "1g z" or "5um x"')
    axis = mm.group(3).lower()
    if "," in axis:
        axis = [number(x, "base axis", '"1g 0,1,1"') for x in axis.split(",")]
    return {"value": float(mm.group(1)), "unit": mm.group(2).lower(), "axis": axis}


def freq_range(text):
    if text in (None, "", "auto", "none"):
        return None, None
    mm = re.fullmatch(rf"\s*({NUM})\s*(?:-|\.\.)\s*({NUM})\s*(?:hz)?\s*", str(text), re.I)
    if not mm:
        raise SimError(f'range {text!r}: write the frequencies in Hz as "20-600", or "auto"')
    return float(mm.group(1)), float(mm.group(2))


def mass(text, target):
    """'inst:4 face:8 1.2kg [cog 10,0,50]' -> (body, face ids, kg, cog | None)"""
    example = '"inst:4 face:8 1.2kg" or "inst:4 face:8 300g cog 10,0,50"'
    s, cog = str(text), None
    mm = re.search(rf"\bcog\s*[= ]\s*({NUM}\s*,\s*{NUM}\s*,\s*{NUM})", s, re.I)
    if mm:
        cog = [float(x) for x in mm.group(1).split(",")]
        s = s[:mm.start()] + s[mm.end():]
    vals = re.findall(rf"(?<![:\w.,])({NUM})\s*(kg|g)\b", s)
    if len(vals) != 1:
        raise SimError(f"mass {text!r}: give one weight with kg or g. Write e.g. {example}")
    s = re.sub(rf"(?<![:\w.,]){re.escape(vals[0][0])}\s*{vals[0][1]}\b", " ", s)
    kg = float(vals[0][0]) / (1000 if vals[0][1] == "g" else 1)
    body, faces = target(s, "mass")
    return body, faces, kg, cog


def watch(items, target, old):
    """'name=target' -> outputs. An output keeps its id when its name stays, so relative pairs keep pointing at it."""
    ids = {o["name"]: o["id"] for o in old}
    used = {o["id"] for o in old}
    out, names = [], set()
    for text in as_list(items):
        name, eq, on = str(text).partition("=")
        name = name.strip()[:40]
        if not eq or not name or re.search(r"[:#]", name):
            raise SimError(f'watch {text!r}: give it a name, e.g. "tool=inst:5 face:9"')
        if name in names:
            raise SimError(f"watch: the name {name!r} is used twice")
        names.add(name)
        body, faces = target(on, f"watch {name}")
        oid = ids.get(name)
        if oid is None:
            oid = next(f"o{i}" for i in range(1, 99) if f"o{i}" not in used)
            used.add(oid)
        out.append({"id": oid, "name": name, "body": body, "face_ids": faces})
    return out


def relative(items, outputs):
    """'tool-bed' (two watched names) or 'gap=tool-bed' -> relative pairs."""
    names = [o["name"] for o in outputs]
    out = []
    for text in as_list(items):
        if isinstance(text, dict):
            out.append(text)
            continue
        name, eq, pair = str(text).partition("=")
        pair = (pair if eq else name).strip()
        hit = [(pair[:i].strip(), pair[i + 1:].strip()) for i, c in enumerate(pair) if c == "-"]
        hit = [(a, b) for a, b in hit if a in names and b in names and a != b]
        if len(hit) != 1:
            raise SimError(f'relative {text!r}: write "A-B" with two watched names ({", ".join(names) or "add watch first"}), '
                           'e.g. "tool-bed"')
        out.append({"name": name.strip() if eq else pair, "a": hit[0][0], "b": hit[0][1]})
    return out


def joints(items, mates, old):
    """'7 trans=30000 rot=2e8 drive=8000 damping=0.03 basis=estimate' (or '7 none') merged into the study's joints."""
    example = '"7 trans=30000 rot=2e8 drive=8000 basis=estimate"'
    out = {k: dict(v) for k, v in old.items()}
    touched = []
    for text in as_list(items):
        head, kv = keyvals(text, ("trans", "rot", "drive", "drive_rot", "damping", "basis"), "joint", example)
        mm = re.fullmatch(r"(?:mate\s*)?#?(\d+)(\s+none)?", head, re.I)
        if not mm:
            raise SimError(f"joint {text!r}: start with the mate id, e.g. {example}")
        mid = mm.group(1)
        if mid not in mates:
            raise SimError(f"joint: there is no mate {mid}. Mates: "
                           + (", ".join(f"{k} {v}" for k, v in mates.items()) or "none (add one, or use links)"))
        if mm.group(2):
            out.pop(mid, None)
            continue
        e = out.setdefault(mid, {})
        for k, v in kv.items():
            e[k] = v if k == "basis" else None if v in ("", "none", "rigid", "free") else number(v, f"joint {mid} {k}", example)
        touched.append(mid)
    return out, touched


def links(items, target):
    """'inst:2 face:4 to inst:3 face:1 axial=9000 [lateral= tilt= damping= name= basis= axis=x,y,z]', or 'spring=12 ...'."""
    example = '"inst:2 face:4 to inst:3 face:1 axial=9000 lateral=3000 basis=estimate" or "spring=12"'
    out = []
    for i, text in enumerate(as_list(items)):
        head, kv = keyvals(text, ("axial", "lateral", "tilt", "damping", "axis", "spring", "name", "basis"), "link", example)
        sides = re.split(r"(?:^|\s)to(?:\s|$)", head) if head else []
        if "spring" not in kv and len(sides) != 2 or head and len(sides) != 2:
            raise SimError(f"link {text!r}: write the two sides with 'to' between them, e.g. {example}")
        ln = {"id": f"l{i + 1}", "name": kv.get("name") or f"link {i + 1}", "basis": kv.get("basis", "")}
        for side, on in zip(("a", "b"), sides):
            body, faces = target(on, f"link {ln['name']} side {side}")
            ln[side] = {"body": body, "face_ids": faces}
        for k in ("axial", "lateral", "tilt", "damping", "spring"):
            if k in kv:
                ln[k] = number(kv[k], f"link {k}", example)
        if "axis" in kv:
            ln["axis"] = [number(x, "link axis", "axis=0,0,1") for x in kv["axis"].split(",")]
        if "spring" not in kv and "axial" not in kv:
            raise SimError(f"link {text!r}: give its stiffness as axial=N/mm, e.g. {example}")
        out.append(ln)
    return out
