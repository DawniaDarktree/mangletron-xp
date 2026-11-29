"""GBC carts must get past SameBoy's boot logo.

The cart froze on the SameBoy screen in the window/Workbench because the pad script pressed Start during the boot
logo; SameBoy's boot ROM then starts even a colour-only cart in DMG mode, where the player's STOP (speed switch)
waited for a button forever. These tests check every header field the boot ROM looks at, that corruption keeps the
checksums valid, and that the scripted pad no longer derails the boot.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from romrot.corrupt import ENGINES, corrupt, run_layers
from romrot.formats import gb_header_problems
from romrot.gbvideo import make_video_rom
from romrot.sheet import BOOT_QUIET, boot_quiet, button_timeline

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gbvideo import make_test_video  # noqa: E402

# one libretro core per process: play the cart through Live (the window/Workbench path) with the scripted pad
LIVE = """
import sys, json
sys.path.insert(0, %r)
from romrot.live import Live
from romrot.gbvideo import stored_frames, playback_indices
rom = open(%r, 'rb').read()
meta = json.load(open(%r))
lv = Live(%r, pad="script")
cap = [lv.frame() for _ in range(%d)]
print(json.dumps({"idx": playback_indices(cap, stored_frames(rom, meta))}))
"""


class TestGbcCarts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.td.name)
        video = make_test_video(cls.dir / "src.mp4", seconds=2)
        cls.rom = cls.dir / "a.gbc"
        cls.blobs, cls.meta = make_video_rom(video, cls.rom, fps=15)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def assertBoots(self, d):
        self.assertEqual(gb_header_problems(d), [])

    def test_header_fields(self):
        d = self.rom.read_bytes()
        self.assertBoots(d)
        self.assertEqual(d[0x100:0x104], b"\x00\xc3\x50\x01")  # nop; jp $0150
        self.assertEqual(d[0x143], 0xC0)                        # colour only
        self.assertEqual(d[0x146], 0x00)                        # no SGB
        self.assertEqual(d[0x147], 0x19)                        # MBC5, no RAM, no battery
        self.assertEqual(d[0x149], 0x00)                        # no cart RAM
        self.assertEqual(len(d) // 0x4000, self.meta["banks"])  # bank count is a power of two that holds every frame
        self.assertGreaterEqual(self.meta["banks"], 1 + max(o // 0x4000 for o in self.meta["frame_offsets"]))
        self.assertEqual((d[0x14B], d[0x144:0x146]), (0x33, b"RW"))  # our licensee: the pad stays off during boot
        self.assertEqual(boot_quiet(d), BOOT_QUIET)
        self.assertEqual(boot_quiet(self.rom), BOOT_QUIET)

    def test_problems_are_reported(self):
        d = bytearray(self.rom.read_bytes())
        d[0x14D] ^= 1
        d[0x2000] ^= 0xFF
        probs = gb_header_problems(d)
        self.assertTrue(any("header checksum" in p for p in probs) and any("global checksum" in p for p in probs))
        self.assertEqual(gb_header_problems(bytes(0x150)), ["logo bytes are wrong"])

    def test_corrupt_keeps_header_and_checksums(self):
        d = self.rom.read_bytes()
        for i, eng in enumerate(sorted(ENGINES)):
            for zone in ("all", "bank0"):
                buf, layer = corrupt(d, eng, zone=zone, intensity=200, seed=70 + i)
                self.assertEqual(bytes(buf[0x100:0x14D]), d[0x100:0x14D], (eng, zone))
                self.assertBoots(buf)
                self.assertEqual(bytes(run_layers(d, [layer])), bytes(buf))

    def test_other_roms_keep_their_pad_script(self):
        # curated presets were recorded with Start pressed from frame 0; those ROMs must replay unchanged
        for name in ("cgb-acid2.gbc", "dmg-acid2.gb"):
            self.assertEqual(boot_quiet(ROOT / "roms" / "thirdparty" / name), 0)
        self.assertEqual(button_timeline(400, 0)[0], "start")
        quiet = button_timeline(400, BOOT_QUIET)
        self.assertTrue(all(b is None for b in quiet[:BOOT_QUIET]))
        self.assertEqual(quiet[BOOT_QUIET:], button_timeline(400)[BOOT_QUIET:])

    def test_window_player_gets_past_boot_logo(self):
        meta = self.dir / "a.gbc.map.json"
        n = 420
        code = LIVE % (str(ROOT), str(self.rom), str(meta), str(self.rom), n)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT).stdout
        res = json.loads(out.strip().splitlines()[-1])
        shown = {i for i in res["idx"] if i is not None and i >= 0}
        # exact colour frames only appear in CGB mode (in DMG mode the screen stays blank)
        self.assertGreaterEqual(len(shown), 5, "the scripted pad left the cart on the boot logo")


if __name__ == "__main__":
    unittest.main()
