"""header lies (checksums re-made, recipe replays) and --as presets (checked against the core's own options)."""
import subprocess, sys, tempfile, unittest
from pathlib import Path
from romrot import lies, asmode
from romrot.corrupt import run_layers, sha1, load_recipe
from romrot.formats import gb_header_checksum, gba_complement, detect

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms/starters/favourites.nes"
GBC = ROOT / "roms/starters/favourites.gbc"
GBA = ROOT / "roms/starters/favourites.gba"


class Lies(unittest.TestCase):
    def test_nes_mapper_bits(self):
        d = NES.read_bytes()
        new, layer = lies.lie(d, "mapper", "mapper 69")
        self.assertEqual((new[6] >> 4) | (new[7] & 0xF0), 69)
        self.assertEqual(new[16:], d[16:])
        self.assertEqual(run_layers(d, [layer]), bytearray(new))  # replays through the recipe machinery, header writes allowed

    def test_gb_checksums_stay_valid(self):
        d = GBC.read_bytes()
        for about, label in lies.all_lies(d):
            new, _ = lies.lie(d, about, label)
            self.assertEqual(new[0x14D], gb_header_checksum(new), (about, label))
            s = (sum(new) - new[0x14E] - new[0x14F]) & 0xFFFF
            self.assertEqual(new[0x14E] << 8 | new[0x14F], s)

    def test_gba_complement_and_md(self):
        d = GBA.read_bytes()
        new, layer = lies.lie(d, "gamecode", "ZZZZ")
        self.assertEqual(new[0xAC:0xB0], b"ZZZZ")
        self.assertEqual(new[0xBD], gba_complement(new))
        self.assertIn("boots identically", layer["note"])

    def test_random_is_seeded_and_unknown_field_is_plain(self):
        d = GBC.read_bytes()
        self.assertEqual(lies.lie(d, "carttype", "random", 5)[1]["to"], lies.lie(d, "carttype", "random", 5)[1]["to"])
        with self.assertRaises(ValueError):
            lies.lie(d, "mapper", "1")  # a GB cart has no mapper field
        with self.assertRaises(ValueError):
            lies.lie(b"x" * 64, "mapper", "1")

    def test_protected_still_protects_normal_layers(self):
        d = NES.read_bytes()
        with self.assertRaises(ValueError):
            run_layers(d, [{"units": [{"addr": 6, "data": "00"}]}])

    def test_cli_writes_recipe_that_replays(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "x.gbc"
            subprocess.run([sys.executable, "-m", "romrot", "lie", str(GBC), "--about", "cgbflag", "--to", "dmg", "--out", str(out)],
                           cwd=ROOT, check=True, capture_output=True)
            rec = load_recipe(Path(t) / "x.recipe.json")
            self.assertTrue(rec["layers"][0]["lie"])
            self.assertEqual(sha1(out.read_bytes()), rec["output_sha1"])
            self.assertEqual(out.read_bytes()[0x143], 0)


class AsPresets(unittest.TestCase):
    def test_validation_against_core_list(self):
        opts = {"fceumm_region": {"values": ["Auto", "NTSC", "PAL", "Dendy"], "default": "Auto", "desc": ""}}
        self.assertEqual(asmode.options_for("fceumm", "pal", opts), {"fceumm_region": "PAL"})
        with self.assertRaises(ValueError):
            asmode.options_for("fceumm", "nosprites", opts)  # core doesn't offer that option: reported, not silent
        with self.assertRaises(ValueError):
            asmode.options_for("fceumm", "nope", opts)

    def test_gb_as_dmg_drops_colour(self):
        from romrot.emu import Emu
        def last(as_):
            e = Emu(str(GBC), as_=as_)
            try:
                for _ in range(260):
                    f = e.step()
                return f
            finally:
                e.close()
        import numpy as np
        a, b = last(None), last("dmg")
        self.assertFalse(np.array_equal(a, b))
        self.assertLess(len(np.unique(b.reshape(-1, 3), axis=0)), 8)  # four greys (plus a tint at most)

    def test_all_presets_exist_in_cores(self):
        from romrot.emu import Emu
        for rom, core in ((NES, "fceumm"), (GBC, "sameboy"), (GBA, "mgba")):
            e = Emu(str(rom))
            try:
                for n in asmode.names(core):
                    asmode.options_for(core, n, e.core_options)
            finally:
                e.close()


if __name__ == "__main__":
    unittest.main()
