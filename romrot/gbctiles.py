"""`romrot gbc-tiles`: the stills -> a Game Boy Color TILE-mode slideshow ROM.

The gb-video cart stores every frame's tiles once each (no repeats), so a corrupted byte only touches one 8x8 spot of
one frame. This cart stores each picture the way GBC games draw backgrounds, in five separate structures:
  regs (16 B)        SCX, SCY, scroll drift X/Y per VBlank, palette-rotate speed, LCDC xor (map select / tile mode)
  palettes (64 B)    8 BG palettes x 4 15-bit colours
  tile map (1 KB) 32x32 tile numbers (the 20x18 picture wraps, so scroll glitches show more of the art)
  attributes (1 KB)  32x32: palette, VRAM bank (set = the other picture's tiles), h/v flip
  tiles (4 KB)       up to 256 2bpp tiles, brightness-sorted and k-means-merged so they repeat like on a NES
A corrupted map entry moves a tile, an attribute recolours / flips it or pulls a tile from the other picture, a
corrupted tile changes every place it repeats, a colour recolours every tile using that palette, a register scrolls,
cycles colours or swaps the map. Deterministic (seeded k-means colour fit, seeded-free tile merge).
ROM: player in bank 0 (romrot/gb/tiles.asm), info block at $3F00, two screens of $1900 bytes per ROMX bank."""
import json
import math
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .formats import _fix_gb
from .gbatiles import reduce_tiles
from .gbcplayers import tile_player
from .gbvideo import BANK, COLS, GB_FPS, MAX_ROWS, W, candidates, convert_frame, rgb15_to_rgb8

H = 8 * MAX_ROWS
TILES = 256
SSZ = 0x1900
REGS_AT, PAL_AT, MAP_AT, ATTR_AT, TILES_AT = 0x000, 0x010, 0x050, 0x450, 0x850
INFO_AT = 0x3F00
MAGIC = b"RGBT"
ZONES = ("regs", "palette", "map", "attr", "tiles")
MAX_SCREENS = 200
DEFAULT_TILES = 192
GREYS = np.repeat(np.array([0, 85, 170, 255], np.uint8)[:, None], 3, 1)


def fit(path):
    with Image.open(path) as im:
        return np.array(ImageOps.fit(im.convert("RGB"), (W, H), Image.LANCZOS), np.uint8)


def encode_screen(rgb, limit=DEFAULT_TILES):
    """One (144, 160, 3) picture -> SSZ screen bytes as stored in ROM."""
    fr = convert_frame(rgb, candidates([rgb]), 8)
    pals, tpal = np.array(fr["palettes"], np.int64), np.asarray(fr["tile_pal"])
    # brightness-sort each palette so a tile's 2-bit pattern means dark..light whatever palette it wears
    order = np.argsort((pals * [3, 6, 1]).sum(2), axis=1, kind="stable")
    pals = np.take_along_axis(pals, order[:, :, None], 1)
    inv = np.argsort(order, axis=1)
    t = fr["idx"].reshape(MAX_ROWS, 8, COLS, 8).swapaxes(1, 2).reshape(-1, 8, 8)
    t = inv[tpal[:, None, None], t].astype(np.uint8)
    pats, tmap = reduce_tiles(t, GREYS, limit)
    tm = np.tile(tmap.reshape(MAX_ROWS, COLS), (2, 2))[:32, :32].astype(np.uint8)
    at = np.tile(tpal.reshape(MAX_ROWS, COLS), (2, 2))[:32, :32].astype(np.uint8)
    pal_b = (pals[:, :, 0] | pals[:, :, 1] << 5 | pals[:, :, 2] << 10).astype("<u2").tobytes()
    tiles = np.zeros((TILES, 8, 8), np.uint8)
    tiles[:len(pats)] = pats
    tb = np.stack([np.packbits(tiles & 1, axis=2)[:, :, 0], np.packbits(tiles >> 1, axis=2)[:, :, 0]], 2).tobytes()
    out = bytes(16) + pal_b + tm.tobytes() + at.tobytes() + tb
    assert len(out) == TILES_AT + TILES * 16
    return out.ljust(SSZ, b"\0")


def decode_screen(blob):
    """What the GBC shows for a screen with clean registers: (144, 160, 3) uint8. Honours tile numbers, palettes and
    h/v flips; a set VRAM-bank bit reads the other picture's tiles on hardware (drawn here from this one's)."""
    b = np.frombuffer(blob, np.uint8)
    p = np.frombuffer(b[PAL_AT:PAL_AT + 64].tobytes(), "<u2").astype(np.int64).reshape(8, 4)
    pal = rgb15_to_rgb8(np.stack([p & 31, (p >> 5) & 31, (p >> 10) & 31], 2))
    m = b[MAP_AT:MAP_AT + 1024].reshape(32, 32)[:MAX_ROWS, :COLS].reshape(-1)
    a = b[ATTR_AT:ATTR_AT + 1024].reshape(32, 32)[:MAX_ROWS, :COLS].reshape(-1)
    bits = np.unpackbits(b[TILES_AT:TILES_AT + TILES * 16].reshape(TILES, 8, 2), axis=2).reshape(TILES, 8, 2, 8)
    tiles = bits[:, :, 0] | (bits[:, :, 1] << 1)
    t = tiles[m]
    t = np.where(((a >> 5) & 1)[:, None, None].astype(bool), t[:, :, ::-1], t)
    t = np.where(((a >> 6) & 1)[:, None, None].astype(bool), t[:, ::-1, :], t)
    px = pal[(a & 7)[:, None, None], t]
    return px.reshape(MAX_ROWS, COLS, 8, 8, 3).swapaxes(1, 2).reshape(H, W, 3)


def screen_offset(i):
    return BANK * (1 + i // 2) + (i % 2) * SSZ


def build_rom(blobs, vblanks, title="ROMROT TILE"):
    n = len(blobs)
    banks = 2
    while banks < 1 + math.ceil(n / 2):
        banks *= 2
    bank0 = tile_player(n, vblanks, title)
    rom = bytearray(bank0.ljust(BANK, b"\xff")) + bytearray(b"\xff" * (BANK * (banks - 1)))
    for i, blob in enumerate(blobs):
        rom[screen_offset(i):screen_offset(i) + SSZ] = blob
    rom[0x148] = int(math.log2(banks)) - 1
    rom[0x149] = 0
    _fix_gb(rom)
    return bytes(rom)


def info(data):
    """(screens, vblanks per screen, screen size) or None if this is not a gbc-tiles cart."""
    if len(data) < BANK or bytes(data[INFO_AT:INFO_AT + 4]) != MAGIC:
        return None
    n, vb, ssz = struct.unpack_from("<BHH", data, INFO_AT + 4)
    return n, vb, ssz


def is_tiles_rom(data):
    return info(data) is not None


def zones(data, seconds=10.0):
    """{name: [(start, end), ...]} byte ranges of each structure for the screens shown in the first `seconds`."""
    n, vb, _ = info(data)
    shown = max(1, min(n, int(np.ceil(seconds * GB_FPS / max(1, vb)))))
    out = {z: [] for z in ZONES}
    for i in range(shown):
        s = screen_offset(i)
        out["regs"].append((s + REGS_AT, s + REGS_AT + 6))
        out["palette"].append((s + PAL_AT, s + PAL_AT + 64))
        out["map"].append((s + MAP_AT, s + MAP_AT + 32 * MAX_ROWS))  # the 18 visible rows
        out["attr"].append((s + ATTR_AT, s + ATTR_AT + 32 * MAX_ROWS))
        out["tiles"].append((s + TILES_AT, s + TILES_AT + TILES * 16))
    return out


def make_tiles_rom(images, out, seconds=4.0, previews=None, limit=DEFAULT_TILES):
    if not images:
        raise ValueError("no images given")
    if len(images) > MAX_SCREENS:
        raise ValueError("at most %d pictures per cart" % MAX_SCREENS)
    if not 1 <= limit <= TILES:
        raise ValueError("--tiles must be 1-256")
    vblanks = max(8, int(round(seconds * GB_FPS)))  # the next picture takes 6 VBlanks to load
    if vblanks > 0xFFFF:
        raise ValueError("--seconds too long (max ~1090 s per picture)")
    blobs = [encode_screen(fit(p), limit) for p in images]
    rom = build_rom(blobs, vblanks)
    out = Path(out)
    out.write_bytes(rom)
    meta = dict(sources=[str(p) for p in images], screens=len(blobs), seconds=seconds, vblanks_per_screen=vblanks,
                tiles=limit, screen_size=SSZ, screen_offsets=[screen_offset(i) for i in range(len(blobs))],
                rom_bytes=len(rom), layout=dict(regs=REGS_AT, palette=PAL_AT, map=MAP_AT, attr=ATTR_AT, tiles=TILES_AT))
    from .hood import with_regions
    meta = with_regions(meta)
    out.with_name(out.name + ".map.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if previews:
        pd = Path(previews)
        pd.mkdir(parents=True, exist_ok=True)
        for i, b in enumerate(blobs):
            Image.fromarray(decode_screen(b)).save(pd / ("screen%02d.png" % i))
    return blobs, meta
