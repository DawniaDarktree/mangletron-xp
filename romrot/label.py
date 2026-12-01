"""`romrot label`: CART LABEL MAKER. A finished piece gets a title, a cartridge label, a box front and a sticker.

Title: from a seeded word bank (no AI call), or `--title`. Upper-case letters, digits and spaces only, since those
are what the header fields hold and what the 3x5 pixel font draws.
Header (rules from Pan Docs "The Cartridge Header" and GBATEK "GBA Cartridge Header", both cited in docs/RESEARCH.md):
- Game Boy: title at 0x134. A CGB cart (0x143 bit 7 set) keeps 0x13F-0x143 (manufacturer code + CGB flag), so it gets
  11 characters; an older cart gets 15 (0x134-0x142; 0x143 is left alone). Then the header checksum 0x14D (checked by
  the boot ROM) and the global checksum 0x14E-0x14F are recomputed (formats._fix_gb).
- GBA: title at 0xA0-0xAB, 12 characters, then the complement byte 0xBD (formats._fix_gba).
- NES: iNES has no title field, so the title goes in the file name and in the sidecar.
Side note (Pan Docs): a CGB picks its colours for an old DMG game from the title bytes, so retitling a DMG cart can
change its colours on a GBC.

Writes beside the piece: <base>.label.png (cart label), <base>.box.png (box front), <base>.sticker.png, <base>.label.json
(title, serial, header bytes), and the titled cart <base>.<ext> (NES: <base>.<TITLE-SLUG>.nes) when a ROM is known."""
import json
import random
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .corrupt import sha1
from .formats import _fix_gb, _fix_gba, detect, gb_header_problems, gba_complement
from .logoart import FONT

ADJ = ["HAUNTED", "MELTING", "FORBIDDEN", "TURBO", "SAD", "COSMIC", "BROKEN", "LOVELY", "SECRET", "HOLLOW", "NEON",
       "SOFT", "FERAL", "VELVET", "STATIC", "DREAMING", "MOLTEN", "LOST", "BAD", "SUPER", "TINY", "ETERNAL", "WET", "GHOST"]
NOUN = ["PICNIC", "MOTHS", "CASTLE", "BABY", "ORCHARD", "MIRROR", "TEETH", "GARDEN", "PILOT", "OCEAN", "CAKE", "SAINT",
        "ENGINE", "DOGS", "WITCH", "TAPE", "PALACE", "HEART", "FEVER", "SWAMP", "ANGEL", "LEMON", "TOWER", "BUNNY"]
TAIL = ["", "", "", "II", "3", "64", "DX", "EX", "ZERO", "99", "XL", "JR"]
PATTERNS = ["{A} {N}", "{A} {N} {T}", "{N} OF {N2}", "{A} {A2} {N}", "{N} {T}", "THE {A} {N}"]
SEALS = ["LICENSED BY NOBODY", "NOT APPROVED", "SEAL OF NOBODY", "UNOFFICIAL"]
CREAM, INK = (244, 236, 214), (24, 20, 30)


def clean_title(t):
    t = re.sub(r"[^A-Z0-9 ]", "", str(t).upper())
    return re.sub(r" +", " ", t).strip()


def fit_title(t, n):
    """Squeeze a title into n header characters: as is, then without a leading THE, then without spaces, then cut."""
    t = clean_title(t)
    for cand in (t, re.sub(r"^THE ", "", t), t.replace(" ", ""), re.sub(r"^THE ", "", t).replace(" ", "")):
        if len(cand) <= n:
            return cand
    return re.sub(r"^THE ", "", t).replace(" ", "")[:n]


def make_title(seed, limit=24):
    """Seeded title from the word bank that fits `limit` characters."""
    rng = random.Random("label|%s" % seed)
    for _ in range(50):
        t = rng.choice(PATTERNS).format(A=rng.choice(ADJ), A2=rng.choice(ADJ), N=rng.choice(NOUN), N2=rng.choice(NOUN),
                                        T=rng.choice(TAIL))
        t = clean_title(t)
        if len(t) <= limit:
            return t
    return fit_title(t, limit)


def serial(seed, console):
    rng = random.Random("serial|%s" % seed)
    code = "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(3))
    return "%s-%s-%s" % ({"nes": "NES", "gb": "DMG", "gbc": "CGB", "gba": "AGB"}.get(console, "ROM"), code,
                         rng.choice(["USA", "EUR", "JPN", "NOE", "XXX"]))


# ------------------------------------------------------------------ ROM header
def console_of(data):
    f = detect(data).name
    if f == "raw" and len(data) >= 0xC0 and data[0xB2] == 0x96:
        return "gba"  # homebrew GBA without the logo bytes (e.g. roms/hello): the fixed 0x96 at 0xB2 still marks it
    return {"ines": "nes", "nes2": "nes"}.get(f, f)


def title_field(data):
    """(start, length) of the title bytes this cart may take, or None (NES)."""
    c = console_of(data)
    if c in ("gb", "gbc"):
        return (0x134, 11) if data[0x143] & 0x80 else (0x134, 15)
    if c == "gba":
        return (0xA0, 12)
    return None


def retitle(data, title):
    """-> (new bytes, title as written). Fixes the checksums; GB carts are checked with gb_header_problems."""
    buf = bytearray(data)
    f = title_field(buf)
    if f is None:
        return bytes(buf), clean_title(title)
    at, n = f
    t = fit_title(title, n)
    buf[at:at + n] = t.encode("ascii").ljust(n, b"\0")
    if console_of(buf) == "gba":
        _fix_gba(buf)
        assert buf[0xBD] == gba_complement(buf)
    else:
        had = gb_header_problems(bytes(data))
        _fix_gb(buf)
        new = gb_header_problems(bytes(buf))
        if new and not had:
            raise ValueError("retitled header does not validate: %s" % "; ".join(new))
    return bytes(buf), t


def read_title(data):
    f = title_field(data)
    if f is None:
        return None
    at, n = f
    return bytes(data[at:at + n]).split(b"\0")[0].decode("ascii", "replace")


# ------------------------------------------------------------------ pictures
def pixel_text(text, scale, colour=INK):
    """The 3x5 font as an RGBA image, `scale` screen pixels per font pixel, one column between letters."""
    glyphs = [FONT.get(c, FONT["?"]) for c in text.upper()]
    w = max(1, len(glyphs) * 4 - 1)
    a = np.zeros((5, w), bool)
    for i, g in enumerate(glyphs):
        a[:, i * 4:i * 4 + 3] = g
    im = Image.new("RGBA", (w, 5), (0, 0, 0, 0))
    px = np.zeros((5, w, 4), np.uint8)
    px[a] = list(colour) + [255]
    im = Image.fromarray(px, "RGBA")
    return im.resize((w * scale, 5 * scale), Image.NEAREST)


def _wrap(title, per_line):
    lines, cur = [], ""
    for w in title.split(" "):
        if cur and len(cur) + 1 + len(w) > per_line:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    return lines + ([cur] if cur else [])


def _paste_text(canvas, text, box, max_scale, colour=INK, per_line=12):
    """Centre wrapped pixel text inside box=(x0, y0, x1, y1), as big as fits up to max_scale."""
    x0, y0, x1, y1 = box
    lines = _wrap(text, per_line)
    for s in range(max_scale, 0, -1):
        ims = [pixel_text(l, s, colour) for l in lines]
        h = sum(i.height for i in ims) + s * 2 * (len(ims) - 1)
        if max(i.width for i in ims) <= x1 - x0 and h <= y1 - y0:
            y = y0 + (y1 - y0 - h) // 2
            for i in ims:
                canvas.alpha_composite(i, (x0 + (x1 - x0 - i.width) // 2, y))
                y += i.height + s * 2
            return s
    return 0


def _art(still, size):
    from PIL import ImageOps
    s = Image.open(still).convert("RGB") if not isinstance(still, Image.Image) else still.convert("RGB")
    return ImageOps.fit(s, size, Image.NEAREST if s.width < size[0] else Image.LANCZOS)


def _seal(canvas, text, centre, r):
    d = ImageDraw.Draw(canvas)
    cx, cy = centre
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(196, 160, 60), outline=INK, width=3)
    d.ellipse([cx - r + 7, cy - r + 7, cx + r - 7, cy + r - 7], outline=INK, width=2)
    _paste_text(canvas, text, (cx - r + 12, cy - r + 14, cx + r - 12, cy + r - 14), 4, INK, per_line=8)


def cart_label(still, title, ser, console, seed):
    """600x480 label: art window, title band, serial, seal."""
    rng = random.Random("look|%s" % seed)
    band = tuple(rng.choice([(200, 30, 60), (30, 60, 160), (20, 120, 90), (120, 40, 150), (220, 120, 20)]))
    W, H = 600, 480
    c = Image.new("RGBA", (W, H), CREAM + (255,))
    d = ImageDraw.Draw(c)
    d.rectangle([0, 0, W - 1, 64], fill=band)
    _paste_text(c, {"nes": "NES CART", "gb": "GAME BOY", "gbc": "GAME BOY COLOR", "gba": "GAME BOY ADVANCE"}.get(console, "CARTRIDGE"),
                (16, 12, W - 16, 54), 6, CREAM, per_line=20)
    c.paste(_art(still, (W - 40, 270)), (20, 78))
    d.rectangle([19, 77, W - 20, 348], outline=INK, width=3)
    _paste_text(c, title, (24, 356, W - 130, 450), 6, INK, per_line=14)
    _paste_text(c, ser, (24, 452, W - 130, 476), 3, (90, 80, 90), per_line=20)
    _seal(c, rng.choice(SEALS), (W - 64, 412), 52)
    return c.convert("RGB")


def box_front(still, title, ser, console, seed):
    """600x840 box front: big title, art, corner badge, seal."""
    rng = random.Random("box|%s" % seed)
    bg = tuple(rng.choice([(20, 16, 40), (60, 10, 30), (10, 40, 50), (40, 40, 40)]))
    W, H = 600, 840
    c = Image.new("RGBA", (W, H), bg + (255,))
    d = ImageDraw.Draw(c)
    for y in range(0, H, 8):  # scanline stripes
        d.line([0, y, W, y], fill=tuple(min(255, v + 12) for v in bg), width=2)
    _paste_text(c, title, (24, 24, W - 24, 200), 9, (255, 236, 120), per_line=10)
    c.paste(_art(still, (W - 64, 480)), (32, 220))
    d.rectangle([30, 218, W - 31, 701], outline=(255, 236, 120), width=4)
    d.rectangle([24, 730, 250, 800], fill=(255, 236, 120))
    _paste_text(c, {"nes": "8 BIT", "gb": "4 SHADES", "gbc": "COLOR", "gba": "32 BIT"}.get(console, "ROM"),
                (30, 736, 244, 794), 6, INK, per_line=10)
    _paste_text(c, ser, (24, 806, 330, 832), 3, (220, 220, 220), per_line=20)
    _seal(c, rng.choice(SEALS), (W - 90, 765), 68)
    return c.convert("RGB")


def sticker(label_im):
    return label_im.resize((240, 192), Image.LANCZOS)


# ------------------------------------------------------------------ the tool
def piece_files(piece):
    """piece = base path, its PNG or its recipe -> (base, still, recipe dict or {})."""
    p = Path(piece)
    for suf in (".recipe.json", ".png"):
        if p.name.endswith(suf):
            p = p.with_name(p.name[:-len(suf)])
    still = p.with_name(p.name + ".png")
    if not still.exists():
        raise ValueError("no still %s for this piece" % still)
    rp = p.with_name(p.name + ".recipe.json")
    rec = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    return p, still, rec


def find_rom(base, rec, rom=None):
    if rom:
        return Path(rom)
    for ext in (".nes", ".gbc", ".gb", ".gba"):
        q = base.with_name(base.name + ext)
        if q.exists():
            return q
    return None


def label(piece, seed=None, title=None, rom=None):
    """Label one piece. Returns the label.json dict."""
    base, still, rec = piece_files(piece)
    seed = rec.get("seed", 1) if seed is None else seed
    romp = find_rom(base, rec, rom)
    data = romp.read_bytes() if romp else None
    console = console_of(data) if data else {"gbc": "gbc", "gba": "gba"}.get(rec.get("console"), rec.get("console", "nes"))
    t = fit_title(title, 32) if title else make_title(seed, 24)  # the label shows this; the header gets what fits
    if not t:
        raise ValueError("the title has no letters or digits left")
    ser = serial(seed, console)
    out = {"romrot_label": 1, "piece": base.name, "seed": seed, "title": t, "serial": ser, "console": console,
           "files": {}}
    if data is not None:
        new, written = retitle(data, t)
        if console == "nes":
            slug = re.sub(r"[^A-Z0-9]+", "-", t).strip("-")
            cart = base.with_name("%s.%s.nes" % (base.name, slug))
        else:
            cart = base.with_name(base.name + romp.suffix)
        cart.write_bytes(new)
        out["cart"] = {"file": cart.name, "source_sha1": sha1(data), "sha1": sha1(new), "header_title": written if console != "nes" else None,
                       "title_field": None if title_field(new) is None else ["0x%X" % title_field(new)[0], title_field(new)[1]]}
        if console in ("gb", "gbc"):
            out["cart"]["header_problems"] = gb_header_problems(new)
        if console == "gba":
            out["cart"]["complement_ok"] = new[0xBD] == gba_complement(new)
    lab = cart_label(still, t, ser, console, seed)
    for kind, im in (("label", lab), ("box", box_front(still, t, ser, console, seed)), ("sticker", sticker(lab))):
        f = base.with_name("%s.%s.png" % (base.name, kind))
        im.save(f)
        out["files"][kind] = f.name
    base.with_name(base.name + ".label.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    return out
