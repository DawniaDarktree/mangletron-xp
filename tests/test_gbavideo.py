import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from romrot.corrupt import corrupt
from romrot.formats import detect, gba_complement
from romrot.gbavideo import DATA_AT, decode_frame, encode_frame, frame_size, make_video_rom, max_frames, plan

ROOT = Path(__file__).resolve().parent.parent

# one libretro core per process: the emulator check runs in a child
PLAY = """
import sys, json
sys.path.insert(0, %r)
from romrot.emu import Emu
from romrot.gbavideo import stored_frames, playback_indices
rom = open(%r, 'rb').read()
meta = json.load(open(%r))
print(json.dumps(playback_indices(Emu(%r).run(%d), stored_frames(rom, meta))))
"""


def make_test_video(path, seconds=1, rate=30):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=%d" % rate,
                    "-t", str(seconds), "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def play(rom, n):
    out = subprocess.run([sys.executable, "-c", PLAY % (str(ROOT), str(rom), str(rom) + ".map.json", str(rom), n)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, universal_newlines=True).stdout
    return json.loads(out.strip().splitlines()[-1])


class TestGbaVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.td.name)
        cls.video = make_test_video(cls.dir / "src.mp4")
        cls.rom = cls.dir / "a.gba"
        cls.blobs, cls.meta = make_video_rom(cls.video, cls.rom, fps=15)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_deterministic(self):
        out = self.dir / "b.gba"
        make_video_rom(self.video, out, fps=15)
        self.assertEqual(hashlib.sha1(out.read_bytes()).hexdigest(), hashlib.sha1(self.rom.read_bytes()).hexdigest())

    def test_header_and_layout(self):
        d = self.rom.read_bytes()
        self.assertEqual(d[0xB2], 0x96)
        self.assertEqual(d[0xBD], gba_complement(d))
        self.assertEqual(d[0xAC:0xB0], b"RVID")
        self.assertEqual(struct.unpack_from("<4s5I", d, 0x2000), (b"RVID", 4, 15, 38912, 4, 512))
        self.assertEqual(len(d), DATA_AT + 15 * 38912)
        for blob, off in zip(self.blobs, self.meta["frame_offsets"]):
            self.assertEqual(d[off:off + len(blob)], blob)
            self.assertEqual(off % 4, 0)  # DMA32 source alignment

    def test_capacity(self):
        self.assertEqual(plan(15)[0], 4)
        self.assertEqual(plan(60)[0], 1)
        self.assertEqual((frame_size(4), frame_size(5)), (38912, 40960))
        self.assertGreaterEqual(max_frames(4) / plan(15)[1], 57)  # a minute of 240x160 in 32 MB
        with self.assertRaises(ValueError):
            make_video_rom(self.video, self.dir / "x.gba", mode=5, dither="fs")

    def test_encode_decode_mode4(self):
        rng = np.random.RandomState(1)
        img = (rng.randint(0, 32, (160, 240, 3)) << 3).astype(np.uint8)
        dec = decode_frame(encode_frame(img, 4), 4)
        self.assertEqual(dec.shape, (160, 240, 3))
        self.assertLessEqual(len(np.unique(dec.reshape(-1, 3), axis=0)), 256)
        flat = np.full((160, 240, 3), 200, np.uint8)  # a flat 15-bit colour survives exactly
        self.assertTrue((decode_frame(encode_frame(flat, 4), 4) == 200 >> 3).all())

    def test_encode_decode_mode5(self):
        rng = np.random.RandomState(2)
        img = rng.randint(0, 256, (128, 160, 3)).astype(np.uint8)
        dec = decode_frame(encode_frame(img, 5), 5)
        self.assertEqual(dec.shape, (160, 240, 3))
        self.assertTrue(np.array_equal(dec[0, 0], img[0, 0] >> 3))
        self.assertTrue(np.array_equal(dec[159, 239], img[127, 159] >> 3))

    def test_corruption_keeps_header(self):
        d = self.rom.read_bytes()
        fmt = detect(d)
        self.assertEqual(fmt.name, "gba")
        self.assertEqual(fmt.zone("frames"), (DATA_AT, len(d)))
        bad, layer = corrupt(d, "nightmare", zone="all", intensity=2000, seed=3)
        self.assertEqual(bad[0x2000:0x2100], d[0x2000:0x2100])
        self.assertEqual(bad[0xBD], gba_complement(bad))
        self.assertTrue(all(u["addr"] >= 0xC0 for u in layer["units"]))

    def test_playback_matches_converted_frames(self):
        seq = play(self.rom, 140)
        first = seq.index(0)
        self.assertLess(first, 10)
        self.assertTrue(all(x == -1 for x in seq[:first]))  # white forced blank while the first frame loads
        # every converted frame appears in order for exactly 4 VBlanks, then the clip loops; nothing torn
        self.assertEqual(seq[first:first + 68], [i for i in range(15) for _ in range(4)] + [0] * 4 + [1] * 4)

    def test_playback_mode5_and_60fps(self):
        r5 = self.dir / "m5.gba"
        make_video_rom(self.video, r5, fps=15, mode=5)
        seq = play(r5, 80)
        first = seq.index(0)
        self.assertEqual(seq[first:first + 64], [i for i in range(15) for _ in range(4)] + [0] * 4)
        r60 = self.dir / "m60.gba"
        v60 = make_test_video(self.dir / "src60.mp4", rate=60)  # every source frame distinct at 60 fps
        _, meta = make_video_rom(v60, r60, fps=60, seconds=0.5, palette="clip", dither="fs")
        seq = play(r60, 80)
        first = seq.index(0)
        n = meta["frames"]
        self.assertEqual(seq[first:first + n + 3], list(range(n)) + [0, 1, 2])  # a new frame every VBlank


if __name__ == "__main__":
    unittest.main()
