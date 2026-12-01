"""MEGA DRIVE / GENESIS art cart (md-art): the stills become a real Sega cartridge whose screen is driven by
lists the console re-reads from its own RAM sixty times a second.

    python3 -m romrot md-art art1.png art2.png --out show.gen [--seconds 4] [--wave] [--cycle]

Each picture is 320x224, 1120 tiles, four 15-colour palettes (every 8x8 tile picks one), shown on plane A with a
second copy on plane B behind it (it appears wherever damage punches a hole in plane A, and it scrolls on its own).

What makes it a glitch instrument: at start-up the cart copies a small block into work RAM, and every refresh it
sends that block to the video chip. So these are live, separate things to corrupt (file offsets in <out>.map.json;
the RAM copies sit at the same order from RAM offset 0):

    vars       frame counter, roll switches and speeds, slide length
    regs       the 19 video registers (mode, plane addresses, scroll mode, backdrop, plane size ...)
    palette    64 colours, re-sent every refresh
    vscroll    20 columns x 2 planes of vertical scroll
    hscroll    224 lines x 2 planes of horizontal scroll
    tiles      (ROM) the tile pictures, 32 bytes each, per slide
    map        (ROM) which tile and which palette sits where, per slide and per plane

The roll switches make damage travel: with hscroll roll on, a wrong value in one line slides down the screen forever.
The player is hand-encoded 68000 (no assembler or SDK needed). Checksum and header are valid.
"""
import json
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

W, H, COLS, ROWS = 320, 224, 40, 28
NTILES = COLS * ROWS
RAM = 0x00FF0000
MAX_SLIDES = 96
CODE_AT = 0x200

# RAM block layout (word offsets are fixed so the player can address them)
VARS_AT = 0                                   # 8 words: cnt, hroll, hmask, vroll, vmask, croll, cmask, hold
REGS_AT = 16                                  # 19 words
SCRIPT_AT = 56
PAL_AT = SCRIPT_AT + 6                        # after count word + control long
VS_AT = PAL_AT + 128 + 6
HS_AT = VS_AT + 80 + 6
RAM_BLOCK = HS_AT + 896 + 2                   # + terminator

REGS = (0x8004, 0x8144, 0x8230, 0x833C, 0x8407, 0x856C, 0x8600, 0x8700, 0x8800, 0x8900, 0x8AFF, 0x8B07, 0x8C81,
        0x8D3F, 0x8E00, 0x8F02, 0x9001, 0x9100, 0x9200)


def vram_write(addr):
    return 0x40000000 | ((addr & 0x3FFF) << 16) | (addr >> 14)


class M68:
    """Just enough 68000: raw words plus labels for short branches, dbra, bsr.w and absolute-long operands."""

    def __init__(self, base):
        self.base, self.w, self.labels, self.fix = base, [], {}, []

    def here(self):
        return self.base + 2 * len(self.w)

    def label(self, n):
        self.labels[n] = self.here()

    def emit(self, *ws):
        self.w.extend(x & 0xFFFF for x in ws)

    def long(self, v):
        self.emit(v >> 16, v)

    def absl(self, name):                       # 32-bit absolute address of a label
        self.fix.append(("l", len(self.w), name))
        self.emit(0, 0)

    def bcc(self, op, name):                    # 8-bit branch: op is the high byte (0x60 bra, 0x66 bne, 0x67 beq, 0x6B bmi, 0x61 bsr)
        self.fix.append(("b", len(self.w), name))
        self.emit(op << 8)

    def bccw(self, op, name):                   # the same with a 16-bit reach
        self.emit(op << 8)
        self.fix.append(("w", len(self.w), name))
        self.emit(0)

    def dbra(self, reg, name):
        self.emit(0x51C8 | reg)
        self.fix.append(("w", len(self.w), name))
        self.emit(0)

    def bsr(self, name):
        self.emit(0x6100)
        self.fix.append(("w", len(self.w), name))
        self.emit(0)

    def assemble(self):
        w = list(self.w)
        for kind, at, name in self.fix:
            t = self.labels[name]
            if kind == "l":
                w[at], w[at + 1] = t >> 16, t & 0xFFFF
            elif kind == "b":
                d = t - (self.base + 2 * at + 2)
                if not -128 <= d <= 127 or d == 0:
                    raise ValueError("short branch to %s out of range" % name)
                w[at] |= d & 0xFF
            else:
                w[at] = (t - (self.base + 2 * at)) & 0xFFFF
        return struct.pack(">%dH" % len(w), *w)


def player(n_slides):
    """The 68000 program. Labels it needs resolved by the caller: ramimg, slidetab (absolute ROM addresses)."""
    m = M68(CODE_AT)
    ram = lambda off: m.long(RAM + off)
    m.label("start")
    m.emit(0x46FC, 0x2700)                      # move.w #$2700,sr         no interrupts
    m.emit(0x2E7C); m.long(0x00FFFE00)          # movea.l #$FFFE00,sp
    m.emit(0x1039); m.long(0x00A10001)          # move.b $A10001,d0        console version
    m.emit(0x0200, 0x000F)                      # andi.b #$0F,d0
    m.bcc(0x67, "notmss")                       # beq.s
    m.emit(0x23FC); m.long(0x53454741); m.long(0x00A14000)   # move.l #'SEGA',$A14000   (licence latch on later consoles)
    m.label("notmss")
    m.emit(0x4BF9); m.long(0x00C00000)          # lea $C00000,a5           video data port; 4(a5) = control
    m.emit(0x4A6D, 0x0004)                      # tst.w 4(a5)
    m.emit(0x41F9); m.absl("ramimg")            # lea ramimg,a0
    m.emit(0x43F9); m.long(RAM)                 # lea $FF0000,a1
    m.emit(0x303C, RAM_BLOCK // 2 - 1)          # move.w #n-1,d0
    m.label("cpram")
    m.emit(0x32D8)                              # move.w (a0)+,(a1)+
    m.dbra(0, "cpram")
    m.emit(0x41F9); ram(REGS_AT)                # lea REGS,a0              registers once now: until the display is
    m.emit(0x7012)                              # moveq #18,d0             switched on there is no vertical blank to wait for
    m.label("regs0")
    m.emit(0x3B58, 0x0004)                      # move.w (a0)+,4(a5)
    m.dbra(0, "regs0")
    m.emit(0x7E00)                              # moveq #0,d7              slide number
    m.label("slide")
    m.emit(0x45F9); m.absl("slidetab")          # lea slidetab,a2
    m.emit(0x3007, 0xD040, 0xD040)              # move.w d7,d0 / add.w d0,d0 / add.w d0,d0
    m.emit(0x2072, 0x0000)                      # movea.l (a2,d0.w),a0     this slide's record
    m.emit(0x43F9); ram(PAL_AT)                 # lea PAL,a1               its colours go to the RAM copy
    m.emit(0x703F)                              # moveq #63,d0
    m.label("cppal")
    m.emit(0x32D8)
    m.dbra(0, "cppal")
    m.bsr("script")                             # tiles + both maps -> video RAM
    m.emit(0x3C39); ram(VARS_AT + 14)           # move.w hold,d6
    m.label("frame")
    m.label("w1")
    m.emit(0x302D, 0x0004, 0x0800, 0x0003)      # move.w 4(a5),d0 / btst #3,d0
    m.bcc(0x66, "w1")                           # bne.s: still in the last vertical blank
    m.label("w2")
    m.emit(0x302D, 0x0004, 0x0800, 0x0003)
    m.bcc(0x67, "w2")                           # beq.s: wait for the next one
    m.emit(0x47F9); ram(VARS_AT)                # lea VARS,a3
    m.emit(0x5253, 0x3413)                      # addq.w #1,(a3) / move.w (a3),d2
    for flag, table, words, times, tag in ((2, HS_AT, 448, 2, "h"), (6, VS_AT, 40, 2, "v"), (10, PAL_AT, 64, 1, "c")):
        m.emit(0x4A6B, flag)                    # tst.w flag(a3)
        m.bcc(0x67, "no" + tag)
        m.emit(0x3002, 0xC06B, flag + 2)        # move.w d2,d0 / and.w mask(a3),d0
        m.bcc(0x66, "no" + tag)
        for _ in range(times):
            m.emit(0x41F9); ram(table)          # lea table,a0
            m.emit(0x303C, words - 2)           # move.w #words-2,d0
            m.bsr("roll")
        m.label("no" + tag)
    m.emit(0x41F9); ram(REGS_AT)                # lea REGS,a0
    m.emit(0x7012)                              # moveq #18,d0
    m.label("regs")
    m.emit(0x3B58, 0x0004)                      # move.w (a0)+,4(a5)
    m.dbra(0, "regs")
    m.emit(0x41F9); ram(SCRIPT_AT)              # lea SCRIPT,a0
    m.bsr("script")
    m.dbra(6, "frame")
    m.emit(0x5247, 0xBE7C, n_slides)            # addq.w #1,d7 / cmp.w #n,d7
    m.bccw(0x66, "slide")
    m.emit(0x7E00)
    m.bccw(0x60, "slide")
    m.label("script")                           # records: count-1, control long, count words; a negative count ends
    m.emit(0x3018)                              # move.w (a0)+,d0
    m.bcc(0x6B, "sdone")
    m.emit(0x2B58, 0x0004)                      # move.l (a0)+,4(a5)
    m.label("sloop")
    m.emit(0x3A98)                              # move.w (a0)+,(a5)
    m.dbra(0, "sloop")
    m.bcc(0x60, "script")
    m.label("sdone")
    m.emit(0x4E75)                              # rts
    m.label("roll")                             # barrel-roll a table of d0+2 words at a0 up by one word
    m.emit(0x3210, 0x43E8, 0x0002)              # move.w (a0),d1 / lea 2(a0),a1
    m.label("rloop")
    m.emit(0x30D9)                              # move.w (a1)+,(a0)+
    m.dbra(0, "rloop")
    m.emit(0x3081, 0x4E75)                      # move.w d1,(a0) / rts
    return m


# ------------------------------------------------------------------ picture -> tiles
def fit(path):
    with Image.open(path) as im:
        return np.array(ImageOps.fit(im.convert("RGB"), (W, H), Image.LANCZOS), np.uint8)


def _median_cut(px, n):
    """px: (k, 3) values 0..7 -> (n, 3) palette, values 0..7."""
    if len(px) == 0:
        return np.zeros((n, 3), int)
    im = Image.fromarray((px.astype(np.uint8) * 36).reshape(-1, 1, 3))
    q = im.quantize(n, method=Image.MEDIANCUT, dither=Image.NONE)
    pal = np.array(q.getpalette()[:n * 3], float).reshape(-1, 3)
    pal = np.clip(np.round(pal / 36), 0, 7).astype(int)
    if len(pal) < n:
        pal = np.concatenate([pal, np.repeat(pal[-1:], n - len(pal), 0)])
    return pal


def quantize(rgb, iters=4):
    """(224, 320, 3) -> palettes (4, 15, 3) in 0..7, tile palette numbers (1120,), pixel indices (1120, 8, 8) in 1..15."""
    q = (rgb.astype(int) + 16).clip(0, 255) >> 5
    tiles = q.reshape(ROWS, 8, COLS, 8, 3).swapaxes(1, 2).reshape(NTILES, 64, 3).astype(np.int16)
    lum = (tiles.mean(1) * [3, 6, 1]).sum(1)
    rank = np.argsort(np.argsort(lum, kind="stable"), kind="stable")
    assign = (rank * 4 // NTILES).astype(int)                  # start: four brightness bands
    pals = None
    for _ in range(iters):
        pals = np.stack([_median_cut(tiles[assign == p].reshape(-1, 3) if (assign == p).any() else tiles.reshape(-1, 3), 15)
                         for p in range(4)]).astype(np.int16)
        d = ((tiles[:, :, None, None, :] - pals[None, None]) ** 2).sum(-1)      # (tiles, 64, 4, 15)
        err = d.min(-1).sum(1)                                                 # (tiles, 4)
        assign = err.argmin(1)
    d = ((tiles[:, :, None, :] - pals[assign][:, None]) ** 2).sum(-1)          # (tiles, 64, 15)
    idx = d.argmin(-1).reshape(NTILES, 8, 8) + 1
    return pals, assign, idx


def encode_slide(rgb):
    """-> (palette 128 B, tiles 35840 B, map plane A 4096 B, map plane B 4096 B), all big-endian as the console wants."""
    pals, assign, idx = quantize(rgb)
    cram = np.zeros((4, 16), int)
    cram[:, 1:] = pals[:, :, 0] << 1 | pals[:, :, 1] << 5 | pals[:, :, 2] << 9
    cram[:, 0] = cram[0, 1]                                    # backdrop = a colour of the picture, not black
    pal_b = struct.pack(">64H", *cram.flatten().tolist())
    nib = idx.reshape(NTILES, 8, 4, 2)
    tiles_b = (nib[..., 0] << 4 | nib[..., 1]).astype(np.uint8).tobytes()
    ent = (assign << 13 | np.arange(NTILES)).reshape(ROWS, COLS)
    plane = np.tile(ent, (2, 2))[:32, :64]                     # the picture wraps to fill the 64x32 plane
    map_b = struct.pack(">2048H", *plane.flatten().tolist())
    return pal_b, tiles_b, map_b, map_b


def decode_slide(pal_b, tiles_b, map_b):
    """What the screen should show (for previews and tests)."""
    cram = np.array(struct.unpack(">64H", pal_b))
    rgb = np.stack([(cram >> 1) & 7, (cram >> 5) & 7, (cram >> 9) & 7], 1) * 36
    t = np.frombuffer(tiles_b, np.uint8).reshape(NTILES, 8, 4)
    px = np.stack([t >> 4, t & 15], -1).reshape(NTILES, 8, 8)
    ent = np.array(struct.unpack(">2048H", map_b)).reshape(32, 64)[:ROWS, :COLS]
    out = np.zeros((H, W, 3), np.uint8)
    for r in range(ROWS):
        for c in range(COLS):
            e = ent[r, c]
            out[r * 8:r * 8 + 8, c * 8:c * 8 + 8] = rgb[((e >> 13) & 3) * 16 + px[e & 0x7FF]]
    return out


def ram_block(hold, wave, hroll, vroll, cycle):
    """The block copied to RAM at start-up and sent to the video chip every refresh."""
    hs = [0] * 448
    vs = [0] * 40
    if wave:
        for y in range(224):
            hs[2 * y] = int(round(wave * np.sin(2 * np.pi * y / 112))) & 0x3FF
            hs[2 * y + 1] = int(round(-wave * 2 * np.sin(2 * np.pi * y / 224))) & 0x3FF
    b = struct.pack(">8H", 0, 1 if hroll else 0, 0, 1 if vroll else 0, 7, 1 if cycle else 0, 3, max(1, min(0xFFFF, hold)) - 1)
    b = b.ljust(REGS_AT * 1, b"\0") + struct.pack(">19H", *REGS)
    b = b.ljust(SCRIPT_AT, b"\0")
    b += struct.pack(">HI", 63, 0xC0000000) + b"\0" * 128               # colours (filled per slide)
    b += struct.pack(">HI", 39, 0x40000010) + struct.pack(">40H", *vs)   # vertical scroll RAM
    b += struct.pack(">HI", 447, vram_write(0xFC00)) + struct.pack(">448H", *hs)
    b += struct.pack(">H", 0xFFFF)
    assert len(b) == RAM_BLOCK
    return b


def fix_checksum(rom):
    s = sum(struct.unpack(">%dH" % ((len(rom) - 0x200) // 2), bytes(rom[0x200:]))) & 0xFFFF
    rom[0x18E:0x190] = struct.pack(">H", s)


def build_rom(slides, hold=240, wave=0, hroll=False, vroll=False, cycle=False, title="ROMROT ART"):
    """slides: list of encode_slide() tuples. Returns (rom bytes, regions dict)."""
    if not 1 <= len(slides) <= MAX_SLIDES:
        raise ValueError("a Mega Drive art cart holds 1-%d pictures, got %d" % (MAX_SLIDES, len(slides)))
    m = player(len(slides))
    code_len = len(m.w) * 2
    at = CODE_AT + code_len
    at += -at % 2
    m.labels["ramimg"] = at
    ramimg = ram_block(hold, wave, hroll or bool(wave), vroll, cycle)
    tab_at = at + len(ramimg)
    m.labels["slidetab"] = tab_at
    rec_at = tab_at + 4 * len(slides)
    regions = {"vars": [[at + VARS_AT, at + VARS_AT + 16]], "regs": [[at + REGS_AT, at + REGS_AT + 38]],
               "vscroll": [[at + VS_AT, at + VS_AT + 80]], "hscroll": [[at + HS_AT, at + HS_AT + 896]],
               "palette": [], "tiles": [], "map": []}
    body, table = b"", b""
    for pal_b, tiles_b, map_a, map_b in slides:
        table += struct.pack(">I", rec_at + len(body))
        s = rec_at + len(body)
        regions["palette"].append([s, s + 128])
        regions["tiles"].append([s + 128 + 6, s + 128 + 6 + len(tiles_b)])
        ma = s + 128 + 6 + len(tiles_b) + 6
        regions["map"] += [[ma, ma + 4096], [ma + 4096 + 6, ma + 4096 + 6 + 4096]]
        body += (pal_b + struct.pack(">HI", NTILES * 16 - 1, vram_write(0)) + tiles_b
                 + struct.pack(">HI", 2047, vram_write(0xC000)) + map_a
                 + struct.pack(">HI", 2047, vram_write(0xE000)) + map_b + struct.pack(">H", 0xFFFF))
    code = m.assemble()
    rom = bytearray(CODE_AT) + code
    rom += b"\0" * (at - len(rom)) + ramimg + table + body
    rom += b"\xff" * (-len(rom) % 0x2000)
    if len(rom) > 4 << 20:
        raise ValueError("too many pictures for a 4 MB cartridge")
    struct.pack_into(">II", rom, 0, 0x00FFFE00, CODE_AT)
    for v in range(2, 64):                                     # every exception restarts the show
        struct.pack_into(">I", rom, v * 4, CODE_AT)
    hdr = (b"SEGA MEGA DRIVE " + b"(C)ROMROT 2026  ".ljust(16) + title.encode()[:48].ljust(48) + title.encode()[:48].ljust(48)
           + b"GM 00000000-00" + b"\0\0" + b"J".ljust(16) + struct.pack(">IIII", 0, len(rom) - 1, 0xFF0000, 0xFFFFFF)
           + b" " * 12 + b" " * 12 + b"made with romrot".ljust(40) + b"JUE".ljust(16))
    assert len(hdr) == 0x100
    rom[0x100:0x200] = hdr
    fix_checksum(rom)
    return bytes(rom), regions


WHAT = {"vars": "frame counter, then switch+speed mask for the hscroll roll, vscroll roll and colour cycle, then slide length",
        "regs": "the 19 video registers as 0x8Nvv words (N = register, vv = value)",
        "palette": "64 colours, 2 bytes each (0000BBB0GGG0RRR0), per slide",
        "vscroll": "vertical scroll: 20 columns x (plane A, plane B), 2 bytes each",
        "hscroll": "horizontal scroll: 224 lines x (plane A, plane B), 2 bytes each",
        "tiles": "tile pictures: 32 bytes each, 4 bits per pixel, per slide",
        "map": "which tile sits where: 2 bytes per cell (priority, palette, flips, tile number), plane A then plane B"}
UNIT = {"vars": 2, "regs": 2, "palette": 2, "vscroll": 4, "hscroll": 4, "tiles": 32, "map": 2}


def make_art_rom(images, out, seconds=4.0, wave=0, hroll=False, vroll=False, cycle=False, previews=None, log=print):
    images = [Path(p) for p in images]
    if len(images) == 1 and images[0].is_dir():
        exts = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
        images = sorted(p for p in images[0].iterdir() if p.suffix.lower() in exts and not p.name.startswith("."))
    if not images:
        raise ValueError("no images given")
    if len(images) > MAX_SLIDES:
        log("%d images found; using the first %d" % (len(images), MAX_SLIDES))
        images = images[:MAX_SLIDES]
    slides = [encode_slide(fit(p)) for p in images]
    hold = max(1, int(round(seconds * 60)))
    rom, regions = build_rom(slides, hold, wave, hroll, vroll, cycle)
    out = Path(out)
    out.write_bytes(rom)
    if previews:
        Path(previews).mkdir(parents=True, exist_ok=True)
        for p, s in zip(images, slides):
            Image.fromarray(decode_slide(s[0], s[1], s[2])).save(Path(previews) / (p.stem + ".md.png"))
    meta = {"kind": "md-art", "console": "md", "sources": [str(p) for p in images], "slides": len(slides), "seconds": seconds,
            "refreshes_per_slide": hold, "rom_bytes": len(rom), "ram_copy": "the vars..hscroll block is copied to RAM offset 0 "
            "at start-up, in the same order; live corruption of work RAM hits the copies",
            "ram_words_swapped": "both Mega Drive cores show 68000 RAM as host-order 16-bit words: each byte pair is "
            "swapped compared with the file",
            "ram_regions": {"vars": [VARS_AT, VARS_AT + 16], "regs": [REGS_AT, REGS_AT + 38], "palette": [PAL_AT, PAL_AT + 128],
                            "vscroll": [VS_AT, VS_AT + 80], "hscroll": [HS_AT, HS_AT + 896]},
            "regions": {k: {"ranges": v, "unit": UNIT[k], "what": WHAT[k]} for k, v in regions.items()}}
    Path(str(out) + ".map.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    log("%s: %d slides, %.1f s each, %d KB" % (out, len(slides), seconds, len(rom) // 1024))
    return meta
