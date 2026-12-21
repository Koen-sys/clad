"""Contract 10: images (snips, pasted screenshots) attached to comments. Same limits and checks as chat images."""
import base64
import binascii
import json
import uuid
from pathlib import Path

from fastapi import HTTPException

from . import designer


def migrate(con):
    """Additive and idempotent."""
    if "images" not in [r[1] for r in con.execute("PRAGMA table_info(comments)")]:
        con.execute("ALTER TABLE comments ADD COLUMN images TEXT")


def images_dir(pid):
    return designer._app().DATA / "projects" / str(pid) / "comment_images"


def names_of(row):
    try:
        names = json.loads(row["images"]) if row["images"] else []
    except (KeyError, IndexError, ValueError):
        return []
    return [n for n in names if designer._NAME_RE.match(n)]


def decode(urls):
    """data URLs -> [(bytes, mime, ext)]. Count, size and magic bytes are checked like chat images."""
    if len(urls) > designer.MAX_IMAGES:
        raise HTTPException(400, f"At most {designer.MAX_IMAGES} images per comment")
    out = []
    for u in urls:
        head, sep, b64 = (u or "").partition(",")
        if not sep or not head.startswith("data:") or ";base64" not in head:
            raise HTTPException(400, "Comment images must be base64 data URLs")
        if len(b64) > designer.MAX_IMAGE_BYTES * 4 // 3 + 16:
            raise HTTPException(413, f"Images can be at most {designer.MAX_IMAGE_BYTES // (1024 * 1024)} MB each")
        try:
            data = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "Comment image is not valid base64")
        if len(data) > designer.MAX_IMAGE_BYTES:
            raise HTTPException(413, f"Images can be at most {designer.MAX_IMAGE_BYTES // (1024 * 1024)} MB each")
        kind = designer.sniff_image(data)      # by the bytes, not by the MIME type in the data URL
        if not kind:
            raise HTTPException(400, "Only PNG, JPEG, WebP and GIF images are accepted")
        out.append((data, *kind))
    return out


def store(pid, items):
    d = images_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    names = []
    for data, _mime, ext in items:
        name = f"{uuid.uuid4().hex}.{ext}"
        (d / name).write_bytes(data)
        names.append(name)
    return names


def urls(cid, names):
    return [f"/api/comments/{cid}/images/{n}" for n in names]


def paths(pid, names):
    """Absolute paths (service access only, like snapshot_path)."""
    return [str(images_dir(pid) / n) for n in names]


def remove_files(pid, names):
    for n in names:
        if designer._NAME_RE.match(n):
            (images_dir(pid) / n).unlink(missing_ok=True)


def merge(pid, current, wanted):
    """PATCH: wanted = kept names/URLs plus new data URLs (in order) -> (new name list, removed names)."""
    if len(wanted) > designer.MAX_IMAGES:
        raise HTTPException(400, f"At most {designer.MAX_IMAGES} images per comment")
    kept, new = [], []
    for i, w in enumerate(wanted):
        if w.startswith("data:"):
            new.append((i, w))
            kept.append(None)
        else:
            name = w.rsplit("/", 1)[-1]
            if name not in current:
                raise HTTPException(400, "unknown image " + name)
            kept.append(name)
    items = decode([w for _, w in new])
    stored = store(pid, items)
    for (i, _), n in zip(new, stored):
        kept[i] = n
    return kept, [n for n in current if n not in kept]
