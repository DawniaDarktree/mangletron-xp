import hashlib
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from romrot import graffiti as g
from romrot.nesart import render

ROOT = Path(__file__).resolve().parent.parent


def romrot(*args):
    subprocess.run([sys.executable, "-m", "romrot"] + [str(a) for a in args], cwd=str(ROOT), check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def cart_save(seed=1):
    r = random.Random(seed)
    sav = bytearray(r.randrange(256) for _ in range(g.SAVE_SIZE))
    sav[g.SIG_AT:g.SIG_AT + 8] = g.SIGNATURE
    return bytes(sav)


def art(path):
    y, x = np.mgrid[0:240, 0:256]
    im = np.stack([x % 256, (y * 2) % 256, ((x + y) // 2) % 256], -1).astype(np.uint8)
    im[60:180, 80:176] = [250, 220, 40]
    Image.fromarray(im).save(path)


def draw(sav):
    """What the save cart should show for this save: the same NES renderer nes-art previews use."""
    return render(sav[0:0x1000], sav[0x1000:0x13C0], sav[0x13C0:0x1400], sav[0x1400:0x1410])


class TestScribble(unittest.TestCase):
    def test_zones_seed_replay(self):
        sav = cart_save()
        for engine in ("spray", "smash", "swap", "tileflip", "nightmare"):
            for zone, (lo, hi) in g.ZONES.items():
                a, layer = g.scribble(sav, engine, zone, 8, seed=3, length=16)
                b, _ = g.scribble(sav, engine, zone, 8, seed=3, length=16)
                self.assertEqual(a, b)
                diff = [i for i in range(len(sav)) if a[i] != sav[i]]
                self.assertTrue(all(lo <= i < hi for i in diff), (engine, zone))
                self.assertEqual(bytes(a[g.SIG_AT:g.SIG_AT + 8]), g.SIGNATURE)
                rec = g.make_recipe(__file__, sav, [layer], a, 60)
                self.assertEqual(g.replay(rec, sav), a)
        a, _ = g.scribble(sav, "spray", "map", 6, seed=9, length=30)
        self.assertGreater(sum(1 for i in range(len(sav)) if a[i] != sav[i]), 30)

    def test_plain_save_whole_range_only(self):
        sav = bytes(range(256)) * 32
        with self.assertRaises(ValueError):
            g.scribble(sav, "spray", "map", 4)
        a, layer = g.scribble(sav, "spray", "all", 4, seed=2)
        self.assertEqual((layer["start"], layer["end"]), (0, len(sav)))
        self.assertNotEqual(a, sav)
        with self.assertRaises(ValueError):
            g.replay(g.make_recipe(__file__, sav, [layer], a, 60), sav[:-1] + b"\x00")


class TestFlatRetry(unittest.TestCase):
    """a flat shot (field note: "rom-graffiti often lands flat grey") is retried with derived seeds."""

    def _cart(self, td):
        art(td / "a.png")
        romrot("save-cart", td / "a.png", "--out", td / "c.nes")
        romrot("graffiti", td / "c.nes", "--out", td / "s0.sav", "--intensity", "0", "--retries", "0")
        return td / "c.nes", (td / "s0.sav").read_bytes()

    def test_flat_tries_are_retried_and_recorded(self):
        from unittest import mock
        from romrot import breaks
        real, calls = breaks.flat_reason, []

        def judge(frame, clean=None):
            calls.append(1)
            return "crash-grey" if len(calls) < 3 else real(frame, clean)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            rom, s0 = self._cart(td)
            with mock.patch.object(breaks, "flat_reason", judge):
                rec = g.run(rom, td / "s1.sav", sav=td / "s0.sav", zone="map", intensity=6, seed=7, length=30)
            self.assertEqual([t["rejected"] for t in rec["tries"]], ["crash-grey", "crash-grey", None])
            self.assertEqual([t["seed"] for t in rec["tries"]], g.attempt_seeds(7)[:3])
            self.assertEqual((rec["seed_asked"], rec["used_seed"], rec["flat"]), (7, rec["tries"][2]["seed"], False))
            self.assertEqual(rec["layers"][0]["seed"], rec["used_seed"])
            self.assertEqual(bytes(g.replay(rec, s0)), (td / "s1.sav").read_bytes())
            # same seed, same retries, same save
            calls[:] = []
            with mock.patch.object(breaks, "flat_reason", judge):
                rec2 = g.run(rom, td / "s2.sav", sav=td / "s0.sav", zone="map", intensity=6, seed=7, length=30)
            self.assertEqual((td / "s1.sav").read_bytes(), (td / "s2.sav").read_bytes())
            self.assertEqual(rec2["tries"], rec["tries"])
            # all flat: the asked seed is kept and the recipe says so
            with mock.patch.object(breaks, "flat_reason", lambda f, c=None: "blank"):
                rec3 = g.run(rom, td / "s3.sav", sav=td / "s0.sav", zone="map", intensity=6, seed=7, length=30, retries=2)
            self.assertTrue(rec3["flat"])
            self.assertEqual((len(rec3["tries"]), rec3["layers"][0]["seed"]), (3, 7))

    def test_a_real_flat_palette_is_retried_away(self):
        """Spray the palette with one value -> the cart draws one colour; a later derived seed must not."""
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            rom, s0 = self._cart(td)
            flat = bytearray(s0)
            flat[0x1400:0x1410] = bytes([0x00]) * 16  # every palette entry the same grey
            from romrot.breaks import flat_reason
            self.assertIsNotNone(flat_reason(g.play_save(rom, flat)))
            self.assertIsNone(flat_reason(g.play_save(rom, s0)))
            rec = g.run(rom, td / "s1.sav", sav=td / "s0.sav", zone="palette", intensity=2, seed=1, length=16)
            shot = g.play_save(rom, (td / "s1.sav").read_bytes())
            self.assertIsNone(flat_reason(shot, g.play_save(rom, s0)))
            self.assertFalse(rec["flat"])
            self.assertIsNone(rec["tries"][-1]["rejected"])

    def test_no_retry_is_the_old_single_shot(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            rom, s0 = self._cart(td)
            rec = g.run(rom, td / "s1.sav", sav=td / "s0.sav", zone="map", intensity=6, seed=7, length=30, retries=0)
            self.assertNotIn("tries", rec)
            self.assertEqual(rec["layers"][0]["seed"], 7)


class TestSaveCart(unittest.TestCase):
    def test_cart_draws_its_save(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            art(td / "a.png")
            romrot("save-cart", td / "a.png", "--out", td / "c.nes")
            rom = (td / "c.nes").read_bytes()
            self.assertEqual(rom[6] & 0x02, 0x02)  # battery flag
            # intensity 0: the save the cart writes on first power-up, untouched
            romrot("graffiti", td / "c.nes", "--out", td / "s0.sav", "--intensity", "0")
            s0 = (td / "s0.sav").read_bytes()
            self.assertEqual(s0[:0x1410], rom[16:16 + 0x1410])
            self.assertEqual(s0[g.SIG_AT:g.SIG_AT + 8], g.SIGNATURE)
            romrot("graffiti", td / "c.nes", "--sav", td / "s0.sav", "--out", td / "s1.sav", "--zone", "map",
                   "--intensity", "10", "--length", "40", "--seed", "5", "--before", td / "b.png", "--shot", td / "a1.png")
            s1 = (td / "s1.sav").read_bytes()
            before, after = np.asarray(Image.open(td / "b.png")), np.asarray(Image.open(td / "a1.png"))
            # the console draws exactly what each save holds
            self.assertTrue(np.array_equal(before, draw(s0)))
            self.assertTrue(np.array_equal(after, draw(s1)))
            self.assertGreater((before != after).any(-1).mean(), 0.02)
            rec = json.loads((td / "s1.sav.recipe.json").read_text())
            self.assertEqual(rec["save_before_sha1"], hashlib.sha1(s0).hexdigest())
            self.assertEqual(bytes(g.replay(rec, s0)), s1)

    def test_press_producer_is_seeded(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / "src").mkdir()
            art(td / "src" / "a.png")
            outs = []
            for i in range(2):
                out = td / ("p%d.png" % i)
                subprocess.run([sys.executable, str(ROOT / "integration" / "glitch-collective" / "rom_workshop.py"),
                                "graffiti", str(out), "22", "200", "250", "--sources", str(td / "src"), "--repo", str(ROOT)],
                               check=True, stdout=subprocess.PIPE)
                outs.append(np.asarray(Image.open(out)).tobytes()) # pixels: the embedded provenance carries the file name and time
            self.assertEqual(outs[0], outs[1])
            self.assertEqual(Image.open(td / "p0.png").size, (200, 250))


if __name__ == "__main__":
    unittest.main()
