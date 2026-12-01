"""`romrot gba-tiles`: the stills -> a Game Boy Advance TILE-mode slideshow ROM.

The gba-video cart stores every frame as a bitmap, so a corrupted byte recolours one pixel of one frame. This cart
stores each picture the way GBA games draw backgrounds (mode 0, BG0, 8bpp tiles), in four separate structures:
  regs (32 B)       DISPCNT, BG0CNT, scroll X/Y, scroll drift X/Y per VBlank, MOSAIC, palette-rotate speed
  palette (512 B)   256 15-bit colours
  tilemap (2 KB)    32x32 entries: tile number (10 bits) + h/v flip bits; the screen shows 30x20
  tiles (16 KB) 256 unique 8x8 tiles (k-means over the picture's tiles, so tiles repeat like on a NES)
A corrupted map entry moves/flips a tile, a corrupted tile changes every place it repeats, a corrupted colour
recolours the whole picture, a corrupted register scrolls / mosaics / cycles colours. Deterministic (fixed resize,
Pillow median-cut, seeded-free k-means). ROM layout: player 0x0-0x1FFF, header 0x2000, screens from 0x2100."""
import json
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .formats import _fix_gba
from .gbavideo import DATA_AT, HEADER_AT, PLAYER_MAX, SCREEN_H, SCREEN_W, build_player, from5, pack15, to5, unpack15

MAGIC = b"RTIL"
TILES = 256
REGS_AT, PAL_AT, MAP_AT, TILES_AT = 0, 32, 32 + 512, 32 + 512 + 2048
SCREEN_SIZE = TILES_AT + TILES * 64  # 18976 bytes
DEFAULT_REGS = (0x0100, 0x1C80, 0, 0, 0, 0, 0, 0)  # mode 0 + BG0; BG0CNT 8bpp, charblock 0, screenblock 28
ZONES = ("regs", "palette", "map", "tiles")


def fit(path):
    with Image.open(path) as im:
        return np.array(ImageOps.fit(im.convert("RGB"), (SCREEN_W, SCREEN_H), Image.LANCZOS), np.uint8)


def _tiles(a):
    """(160, 240, ...) -> (600, 8, 8, ...) row-major tiles."""
    t = a.reshape(20, 8, 30, 8, *a.shape[2:]).swapaxes(1, 2)
    return t.reshape(600, 8, 8, *a.shape[2:])


def reduce_tiles(idx, pal, limit=TILES, iters=6):
    """idx (n, 8, 8) palette indices -> (patterns (k, 8, 8), tilemap (n,)). Exact duplicates merge first; if more
    than `limit` remain, k-means in RGB space picks `limit` groups and each group is drawn by its most central member."""
    flat = idx.reshape(len(idx), 64)
    uniq, inv = np.unique(flat, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    if len(uniq) <= limit:
        return uniq.reshape(-1, 8, 8), inv
    rgb = pal[uniq].reshape(len(uniq), -1).astype(np.float32)
    cent = rgb[np.linspace(0, len(uniq) - 1, limit).astype(int)].copy()
    for _ in range(iters):
        d = ((rgb ** 2).sum(1)[:, None] - 2 * rgb @ cent.T + (cent ** 2).sum(1)[None])
        lab = d.argmin(1)
        for c in range(limit):
            m = lab == c
            if m.any():
                cent[c] = rgb[m].mean(0)
    d = ((rgb ** 2).sum(1)[:, None] - 2 * rgb @ cent.T + (cent ** 2).sum(1)[None])
    lab = d.argmin(1)
    reps = np.zeros(limit, int)
    for c in range(limit):
        m = np.flatnonzero(lab == c)
        reps[c] = m[d[m, c].argmin()] if len(m) else 0
    return uniq[reps].reshape(-1, 8, 8), lab[inv]


PACKINGS = ("legacy", "rows", "columns", "hilbert") # legacy = the original order; the rest are opt-in


def _hilbert_rank(w=32):
    """rank[y, x] along a Hilbert curve over a w x w grid (w a power of two)."""
    rank = np.zeros((w, w), int)
    for d in range(w * w):
        t, x, y, s = d, 0, 0, 1
        while s < w:
            rx, ry = 1 & (t // 2), 1 & (t ^ (t // 2))
            if ry == 0:
                if rx == 1:
                    x, y = s - 1 - x, s - 1 - y
                x, y = y, x
            x, y, t, s = x + s * rx, y + s * ry, t // 4, s * 2
        rank[y, x] = d
    return rank


def repack(blob, packing):
    """Reorder the 256-tile bank of one screen blob so tile numbers follow `packing`, rewriting every visible map entry's
    10-bit tile number and keeping its flip bits. Same picture on screen; different bytes sit at each ROM offset.
    rows/columns: first occurrence reading across rows / down columns. hilbert: first occurrence along a Hilbert curve
    over the visible 30x20 map (neighbouring tiles stay neighbours in the bank). Unused tiles follow, in old order."""
    if packing not in PACKINGS:
        raise ValueError("--packing must be one of: %s" % ", ".join(PACKINGS))
    if packing == "legacy":
        return bytes(blob)
    data = bytearray(blob)
    maps = np.frombuffer(data, "<u2", count=1024, offset=MAP_AT).reshape(32, 32)
    bank = np.frombuffer(data, np.uint8, count=TILES * 64, offset=TILES_AT).reshape(TILES, 64)
    vis = maps[:20, :30]
    tile = (vis & 0x3FF).astype(int)
    if packing == "rows":
        seq = tile.ravel()
    elif packing == "columns":
        seq = tile.T.ravel()
    else:
        rk = _hilbert_rank()[:20, :30]
        seq = tile.ravel()[np.argsort(rk.ravel(), kind="stable")]
    ids, first = np.unique(seq, return_index=True)
    active = ids[np.argsort(first)].tolist()
    order = np.array(active + [t for t in range(TILES) if t not in set(active)])
    inv = np.argsort(order)
    bank[:] = bank[order]
    full = maps.copy()
    flags = full & 0xFC00
    low = np.minimum(full & 0x3FF, TILES - 1)
    maps[:] = flags | inv[low].astype("<u2")
    return bytes(data)


def encode_screen(rgb, limit=TILES):
    """One picture -> screen bytes (SCREEN_SIZE) as stored in ROM."""
    img = Image.fromarray(from5(to5(rgb)))
    q = img.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    p = np.array(q.getpalette()[:768], np.uint8).reshape(-1, 3)
    pal = np.zeros((256, 3), np.uint8)
    pal[:len(p)] = to5(p)
    pats, tmap = reduce_tiles(_tiles(np.array(q, np.uint8)), pal, limit)
    full = np.zeros((32, 32), "<u2")
    full[:20, :30] = tmap.reshape(20, 30)
    tiles = np.zeros((TILES, 8, 8), np.uint8)
    tiles[:len(pats)] = pats
    out = struct.pack("<8H", *DEFAULT_REGS).ljust(32, b"\0") + pack15(pal).tobytes() + full.tobytes() + tiles.tobytes()
    assert len(out) == SCREEN_SIZE
    return out


def decode_screen(blob):
    """What the GBA shows for an UNcorrupted-register screen: (160, 240, 3) 5-bit channels. Honours map tile numbers
    0-255 and h/v flips (numbers past 255 read the other VRAM buffer on hardware; shown here as tile n & 255)."""
    b = np.frombuffer(blob, np.uint8)
    pal = unpack15(np.frombuffer(b[PAL_AT:PAL_AT + 512].tobytes(), "<u2"))
    m = np.frombuffer(b[MAP_AT:MAP_AT + 2048].tobytes(), "<u2").reshape(32, 32)[:20, :30].reshape(-1)
    tiles = b[TILES_AT:TILES_AT + TILES * 64].reshape(TILES, 8, 8)
    t = tiles[m & 255]
    t = np.where(((m >> 10) & 1)[:, None, None].astype(bool), t[:, :, ::-1], t)
    t = np.where(((m >> 11) & 1)[:, None, None].astype(bool), t[:, ::-1, :], t)
    px = t.reshape(20, 30, 8, 8).swapaxes(1, 2).reshape(SCREEN_H, SCREEN_W)
    return pal[px]


def build_rom(blobs, vblanks, title="ROMROTTILES"):
    rom = bytearray(DATA_AT + SCREEN_SIZE * len(blobs))
    rom[:PLAYER_MAX] = build_player("tiles.c").ljust(PLAYER_MAX, b"\0")
    rom[0xA0:0xAC] = title.encode("ascii")[:12].ljust(12, b"\0")
    rom[0xAC:0xB0] = b"RTIL"
    rom[0xB0:0xB2] = b"00"
    rom[0xB2] = 0x96
    struct.pack_into("<4s8I", rom, HEADER_AT, MAGIC, len(blobs), SCREEN_SIZE, vblanks, REGS_AT, PAL_AT, MAP_AT, TILES_AT, TILES * 64)
    for i, blob in enumerate(blobs):
        rom[DATA_AT + i * SCREEN_SIZE:DATA_AT + (i + 1) * SCREEN_SIZE] = blob
    _fix_gba(rom)
    return bytes(rom)


def is_tiles_rom(data):
    return len(data) >= DATA_AT and bytes(data[HEADER_AT:HEADER_AT + 4]) == MAGIC


def zones(data, seconds=10.0):
    """{name: [(start, end), ...]} byte ranges of each structure for the screens shown in the first `seconds`."""
    n, ssz, vb = struct.unpack_from("<3I", data, HEADER_AT + 4)
    shown = max(1, min(n, int(np.ceil(seconds * 60 / max(1, vb)))))
    out = {z: [] for z in ZONES}
    for i in range(shown):
        s = DATA_AT + i * ssz
        out["regs"].append((s + REGS_AT, s + REGS_AT + 16))
        out["palette"].append((s + PAL_AT, s + PAL_AT + 512))
        out["map"].append((s + MAP_AT, s + MAP_AT + 20 * 64))  # the 20 visible rows
        out["tiles"].append((s + TILES_AT, s + TILES_AT + TILES * 64))
    return out


def make_tiles_rom(images, out, seconds=4.0, previews=None, limit=TILES, packing="legacy"):
    if not images:
        raise ValueError("no images given")
    if not 1 <= limit <= TILES:
        raise ValueError("--tiles must be 1-256")
    vblanks = max(1, int(round(seconds * 60)))
    if packing not in PACKINGS:
        raise ValueError("--packing must be one of: %s" % ", ".join(PACKINGS))
    blobs = [repack(encode_screen(fit(p), limit), packing) for p in images]
    rom = build_rom(blobs, vblanks)
    out = Path(out)
    out.write_bytes(rom)
    meta = dict(sources=[str(p) for p in images], screens=len(blobs), seconds=seconds, vblanks_per_screen=vblanks,
                tiles=limit, screen_size=SCREEN_SIZE, header_at=HEADER_AT, data_at=DATA_AT, rom_bytes=len(rom),
                layout=dict(regs=REGS_AT, palette=PAL_AT, map=MAP_AT, tiles=TILES_AT))
    if packing != "legacy":
        meta["packing"] = packing
        meta["named_ranges"] = {k: [list(r) for r in v] for k, v in zones(rom, 1e9).items()}
        meta["player_code_range"] = [0, PLAYER_MAX]
    from .hood import with_regions
    meta = with_regions(meta)
    out.with_name(out.name + ".map.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if previews:
        pd = Path(previews)
        pd.mkdir(parents=True, exist_ok=True)
        for i, b in enumerate(blobs):
            Image.fromarray(from5(decode_screen(b))).save(pd / ("screen%02d.png" % i))
    return blobs, meta
