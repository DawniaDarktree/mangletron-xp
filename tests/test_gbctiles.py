import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from romrot.corrupt import make_recipe, replay, save_recipe
from romrot.formats import detect, gb_header_problems
from romrot.gallery import build_candidate, make_layers, tile_cart, tile_ladder_layers, tile_layers
from romrot.gbctiles import (ATTR_AT, MAP_AT, SSZ, TILES, TILES_AT, decode_screen, info, is_tiles_rom, make_tiles_rom,
                             screen_offset, zones)
from romrot import gbctiles

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gbatiles import pictures  # noqa: E402

# one libretro core per process: the emulator check runs in a child
PLAY = """
import sys, json
sys.path.insert(0, %r)
from romrot.emu import Emu
from romrot.gbctiles import decode_screen, screen_offset, SSZ
rom = open(%r, 'rb').read()
exp = [decode_screen(rom[screen_offset(i):screen_offset(i) + SSZ]) for i in range(%d)]
fr = Emu(%r, options={"sameboy_color_correction_mode": "off"}).run(%d)
out = []
for f in fr[200::10]:
    k = [i for i, e in enumerate(exp) if f is not None and f.shape == e.shape and (f == e).all()]
    out.append(k[0] if k else -1)
print(json.dumps(out))
"""


class TestGbcTiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.td.name)
        cls.imgs = pictures(cls.dir)
        cls.rom = cls.dir / "t.gbc"
        cls.blobs, cls.meta = make_tiles_rom(cls.imgs, cls.rom, seconds=0.5)
        cls.data = cls.rom.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_layout_and_header(self):
        self.assertTrue(is_tiles_rom(self.data))
        self.assertEqual(info(self.data)[0], 3)
        self.assertEqual(detect(self.data).name, "gbc")
        self.assertEqual(gb_header_problems(self.data), [])
        self.assertEqual(self.data[0x143], 0xC0)
        self.assertEqual(len(self.data), 4 * 16384)  # bank 0 + 2 screen banks, rounded up to a power of two
        self.assertEqual(json.loads((self.dir / "t.gbc.map.json").read_text())["screens"], 3)
        self.assertIs(tile_cart(self.data, "gbc"), gbctiles)
        self.assertIsNone(tile_cart(self.data, "gba"))

    def test_deterministic(self):
        make_tiles_rom(self.imgs, self.dir / "u.gbc", seconds=0.5)
        self.assertEqual((self.dir / "u.gbc").read_bytes(), self.data)

    def test_tiles_repeat_and_limit(self):
        m = np.frombuffer(self.blobs[0][MAP_AT:MAP_AT + 1024], np.uint8).reshape(32, 32)
        self.assertLess(m[:18, :20].max(), 192)
        self.assertTrue((m[18:, :20] == m[:14, :20]).all())  # the picture wraps past the visible 20x18

    def test_decode_close_to_picture(self):
        shown = decode_screen(self.blobs[0]).astype(int)
        ref = np.array(Image.open(self.imgs[0]).convert("RGB").resize((192, 144)))[:, 16:176].astype(int)
        self.assertLess(np.abs(shown - ref).mean(), 70)  # 4 colours a tile is lossy but still the picture

    def test_attr_flip_and_map_entry_touch_one_tile(self):
        for at, val in ((MAP_AT + 33, 7), (ATTR_AT + 33, 0x20 | 3)):  # row 1 col 1: other tile / h-flip + palette 3
            b = bytearray(self.blobs[0])
            b[at] = val if at == ATTR_AT + 33 else (b[at] + val) % 192
            a, c = decode_screen(self.blobs[0]), decode_screen(bytes(b))
            diff = (a != c).any(-1)
            self.assertTrue(diff[8:16, 8:16].any())
            diff[8:16, 8:16] = False
            self.assertFalse(diff.any())

    def test_zones_cover_structures_of_shown_screens(self):
        z = zones(self.data, seconds=0.5)
        self.assertEqual(len(z["tiles"]), 1)
        s = screen_offset(0)
        self.assertEqual(z["tiles"][0], (s + TILES_AT, s + TILES_AT + TILES * 16))
        self.assertEqual(len(zones(self.data)["attr"]), 3)
        self.assertEqual(screen_offset(1) - screen_offset(0), SSZ)

    def test_ladder_and_random_layers_replay_byte_identical(self):
        for layers in (tile_ladder_layers(self.data, "smash", 400, kind="gbc"), tile_layers(self.data, random.Random(3), "gbc"),
                       make_layers(self.data, "gbc", random.Random(5), 0)):
            buf, recs = build_candidate(self.rom, self.data, layers)
            self.assertNotEqual(bytes(buf), self.data)
            # the player bank is never touched (only the global checksum at $14E-$14F is refreshed)
            self.assertEqual(bytes(buf[:0x14E]) + bytes(buf[0x150:0x4000]), self.data[:0x14E] + self.data[0x150:0x4000])
            self.assertEqual(gb_header_problems(bytes(buf)), [])
            rp = self.dir / "r.json"
            save_recipe(rp, make_recipe(self.rom, self.data, recs, buf))
            out = self.dir / "replayed.gbc"
            _, ok = replay(str(rp), str(out))
            self.assertTrue(ok)
            self.assertEqual(out.read_bytes(), bytes(buf))

    def test_ladder_hits_attributes_and_keeps_regs_for_high_steps(self):
        lo, hi = tile_ladder_layers(self.data, "smash", 10, kind="gbc"), tile_ladder_layers(self.data, "smash", 400, kind="gbc")
        z = zones(self.data)
        starts = lambda name: {a for a, _ in z[name]}
        self.assertFalse(any(L["start"] in starts("regs") for L in lo))
        self.assertTrue(any(L["start"] in starts("regs") for L in hi))
        self.assertTrue(any(L["start"] in starts("attr") for L in lo))

    def test_plays_in_sameboy(self):
        out = subprocess.run([sys.executable, "-c", PLAY % (str(ROOT), str(self.rom), 3, str(self.rom), 400)],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, universal_newlines=True).stdout
        seen = json.loads(out.strip().splitlines()[-1])
        shown = [s for s in seen if s >= 0]
        self.assertEqual(sorted(set(shown)), [0, 1, 2])  # every picture, exactly as stored, no torn frames
        self.assertEqual(seen.count(-1), 0)
        self.assertEqual([k for i, k in enumerate(shown) if i == 0 or shown[i - 1] != k][:4], [0, 1, 2, 0])


if __name__ == "__main__":
    unittest.main()
