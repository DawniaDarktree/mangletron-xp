"""`romrot nes-art`: turn images into real NES background screens and a slideshow ROM.

Per image: 256x240, one shared backdrop + 4 background palettes of 3 colours from the NES master palette,
one palette per 16x16 area (attribute table), at most 256 unique 8x8 tiles (merged if needed).
The ROM is UNROM (mapper 2) + 8 KB CHR-RAM: images live 3 per 16 KB bank, romrot/nes/slideshow.s copies one
into the PPU at a time. Everything is deterministic (no RNG)."""
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .players import nes_player

W, H = 256, 240
DITHERS = ("none", "ordered", "diffusion")

# RGB of NES colours $00-$3F as fceumm (our default core) shows them; measured with nes/palprobe.s.
PAL_RGB = np.frombuffer(bytes.fromhex(
    "6c6c6c00268e0000a8400094700070780040700000621600442400343400005000004444004060000000101010101010"
    "bababa205cdc3838ff8020f0c000c0d01474d02020ac40147c540058640000880000746800749c202020101010101010"
    "ffffff4ca0ff8888ffc06cffff50ffff64b8ff7878ff9638dbab00a2ca204adc4a2ccca41cc2ea585858101010101010"
    "ffffffb0d4ffc4c4ffe8b8ffffb0ffffb8e8ffc4c4ffd4a8ffe890f0f4a4c0ffc0acf4f0a0e8ffc2c2c2202020101010"),
    dtype=np.uint8).reshape(64, 3)


def usable_colours():
    """NES indices with distinct RGB; $0F is the black, $30 the white, $0D (blacker than black) never used."""
    seen, out = set(), []
    for c in [0x0F, 0x30] + list(range(64)):
        rgb = tuple(PAL_RGB[c])
        if c == 0x0D or rgb in seen:
            continue
        seen.add(rgb)
        out.append(c)
    return out


def oklab(rgb):
    """sRGB floats 0..1 (..., 3) -> OKLab."""
    c = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    m1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                   [0.0883024619, 0.2817188376, 0.6299787005]])
    m2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                   [0.0259040371, 0.7827717662, -0.8086757660]])
    return np.cbrt(c @ m1.T) @ m2.T


def fit_image(path):
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    return np.asarray(ImageOps.fit(img, (W, H), Image.LANCZOS), dtype=np.float64) / 255.0


def _by_area(a):
    """(240, 256, ...) -> (240 areas, 256 px, ...) in area order (15 rows x 16 cols of 16x16)."""
    return a.reshape(15, 16, 16, 16, *a.shape[2:]).swapaxes(1, 2).reshape(240, 256, *a.shape[2:])


def _greedy(P, bg, passes=2):
    """Pick 3 colour columns of P (pixels x colours) that, with column bg, minimise sum of per-pixel min."""
    S = []
    for _ in range(3):
        cur = P[:, [bg] + S].min(axis=1)
        S.append(int(np.minimum(cur[:, None], P).sum(axis=0).argmin()))
    for _ in range(passes):
        for i in range(3):
            rest = [bg] + S[:i] + S[i + 1:]
            cur = P[:, rest].min(axis=1)
            S[i] = int(np.minimum(cur[:, None], P).sum(axis=0).argmin())
    return S


def _area_err(PA, bg, pals):
    """(areas, palettes) error of each 16x16 area under each palette."""
    return np.stack([PA[:, :, [bg] + p].min(axis=2).sum(axis=1) for p in pals], axis=1)


def choose_palettes(lab, ucols, iters=8):
    """Backdrop + 4x3 colours (as columns of ucols) and per-area palette choice, by alternating fit/assign."""
    ulab = oklab(PAL_RGB[ucols] / 255.0)
    P = ((lab.reshape(-1, 1, 3) - ulab[None]) ** 2).sum(axis=2)  # pixels x usable colours
    PA = _by_area(P.reshape(H, W, -1))
    counts = np.bincount(P.argmin(axis=1), minlength=len(ucols))
    best = None
    for bg in [int(x) for x in np.argsort(-counts, kind="stable")[:4]]:
        pals = [_greedy(P, bg)]
        while len(pals) < 4:
            err = _area_err(PA, bg, pals).min(axis=1)
            worst = np.argsort(-err, kind="stable")[:60]
            pals.append(_greedy(PA[worst].reshape(-1, P.shape[1]), bg))
        for _ in range(iters):
            assign = _area_err(PA, bg, pals).argmin(axis=1)
            new = [(_greedy(PA[assign == k].reshape(-1, P.shape[1]), bg) if (assign == k).any() else pals[k]) for k in range(4)]
            if new == pals:
                break
            pals = new
        E = _area_err(PA, bg, pals)
        assign, total = E.argmin(axis=1), E.min(axis=1).sum()
        if best is None or total < best[0]:
            best = (total, bg, pals, assign)
    _, bg, pals, assign = best
    return ucols[bg], [[ucols[c] for c in p] for p in pals], assign.reshape(15, 16)


BAYER8 = (np.array([[0, 32, 8, 40, 2, 34, 10, 42], [48, 16, 56, 24, 50, 18, 58, 26], [12, 44, 4, 36, 14, 46, 6, 38],
                    [60, 28, 52, 20, 62, 30, 54, 22], [3, 35, 11, 43, 1, 33, 9, 41], [51, 19, 59, 27, 49, 17, 57, 25],
                    [15, 47, 7, 39, 13, 45, 5, 37], [63, 31, 55, 23, 61, 29, 53, 21]]) + 0.5) / 64.0 - 0.5


def pixel_indices(rgb, bg, pals, attr, dither="none", strength=1.0):
    """Per-pixel colour number 0-3 (0 = backdrop) within each pixel's area palette."""
    plab = oklab(PAL_RGB[[[bg] + p for p in pals]] / 255.0)  # (4 palettes, 4 colours, 3)
    pal_of = np.repeat(np.repeat(attr, 16, axis=0), 16, axis=1)  # (240, 256)
    allowed = plab[pal_of]  # (240, 256, 4, 3)
    if dither == "ordered":
        t = np.tile(BAYER8, (H // 8, W // 8))[:, :, None]
        lab = oklab(np.clip(rgb + t * 0.25 * strength, 0, 1))
    else:
        lab = oklab(rgb)
    if dither != "diffusion":
        return ((lab[:, :, None, :] - allowed) ** 2).sum(axis=3).argmin(axis=2).astype(np.uint8)
    # serpentine Floyd-Steinberg in OKLab, error scaled by `strength` * 0.85 so it stays punchy, not mush
    k = 0.85 * strength
    work = lab.copy()
    out = np.zeros((H, W), np.uint8)
    for y in range(H):
        xs = range(W) if y % 2 == 0 else range(W - 1, -1, -1)
        d = 1 if y % 2 == 0 else -1
        row, al = work[y], allowed[y]
        for x in xs:
            v = row[x]
            i = int(((al[x] - v) ** 2).sum(axis=1).argmin())
            out[y, x] = i
            e = (v - al[x][i]) * k
            if 0 <= x + d < W:
                row[x + d] += e * (7 / 16)
            if y + 1 < H:
                nxt = work[y + 1]
                if 0 <= x - d < W:
                    nxt[x - d] += e * (3 / 16)
                nxt[x] += e * (5 / 16)
                if 0 <= x + d < W:
                    nxt[x + d] += e * (1 / 16)
    return out


def reduce_tiles(idx, bg, pals, attr, limit=256):
    """Tile patterns (<= limit, each 64 values 0-3) and the nametable (30x32 pattern numbers)."""
    tiles = idx.reshape(30, 8, 32, 8).swapaxes(1, 2).reshape(960, 64)
    uniq, inv = np.unique(tiles, axis=0, return_inverse=True)
    if len(uniq) <= limit:
        return uniq, inv.reshape(30, 32)
    plab = oklab(PAL_RGB[[[bg] + p for p in pals]] / 255.0)
    M = ((plab[:, :, None] - plab[:, None, :]) ** 2).sum(axis=3)  # (4 pals, 4, 4) colour distance
    tile_pal = np.repeat(np.repeat(attr, 2, axis=0), 2, axis=1).reshape(-1)  # 30x32
    # agglomerative over distinct (pattern, palette) uses: repeatedly fold the use whose colour error
    # (in its own palette, times how often it appears) is smallest into another surviving pattern
    keys = np.concatenate([tiles, tile_pal[:, None]], axis=1)
    ent, cnt = np.unique(keys, axis=0, return_counts=True)
    pat, epal = ent[:, :64], ent[:, 64]
    oh = np.eye(4)[pat].reshape(len(ent), 256)
    C = np.take_along_axis(M[epal], pat[:, :, None], axis=1).reshape(len(ent), 256)  # cost of each target value
    E = C @ oh.T  # E[j, i] = error of drawing use j with pattern i
    cnt = cnt.astype(np.float64)
    cost = E * cnt[:, None]
    np.fill_diagonal(cost, np.inf)
    alive = np.ones(len(ent), bool)
    while len(np.unique(pat[alive], axis=0)) > limit:
        for _ in range(max(1, int(alive.sum()) - limit)):
            j, i = np.unravel_index(int(cost.argmin()), cost.shape)
            alive[j] = False
            cost[i] += cost[j]  # j (and what it absorbed) now travels with i
            cost[j, :] = np.inf
            cost[:, j] = np.inf
            cost[i, i] = np.inf
    keep = np.unique(pat[alive], axis=0)
    # final pick per screen tile: least colour error in that tile's own palette
    koh = np.eye(4)[keep].reshape(len(keep), 256)
    nt = np.zeros(960, np.int64)
    for p in range(4):
        sel = np.where(tile_pal == p)[0]
        if len(sel):
            c = M[p][tiles[sel]].reshape(len(sel), 256)
            nt[sel] = (c @ koh.T).argmin(axis=1)
    return keep, nt.reshape(30, 32)


def encode_chr(patterns):
    out = bytearray(4096)
    for n, t in enumerate(patterns):
        t = np.asarray(t).reshape(8, 8)
        for r in range(8):
            out[n * 16 + r] = int(np.packbits(t[r] & 1)[0])
            out[n * 16 + 8 + r] = int(np.packbits(t[r] >> 1)[0])
    return bytes(out)


def encode_attr(attr):
    a = np.zeros((16, 16), np.uint8)
    a[:15] = attr
    out = bytearray(64)
    for ay in range(8):
        for ax in range(8):
            q = a[2 * ay:2 * ay + 2, 2 * ax:2 * ax + 2]
            out[ay * 8 + ax] = int(q[0, 0]) | int(q[0, 1]) << 2 | int(q[1, 0]) << 4 | int(q[1, 1]) << 6
    return bytes(out)


def convert(path, dither="none", strength=1.0):
    """Image -> screen dict: chr (4096 B), nametable (960 B), attributes (64 B), palette (16 B) + stats."""
    rgb = fit_image(path)
    ucols = usable_colours()
    bg, pals, attr = choose_palettes(oklab(rgb), ucols)
    idx = pixel_indices(rgb, bg, pals, attr, dither, strength)
    patterns, nt = reduce_tiles(idx, bg, pals, attr)
    pal = bytes(sum(([bg] + p for p in pals), []))
    uniq = len(np.unique(idx.reshape(30, 8, 32, 8).swapaxes(1, 2).reshape(960, 64), axis=0))
    return dict(chr=encode_chr(patterns), nametable=bytes(nt.reshape(-1).astype(np.uint8)), attributes=encode_attr(attr),
                palette=pal, source=str(path), dither=dither, unique_tiles_before=int(uniq), tiles=len(patterns),
                backdrop=bg, palettes=pals)


def decode_chr(chr_bytes):
    b = np.frombuffer(chr_bytes, np.uint8).reshape(256, 2, 8)
    bits = np.unpackbits(b, axis=2)  # (256, 2, 8 rows, 8 px)
    return (bits[:, 0] | (bits[:, 1] << 1)).reshape(256, 8, 8)


def render(chr_bytes, nametable, attributes, palette):
    """What the PPU shows for this screen (scroll 0, bg tiles at $0000): (240, 256, 3) uint8."""
    pats = decode_chr(chr_bytes)
    nt = np.frombuffer(nametable, np.uint8).reshape(30, 32)
    at = np.frombuffer(attributes, np.uint8).reshape(8, 8)
    vals = pats[nt].swapaxes(1, 2).reshape(H, W)
    ty, tx = np.mgrid[0:30, 0:32]
    shift = ((ty // 2) % 2) * 4 + ((tx // 2) % 2) * 2
    tpal = (at[ty // 4, tx // 4] >> shift) & 3
    ppal = np.repeat(np.repeat(tpal, 8, axis=0), 8, axis=1)
    pal = np.frombuffer(palette, np.uint8).reshape(4, 4)
    cols = np.where(vals == 0, pal[0, 0], pal[ppal, vals])
    return PAL_RGB[cols]


def render_screen(s):
    return render(s["chr"], s["nametable"], s["attributes"], s["palette"])


def screen_blob(s):
    return s["chr"] + s["nametable"] + s["attributes"] + s["palette"]


BLOB = 4096 + 960 + 64 + 16
PER_BANK = 3


def build_rom(screens, delay_frames=240):
    """UNROM ROM bytes + a map of where each image's data sits in the file."""
    n = len(screens)
    fixed = nes_player(n, delay_frames)
    data_banks = math.ceil(n / PER_BANK)
    total = 2
    while total < data_banks + 1:
        total *= 2
    if total > 16:
        raise ValueError("at most %d images fit (UNROM 256 KB)" % (15 * PER_BANK))
    prg = bytearray(b"\xff" * (16384 * (total - 1)))
    layout = []
    for i, s in enumerate(screens):
        b, off = divmod(i, PER_BANK)
        off *= BLOB
        prg[b * 16384 + off:b * 16384 + off + BLOB] = screen_blob(s)
        f = 16 + b * 16384 + off
        layout.append(dict(source=s["source"], bank=b, tiles=[f, f + 4096], nametable=[f + 4096, f + 5056],
                           attributes=[f + 5056, f + 5120], palette=[f + 5120, f + BLOB]))
    header = b"NES\x1a" + bytes([total, 0, 0x21, 0]) + bytes(8)  # mapper 2, CHR-RAM, vertical mirroring
    return header + bytes(prg) + fixed, layout


def make_art_rom(images, out, dither="none", seconds=4.0, previews=None, strength=1.0):
    screens = [convert(p, dither, strength) for p in images]
    rom, layout = build_rom(screens, int(round(seconds * 60)))
    out = Path(out)
    out.write_bytes(rom)
    for s, l in zip(screens, layout):
        l.update(tiles_used=s["tiles"], unique_tiles_before_merge=s["unique_tiles_before"], backdrop=s["backdrop"],
                 palettes=s["palettes"])
    meta = dict(dither=dither, strength=strength, advance_seconds=seconds, images=layout)
    from .hood import with_regions
    meta = with_regions(meta)
    out.with_name(out.name + ".map.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if previews:
        Path(previews).mkdir(parents=True, exist_ok=True)
        for i, s in enumerate(screens):
            Image.fromarray(render_screen(s)).save(
                Path(previews) / ("%02d-preview.png" % i))
    return screens, meta
