"""the same seed must give the same frame at any output size; size only changes the final resample."""
import hashlib
import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from romrot.mashart import fit  # noqa: E402


def thumb(im, n=(96, 120)):
    return np.asarray(Image.fromarray(np.asarray(im)).convert("RGB").resize(n, Image.BOX), float)


class SizeOnlyResamples(unittest.TestCase):
    def test_fit_is_size_independent(self):
        rng = np.random.RandomState(7)
        frame = rng.randint(0, 255, (240, 256, 3)).astype(np.uint8)
        a, b = fit(frame, 960, 1200), fit(frame, 2400, 3000)
        self.assertLess(np.abs(thumb(a) - thumb(b)).mean(), 2.0)



if __name__ == "__main__":
    unittest.main()
