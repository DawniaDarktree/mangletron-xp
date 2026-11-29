"""gba-tiles --packing keeps the picture, changes bank order, legacy bytes untouched."""
import hashlib, subprocess, sys, tempfile, unittest
from pathlib import Path
import numpy as np
from PIL import Image
from romrot import gbatiles as gb

ROOT = Path(__file__).resolve().parent.parent


def pic(seed):
    r = np.random.RandomState(seed)
    base = r.randint(0, 255, (20, 30, 3)).astype(np.uint8)
    img = np.kron(base[:, :, :], np.ones((8, 8, 1), np.uint8))
    return img


class Packing(unittest.TestCase):
    def test_pictures_equal_and_flags_kept(self):
        blob = bytearray(gb.encode_screen(pic(1)))
        m = np.frombuffer(blob, "<u2", count=1024, offset=gb.MAP_AT).reshape(32, 32)
        m[0, 0] |= 0x0400; m[1, 1] |= 0x0800  # flips
        blob = bytes(blob)
        ref = gb.decode_screen(blob)
        outs = set()
        for p in gb.PACKINGS:
            b = gb.repack(blob, p)
            self.assertEqual(len(b), len(blob))
            self.assertTrue(np.array_equal(gb.decode_screen(b), ref), p)
            self.assertEqual(b, gb.repack(blob, p))  # deterministic
            outs.add(hashlib.sha1(b).hexdigest())
        self.assertEqual(gb.repack(blob, "legacy"), blob)
        self.assertEqual(len(outs), 4)

    def test_cli_default_bytes_match_legacy(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t); Image.fromarray(pic(2)).save(t / "a.png")
            for name, extra in (("d", []), ("l", ["--packing", "legacy"])):
                subprocess.run([sys.executable, "-m", "romrot", "gba-tiles", str(t / "a.png"), "--out", str(t / (name + ".gba"))] + extra,
                               cwd=ROOT, check=True, capture_output=True)
            self.assertEqual((t / "d.gba").read_bytes(), (t / "l.gba").read_bytes())
            subprocess.run([sys.executable, "-m", "romrot", "gba-tiles", str(t / "a.png"), "--out", str(t / "h.gba"), "--packing", "hilbert"],
                           cwd=ROOT, check=True, capture_output=True)
            self.assertNotEqual((t / "d.gba").read_bytes(), (t / "h.gba").read_bytes())
            self.assertEqual((t / "d.gba").read_bytes()[:gb.PLAYER_MAX], (t / "h.gba").read_bytes()[:gb.PLAYER_MAX])


if __name__ == "__main__":
    unittest.main()
