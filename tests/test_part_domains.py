""" parts 2 (ppu_regs) and 3 (pointer_swizzle): verified against Pan Docs (gbdev.io), GBATEK and the nesdev
wiki, and against real libretro cores (mgba always; gambatte/nestopia standing in for SameBoy/fceumm -- see
artifacts/cloud//README.md for why, and for the empirical finding that a real mgba core does not honour raw
memory-map writes to its PPU registers). Part 1 (stride/offset/bitmask) is covered by test_stride.py; this file
covers its live-session wiring plus the two new pieces.
"""
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from romrot.corrupt import POINTER_RANGES, POINTER_WIDTH, corrupt
from romrot.live import PPU_REGS, Live
from romrot.formats import detect, gb_header_checksum, gba_complement

ROOT = Path(__file__).resolve().parent.parent
HELLO_GB = ROOT / "roms" / "hello" / "gb" / "hello.gb"
DMG_ACID2 = ROOT / "roms" / "thirdparty" / "dmg-acid2.gb"
NROM = ROOT / "roms" / "thirdparty" / "nrom-template.nes"
LOGO = bytes.fromhex("CEED6666CC0D000B03730083000C000D0008111F8889000EDCCC6EE6DDDDD999BBBB67636E0EECCCDDDC999FBBB9333E")


def make_gba_tiles_rom(path):
    from romrot.gbatiles import make_tiles_rom
    rng = np.random.RandomState(4)
    paths = []
    tmp = Path(path).parent
    for i in range(2):
        yy, xx = np.mgrid[0:300, 0:400]
        a = np.stack([(xx * (i + 1)) % 256, (yy * 2 + 40 * i) % 256, ((xx ^ yy) * 3) % 256], -1).astype(np.uint8)
        a[rng.rand(300, 400) < 0.02] = 255
        p = tmp / ("p%d.png" % i)
        Image.fromarray(a).save(p)
        paths.append(str(p))
    make_tiles_rom(paths, path, seconds=0.5)


class PointerSwizzleTests(unittest.TestCase):
    def test_gb_range_is_rom_not_vram(self):
        """The README's flagged error: GB pointers are NOT 16-bit values in $8000-$FFFF (that's VRAM, Pan Docs
        gbdev.io memory map). ROM is $0000-$7FFF."""
        self.assertEqual(POINTER_RANGES["gb"], (0x0000, 0x8000))
        self.assertEqual(POINTER_RANGES["gbc"], (0x0000, 0x8000))

    def test_nes_and_gba_ranges(self):
        # nesdev: PRG is mapped at $8000-$FFFF on the CPU bus.
        self.assertEqual(POINTER_RANGES["ines"], (0x8000, 0x10000))
        # GBATEK: Game Pak ROM wait state 0 is 0x08000000-0x09FFFFFF.
        self.assertEqual(POINTER_RANGES["gba"], (0x08000000, 0x0A000000))
        # NES/GB pointers are 16-bit; GBA (ARM) pointers are 32-bit.
        self.assertEqual(POINTER_WIDTH["ines"], 2)
        self.assertEqual(POINTER_WIDTH["gba"], 4)

    def test_default_is_byte_identical(self):
        data = DMG_ACID2.read_bytes()
        buf, layer = corrupt(data, "pointer_swizzle", seed=1, intensity=0)
        self.assertEqual(bytes(buf), data)
        self.assertEqual(layer["units"], [])

    def test_swizzles_real_pointers_in_range_and_replays(self):
        data = DMG_ACID2.read_bytes()
        buf, layer = corrupt(data, "pointer_swizzle", seed=5, intensity=100)
        self.assertNotEqual(bytes(buf), data)
        plo, phi = POINTER_RANGES["gb"]
        for u in layer["units"]:
            self.assertEqual(len(u["data"]), 4)  # 2 bytes hex
            v = int.from_bytes(bytes.fromhex(u["data"]), "little")
            self.assertTrue(plo <= v < phi, hex(v))
        # deterministic / replayable
        buf2, _ = corrupt(data, "pointer_swizzle", seed=5, intensity=100)
        self.assertEqual(bytes(buf), bytes(buf2))

    def test_unknown_format_is_a_no_op(self):
        import random
        data = bytes(random.Random(1).randrange(256) for _ in range(4096))  # no header -> detect() says "raw"
        self.assertEqual(detect(data).name, "raw")
        buf, layer = corrupt(data, "pointer_swizzle", seed=1, intensity=50)
        self.assertEqual(bytes(buf), data)
        self.assertEqual(layer["units"], [])

    def test_nes_prg_pointer_swizzle_live_on_real_core(self):
        """pointer_swizzle through a live ROM domain (nestopia, our fceumm stand-in -- see README): the
        snapshot handed to corrupt() is the real ROM bytes, so detect() sees "ines"/"nes2", not "raw"."""
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="pointer_swizzle", every=1, intensity=50)
        try:
            lv.frame()
            lv.start()
            before = lv.rom.current()
            for _ in range(3):
                lv.frame()
            after = lv.rom.current()
            self.assertNotEqual(before, after)
        finally:
            lv.close()


class StrideBitmaskLiveWiringTests(unittest.TestCase):
    def test_defaults_are_byte_identical(self):
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="nightmare", every=1, intensity=20)
        try:
            lv.frame()
            self.assertIsNone(lv.s["stride"])
            self.assertEqual(lv.s["offset"], 0)
            self.assertIsNone(lv.s["bitmask"])
            lv.start()
            before = lv.rom.current()
            for _ in range(2):
                lv.frame()
            self.assertNotEqual(before, lv.rom.current())  # the plain engine still does something
        finally:
            lv.close()

    def test_rejects_stride_on_non_maskable_engine(self):
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="freeze")
        try:
            lv.frame()
            with self.assertRaises(ValueError):
                lv.set(stride=16)
        finally:
            lv.close()

    def test_rejects_bad_offset(self):
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="nightmare")
        try:
            lv.frame()
            with self.assertRaises(ValueError):
                lv.set(stride=4, offset=4)  # must be 0..stride-1
        finally:
            lv.close()

    def test_stride_narrows_hits_to_the_grid(self):
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="nightmare", every=1, intensity=60,
                  stride=16, offset=0, bitmask=0x0F)
        try:
            lv.frame()
            dom = lv.domains["prg"]
            before = lv.rom.current()
            lv.start()
            for _ in range(2):
                lv.frame()
            after = lv.rom.current()
            changed = [i for i in range(dom.lo, dom.hi) if before[i] != after[i]]
            for i in changed:
                self.assertEqual((i - dom.lo) % 16, 0, i)  # on the stride grid
                self.assertEqual(before[i] & ~0x0F, after[i] & ~0x0F, i)  # only the low nibble moved
        finally:
            lv.close()

    def test_event_string_round_trip_including_off(self):
        lv = Live(str(NROM), core="nestopia", domain="prg", engine="nightmare")
        try:
            lv.frame()
            lv.event("stride=8")
            lv.event("bitmask=0xF0")
            self.assertEqual(lv.s["stride"], 8)
            self.assertEqual(lv.s["bitmask"], 0xF0)
            lv.event("stride=none")
            lv.event("bitmask=none")
            self.assertIsNone(lv.s["stride"])
            self.assertIsNone(lv.s["bitmask"])
        finally:
            lv.close()


class PpuRegsDomainTests(unittest.TestCase):
    def test_gba_window_matches_verified_addresses_and_is_writable(self):
        """Verified against GBATEK (DISPCNT 0x04000000 .. BLDY 0x04000054) and empirically against a real mgba
        core: the window is exposed and writes to it persist (see README for the separate, verified finding
        that mgba's renderer does not react to them)."""
        self.assertEqual(PPU_REGS["gba"][:2], (0x4000000, 0x4000055))
        with tempfile.TemporaryDirectory() as td:
            rom = Path(td) / "t.gba"
            make_gba_tiles_rom(rom)
            self.assertEqual(detect(rom.read_bytes()).name, "gba")
            lv = Live(str(rom), core="mgba", domain="ewram")
            try:
                lv.frame()
                self.assertIn("ppu_regs", lv.domains)
                dom = lv.domains["ppu_regs"]
                self.assertEqual(dom.size, 0x55)
                before = dom.read(0, 2)
                dom.write(0, bytes([before[0] ^ 0xFF, before[1]]))
                self.assertEqual(dom.read(0, 1), bytes([before[0] ^ 0xFF]))
            finally:
                lv.close()

    def test_gb_ly_and_dma_are_protected(self):
        """Pan Docs: LY ($FF44) is read-only (Hardware_Reg_List) and DMA ($FF46) starts an OAM DMA transfer rather
        than holding a plain value (OAM_DMA_Transfer) -- both excluded from the corruptable window."""
        lo, hi, prot = PPU_REGS["gb"]
        self.assertEqual((lo, hi), (0xFF40, 0xFF4C))
        ly_off, dma_off = 0xFF44 - lo, 0xFF46 - lo
        self.assertIn((ly_off, ly_off + 1), prot)
        self.assertIn((dma_off, dma_off + 1), prot)

    def test_gb_core_ppu_regs_domain_is_writable(self):
        """Gambatte now exposes $FF40-$FF4C as a memory-map descriptor, so ppu_regs is available (as of 2026-11-15;
        earlier versions did not expose this window). Writes to it persist in memory."""
        lv = Live(str(HELLO_GB), core="gambatte")
        try:
            lv.frame()
            self.assertIn("ppu_regs", lv.domains)
            dom = lv.domains["ppu_regs"]
            self.assertEqual(dom.size, 0x0C)  # $FF40-$FF4C
            before = dom.read(0, 2)
            dom.write(0, bytes([before[0] ^ 0xFF, before[1]]))
            self.assertEqual(dom.read(0, 1), bytes([before[0] ^ 0xFF]))
        finally:
            lv.close()


if __name__ == "__main__":
    unittest.main()
