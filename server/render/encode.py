"""Frames -> MP4 or GIF. MP4: the ffmpeg of the package imageio-ffmpeg (a separate program) through the sandbox. GIF: this
module as its own sandboxed stage (python -m server.render.encode JOBDIR): encode.json {fps, frames, width} -> clip.gif."""
import importlib.util
import json
import os
import resource
import struct
import sys
from pathlib import Path

INSTALL = "uv pip install --python .venv/bin/python imageio-ffmpeg"


def ffmpeg():
    """(path of the program, message); path None when it is not there."""
    try:
        if importlib.util.find_spec("imageio_ffmpeg") is None:
            raise ImportError
        import imageio_ffmpeg
        exe = os.path.realpath(imageio_ffmpeg.get_ffmpeg_exe())
        if not os.access(exe, os.X_OK):
            raise ImportError
    except (ImportError, RuntimeError, OSError, ValueError):
        return None, ("MP4 clips need ffmpeg from the package imageio-ffmpeg, which is not installed. Install it with: "
                      f"{INSTALL} (GIF clips and still images work without it)")
    return exe, "ffmpeg"


def mp4_command(exe, fps, threads):
    """Runs in the job dir, on seq_0000.png ...; writes clip.mp4.tmp."""
    return [exe, "-hide_banner", "-nostdin", "-y", "-framerate", str(fps), "-start_number", "0", "-i", "seq_%04d.png",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "animation", "-pix_fmt", "yuv420p",
            "-threads", str(threads), "-movflags", "+faststart", "-f", "mp4", "clip.mp4.tmp"]


def check_mp4(path, limit=1 << 30):
    """None when the file is a whole MP4 with its index in front, else what is wrong."""
    try:
        if path.is_symlink() or not path.is_file() or not 100 < path.stat().st_size <= limit:
            return "the video is missing"
        size, pos, boxes = path.stat().st_size, 0, []
        with open(path, "rb") as f:
            while pos < size and len(boxes) < 64:
                f.seek(pos)
                head = f.read(16)
                n, name = struct.unpack(">I4s", head[:8])
                if n == 1:
                    n = struct.unpack(">Q", head[8:16])[0]
                if n < 8:
                    return "the video is not whole"
                boxes.append(name)
                pos += n
    except (OSError, struct.error):
        return "the video is not whole"
    if pos != size or boxes[:1] != [b"ftyp"] or b"moov" not in boxes or b"mdat" not in boxes \
            or boxes.index(b"moov") > boxes.index(b"mdat"):
        return "the video is not whole"
    return None


def check_gif(path, limit=1 << 29):
    try:
        if path.is_symlink() or not path.is_file() or not 20 < path.stat().st_size <= limit:
            return "the GIF is missing"
        with open(path, "rb") as f:
            head = f.read(6)
            f.seek(-1, 2)
            tail = f.read()
    except OSError:
        return "the GIF is not whole"
    return None if head == b"GIF89a" and tail == b";" else "the GIF is not whole"


def gif(root):
    """One palette for all frames and an ordered (fixed pattern) dither: still areas stay still."""
    import numpy as np
    from PIL import Image
    cfg = json.loads((root / "encode.json").read_text())
    n, fps = cfg["frames"], cfg["fps"]

    def load(k):
        return Image.open(root / f"seq_{k:04d}.png").convert("RGB")
    sample = [load(k) for k in range(0, n, max(1, n // 8))]
    sheet = Image.new("RGB", (sample[0].width, sample[0].height * len(sample)))
    for k, im in enumerate(sample):
        sheet.paste(im, (0, k * im.height))
    palette = sheet.quantize(colors=256, method=Image.MEDIANCUT)
    del sheet, sample
    bayer = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=np.float32) / 16 - 0.47
    frames, noise = [], None
    for k in range(n):
        a = np.asarray(load(k), dtype=np.float32)
        if noise is None:
            h, w = a.shape[:2]
            noise = np.tile(bayer, (h // 4 + 1, w // 4 + 1))[:h, :w, None] * 6
        frames.append(Image.fromarray(np.clip(a + noise + .5, 0, 255).astype(np.uint8))
                      .quantize(palette=palette, dither=Image.Dither.NONE))
    # GIF times are whole hundredths of a second: spread them so that the clip keeps its length
    ends = [round((k + 1) * 100 / fps) for k in range(n)]
    times = [10 * (e - s) for s, e in zip([0] + ends, ends)]
    tmp = root / "clip.gif.tmp"
    frames[0].save(tmp, format="GIF", save_all=True, append_images=frames[1:], duration=times, loop=0, optimize=False,
                   disposal=1)
    os.replace(tmp, root / "clip.gif")


if __name__ == "__main__":
    try:
        gif(Path(sys.argv[1]))
        code = 0
    except BaseException as ex:
        print(f"ERROR: writing the GIF failed: {type(ex).__name__}: {str(ex)[:300]}", flush=True)
        code = 1
    print(f"PEAK {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}", flush=True)
    sys.stdout.flush()
    os._exit(code)
