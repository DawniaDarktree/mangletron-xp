import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from romrot.nesart import PAL_RGB, decode_chr, make_art_rom, render, render_screen, usable_colours

ROOT = Path(__file__).resolve().parent.parent

# each emulator run in its own process (one libretro core per process)
PLAY = """
import sys, numpy as np
sys.path.insert(0, %r)
from romrot.emu import Emu, BUTTONS
e = Emu(%r)
press = %r
for i in range(%d + 1):
    e.buttons = (1 << BUTTONS['a']) if i in press else 0
    f = e.step()
np.save(%r, f[None])
"""


def art(path, seed):
    """A busy synthetic picture (gradients + blocks + noise) so tiles must be merged."""
    r = np.random.RandomState(seed)
    y, x = np.mgrid[0:300, 0:320]
    img = np.stack([x / 320 * 255, y / 300 * 255, (x + y) % 255], axis=2)
    for _ in range(12):
        a, b = r.randint(0, 260, 2)
        img[a:a + 40, b:b + 60] = r.randint(0, 255, 3)
    img += r.normal(0, 25, img.shape)
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(path)
    return path


def play(rom, n, press=()):
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "f.npy"
        subprocess.check_call([sys.executable, "-c", PLAY % (str(ROOT), str(rom), set(press), n, str(out))],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return np.load(out)[-1]


class NesArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._td.cleanup)
        cls.tmp = Path(cls._td.name)
        cls.imgs = [art(cls.tmp / ("a%d.png" % i), i) for i in range(2)]
        cls.screens, cls.meta = make_art_rom(cls.imgs, cls.tmp / "art.nes", "none", 1.0)
        cls.rom = (cls.tmp / "art.nes").read_bytes()

    def test_deterministic(self):
        for d in ("none", "ordered", "diffusion"):
            a = make_art_rom(self.imgs[:1], self.tmp / ("x-%s.nes" % d), d)[0][0]
            b = make_art_rom(self.imgs[:1], self.tmp / ("y-%s.nes" % d), d)[0][0]
            self.assertEqual((self.tmp / ("x-%s.nes" % d)).read_bytes(), (self.tmp / ("y-%s.nes" % d)).read_bytes(), d)
            self.assertEqual(a["chr"], b["chr"])

    def test_rom_layout(self):
        r = self.rom
        self.assertEqual(r[:4], b"NES\x1a")
        self.assertEqual(r[5], 0)  # CHR-RAM
        self.assertEqual(((r[6] >> 4) | (r[7] & 0xF0)), 2)  # UNROM
        self.assertEqual(len(r), 16 + r[4] * 16384)
        im = self.meta["images"][1]
        self.assertEqual(r[im["tiles"][0]:im["tiles"][1]], self.screens[1]["chr"])

    def test_palette_attribute_and_tile_constraints(self):
        ok = set(usable_colours())
        for s in self.screens:
            self.assertGreater(s["unique_tiles_before"], 256)  # the merge path really ran
            self.assertLessEqual(s["tiles"], 256)
            pal = np.frombuffer(s["palette"], np.uint8).reshape(4, 4)
            self.assertEqual(len(set(pal[:, 0])), 1)  # one shared backdrop
            self.assertTrue(set(pal.reshape(-1)) <= ok)
            self.assertEqual(len(s["nametable"]), 960)
            self.assertEqual(len(decode_chr(s["chr"])), 256)
            img = render(s["chr"], s["nametable"], s["attributes"], s["palette"])
            at = np.frombuffer(s["attributes"], np.uint8).reshape(8, 8)
            for ay in range(15):
                for ax in range(16):
                    p = (at[ay // 2, ax // 2] >> ((ay % 2) * 4 + (ax % 2) * 2)) & 3
                    area = {tuple(c) for c in img[ay * 16:ay * 16 + 16, ax * 16:ax * 16 + 16].reshape(-1, 3)}
                    allowed = {tuple(PAL_RGB[c]) for c in pal[p]}
                    self.assertTrue(area <= allowed, (ay, ax))

    def test_boots_and_frame_60_matches_preview(self):
        f = play(self.tmp / "art.nes", 60).astype(int)
        prev = render_screen(self.screens[0]).astype(int)
        self.assertLess(np.abs(f - prev).mean(), 1.0)

    def test_slideshow_advances_on_timer_and_button(self):
        prev1 = render_screen(self.screens[1]).astype(int)
        self.assertLess(np.abs(play(self.tmp / "art.nes", 120).astype(int) - prev1).mean(), 1.0)  # 1 s timer
        make_art_rom(self.imgs, self.tmp / "btn.nes", "none", 0)  # buttons only
        prev0 = render_screen(self.screens[0]).astype(int)
        self.assertLess(np.abs(play(self.tmp / "btn.nes", 200).astype(int) - prev0).mean(), 1.0)
        self.assertLess(np.abs(play(self.tmp / "btn.nes", 90, range(30, 36)).astype(int) - prev1).mean(), 1.0)


if __name__ == "__main__":
    unittest.main()
