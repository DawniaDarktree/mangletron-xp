import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from romrot.corrupt import corrupt, make_recipe, replay, save_recipe
from romrot.formats import detect
from romrot.gallery import build_candidate, tile_ladder_layers, tile_layers
from romrot.gbatiles import (DATA_AT, MAP_AT, SCREEN_SIZE, TILES, TILES_AT, decode_screen, is_tiles_rom, make_tiles_rom,
                             reduce_tiles, zones)
from romrot.gbavideo import from5

ROOT = Path(__file__).resolve().parent.parent

# one libretro core per process: the emulator check runs in a child
PLAY = """
import sys, json
import numpy as np
sys.path.insert(0, %r)
from romrot.emu import Emu
from romrot.gbatiles import decode_screen, DATA_AT, SCREEN_SIZE
rom = open(%r, 'rb').read()
n = %d
exp = [decode_screen(rom[DATA_AT + i * SCREEN_SIZE:DATA_AT + (i + 1) * SCREEN_SIZE]) for i in range(n)]
fr = Emu(%r).run(%d)
out = []
for f in fr[::15]:
    k = [i for i, e in enumerate(exp) if f is not None and ((f >> 3) == e).all()]
    out.append(k[0] if k else -1)
print(json.dumps(out))
"""


def pictures(d, n=3):
    rng = np.random.RandomState(4)
    paths = []
    for i in range(n):
        yy, xx = np.mgrid[0:300, 0:400]
        a = np.stack([(xx * (i + 1)) % 256, (yy * 2 + 40 * i) % 256, ((xx ^ yy) * 3) % 256], -1).astype(np.uint8)
        a[rng.rand(300, 400) < 0.02] = 255  # speckle so tiles don't all dedupe
        p = Path(d) / ("p%d.png" % i)
        Image.fromarray(a).save(p)
        paths.append(str(p))
    return paths


class TestGbaTiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.td.name)
        cls.imgs = pictures(cls.dir)
        cls.rom = cls.dir / "t.gba"
        cls.blobs, cls.meta = make_tiles_rom(cls.imgs, cls.rom, seconds=0.5)
        cls.data = cls.rom.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_layout_and_header(self):
        self.assertTrue(is_tiles_rom(self.data))
        self.assertEqual(len(self.data), DATA_AT + 3 * SCREEN_SIZE)
        self.assertEqual(detect(self.data).name, "gba")
        self.assertEqual(json.loads((self.dir / "t.gba.map.json").read_text())["screens"], 3)

    def test_deterministic(self):
        make_tiles_rom(self.imgs, self.dir / "u.gba", seconds=0.5)
        self.assertEqual((self.dir / "u.gba").read_bytes(), self.data)

    def test_reduce_keeps_limit_and_exact_when_small(self):
        idx = np.random.RandomState(1).randint(0, 256, (600, 8, 8)).astype(np.uint8)
        pal = np.random.RandomState(2).randint(0, 32, (256, 3)).astype(np.uint8)
        pats, tmap = reduce_tiles(idx, pal, 64)
        self.assertEqual(len(pats), 64)
        self.assertEqual(tmap.max(), 63)
        few = np.repeat(idx[:10], 60, 0)
        pats, tmap = reduce_tiles(few, pal)
        self.assertTrue((pats[tmap] == few).all())  # <= 256 unique tiles: lossless

    def test_decode_close_to_picture(self):
        shown = from5(decode_screen(self.blobs[0])).astype(int)
        src = np.array(Image.open(self.imgs[0]).convert("RGB").resize((240, 180)))[10:170].astype(int)
        self.assertLess(np.abs(shown - src).mean(), 60)  # 256 tiles is lossy but still the picture

    def test_map_entry_moves_one_tile(self):
        b = bytearray(self.blobs[0])
        b[MAP_AT + 2 * 33:MAP_AT + 2 * 33 + 2] = (5 | 0x400).to_bytes(2, "little")  # row 1 col 1 -> tile 5, h-flipped
        a, c = decode_screen(self.blobs[0]), decode_screen(bytes(b))
        diff = (a != c).any(-1)
        self.assertTrue(diff[8:16, 8:16].any())
        diff[8:16, 8:16] = False
        self.assertFalse(diff.any())

    def test_zones_cover_structures_of_shown_screens(self):
        z = zones(self.data, seconds=0.5)
        self.assertEqual(len(z["tiles"]), 1)
        self.assertEqual(z["tiles"][0], (DATA_AT + TILES_AT, DATA_AT + TILES_AT + TILES * 64))
        self.assertEqual(len(zones(self.data)["map"]), 3)

    def test_ladder_and_random_layers_replay_byte_identical(self):
        for layers in (tile_ladder_layers(self.data, "smash", 400), tile_layers(self.data, random.Random(3))):
            buf, recs = build_candidate(self.rom, self.data, layers)
            self.assertNotEqual(bytes(buf), self.data)
            self.assertEqual(bytes(buf[:0xC0]), self.data[:0xC0])
            rp = self.dir / "r.json"
            save_recipe(rp, make_recipe(self.rom, self.data, recs, buf))
            out = self.dir / "replayed.gba"
            _, ok = replay(str(rp), str(out))
            self.assertTrue(ok)
            self.assertEqual(out.read_bytes(), bytes(buf))

    def test_ladder_scales_and_keeps_regs_for_high_steps(self):
        lo, hi = tile_ladder_layers(self.data, "smash", 10), tile_ladder_layers(self.data, "smash", 400)
        regs = zones(self.data)["regs"]
        in_regs = lambda L: any(L["start"] == a for a, _ in regs)
        self.assertFalse(any(in_regs(L) for L in lo))
        self.assertTrue(any(in_regs(L) for L in hi))
        self.assertLess(sum(L["intensity"] for L in lo), sum(L["intensity"] for L in hi))

    def test_plays_in_mgba(self):
        out = subprocess.run([sys.executable, "-c", PLAY % (str(ROOT), str(self.rom), 3, str(self.rom), 200)],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, universal_newlines=True).stdout
        seen = json.loads(out.strip().splitlines()[-1])
        self.assertEqual([s for s in seen if s >= 0][:6], [0, 0, 1, 1, 2, 2])
        self.assertLessEqual(seen.count(-1), 1)


if __name__ == "__main__":
    unittest.main()
