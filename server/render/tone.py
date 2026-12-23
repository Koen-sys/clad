"""Linear float frames -> PNG: AgX (Troy Sobotka's matrices, the polynomial curve used by three.js) with a contrast power
and saturation calibrated, together with the light strengths in scene.py, against a Blender reference. Also runs as its own sandboxed stage (python -m server.render.tone JOBDIR), so the server never holds a big image.
Worked through in bands of rows: a 4K frame needs little memory beyond the image itself."""
import json
import os
import resource
import sys
from pathlib import Path

import numpy as np

POWER = 1.924
SATURATION = 1.05
BAND = 64
_IN = np.array([[.842479062253094, .0784335999999992, .0792237451477643],
                [.0423282422610123, .878468636469772, .0791661274605434],
                [.0423756549057051, .0784336, .879142973793104]], dtype=np.float32)
_OUT = np.linalg.inv(_IN.astype(np.float64)).astype(np.float32)


def agx(rgb):
    """(..., 3) linear scene colour -> (..., 3) display colour 0..1."""
    x = np.maximum(np.nan_to_num(np.asarray(rgb, dtype=np.float32), posinf=1e6, neginf=0), 0)
    c = np.clip((np.log2(np.maximum(x @ _IN.T, 1e-10)) + 12.47393) / (4.026069 + 12.47393), 0, 1)
    c = ((((((15.5 * c - 40.14) * c + 31.96) * c - 6.868) * c + .4298) * c + .1191) * c - .00232)
    c = np.clip(c, 0, 1) ** POWER
    luma = c @ np.array([.2126, .7152, .0722], dtype=np.float32)
    c = luma[..., None] + SATURATION * (c - luma[..., None])
    return np.clip(c @ _OUT.T, 0, 1)


def to_image(frame, shadow=None):
    """(H, W, 3|4) linear -> uint8 array of the same shape. RGB: tone mapped. RGBA: `frame` is colour over black plus the
    coverage; `shadow` (any size, 1 = lit) is laid under it as black with alpha."""
    H, W = frame.shape[:2]
    out = np.empty(frame.shape, dtype=np.uint8)
    dark = None
    if shadow is not None:
        from PIL import Image
        s = np.asarray(Image.fromarray(np.asarray(shadow, dtype=np.float32)).resize((W, H), Image.BILINEAR))
        # as seen over a light page (images are mixed in display space); the first 3 % is noise
        dark = np.clip((1 - np.clip(s, 0, 1) ** (1 / 2.2) - 0.03) / 0.97, 0, 1).astype(np.float32)
    for y in range(0, H, BAND):
        part = np.asarray(frame[y:y + BAND])
        if frame.shape[2] == 3:
            out[y:y + BAND] = agx(part) * 255 + .5
            continue
        cover = np.clip(np.nan_to_num(part[..., 3]), 0, 1)
        col = agx(part[..., :3] / np.maximum(cover, 1e-4)[..., None])
        a = cover if dark is None else cover + (1 - cover) * dark[y:y + BAND]
        col = col * (cover / np.maximum(a, 1e-6))[..., None]
        col[a <= 1 / 512] = 0
        out[y:y + BAND, :, :3] = col * 255 + .5
        out[y:y + BAND, :, 3] = a * 255 + .5
    return out


def main():
    from PIL import Image
    root = Path(sys.argv[1])
    job = json.loads((root / "job.json").read_text())
    for n in range(len(job["frames"])):
        src = root / f"frame_{n:04d}.npy"
        if job.get("clip") and not src.is_file():         # a clip is made in chunks
            continue
        sh = root / f"frame_{n:04d}_shadow.npy"
        img = to_image(np.load(src, mmap_mode="r", allow_pickle=False),
                       np.load(sh, allow_pickle=False) if sh.is_file() else None)
        out = root / (f"frame_{n:04d}.png" if job.get("clip") else "render.png")
        tmp = Path(str(out) + ".tmp")
        with open(tmp, "wb") as f:                       # atomic, like the worker's files
            Image.fromarray(img).save(f, format="PNG", compress_level=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
        src.unlink()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as ex:
        print(f"ERROR: writing the image failed: {type(ex).__name__}: {str(ex)[:300]}", flush=True)
        code = 1
    print(f"PEAK {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}", flush=True)
    sys.stdout.flush()
    os._exit(code)
