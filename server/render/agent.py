"""Renders for Claude: compact text of a render, and setting a part's material (the routes and `clad render` use it).
Designer and MCP tools (render_create, render_get) are a later step."""
from . import scene, store
from .store import RenderError


def brief(r):
    """One line about a render_json dict."""
    cfg = r["config"]
    what = cfg["part"] if cfg["target"] == "part" else "assembly"
    v = cfg["view"]
    view = v.get("name") or ("viewer camera" if "camera" in v else f"{v['az']:g},{v['el']:g}")
    text = f"render {r['id']}: {r['status']} {what} {cfg['width']}x{cfg['height']} {cfg['look']} {view}"
    c = cfg.get("clip")
    if c:
        text += f" {c['type']} clip {c['seconds']:g} s {c['format']}"
    if cfg["explode"]:
        text += f" explode {cfg['explode']:g}"
    st = r.get("stats")
    if st:
        text += f", {st['seconds']:g} s"
    if r.get("error") and r["status"] == "failed":
        text += f" ({r['error']})"
    return text


def set_material(con, p, part_ref, preset, color):
    """preset None/"auto" and color None remove the choice. -> the part's material entry. Raises RenderError."""
    parts = con.execute("SELECT * FROM parts WHERE project_id=? ORDER BY idx, id", (p["id"],)).fetchall()
    part = next((x for x in parts if x["slug"] == part_ref or str(x["id"]) == str(part_ref)), None)
    if part is None:
        raise RenderError(f"no part {part_ref!r} in this project. Parts: " + (", ".join(x["slug"] for x in parts) or "none"), 404)
    preset = None if preset in (None, "", "auto") else str(preset).strip().lower().replace(" ", "_").replace("-", "_")
    if preset == "aluminum":
        preset = "aluminium"
    if preset is not None and preset not in store.PRESETS:
        raise RenderError(f"no material {preset!r}. Presets: {', '.join(store.PRESETS)}, or auto")
    color = None if color in (None, "") else store.parse_color(color)
    if preset is None and color is None:
        con.execute("DELETE FROM render_materials WHERE part_id=?", (part["id"],))
    else:
        con.execute("INSERT INTO render_materials(part_id, preset, color) VALUES(?,?,?) "
                    "ON CONFLICT(part_id) DO UPDATE SET preset=excluded.preset, color=excluded.color",
                    (part["id"], preset, color))
    return next(x for x in scene.part_materials(con, p) if x["part_id"] == part["id"])
