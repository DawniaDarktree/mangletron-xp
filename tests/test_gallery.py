import random
import tempfile
import unittest
from pathlib import Path

import numpy as np

from romrot.gallery import build_candidate, make_gallery, make_layers, pick_distinct, score, sig_dist, signature

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "hello" / "nes" / "hello.nes"


class GalleryTests(unittest.TestCase):
    def test_score_rejects_blank_and_identical(self):
        rng = np.random.RandomState(0)
        ref = (rng.rand(7, 48, 48, 3) * 255).astype(np.uint8)
        self.assertEqual(score(ref.copy(), ref)[0], 0.0)
        self.assertEqual(score(np.zeros_like(ref), ref)[0], 0.0)

    def test_score_prefers_moderate_change_over_noise(self):
        yy, xx = np.mgrid[0:48, 0:48]
        base = np.stack([(xx * 5) % 256, (yy * 5) % 256, ((xx + yy) * 3) % 256], -1).astype(np.uint8)
        ref = np.stack([base] * 7)
        mod = ref.copy()
        mod[:, 10:30, 10:30] = 255 - mod[:, 10:30, 10:30]
        noise = np.random.RandomState(1).randint(0, 256, ref.shape).astype(np.uint8)
        self.assertGreater(score(mod, ref)[0], score(noise, ref)[0])

    def test_layers_deterministic_and_candidate_differs(self):
        d = NES.read_bytes()
        a, b = make_layers(d, "nes", random.Random(3), 0), make_layers(d, "nes", random.Random(3), 0)
        self.assertEqual(a, b)
        buf, recs = build_candidate(NES, d, a)
        self.assertEqual(len(recs), len(a))
        self.assertEqual(bytes(buf[:16]), d[:16])

    def test_signature_dedupe_drops_lookalikes(self):
        rng = np.random.RandomState(2)
        def clip(img):
            return np.stack([img] * 10)
        a = (rng.rand(48, 48, 3) * 255).astype(np.uint8)
        a2 = a.copy(); a2[0, 0] ^= 1  # near-identical
        b = (rng.rand(48, 48, 3) * 255).astype(np.uint8)
        sa, sa2, sb = signature(clip(a)), signature(clip(a2)), signature(clip(b))
        self.assertLess(sig_dist(sa, sa2), 0.01)
        self.assertGreater(sig_dist(sa, sb), 0.12)
        cands = [dict(score=1.0, sig=sa), dict(score=0.9, sig=sa2), dict(score=0.5, sig=sb)]
        got = pick_distinct(cands, signature(clip(np.zeros((48, 48, 3), np.uint8))), 3)
        self.assertEqual(len(got), 2)  # the look-alike of the first pick is dropped
        self.assertIs(got[0], cands[0])
        # a candidate that looks like the clean original is dropped too
        self.assertEqual(pick_distinct([dict(score=1.0, sig=sa)], sa2, 1), [])

    def test_gallery_leaves_no_temp_folders(self):
        tmp = Path(tempfile.gettempdir())
        leftovers = lambda: {p.name for p in tmp.glob("*gallery-*")}
        before = leftovers()
        with tempfile.TemporaryDirectory() as out:
            idx = make_gallery([("hello", NES, "nes")], out, count=2, picks_per_rom=3, log=lambda *_: None)
            self.assertTrue(idx.exists())
        self.assertEqual(leftovers() - before, set())


if __name__ == "__main__":
    unittest.main()
