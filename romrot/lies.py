"""HEADER LIES: tell the machine something false about the cartridge, on purpose.

`lie(data, about, to, seed)` rewrites ONE header field and re-makes the checksums so the cart still gets past the
boot logo. Every lie comes back as plain byte writes (a recipe layer marked "lie"), so it replays byte-identical.
Fields per console are listed in docs/HOOD.md with their source (Pan Docs / nesdev / Sega header notes) and what the
libretro core actually does with them.
"""
import random

from .formats import detect, _fix_gb, _fix_gba, _fix_md

# Per-console field tables: name -> dict(about, choices, ignored)
#   choices: list of (label, value) the lie may take (what `random` draws from, and what the sweep tries)
#   ignored: text when the core is known to disregard the field (measured in ), else ""


def _nes_console(fmt):
    return fmt.name in ("ines", "nes2")


def _set_mapper(buf, v):
    buf[6] = (buf[6] & 0x0F) | ((v & 0x0F) << 4)
    buf[7] = (buf[7] & 0x0F) | (v & 0xF0)


MAPPERS = [(("mapper %d" % m), m) for m in (0, 1, 2, 3, 4, 5, 7, 9, 10, 11, 19, 21, 23, 25, 34, 66, 69, 71, 78, 206)]

NES = {
    "mapper": ("the mapper number (how the cart's bank-switching is wired)", MAPPERS, _set_mapper, ""),
    "mirroring": ("nametable mirroring: 0 horizontal, 1 vertical (header bit 0)", [("horizontal", 0), ("vertical", 1)],
                  lambda b, v: b.__setitem__(6, (b[6] & ~1) | (v & 1)), ""),
    "fourscreen": ("four-screen VRAM flag (header bit 3)", [("off", 0), ("on", 8)],
                   lambda b, v: b.__setitem__(6, (b[6] & ~8) | (v & 8)), ""),
    "battery": ("battery-backed save flag (header bit 1)", [("off", 0), ("on", 2)],
                lambda b, v: b.__setitem__(6, (b[6] & ~2) | (v & 2)), ""),
    "prgsize": ("PRG size in 16 KB units (byte 4): a lie leaves the file the same size", [("x%d" % n, n) for n in (1, 2, 4, 8)],
                lambda b, v: b.__setitem__(4, v & 0xFF), ""),
    "chrsize": ("CHR size in 8 KB units (byte 5), 0 = CHR-RAM", [("x%d" % n, n) for n in (0, 1, 2, 4)],
                lambda b, v: b.__setitem__(5, v & 0xFF), ""),
}

CART_TYPES = [("ROM only", 0x00), ("MBC1", 0x01), ("MBC1+RAM+battery", 0x03), ("MBC2", 0x05), ("MBC3+timer+battery", 0x0F),
              ("MBC3+RAM+battery", 0x13), ("MBC5", 0x19), ("MBC5+RAM+battery", 0x1B), ("MBC5+rumble", 0x1C),
              ("MBC6", 0x20), ("MBC7 tilt", 0x22), ("HuC1", 0xFF), ("HuC3", 0xFE), ("pocket camera", 0xFC)]

GB = {
    "carttype": ("cartridge type byte $147 (which memory controller the cart claims)", CART_TYPES,
                 lambda b, v: b.__setitem__(0x147, v & 0xFF), ""),
    "romsize": ("ROM size byte $148 (32 KB << n); the file keeps its real size", [("%dKB" % (32 << n), n) for n in range(0, 8)],
                lambda b, v: b.__setitem__(0x148, v & 0xFF), ""),
    "ramsize": ("cart RAM size byte $149", [("none", 0), ("8KB", 2), ("32KB", 3), ("128KB", 4), ("64KB", 5)],
                lambda b, v: b.__setitem__(0x149, v & 0xFF), ""),
    "cgbflag": ("colour flag $143: $80 works on both, $C0 colour only, $00 plain Game Boy", [("dmg", 0x00), ("both", 0x80), ("cgb-only", 0xC0)],
                lambda b, v: b.__setitem__(0x143, v & 0xFF), ""),
    "sgbflag": ("Super Game Boy flag $146 ($03 = SGB features)", [("off", 0x00), ("sgb", 0x03)],
                lambda b, v: b.__setitem__(0x146, v & 0xFF), ""),
    "region": ("destination code $14A: 0 Japan, 1 overseas", [("japan", 0), ("world", 1)],
               lambda b, v: b.__setitem__(0x14A, v & 0xFF), ""),
}

MD = {
    "region": ("region letters at $1F0 (J Japan, U Americas, E Europe)", [("J", b"J   "), ("U", b"U   "), ("E", b"E   "), ("JUE", b"JUE "), ("blank", b"    ")],
               lambda b, v: b.__setitem__(slice(0x1F0, 0x1F4), v), ""),
    "ramrange": ("the header's save-RAM claim at $1B0-$1BB ('RA' $F820 + start/end)",
                 [("none", b"            "), ("odd bytes 200001-203FFF", b"RA\xf8\x20\x00\x20\x00\x01\x00\x20\x3f\xff"),
                  ("even+odd 200000-20FFFF", b"RA\xe8\x40\x00\x20\x00\x00\x00\x20\xff\xff")],
                 lambda b, v: b.__setitem__(slice(0x1B0, 0x1BC), v), ""),
    "devices": ("I/O support string at $190 (J = 3-button pad, 6 = 6-button, M = mouse)", [("3-button", b"J               "), ("6-button", b"6               "), ("mouse", b"M               ")],
                lambda b, v: b.__setitem__(slice(0x190, 0x1A0), v), ""),
    "romend": ("ROM end address at $1A4 (claims a different size than the file)", [("64KB", (0xFFFF).to_bytes(4, "big")), ("1MB", (0xFFFFF).to_bytes(4, "big"))],
               lambda b, v: b.__setitem__(slice(0x1A4, 0x1A8), v), ""),
}

GBA = {
    "gamecode": ("game code at $AC (4 letters; mGBA looks it up only for a few special-hardware games)", [("AAAA", b"AAAA"), ("BPEE", b"BPEE"), ("ZZZZ", b"ZZZZ")],
                 lambda b, v: b.__setitem__(slice(0xAC, 0xB0), v), "mGBA never reads this for our carts (no save-type DB hit): boots identically"),
    "unitcode": ("main unit code $B3 / device type $B4", [("0", 0), ("128", 0x80)], lambda b, v: b.__setitem__(0xB3, v & 0xFF),
                 "mGBA does not read it: boots identically"),
    "version": ("software version $BC", [("1", 1), ("255", 255)], lambda b, v: b.__setitem__(0xBC, v & 0xFF),
                "mGBA does not read it: boots identically"),
}

TABLES = {"nes": NES, "gb": GB, "gbc": GB, "gba": GBA, "md": MD}
FIXUPS = {"gb": _fix_gb, "gbc": _fix_gb, "gba": _fix_gba, "md": _fix_md}


def console_of(data):
    fmt = detect(data)
    if fmt.name in ("ines", "nes2"):
        return "nes", fmt
    if fmt.name in TABLES:
        return fmt.name, fmt
    raise ValueError("header lies need a NES, Game Boy, GBA or Mega Drive cart (this looks like %s)" % fmt.name)


def fields_for(data):
    c, _ = console_of(data)
    return TABLES[c]


def choose(table, about, to, seed, current_bytes=None):
    """Resolve `to` (a label, a number or 'random') to the value for table[about]."""
    desc, choices, setter, ignored = table[about]
    if to is None or str(to).lower() == "random":
        return random.Random(seed).choice(choices)
    for label, v in choices:
        if str(to).lower() == label.lower():
            return label, v
    if isinstance(choices[0][1], (bytes, bytearray)):
        return str(to), str(to).encode("latin-1").ljust(len(choices[0][1]))[:len(choices[0][1])]
    try:
        return str(to), int(str(to), 0)
    except ValueError:
        raise ValueError("%s: %r is not one of %s" % (about, to, ", ".join(l for l, _ in choices)))


def lie(data, about, to="random", seed=1):
    """-> (new bytes, layer dict). The layer holds the byte writes (header field + checksum bytes) and the story."""
    c, fmt = console_of(data)
    table = TABLES[c]
    if about not in table:
        raise ValueError("%s carts have no %r field (have: %s)" % (c, about, ", ".join(sorted(table))))
    label, value = choose(table, about, to, seed)
    buf = bytearray(data)
    table[about][2](buf, value)
    if c in FIXUPS:
        FIXUPS[c](buf)
    units = [{"addr": i, "data": "%02x" % buf[i]} for i in range(min(len(buf), 0x200)) if buf[i] != data[i]]
    layer = {"lie": True, "console": c, "about": about, "to": label, "seed": seed, "units": units,
             "note": table[about][3] or "the core reads this field"}
    return bytes(buf), layer


def all_lies(data):
    """Every (about, label) this cart can be told, for the sweep."""
    return [(a, l) for a, (d, ch, s, ig) in fields_for(data).items() for l, _ in ch]


def describe(console):
    t = TABLES[console]
    return ["%-11s %s%s" % (k, v[0], ("  [ignored by core: %s]" % v[3]) if v[3] else "") for k, v in t.items()]
