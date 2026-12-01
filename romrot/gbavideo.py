"""`romrot gba-video`: turn a video into a real Game Boy Advance ROM (up to 32 MB) that plays it.

Bitmap video, every frame stored whole and uncompressed (so a corrupted byte is a corrupted pixel):
- mode 4 (default): 240x160, a 256-colour 15-bit palette per frame (or one for the clip), 38.9 KB/frame.
- mode 5: 160x128 direct 15-bit colour, stretched to 240x160 by the BG2 affine matrix, 40 KB/frame.
The prebuilt player (source: romrot/gba/player.c) double-buffers the two bitmap pages
and flips at VBlank, so frames never tear. ROM layout: player at 0x0-0x1FFF, clip header at 0x2000,
frames from 0x2100. Deterministic: fixed ffmpeg filters and Pillow median-cut, no randomness."""
from . import platform
import json
import shutil
import struct
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from .formats import _fix_gba
from .players import gba_player

SCREEN_W, SCREEN_H = 240, 160
GBA_FPS = 16777216 / 280896  # 59.7275
MAX_ROM = 32 << 20
PLAYER_MAX, HEADER_AT, DATA_AT = 0x2000, 0x2000, 0x2100
MAGIC = b"RVID"
MODES = {4: (240, 160), 5: (160, 128)}
PA, PD = 171, 205  # mode 5 stretch: 160/240 and 128/160 in 8.8 fixed point


def plan(fps):
    v = max(1, int(round(GBA_FPS / fps)))
    return v, GBA_FPS / v


def frame_size(mode):
    w, h = MODES[mode]
    return (512 + w * h) if mode == 4 else w * h * 2


def max_frames(mode):
    return (MAX_ROM - DATA_AT) // frame_size(mode)


# ---------------------------------------------------------------- video in
def read_video(path, fps, mode, seconds=None, start=0.0):
    """ffmpeg -> list of (h, w, 3) uint8 frames in the mode's stored size, centre-cropped to the 3:2 screen.
    Mode 5 frames are squashed to 160x128 so the hardware stretch shows them at the right shape."""
    ff = platform.which_ffmpeg()
    if not ff:
        raise RuntimeError(platform.ffmpeg_missing_message())
    w, h = MODES[mode]
    cmd = [ff, "-v", "error", "-nostdin"]
    if seconds:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-ss", str(start), "-i", str(path)]
    if seconds:
        cmd += ["-t", str(seconds)]
    vf = "fps=%.6f,scale=%d:%d:force_original_aspect_ratio=increase:flags=area,crop=%d:%d" % (
        fps, SCREEN_W, SCREEN_H, SCREEN_W, SCREEN_H)
    if mode == 5:
        vf += ",scale=%d:%d:flags=area" % (w, h)
    cmd += ["-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)
    if not len(frames):
        raise ValueError("no frames decoded from %s" % path)
    return list(frames)


# ---------------------------------------------------------------- colour
def to5(rgb):
    return np.asarray(rgb, np.uint8) >> 3


def from5(c):
    c = np.asarray(c, np.uint16)
    return ((c << 3) | (c >> 2)).astype(np.uint8)


def pack15(c5):
    c5 = np.asarray(c5, np.uint16)
    return (c5[..., 0] | (c5[..., 1] << 5) | (c5[..., 2] << 10)).astype("<u2")


def unpack15(v):
    v = np.asarray(v, np.uint16)
    return np.stack([v & 31, (v >> 5) & 31, (v >> 10) & 31], -1).astype(np.uint8)


_DITHER = {"none": Image.Dither.NONE, "fs": Image.Dither.FLOYDSTEINBERG}


def clip_palette(frames):
    """One 256-colour palette image for the whole clip, from up to 24 sampled frames (snapped to 15-bit first)."""
    pick = frames[::max(1, len(frames) // 24)]
    strip = np.concatenate([from5(to5(f)) for f in pick], 0)
    return Image.fromarray(strip).quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)


def quantize4(rgb, dither="none", palimg=None):
    """Mode 4 frame -> (palette (256, 3) 5-bit, indices (160, 240) uint8)."""
    img = Image.fromarray(from5(to5(rgb)))
    if palimg is None:
        palimg = img.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    q = img.quantize(palette=palimg, dither=_DITHER[dither])
    pal = np.zeros((256, 3), np.uint8)
    p = np.array(q.getpalette()[:768], np.uint8).reshape(-1, 3)
    pal[:len(p)] = to5(p)
    return pal, np.array(q, np.uint8)


# ---------------------------------------------------------------- encode / decode
def encode_frame(rgb, mode, dither="none", palimg=None):
    """Frame bytes as stored in ROM. Mode 4: 512-byte palette + 8-bit pixels. Mode 5: 15-bit pixels."""
    if mode == 4:
        pal, idx = quantize4(rgb, dither, palimg)
        return pack15(pal).tobytes() + idx.tobytes()
    return pack15(to5(rgb)).tobytes()


def decode_frame(blob, mode):
    """What the GBA screen shows for one stored frame: (160, 240, 3) uint8 of 5-bit channel values (0-31)."""
    b = np.frombuffer(blob, np.uint8)
    w, h = MODES[mode]
    if mode == 4:
        pal = unpack15(np.frombuffer(b[:512].tobytes(), "<u2"))
        return pal[b[512:512 + w * h].reshape(h, w)]
    img = unpack15(np.frombuffer(b[:w * h * 2].tobytes(), "<u2").reshape(h, w))
    ys = (np.arange(SCREEN_H) * PD) >> 8  # affine BG2, nearest texel, as the PPU samples it
    xs = (np.arange(SCREEN_W) * PA) >> 8
    return img[ys][:, xs]


# ---------------------------------------------------------------- ROM
def build_player(source="player.c"):
    """Load our verified player bytes (<= 8 KB), without a runtime compiler."""
    return gba_player(source)


def build_rom(blobs, mode, vblanks, title="ROMROTVIDEO"):
    """GBA ROM bytes + layout dict."""
    fsz = frame_size(mode)
    if len(blobs) > max_frames(mode):
        raise ValueError("%d frames do not fit 32 MB (mode %d holds %d frames). Use fewer --seconds, lower --fps, or the other --mode."
                         % (len(blobs), mode, max_frames(mode)))
    w, h = MODES[mode]
    rom = bytearray(DATA_AT + fsz * len(blobs))
    rom[:PLAYER_MAX] = build_player().ljust(PLAYER_MAX, b"\0")
    rom[0xA0:0xAC] = title.encode("ascii")[:12].ljust(12, b"\0")
    rom[0xAC:0xB0] = b"RVID"
    rom[0xB0:0xB2] = b"00"
    rom[0xB2] = 0x96
    pb = 512 if mode == 4 else 0
    struct.pack_into("<4s8I", rom, HEADER_AT, MAGIC, mode, len(blobs), fsz, vblanks, pb, w * h * (1 if mode == 4 else 2), PA, PD)
    offsets = []
    for i, blob in enumerate(blobs):
        off = DATA_AT + i * fsz
        rom[off:off + fsz] = blob
        offsets.append(off)
    _fix_gba(rom)
    return bytes(rom), dict(frame_size=fsz, frame_offsets=offsets, palette_bytes=pb, header_at=HEADER_AT, data_at=DATA_AT)


def make_video_rom(video, out, fps=15.0, mode=4, seconds=None, start=0.0, dither="none", palette="frame",
                   previews=None, log=None):
    if mode not in MODES:
        raise ValueError("--mode must be 4 or 5")
    if mode == 5 and (dither != "none" or palette != "frame"):
        raise ValueError("--dither/--palette apply to mode 4 only (mode 5 is direct 15-bit colour)")
    vblanks, real_fps = plan(fps)
    frames = read_video(video, real_fps, mode, seconds, start)
    if len(frames) > max_frames(mode):
        raise ValueError("%d frames do not fit 32 MB (mode %d at %.1f fps holds %.1f s). Use --seconds, lower --fps, or the other --mode."
                         % (len(frames), mode, real_fps, max_frames(mode) / real_fps))
    palimg = clip_palette(frames) if mode == 4 and palette == "clip" else None
    blobs = []
    for i, f in enumerate(frames):
        blobs.append(encode_frame(f, mode, dither, palimg))
        if log and i % 50 == 0:
            log("frame %d/%d" % (i, len(frames)))
    rom, lay = build_rom(blobs, mode, vblanks)
    out = Path(out)
    out.write_bytes(rom)
    w, h = MODES[mode]
    meta = dict(source=str(video), mode=mode, width=w, height=h, fps=real_fps, vblanks_per_frame=vblanks, frames=len(blobs),
                dither=dither, palette=palette if mode == 4 else "direct", seconds=seconds, start=start, rom_bytes=len(rom), **lay)
    from .hood import with_regions
    meta = with_regions(meta)
    out.with_name(out.name + ".map.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if previews:
        from .frames import write_mp4
        write_mp4([from5(decode_frame(b, mode)) for b in blobs], previews, fps=real_fps, scale=3)
    return blobs, meta


# ---------------------------------------------------------------- checking playback
def stored_frames(rom, meta):
    """Decode every frame stored in a gba-video ROM (5-bit channels, what the screen should show)."""
    fsz, mode = meta["frame_size"], meta["mode"]
    return [decode_frame(rom[o:o + fsz], mode) for o in meta["frame_offsets"]]


def playback_indices(captured, expected):
    """For each captured mgba frame: index of the stored frame it equals (compared at 5 bits per channel),
    -1 if blank (one flat colour, e.g. the white forced-blank start-up frames), None if neither."""
    keyed = {}
    for i, e in enumerate(expected):
        keyed.setdefault(np.ascontiguousarray(e).tobytes(), i)
    return [keyed.get(np.ascontiguousarray(f >> 3).tobytes(), -1 if (f == f[0, 0]).all() else None) for f in captured]
