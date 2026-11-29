import random
import tempfile
import unittest
from pathlib import Path

from romrot.cli import main
from romrot.corrupt import ENGINES, corrupt, replay
from romrot.formats import detect, gb_header_checksum, gba_complement

LOGO = bytes.fromhex("CEED6666CC0D000B03730083000C000D0008111F8889000EDCCC6EE6DDDDD999BBBB67636E0EECCCDDDC999FBBB9333E")


def rnd(n, seed=1):
    r = random.Random(seed)
    return bytes(r.randrange(256) for _ in range(n))


def make_gb():
    d = bytearray(rnd(0x8000))
    d[0x104:0x134] = LOGO
    d[0x143] = 0
    d[0x14D] = gb_header_checksum(d)
    s = (sum(d) - d[0x14E] - d[0x14F]) & 0xFFFF
    d[0x14E], d[0x14F] = s >> 8, s & 0xFF
    return bytes(d)


def make_nes(prg=2, chr_=1):
    return b"NES\x1a" + bytes([prg, chr_, 0, 0]) + bytes(8) + rnd(prg * 16384 + chr_ * 8192, 2)


def make_gba():
    d = bytearray(rnd(0x4000, 3))
    d[4:8] = b"\x24\xff\xae\x51"
    d[0xB2] = 0x96
    d[0xBD] = gba_complement(d)
    return bytes(d)


class T(unittest.TestCase):
    def test_same_seed_same_bytes_all_engines(self):
        for rom in (make_gb(), make_nes(), make_gba(), rnd(5000)):
            for e in ENGINES:
                a, _ = corrupt(rom, e, seed=7, intensity=20)
                b, _ = corrupt(rom, e, seed=7, intensity=20)
                self.assertEqual(a, b, e)
                # pointer_swizzle only touches bytes that already look like a pointer for a *known* console
                # format; plain `rnd()` bytes with no header detect as "raw", so it is correctly a no-op there.
                if e == "pointer_swizzle" and detect(rom).name == "raw":
                    self.assertEqual(bytes(a), rom, e)
                else:
                    self.assertNotEqual(bytes(a), rom, e)

    def test_tileflip_ops(self):
        from romrot.corrupt import tile_op
        t = bytes(range(1, 17))
        for il in (False, True):
            for op in ("hflip", "vflip", "planeswap", "invert"):
                self.assertEqual(tile_op(tile_op(t, op, il), op, il), t, op)
                self.assertNotEqual(tile_op(t, op, il), t, op)
        # NES planar: vflip reverses rows within each plane; GB interleaved: reverses row pairs
        self.assertEqual(tile_op(t, "vflip", False), bytes(range(8, 0, -1)) + bytes(range(16, 8, -1)))
        self.assertEqual(tile_op(t, "vflip", True)[:2], bytes([15, 16]))
        self.assertEqual(tile_op(t, "planeswap", True)[:2], bytes([2, 1]))
        self.assertEqual(tile_op(t, "planeswap", False)[:8], t[8:])
        nes = make_nes()
        o, layer = corrupt(nes, "tileflip", zone="chr", seed=4, intensity=30, op="hflip")
        for u in layer["units"]:
            self.assertEqual(u["addr"] % 16, 0)
            self.assertEqual(len(u["data"]), 32)
        self.assertEqual(o[:16 + 32768], nes[:16 + 32768])

    def test_intensity_zero_identical(self):
        for rom in (make_gb(), make_nes(), make_gba()):
            for e in ENGINES:
                self.assertEqual(bytes(corrupt(rom, e, seed=1, intensity=0)[0]), rom)

    def test_headers_untouched_and_gb_checksum_valid(self):
        gb, nes, gba = make_gb(), make_nes(), make_gba()
        for e in ENGINES:
            for r in ("spread", "chunk", "burst"):
                o, _ = corrupt(gb, e, seed=3, intensity=300, radius=r)
                self.assertEqual(o[0:0x14D], gb[0:0x14D])
                self.assertEqual(o[0x14D], gb_header_checksum(o))
                self.assertEqual((sum(o) - o[0x14E] - o[0x14F]) & 0xFFFF, o[0x14E] << 8 | o[0x14F])
                o, _ = corrupt(nes, e, seed=3, intensity=300, radius=r)
                self.assertEqual(o[:16], nes[:16])
                o, _ = corrupt(gba, e, seed=3, intensity=300, radius=r)
                self.assertEqual(o[:0xC0], gba[:0xC0])

    def test_nes_zones(self):
        nes = make_nes(2, 1)
        f = detect(nes)
        self.assertEqual(f.zones["prg"], (16, 16 + 32768))
        self.assertEqual(f.zones["chr"], (16 + 32768, 16 + 32768 + 8192))
        o, _ = corrupt(nes, "nightmare", zone="chr", seed=5, intensity=200)
        self.assertEqual(o[:16 + 32768], nes[:16 + 32768])
        self.assertNotEqual(o, nes)
        o, _ = corrupt(nes, "nightmare", zone="prg", seed=5, intensity=200)
        self.assertEqual(o[16 + 32768:], nes[16 + 32768:])
        with self.assertRaises(ValueError):
            corrupt(make_nes(2, 0), "nightmare", zone="chr")

    def test_tilt_moves_by_one(self):
        o, L = corrupt(bytes(100), "nightmare", mode="tilt", seed=2, intensity=1)
        self.assertEqual(len(L["units"]), 1)
        self.assertIn(L["units"][0]["data"], ("01", "ff"))

    def test_replay_and_stack_roundtrip(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            rom = t / "g.gb"
            rom.write_bytes(make_gb())
            o1, o2, o3 = t / "a.gb", t / "b.gb", t / "c.gb"
            self.assertEqual(main(["corrupt", str(rom), "--engine", "cluster", "--seed", "1", "--intensity", "30", "--out", str(o1)]), 0)
            self.assertEqual(main(["corrupt", str(rom), "--engine", "nightmare", "--seed", "2", "--intensity", "30", "--out", str(o2)]), 0)
            self.assertTrue((t / "a.recipe.json").exists())
            res, ok = replay(t / "a.recipe.json", t / "a2.gb")
            self.assertTrue(ok)
            self.assertEqual((t / "a2.gb").read_bytes(), o1.read_bytes())
            self.assertEqual(main(["stack", str(t / "a.recipe.json"), str(t / "b.recipe.json"), "--out", str(o3)]), 0)
            self.assertEqual(main(["replay", str(t / "c.recipe.json"), "--out", str(t / "c2.gb")]), 0)
            self.assertEqual(o3.read_bytes(), (t / "c2.gb").read_bytes())
            self.assertNotEqual(o3.read_bytes(), o1.read_bytes())
            rom.write_bytes(b"x" * 10)
            with self.assertRaises(FileNotFoundError):
                replay(t / "a.recipe.json")


if __name__ == "__main__":
    unittest.main()
