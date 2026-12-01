"""ROM format awareness: protected header ranges, named zones, checksum fix-ups."""


class RomFormat:
    def __init__(self, name, size, protected, zones, fixup=None, note=""):
        self.name = name
        self.size = size
        self.protected = protected  # list of (start, end) file-offset ranges never written
        self.zones = zones          # name -> (start, end)
        self._fixup = fixup
        self.note = note

    def is_protected(self, start, end):
        return any(start < pe and end > ps for ps, pe in self.protected)

    def fix(self, data):
        if self._fixup:
            self._fixup(data)

    def zone(self, name):
        if name not in self.zones:
            raise ValueError("zone %r not available for %s ROMs (have: %s)" % (name, self.name, ", ".join(sorted(self.zones))))
        s, e = self.zones[name]
        if e <= s:
            raise ValueError("zone %r is empty in this ROM" % name)
        return s, e


def gb_header_checksum(d):
    x = 0
    for i in range(0x134, 0x14D):
        x = (x - d[i] - 1) & 0xFF
    return x


def gb_header_problems(d):
    """Reasons a GB/GBC image would stop at the boot logo (empty list = header is sound).."""
    out = []
    if len(d) < 0x150 or bytes(d[0x104:0x134]) != _NINTENDO_LOGO:
        return ["logo bytes are wrong"]
    if 32768 << d[0x148] != len(d):
        out.append("ROM size byte $%02X says %d bytes, file is %d" % (d[0x148], 32768 << d[0x148], len(d)))
    if d[0x14D] != gb_header_checksum(d):
        out.append("header checksum $%02X, should be $%02X" % (d[0x14D], gb_header_checksum(d)))
    s = (sum(d) - d[0x14E] - d[0x14F]) & 0xFFFF
    if d[0x14E] << 8 | d[0x14F] != s:
        out.append("global checksum $%04X, should be $%04X" % (d[0x14E] << 8 | d[0x14F], s))
    return out


def _fix_gb(d):
    d[0x14D] = gb_header_checksum(d)
    s = (sum(d) - d[0x14E] - d[0x14F]) & 0xFFFF
    d[0x14E], d[0x14F] = s >> 8, s & 0xFF


def gba_complement(d):
    return (-(sum(d[0xA0:0xBD])) - 0x19) & 0xFF


def _fix_gba(d):
    d[0xBD] = gba_complement(d)


def _fix_md(d):
    s = 0
    for i in range(0x200, len(d) - 1, 2):
        s += (d[i] << 8) | d[i + 1]
    d[0x18E], d[0x18F] = (s >> 8) & 0xFF, s & 0xFF


_NINTENDO_LOGO = bytes.fromhex("CEED6666CC0D000B03730083000C000D0008111F8889000EDCCC6EE6DDDDD999BBBB67636E0EECCCDDDC999FBBB9333E")


def detect(data):
    n = len(data)
    if n >= 16 and data[:4] == b"NES\x1a":
        nes2 = (data[7] & 0x0C) == 0x08
        prg_units, chr_units = data[4], data[5]
        if nes2:
            if (data[9] & 0x0F) == 0x0F or (data[9] >> 4) == 0x0F:
                prg_units = chr_units = -1  # exponent form: sizes not simple multiples
            else:
                prg_units |= (data[9] & 0x0F) << 8
                chr_units |= (data[9] >> 4) << 8
        start = 16 + (512 if data[6] & 0x04 else 0)
        zones = {"all": (start, n)}
        if prg_units >= 0:
            pe = min(n, start + prg_units * 16384)
            ce = min(n, pe + chr_units * 8192)
            zones["prg"] = (start, pe)
            zones["chr"] = (pe, ce)
        return RomFormat("nes2" if nes2 else "ines", n, [(0, start)], zones,
                         note="PRG %s x16KB, CHR %s x8KB%s" % (prg_units, chr_units, " (CHR-RAM: no chr zone)" if chr_units == 0 else ""))
    if n >= 0x150 and data[0x104:0x134] == _NINTENDO_LOGO:
        zones = {"all": (0x150, n), "bank0": (0x150, min(n, 0x4000)), "banked": (0x4000, n)}
        return RomFormat("gbc" if data[0x143] & 0x80 else "gb", n, [(0, 0x150)], zones, _fix_gb)
    if n >= 0x2100 and data[0xB2] == 0x96 and data[0x2000:0x2004] == b"RVID":
        # our own gba-video ROM (no Nintendo logo): keep the clip header intact so playback survives
        return RomFormat("gba", n, [(0, 0xC0), (0x2000, 0x2100)],
                         {"all": (0xC0, n), "player": (0xC0, 0x2000), "frames": (0x2100, n)}, _fix_gba,
                         note="romrot gba-video ROM")
    if n >= 0x2100 and data[0xB2] == 0x96 and data[0x2000:0x2004] == b"RTIL":
        # our own gba-tiles ROM: same layout rule; per-structure ranges come from romrot.gbatiles.zones()
        return RomFormat("gba", n, [(0, 0xC0), (0x2000, 0x2100)],
                         {"all": (0xC0, n), "player": (0xC0, 0x2000), "screens": (0x2100, n)}, _fix_gba,
                         note="romrot gba-tiles ROM")
    if n >= 0x2400 and data[0xB2] == 0x96 and data[0x2000:0x2004] == b"RSYN":
        # our own synesthesia ROM: the header at 0x2000 is left open on purpose (it is a region to play with)
        return RomFormat("gba", n, [(0, 0xC0)],
                         {"all": (0xC0, n), "player": (0xC0, 0x2000), "header": (0x2004, 0x201C),
                          "palette": (0x2100, 0x2300), "samples": (0x2400, n)}, _fix_gba,
                         note="romrot synesthesia ROM")
    if n >= 0xC0 and data[0xB2] == 0x96 and data[0x04:0x08] == b"\x24\xff\xae\x51":
        return RomFormat("gba", n, [(0, 0xC0)], {"all": (0xC0, n)}, _fix_gba)
    if n >= 0x200 and data[0x100:0x104] == b"SEGA" and n % 2 == 0:
        return RomFormat("md", n, [(0, 0x200)], {"all": (0x200, n)}, _fix_md,
                         note="Mega Drive / Genesis: vectors + header protected, checksum re-made")
    return RomFormat("raw", n, [], {"all": (0, n)})
