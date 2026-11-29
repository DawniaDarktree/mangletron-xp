import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from romrot.formats import gb_header_checksum
from romrot.gbvideo import (BUDGET, OP_DMA, OP_SWAP, PAL_COST, decode_frame, encode_frame, make_video_rom, plan,
                            schedule)

ROOT = Path(__file__).resolve().parent.parent

# one libretro core per process: the emulator check runs in a child
PLAY = """
import sys, json, numpy as np
sys.path.insert(0, %r)
from romrot.emu import Emu
from romrot.gbvideo import EMU_OPTIONS, stored_frames, playback_indices
rom = open(%r, 'rb').read()
meta = json.load(open(%r))
e = Emu(%r, options=EMU_OPTIONS)
cap = e.run(%d)
print(json.dumps(playback_indices(cap, stored_frames(rom, meta))))
"""


def make_test_video(path, seconds=1):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x288:rate=30",
                    "-t", str(seconds), "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


class TestGbVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.td.name)
        cls.video = make_test_video(cls.dir / "src.mp4")
        cls.rom = cls.dir / "a.gbc"
        cls.blobs, cls.meta = make_video_rom(cls.video, cls.rom, fps=15)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_deterministic(self):
        out = self.dir / "b.gbc"
        make_video_rom(self.video, out, fps=15)
        self.assertEqual(hashlib.sha1(out.read_bytes()).hexdigest(), hashlib.sha1(self.rom.read_bytes()).hexdigest())

    def test_header_valid(self):
        d = self.rom.read_bytes()
        hello = (ROOT / "roms" / "hello" / "gb" / "hello.gb").read_bytes()
        self.assertEqual(d[0x104:0x134], hello[0x104:0x134])  # Nintendo logo (rgbfix -v)
        self.assertEqual(d[0x143], 0xC0)                      # GBC only
        self.assertEqual(d[0x147], 0x19)                      # MBC5
        self.assertEqual(32768 << d[0x148], len(d))
        self.assertEqual(d[0x14D], gb_header_checksum(d))
        self.assertEqual((sum(d) - d[0x14E] - d[0x14F]) & 0xFFFF, d[0x14E] << 8 | d[0x14F])

    def test_frames_stored(self):
        self.assertEqual(self.meta["frames"], 15)
        self.assertEqual((self.meta["rows"], self.meta["vblanks_per_frame"]), (18, 4))
        d = self.rom.read_bytes()
        for blob, off in zip(self.blobs, self.meta["frame_offsets"]):
            self.assertEqual(d[off:off + len(blob)], blob)
            self.assertLessEqual(off % 16384 + len(blob), 16384)  # never crosses a bank
            self.assertEqual(off % 16, 0)                         # HDMA source alignment

    def test_tradeoffs_fit_vblank(self):
        self.assertEqual(plan(30), (2, 10))
        self.assertEqual(plan(20), (3, 15))
        self.assertEqual(plan(10), (6, 18))
        with self.assertRaises(ValueError):
            plan(30, rows=18)
        for v in (2, 3, 4, 6):
            ops = schedule(plan(60 / v)[1], v)
            slots, cur = [], None
            for op in ops:
                if op[0] == 1:
                    cur = []
                    slots.append(cur)
                elif op[0] in (OP_DMA, OP_SWAP):
                    cur.append(op)
            for sl in slots:
                cost = sum(op[5] + 1 for op in sl if op[0] == OP_DMA) + sum(PAL_COST for op in sl if op[0] == OP_SWAP)
                self.assertLessEqual(cost, BUDGET)
                self.assertTrue(all(op[5] <= 128 for op in sl if op[0] == OP_DMA))

    def test_letterbox_roundtrip(self):
        out = self.dir / "c.gbc"
        blobs, meta = make_video_rom(self.video, out, fps=30)
        f = decode_frame(blobs[0], meta["rows"])
        top = (18 - meta["rows"]) // 2 * 8
        self.assertEqual(f[:top].max(), 0)
        self.assertEqual(f[top + 8 * meta["rows"]:].max(), 0)
        self.assertGreater(f[top:top + 8 * meta["rows"]].std(), 10)

    def test_encode_decode(self):
        rng = np.random.RandomState(1)
        fr = dict(palettes=rng.randint(0, 32, (8, 4, 3)), tile_pal=rng.randint(0, 8, 360), idx=rng.randint(0, 4, (144, 160)).astype(np.uint8))
        img = decode_frame(encode_frame(fr, 18), 18)
        pal = fr["palettes"][fr["tile_pal"].reshape(18, 20).repeat(8, 0).repeat(8, 1), fr["idx"]]
        self.assertTrue(np.array_equal(img, ((pal << 3) | (pal >> 2)).astype(np.uint8)))

    def test_playback_matches_converted_frames(self):
        mp = str(self.rom) + ".map.json"
        n = 200 + 4 * 15 * 2
        out = subprocess.run([sys.executable, "-c", PLAY % (str(ROOT), str(self.rom), mp, str(self.rom), n)],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, universal_newlines=True).stdout
        seq = json.loads(out.strip().splitlines()[-1])
        first = seq.index(0)
        self.assertLess(first, 260)
        shown = seq[first:first + 4 * 15 + 8]
        # every converted frame appears in order for exactly 4 VBlanks, then the clip loops; nothing torn
        self.assertEqual(shown, [i for i in range(15) for _ in range(4)] + [0] * 4 + [1] * 4)


if __name__ == "__main__":
    unittest.main()
