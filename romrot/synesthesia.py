"""SYNESTHESIA (sound <-> picture, GBA): one block of bytes in the cartridge is shown as pixels AND played as
sound by the console, so damage to it is seen and heard at once.

    python3 -m romrot synesthesia song.wav --out song.gba            # a sound you can see
    python3 -m romrot synesthesia art.png more.png --out hum.gba     # pictures you can hear
    python3 -m romrot synesthesia clip.mp4 --out clip.gba            # video that sings its own frames

Three ways in, one player (romrot/gba/synesthesia.c):

    sound    Any audio file becomes 8-bit samples. The screen shows the next two seconds of them as a scrolling
             picture: one sample = one pixel, loudness = colour, the row at the top is what you hear now.
    picture  Stills are reduced to one shared 256-colour palette sorted dark to bright, so a pixel's byte IS its
             brightness. Each picture is held while the console plays its bytes as a waveform (about 2 s).
    video    Frames play at video speed; every refresh the sound jumps to the frame on screen and a playhead
             scans down it, so the buzz follows the moving image.

Real hardware path: mode 4 bitmap copied by DMA 3, Direct Sound A fed by DMA 1 from the same ROM bytes, timer 0
as the sample clock. Sample rates are the ones that give a whole number of samples per screen refresh, so sound
and picture never drift. Regions for --region: samples (the shared bytes), palette, header.
"""
from . import platform
import json
import shutil
import struct
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .formats import _fix_gba
from .players import gba_player

W, H = 240, 160
PAGE = W * H
CYCLES_PER_REFRESH = 280896
CPU_HZ = 16777216
HEADER_AT, PAL_AT, DATA_AT = 0x2000, 0x2100, 0x2400
MAGIC = b"RSYN"
MAX_ROM = 32 << 20
# bytes of sound per refresh -> exact sample rate (cycles per sample = 280896 / n is whole for each of these)
RATES = {n: CPU_HZ * n / CYCLES_PER_REFRESH for n in (176, 224, 266, 304, 352, 448, 532)}   # 10.5 kHz .. 31.8 kHz
LOOKS = ("scope", "heat", "bone", "candy")
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".aif", ".aiff", ".ogg", ".m4a", ".aac", ".opus"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".gif"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}


def kind_of(paths):
    exts = {Path(p).suffix.lower() for p in paths}
    if exts <= AUDIO_EXTS:
        return "sound"
    if exts <= IMAGE_EXTS:
        return "picture"
    if exts <= VIDEO_EXTS and len(paths) == 1:
        return "video"
    raise ValueError("give one audio file, one video, or one or more pictures (got: %s)" % ", ".join(sorted(exts)))


def pick_rate(hz):
    """Nearest drift-free rate to the one asked for -> (bytes per refresh, exact Hz)."""
    n = min(RATES, key=lambda k: abs(RATES[k] - float(hz)))
    return n, RATES[n]


def _ffmpeg():
    ff = platform.which_ffmpeg()
    if not ff:
        raise RuntimeError(platform.ffmpeg_missing_message())
    return ff


def read_audio(path, hz, seconds=None, start=0.0):
    """Any audio (or a video's sound track) -> signed 8-bit mono samples at hz, loudness-normalised."""
    cmd = [_ffmpeg(), "-v", "error", "-nostdin", "-ss", str(start), "-i", str(path)]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-vn", "-ac", "1", "-ar", str(int(round(hz))), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
    a = np.frombuffer(raw, "<i2").astype(np.float64)
    if not len(a):
        raise ValueError("no sound decoded from %s" % path)
    peak = np.abs(a).max() or 1.0
    return np.clip(np.round(a / peak * 127), -128, 127).astype(np.int8)


def look_palette(look):
    """256 colours for sample bytes, indexed by the byte as stored (two's complement: 0 = silence, 128 = -128)."""
    amp = np.abs(np.arange(256).astype(np.int8).astype(float)) / 128.0          # loudness 0..1
    sign = np.arange(256) >= 128                                                 # negative half of the wave
    if look == "scope":
        rgb = np.stack([amp * 60, amp ** .6 * 255, amp * 120], 1)
        rgb[sign] = np.stack([amp * 255, amp ** .6 * 80, amp ** .8 * 255], 1)[sign]
    elif look == "heat":
        rgb = np.stack([np.clip(amp * 3, 0, 1) * 255, np.clip(amp * 3 - 1, 0, 1) * 255, np.clip(amp * 3 - 2, 0, 1) * 255], 1)
    elif look == "bone":
        v = (np.arange(256).astype(np.int8).astype(float) + 128)
        rgb = np.stack([v, v, v], 1)
    elif look == "candy":
        t = np.arange(256).astype(np.int8).astype(float) / 128 * np.pi
        rgb = np.stack([128 + 127 * np.sin(t), 128 + 127 * np.sin(t + 2.1), 128 + 127 * np.sin(t * 2 + 4.2)], 1) * (.25 + .75 * amp[:, None])
    else:
        raise ValueError("unknown look %r (have: %s)" % (look, ", ".join(LOOKS)))
    return np.clip(rgb, 0, 255).astype(np.uint8)


def palette_from_image(path):
    """256 colours taken from a picture, dark to bright, laid out so silence is darkest and loud is brightest."""
    q = Image.open(path).convert("RGB").resize((128, 128)).quantize(256, method=Image.MEDIANCUT, dither=Image.NONE)
    pal = np.array(q.getpalette()[:768], np.uint8).reshape(256, 3)
    pal = pal[np.argsort(pal.astype(int) @ [299, 587, 114], kind="stable")]
    amp = np.abs(np.arange(256).astype(np.int8).astype(int))                     # 0..128
    return pal[np.clip(amp * 2, 0, 255)]


def pack15(rgb):
    c = rgb.astype(np.uint16) >> 3
    return (c[:, 0] | (c[:, 1] << 5) | (c[:, 2] << 10)).astype("<u2").tobytes()


def quantize_shared(frames):
    """Frames (h, w, 3) -> one brightness-sorted 256-colour palette + index arrays. Index = brightness rank."""
    sample = np.concatenate([f[::2, ::2].reshape(-1, 3) for f in frames[:: max(1, len(frames) // 24)]])
    side = int(np.ceil(np.sqrt(len(sample))))
    pad = np.zeros((side * side, 3), np.uint8)
    pad[:len(sample)] = sample
    q = Image.fromarray(pad.reshape(side, side, 3)).quantize(256, method=Image.MEDIANCUT, dither=Image.NONE)
    pal = np.array(q.getpalette()[:768], np.uint8).reshape(256, 3)
    order = np.argsort(pal.astype(int) @ [299, 587, 114], kind="stable")
    pal = pal[order]
    palimg = Image.new("P", (1, 1))
    palimg.putpalette(pal.flatten().tolist())
    out = [np.asarray(Image.fromarray(f).quantize(palette=palimg, dither=Image.FLOYDSTEINBERG), np.uint8) for f in frames]
    return pal, out


def build_rom(data, palette_rgb, vblanks, n, view_step, snap, flags):
    """data: the shared bytes (already a whole number of refreshes). A page of wrap-around padding is added."""
    player = gba_player("synesthesia.c")
    body = bytes(data)
    tail = (body + b"\0" * PAGE)[:PAGE]
    size = DATA_AT + len(body) + PAGE
    if size > MAX_ROM:
        raise ValueError("that needs %d MB; a GBA cart holds 32 MB (use fewer seconds or a lower --rate)" % (size >> 20))
    rom = bytearray(size + (-size % 4))
    rom[:len(player)] = player
    rom[0xA0:0xAC] = b"SYNESTHESIA\0"
    rom[0xAC:0xB0] = b"RSYN"
    rom[0xB0:0xB2] = b"RR"
    rom[0xB2] = 0x96
    _fix_gba(rom)
    timer = 65536 - CYCLES_PER_REFRESH // n
    rom[HEADER_AT:HEADER_AT + 28] = MAGIC + struct.pack("<6I", vblanks, timer, n, view_step, snap, flags)
    rom[PAL_AT:PAL_AT + 512] = pack15(palette_rgb)
    rom[DATA_AT:DATA_AT + len(body)] = body
    rom[DATA_AT + len(body):DATA_AT + len(body) + PAGE] = tail
    return bytes(rom)


def make(sources, out, rate=18157, seconds=None, look="scope", palette_from=None, fps=12, snap=None, log=print):
    """Front door. sources: list of paths. Returns the map dict (also written to <out>.map.json)."""
    sources = [Path(s) for s in sources]
    if len(sources) == 1 and sources[0].is_dir():
        sources = sorted(p for p in sources[0].iterdir() if p.suffix.lower() in IMAGE_EXTS and not p.name.startswith("."))
    if not sources:
        raise ValueError("nothing to convert")
    kind = kind_of(sources)
    n, hz = pick_rate(rate)
    if kind == "sound":
        pcm = read_audio(sources[0], hz, seconds or 60)
        pcm = pcm[:len(pcm) - len(pcm) % n] if len(pcm) >= n else np.resize(pcm, n)
        data = pcm.tobytes()
        pal = palette_from_image(palette_from) if palette_from else look_palette(look)
        vblanks, view_step, snp, flags = len(data) // n, n, snap or W, 0
    else:
        if kind == "picture":
            frames = [np.asarray(ImageOps.fit(Image.open(p).convert("RGB"), (W, H), Image.LANCZOS)) for p in sources]
        else:
            from .gbavideo import read_video
            frames = read_video(sources[0], fps, 4, seconds or 10)
        pal_sorted, idx = quantize_shared(frames)
        # stored byte = brightness rank - 128 (two's complement), so mid-grey is silence and the picture's light
        # and dark swing the speaker both ways; the palette is rotated to match
        data = b"".join(((i.astype(np.int16) - 128) & 0xFF).astype(np.uint8).tobytes() for i in idx)
        pal = pal_sorted[(np.arange(256) + 128) % 256]
        if kind == "picture":      # the view flips to the next picture exactly when the sound crosses into it
            vblanks, view_step, snp, flags = -(-len(data) // n), n, snap or PAGE, 0
        else:
            v = max(1, int(round(59.7275 / fps)))
            vblanks, view_step, snp, flags = v * len(frames), -(-PAGE // v), snap or PAGE, 1
    rom = build_rom(data, pal, vblanks, n, view_step, snp, flags)
    out = Path(out)
    out.write_bytes(rom)
    meta = {"kind": "synesthesia", "console": "gba", "way_in": kind, "sources": [str(s) for s in sources],
            "sample_rate": hz, "bytes_per_refresh": n, "refreshes_per_pass": vblanks, "seconds": vblanks / 59.7275,
            "view_step": view_step, "snap": snp, "flags": flags, "rom_bytes": len(rom),
            "regions": {
                "samples": {"offset": DATA_AT, "length": len(data), "unit": 1,
                            "what": "the shared bytes: each one is a pixel on screen and a sample in the speaker"},
                "palette": {"offset": PAL_AT, "length": 512, "unit": 2, "what": "256 colours, 2 bytes each (changes the look, not the sound)"},
                "header": {"offset": HEADER_AT + 4, "length": 24, "unit": 4,
                           "what": "refreshes per pass, sample clock, sound bytes per refresh, view step, view snap, flags"}}}
    Path(str(out) + ".map.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    log("%s: %s, %.1f s per pass at %d Hz, %d KB" % (out, kind, meta["seconds"], round(hz), len(rom) // 1024))
    return meta
