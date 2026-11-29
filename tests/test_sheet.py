import tempfile
import unittest
from pathlib import Path

import numpy as np

from romrot.sheet import blank_kind, button_timeline, pick_recipes, make_sheet
from romrot.emu import Emu, BUTTONS

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "hello" / "nes" / "hello.nes"


class SheetTests(unittest.TestCase):
    def test_timeline_presses_start_then_walks(self):
        t = button_timeline(600)
        self.assertEqual(len(t), 600)
        self.assertIn("start", t[:10])
        self.assertTrue({"right", "down", "left", "up", "a"} <= set(t))

    def test_recipes_are_varied_and_deterministic(self):
        d = NES.read_bytes()
        a, b = pick_recipes(d, 12, 1), pick_recipes(d, 12, 1)
        self.assertEqual(a, b)
        self.assertGreaterEqual(len({s["engine"] for s in a}), 8)
        self.assertGreaterEqual(len({s["zone"] for s in a}), 2)
        self.assertEqual(len({s["intensity"] for s in a}), 3)

    def test_blank_detector(self):
        self.assertEqual(blank_kind(np.zeros((8, 8, 3), np.uint8)), "black")
        self.assertEqual(blank_kind(np.full((8, 8, 3), 200, np.uint8)), "flat")
        self.assertIsNone(blank_kind(np.random.RandomState(0).randint(0, 255, (8, 8, 3)).astype(np.uint8)))

    def test_input_reaches_core(self):
        e = Emu(NES)
        e.buttons = 1 << BUTTONS["start"]
        self.assertEqual(e._input(0, 1, 0, 3), 1)
        self.assertEqual(e._input(0, 1, 0, 4), 0)
        self.assertEqual(e._input(0, 1, 0, 256), 8)
        e.close()

    def test_sheet_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            png, res = make_sheet(NES, 2, [10, 30], tmp)
            self.assertTrue(Path(png).exists())
            self.assertEqual(len(res), 3)
            self.assertEqual(len(list(Path(tmp).glob("*.recipe.json"))), 2)
            self.assertEqual(len(list(Path(tmp).glob("*.mp4"))), 3)

    def test_sheet_range_keeps_writes_inside(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            make_sheet(NES, 3, [5], tmp, start=0x8010, end=0x8410)  # hello.nes CHR
            for rp in Path(tmp).glob("*.recipe.json"):
                for u in json.loads(rp.read_text())["layers"][0]["units"]:
                    self.assertTrue(0x8010 <= u["addr"] < 0x8410, u)


if __name__ == "__main__":
    unittest.main()
