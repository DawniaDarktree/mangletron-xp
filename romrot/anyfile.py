"""ANY FILE IN. The raw bytes of anything (a PDF, a .blend, a ZIP, an app, another console's ROM) read as the wrong
thing on purpose: tile pictures, sound samples, a 15-bit texture, or 3D corners. The source file is only ever READ.

Each reader turns the bytes into an ordinary scratch picture / wav / obj inside a TemporaryDirectory (cleaned up on exit)
and hands it to an existing converter, so the cartridge that comes out is a normal one with named parts.
Options (all optional): skip = header bytes to leave out, stride = bytes between the ones that are used, width = picture width.
"""
import math
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image

SAY = ("Reading %s as %s on purpose: it isn't one, so what you see is its raw bytes misread. The original file is not touched.")
MAX_BYTES = 64 << 20


def read_bytes(path, skip=0, stride=1, width_bytes=1, limit=None):
    """Bytes of the file after `skip`, taking `width_bytes` out of every `stride` (stride 1 = every byte)."""
    p = Path(path)
    if not p.is_file():
        raise ValueError("%s is a folder or missing; give one file" % p)
    with open(p, "rb") as f:
        f.seek(max(0, int(skip or 0)))
        raw = f.read(MAX_BYTES)
    a = np.frombuffer(raw, np.uint8)
    stride = max(1, int(stride or 1))
    if stride > 1 or width_bytes > 1:
        n = len(a) // stride
        if n:
            a = a[:n * stride].reshape(n, stride)[:, :min(width_bytes, stride)].reshape(-1)
        else:
            a = a[:0]
    if limit:
        a = a[:limit]
    return a


def tile_pages(path, skip=0, stride=1, width=240, look="scope", pages=8):
    """-> list of (H, W, 3) uint8 pictures: each byte is one pixel, coloured by the look's 256-colour palette."""
    from .synesthesia import look_palette
    w = max(8, min(1024, int(width or 240)))
    h = 160
    a = read_bytes(path, skip, stride, 1, w * h * pages)
    if not len(a):
        raise ValueError("nothing left in %s after skipping %d bytes" % (path, skip or 0))
    pal = np.asarray(look_palette(look), np.uint8)
    out = []
    for i in range(0, len(a), w * h):
        page = np.zeros(w * h, np.uint8)
        chunk = a[i:i + w * h]
        page[:len(chunk)] = chunk
        out.append(pal[page].reshape(h, w, 3))
    return out


def texture_picture(path, skip=0, stride=1):
    """256x256 picture: every two bytes (little-endian) are one 15-bit PlayStation pixel, bit for bit."""
    a = read_bytes(path, skip, stride, 2, 256 * 256 * 2)
    a = a[:len(a) - len(a) % 2]
    if len(a) < 2:
        raise ValueError("not enough bytes for even one pixel")
    px = np.zeros(256 * 256, np.uint16)
    v = a.view("<u2")
    px[:len(v)] = v
    px = px.reshape(256, 256)
    rgb = np.stack([(px & 31) << 3, ((px >> 5) & 31) << 3, ((px >> 10) & 31) << 3], -1).astype(np.uint8)
    return rgb


def corners_obj(path, skip=0, stride=6, max_verts=1000):
    """OBJ text: every 6 bytes are x, y, z as signed 16-bit; faces are a strip (i, i+1, i+2)."""
    stride = max(6, int(stride or 6))
    a = read_bytes(path, skip, stride, 6, max_verts * 6)
    n = len(a) // 6
    if n < 3:
        raise ValueError("need at least 18 bytes (three corners) after skipping")
    v = a[:n * 6].view("<i2").reshape(n, 3) / 32768.0
    lines = ["v %.5f %.5f %.5f" % tuple(r) for r in v]
    lines += ["f %d %d %d" % (i + 1, i + 2, i + 3) for i in range(n - 2)]
    return "\n".join(lines) + "\n", n


def _with_scratch(fn):
    with tempfile.TemporaryDirectory(prefix="romrot-any-") as t:
        return fn(Path(t))


def build_tiles(src, out, o):
    pages = tile_pages(src[0], o.get("skip", 0), o.get("stride", 1), o.get("width", 240), o.get("look", "scope"))
    o["log"](SAY % (Path(src[0]).name, "tile pictures"))

    def go(t):
        files = []
        for i, pg in enumerate(pages):
            f = t / ("page%02d.png" % i)
            Image.fromarray(pg).save(f)
            files.append(f)
        if o.get("console") == "md":
            from .mdart import make_art_rom
            make_art_rom(files, out, o.get("seconds", 4.0), log=o["log"])
        else:
            from .gbatiles import TILES, make_tiles_rom
            make_tiles_rom([str(f) for f in files], str(out), o.get("seconds", 4.0), None, TILES)
    _with_scratch(go)


def build_sound(src, out, o):
    from .synesthesia import make
    rate = 18157
    secs = o.get("seconds") or 20
    a = read_bytes(src[0], o.get("skip", 0), o.get("stride", 1), 1, int(rate * secs))
    if len(a) < 64:
        raise ValueError("fewer than 64 bytes left: nothing to play")
    o["log"](SAY % (Path(src[0]).name, "sound samples"))

    def go(t):
        f = t / "bytes.wav"
        with wave.open(str(f), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(1)
            w.setframerate(rate)
            w.writeframes(a.tobytes())      # 8-bit WAV is unsigned: the file's own bytes, unchanged
        make([f], out, seconds=secs, log=o["log"])
    _with_scratch(go)


def build_texture(src, out, o):
    from .ps1mesh import make_mesh
    o["log"](SAY % (Path(src[0]).name, "a PlayStation texture"))

    def go(t):
        f = t / "tex.png"
        Image.fromarray(texture_picture(src[0], o.get("skip", 0), o.get("stride", 1))).save(f)
        make_mesh(None, out, texture=f, shape_name=o.get("shape", "torus"), path=o.get("path", "spin"), log=o["log"])
    _with_scratch(go)


def build_corners(src, out, o):
    from .ps1mesh import make_mesh
    obj, n = corners_obj(src[0], o.get("skip", 0), o.get("stride", 6))
    o["log"](SAY % (Path(src[0]).name, "%d 3D corners" % n))

    def go(t):
        f = t / "corners.obj"
        f.write_text(obj, encoding="utf-8")
        tex = o.get("texture")
        make_mesh(f, out, texture=tex, path=o.get("path", "spin"), log=o["log"])
    _with_scratch(go)
