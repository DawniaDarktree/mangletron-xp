import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from romrot import hunt as H
from romrot import presets as PR
from romrot.corrupt import sha1

ROOT = Path(__file__).resolve().parent.parent
LIB = PR.all_presets()


def _playable(pr):
    p = PR.rom_path(pr)
    return p.exists() and sha1(p.read_bytes()) == pr["made_on"]["sha1"]


class PresetLibraryTests(unittest.TestCase):
    def test_library_shape(self):
        self.assertTrue(24 <= len(LIB) <= 70, len(LIB))  # +24 for md, psx, syn
        slugs, names = set(), set()
        for path, pr in LIB:
            with self.subTest(preset=path.name):
                self.assertEqual(pr["romrot_preset"], PR.PRESET_VERSION)
                self.assertEqual(pr["origin"], "curated")
                self.assertEqual(path.parent.name, pr["console"])
                self.assertEqual(path.stem, pr["slug"])
                self.assertIn(pr["look"], PR.LOOKS)
                self.assertTrue(pr["name"] and pr["description"] and pr["suits"] and pr["frames_sha1"])
                self.assertTrue(pr["recipe"].get("static") or (pr["recipe"].get("live") or {}).get("layers"))
                # name + description may end up next to a piece; keep them about the look, not how it was picked
                self.assertIsNone(re.search(r"\bAI\b|curat|LLM|model", pr["name"] + " " + pr["description"]))
                slugs.add(pr["slug"])
                names.add(pr["name"])
        self.assertEqual(len(slugs), len(LIB))
        self.assertEqual(len(names), len(LIB))
        for k in PR.CONSOLES:
            self.assertGreaterEqual(sum(1 for _, p in LIB if p["console"] == k), 5, k)
        self.assertEqual({p["look"] for _, p in LIB}, set(PR.LOOKS))  # a spread of looks

    def test_every_preset_replays_identically(self):
        """Each preset, played from its JSON on the ROM it was made on, gives the recorded frame hash."""
        todo = [pr for _, pr in LIB if _playable(pr)]
        repo_roms = [pr for _, pr in LIB if not Path(pr["made_on"]["path"]).is_absolute()]
        self.assertTrue(repo_roms and all(_playable(pr) for pr in repo_roms))  # the in-repo ROMs are always here
        with tempfile.TemporaryDirectory(prefix="romrot-preset-test-") as td:
            with ThreadPoolExecutor(6) as ex:
                res = list(ex.map(lambda pr: (pr["slug"], PR.render(pr, work=td)), todo))
        for slug, info in res:
            with self.subTest(preset=slug):
                self.assertTrue(info["identical"], info["frames_sha1"])
        skipped = len(LIB) - len(todo)
        if skipped:
            print("\n(%d presets made on ROMs outside the repo were not found and skipped)" % skipped)

    def test_preset_on_another_rom(self):
        pr = PR.load("venetian-blinds")  # static CHR layer, made on nrom-template
        other = ROOT / "roms" / "hello" / "nes" / "hello.nes"
        c = PR.to_candidate(pr, other)
        zones = H.static_zones(other.read_bytes(), "nes")
        lo, hi = zones.get("chr") or zones["bank0"]
        self.assertEqual((c["static"][0]["start"], c["static"][0]["end"]), (lo, hi))
        self.assertEqual(c["events"], [])
        info = PR.render(pr, other)
        self.assertFalse(info["identical"])
        self.assertEqual(len(info["frames_sha1"]), 40)
        with self.assertRaises(ValueError):
            PR.to_candidate(pr, ROOT / "roms" / "hello" / "gb" / "hello.gb")


if __name__ == "__main__":
    unittest.main()
