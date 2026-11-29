"""Boot logo art: put a 48x8 picture into a Game Boy/GBC cart's header logo (0x104-0x133).

Pan Docs (gbdev.io/pandocs/The_Cartridge_Header.html): bytes 0x104-0x11B are the top half, 0x11C-0x133 the
bottom half; in each half every nibble is 4 pixels (MSB = leftmost, set = lit/dark), and the 4-pixel groups run
top to bottom, then left to right. So in a half, byte 2*col + row//2 holds row `row` (high nibble = even row).

Real DMG boot ROMs lock up when the logo isn't Nintendo's (CGB+ only check the top half); SameBoy's own boot ROMs
(built into the libretro core, no BIOS file) draw whatever the cart holds and boot anyway. The header checksum
(0x14D) covers 0x134-0x14C, so the logo never changes it; we still recompute it and the global checksum (0x14E).

GBA (header logo 0x04-0x9F) is not a target: mgba's HLE BIOS has no boot animation, the logo bytes change nothing
on screen (checked 2026-10-30), and we never download the real BIOS.
"""
import random

import numpy as np

LOGO_AT, LOGO_LEN = 0x104, 48
W, H = 48, 8
MODELS = {"gbc": "Game Boy Color", "dmg": "Game Boy", "auto": "Auto"}

# 3x5 capitals/digits, rows top->bottom, '#' = ink
_FONT_SRC = {
    "A": ".#.|#.#|###|#.#|#.#", "B": "##.|#.#|##.|#.#|##.", "C": ".##|#..|#..|#..|.##", "D": "##.|#.#|#.#|#.#|##.",
    "E": "###|#..|##.|#..|###", "F": "###|#..|##.|#..|#..", "G": ".##|#..|#.#|#.#|.##", "H": "#.#|#.#|###|#.#|#.#",
    "I": "###|.#.|.#.|.#.|###", "J": "..#|..#|..#|#.#|.#.", "K": "#.#|#.#|##.|#.#|#.#", "L": "#..|#..|#..|#..|###",
    "M": "#.#|###|###|#.#|#.#", "N": "##.|#.#|#.#|#.#|#.#", "O": ".#.|#.#|#.#|#.#|.#.", "P": "##.|#.#|##.|#..|#..",
    "Q": ".#.|#.#|#.#|##.|.##", "R": "##.|#.#|##.|#.#|#.#", "S": ".##|#..|.#.|..#|##.", "T": "###|.#.|.#.|.#.|.#.",
    "U": "#.#|#.#|#.#|#.#|###", "V": "#.#|#.#|#.#|#.#|.#.", "W": "#.#|#.#|###|###|#.#", "X": "#.#|#.#|.#.|#.#|#.#",
    "Y": "#.#|#.#|.#.|.#.|.#.", "Z": "###|..#|.#.|#..|###", "0": "###|#.#|#.#|#.#|###", "1": ".#.|##.|.#.|.#.|###",
    "2": "##.|..#|.#.|#..|###", "3": "##.|..#|.#.|..#|##.", "4": "#.#|#.#|###|..#|..#", "5": "###|#..|##.|..#|##.",
    "6": ".##|#..|###|#.#|###", "7": "###|..#|.#.|.#.|.#.", "8": "###|#.#|###|#.#|###", "9": "###|#.#|###|..#|##.",
    "!": ".#.|.#.|.#.|...|.#.", "?": "##.|..#|.#.|...|.#.", "-": "...|...|###|...|...", ".": "...|...|...|...|.#.",
    "*": "#.#|.#.|###|.#.|#.#", "+": "...|.#.|###|.#.|...", " ": "...|...|...|...|...",
}
FONT = {k: np.array([[c == "#" for c in r] for r in v.split("|")]) for k, v in _FONT_SRC.items()}


def encode(bits):
    """(8, 48) bool array -> the 48 header bytes."""
    bits = np.asarray(bits, dtype=bool)
    if bits.shape != (H, W):
        raise ValueError("logo must be 48x8, got %dx%d" % (bits.shape[1], bits.shape[0]))
    out = bytearray(LOGO_LEN)
    for y in range(H):
        for x in range(W):
            if bits[y, x]:
                half, row, col = y // 4, y % 4, x // 4
                i = half * 24 + col * 2 + row // 2
                out[i] |= 1 << (7 - 4 * (row % 2) - x % 4)
    return bytes(out)


def decode(data):
    """48 header bytes -> (8, 48) bool array (True = lit/dark pixel)."""
    data = bytes(data)
    if len(data) != LOGO_LEN:
        raise ValueError("logo is 48 bytes")
    bits = np.zeros((H, W), dtype=bool)
    for y in range(H):
        half, row = y // 4, y % 4
        for x in range(W):
            b = data[half * 24 + (x // 4) * 2 + row // 2]
            bits[y, x] = (b >> (7 - 4 * (row % 2) - x % 4)) & 1
    return bits


def from_text(word):
    """A word in the 3x5 font, centred; two-pixel-wide letters when the word is short enough."""
    word = word.upper()
    bad = sorted({c for c in word if c not in FONT})
    if bad:
        raise ValueError("no glyph for %s (letters, digits, ! ? - . * + and space)" % "".join(bad))
    glyphs = [FONT[c] for c in word]
    for sx, gap in ((2, 2), (1, 1)):
        width = len(glyphs) * (3 * sx + gap) - gap
        if width <= W:
            break
    else:
        raise ValueError("'%s' is too long: at most 12 characters fit in 48 pixels" % word)
    bits = np.zeros((H, W), dtype=bool)
    x = (W - width) // 2
    for g in glyphs:
        bits[1:6, x:x + 3 * sx] = np.repeat(g, sx, axis=1)
        x += 3 * sx + gap
    return bits


def from_image(path, fit="crop", threshold=None, invert=False):
    """A picture -> 48x8 bits. fit=crop takes the busiest 6:1 band; squash fits the whole picture.
    Dark pixels become lit logo pixels (the logo is dark ink on a light screen)."""
    from PIL import Image
    im = Image.open(path).convert("L")
    if fit == "crop":
        w, h = im.size
        bh = max(1, min(h, round(w / 6)))
        bw = min(w, bh * 6)
        g = np.asarray(im, dtype=np.float32)
        # the band with the most edge detail, so a face/tag beats an empty sky
        rows = np.abs(np.diff(g, axis=1)).sum(axis=1) + np.r_[np.abs(np.diff(g, axis=0)).sum(axis=1), 0]
        csum = np.r_[0, np.cumsum(rows)]
        top = int(np.argmax(csum[bh:] - csum[:-bh])) if h > bh else 0
        left = (w - bw) // 2
        im = im.crop((left, top, left + bw, top + bh))
    elif fit != "squash":
        raise ValueError("fit is crop or squash")
    g = np.asarray(im.resize((W, H), Image.LANCZOS), dtype=np.float32)
    t = float(g.mean()) if threshold is None else float(threshold)
    bits = g < t
    if g.max() - g.min() < 8:  # a flat picture: nothing to threshold, keep it blank rather than all-lit
        bits[:] = False
    return ~bits if invert else bits


def glitch(data, seed=0, flips=24, smears=3):
    """Corrupt a logo the RTC way: seeded bit flips plus a few smeared (duplicated) bytes."""
    rng = random.Random(seed)
    b = bytearray(data)
    for _ in range(flips):
        b[rng.randrange(LOGO_LEN)] ^= 1 << rng.randrange(8)
    for _ in range(smears):
        i = rng.randrange(LOGO_LEN - 1)
        b[i + 1] = b[i]
    return bytes(b)


def header_checksum(rom):
    c = 0
    for v in rom[0x134:0x14D]:
        c = (c - v - 1) & 0xFF
    return c


def global_checksum(rom):
    return (sum(rom) - rom[0x14E] - rom[0x14F]) & 0xFFFF


def read_logo(rom):
    if len(rom) < 0x150:
        raise ValueError("not a Game Boy ROM (shorter than its header)")
    return bytes(rom[LOGO_AT:LOGO_AT + LOGO_LEN])


def patch(rom, logo):
    """Return the ROM with `logo` (48 bytes) in its header; header + global checksums recomputed."""
    read_logo(rom)
    r = bytearray(rom)
    r[LOGO_AT:LOGO_AT + LOGO_LEN] = bytes(logo)
    r[0x14D] = header_checksum(r)
    g = global_checksum(r)
    r[0x14E], r[0x14F] = g >> 8, g & 0xFF
    return bytes(r)


def preview(bits, scale=8):
    """The logo as an RGB array, dark ink on the DMG's light green-grey."""
    img = np.where(np.asarray(bits)[..., None], np.uint8([15, 56, 15]), np.uint8([200, 212, 160]))
    return np.repeat(np.repeat(img, scale, axis=0), scale, axis=1).astype(np.uint8)


def boot_frames(rom_bytes, model="gbc", frames=200, every=10, path="cart.gbc"):
    """Run the cart's boot in SameBoy (one core per process: call from a fresh process) -> sampled frames."""
    from .emu import Emu
    e = Emu(path, core="sameboy", rom_bytes=rom_bytes, options={"sameboy_model": MODELS[model]})
    try:
        return e.run(frames)[::every]
    finally:
        e.close()
