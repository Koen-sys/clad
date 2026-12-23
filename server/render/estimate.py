"""How long a render will take, from how fast this server's earlier renders were.

A render is sampling (pixels x samples per second), denoising (per pixel) and the rest: preparing the meshes, loading them
into the engine, tone mapping, writing. Every finished render stores what it measured (stats: sample_s, work, denoise_s,
denoise_px, triangles); the estimate takes the middle of the newest ones, and first values from a 4 core VM before that."""
import json
import math
import statistics

from . import store

RATE = 2.0e6             # pixel samples per second
DENOISE = 7e-7           # seconds per denoised pixel
HISTORY = 12


def passes(cfg, glass):
    """(work in pixel samples, denoised pixels) of a config, mirroring server/render/worker.py."""
    w, h, s = cfg["width"], cfg["height"], cfg["samples"]
    work, denoised = w * h * s, w * h
    if cfg["look"] == "transparent":
        small = max(w // 2, 32) * max(h // 2, 32)
        work += 2 * small * max(s * 2 // 3, 16)           # the two shadow passes
        denoised += 2 * small
        if glass:
            work += 2 * w * h * 16                        # the two coverage passes
    return work, denoised


def overhead(triangles, pixels):
    """Seconds outside sampling and denoising, on the reference VM."""
    return 1.0 + triangles * 1.2e-6 + pixels * 2e-7


def history(con):
    out = []
    for r in con.execute("SELECT config, stats FROM renders WHERE status='done' AND stats IS NOT NULL AND config NOT LIKE '%\"clip\"%' "
                         "ORDER BY finished DESC LIMIT ?", (HISTORY,)):
        try:
            st, cfg = json.loads(r["stats"]), json.loads(r["config"])
            nums = [st[k] for k in ("sample_s", "work", "denoise_s", "denoise_px", "seconds", "triangles")]
            nums += [cfg["width"], cfg["height"]]
            # a row that cannot be used (an older version, a damaged database) is left out as a whole
            if all(math.isfinite(v) and v >= 0 for v in nums) and st["sample_s"] > 0 and st["work"] > 0:
                out.append((cfg, st))
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return out


def seconds(con, cfg, triangles, glass):
    """-> (seconds, number of earlier renders it is based on)"""
    rows = history(con)
    big = [(c, s) for c, s in rows if s["work"] >= 5e6] or rows      # tiny images say little about speed
    rate = statistics.median(s["work"] / s["sample_s"] for _, s in big) if big else RATE
    per_px = [s["denoise_s"] / s["denoise_px"] for _, s in big if s["denoise_px"]]
    dn = statistics.median(per_px) if per_px else DENOISE
    scale = statistics.median(
        max(s["seconds"] - s["sample_s"] - s["denoise_s"], 0.1) / overhead(s["triangles"], c["width"] * c["height"])
        for c, s in rows) if rows else 1.0
    work, denoised = passes(cfg, glass)
    t = work / rate + denoised * dn + scale * overhead(triangles, cfg["width"] * cfg["height"])
    return round(t, 1), len(rows)


FRAME_EXTRA = 0.1        # seconds per clip frame besides sampling and denoising (measured, 20,000 to 2.5 M triangles)


def clip_seconds(con, cfg, triangles, rendered):
    """rendered: the different pictures (clip.different()). -> (seconds, earlier clips it is based on, rendered)"""
    c, px = cfg["clip"], cfg["width"] * cfg["height"]
    frames = c["frames"]
    extra, n = [], 0
    for r in con.execute("SELECT config, stats FROM renders WHERE status='done' AND kind='clip' ORDER BY finished DESC "
                         "LIMIT ?", (HISTORY,)):
        try:
            st, old = json.loads(r["stats"]), json.loads(r["config"])
            work = old["width"] * old["height"] * old["samples"] / RATE + old["width"] * old["height"] * DENOISE
            v = st["frame_s"] / (work + FRAME_EXTRA)
            if math.isfinite(v) and v > 0:
                extra.append(v)
                n += 1
        except (ValueError, KeyError, TypeError, ZeroDivisionError):
            continue
    frame = px * cfg["samples"] / RATE + px * DENOISE + FRAME_EXTRA
    if extra:
        frame *= statistics.median(extra)
    total = rendered * frame
    chunks = math.ceil(total / 60) or 1
    cutting = rendered * (0.1 + triangles * 1e-7) if c["type"] == "cut" else 0
    total += chunks * overhead(triangles, px) + overhead(triangles, px) + cutting + 2 + frames * px * 5e-8
    return round(total, 1), n, rendered


def scene_facts(con, p, cfg, materials):
    """(triangles, any glass) of what a config would render, without building anything."""
    from .. import assembly
    parts = con.execute("SELECT * FROM parts WHERE project_id=?", (p["id"],)).fetchall()
    rows = assembly.inst_rows(con, p["id"])
    if cfg["part"]:
        hit = next((x for x in parts if x["slug"] == cfg["part"] or str(x["id"]) == cfg["part"]), None)
        if hit is None:
            raise store.RenderError(f"no part {cfg['part']!r} in this project", 404)
        ids = [hit["id"]]
    elif rows:
        ids = [r["part_id"] for r in rows if r["visible"]]
    else:
        ids = [parts[0]["id"]] if len(parts) == 1 else []
    counts, total = {}, 0
    for i in ids:
        if i not in counts:
            v = assembly.version_dir(con, i)[0]
            try:
                counts[i] = int(json.loads(v["stats"])["triangles"]) if v else 0
            except (ValueError, KeyError, TypeError):
                counts[i] = 0
        total += counts[i]
    glass = {m["part_id"] for m in materials if m["preset"] == "glass"}
    return total, bool(glass.intersection(ids))
