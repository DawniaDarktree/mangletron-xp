import json
import tempfile
import unittest
from pathlib import Path

from romrot import mash as M
from romrot.cli import main
from romrot.corrupt import corrupt, make_recipe, recipe_path_for, replay, save_recipe, sha1
from romrot.formats import detect, gb_header_checksum, gba_complement

from test_corrupt import make_gb, make_gba, make_nes


def gb_ok(d):
    s = (sum(d) - d[0x14E] - d[0x14F]) & 0xFFFF
    return d[0x14D] == gb_header_checksum(d) and (d[0x14E] << 8 | d[0x14F]) == s


class T(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def rom(self, name, data):
        p = self.d / name
        p.write_bytes(data)
        return p

    def recipe(self, rom, engine, seed, zone="all", intensity=40, name=None):
        data = rom.read_bytes()
        out, layer = corrupt(data, engine, zone=zone, intensity=intensity, seed=seed, length=8)
        o = self.d / (name or "%s-%s-%d%s" % (rom.stem, engine, seed, rom.suffix))
        o.write_bytes(bytes(out))
        rp = recipe_path_for(o)
        save_recipe(rp, make_recipe(rom, data, [layer], out))
        return rp

    def roundtrip(self, res, rec, name):
        out = self.d / name
        rp = M.write(res, rec, out)
        res2, ok = replay(rp)  # plain `romrot replay` rebuilds it byte-identically
        self.assertTrue(ok)
        self.assertEqual(bytes(res2), out.read_bytes())
        again, rec2 = M.rebuild(json.loads(rp.read_text()))  # and the mash itself re-derives identically
        self.assertEqual(sha1(again), rec["output_sha1"])
        self.assertEqual(rec2["output_sha1"], rec["output_sha1"])
        return out.read_bytes(), rp

    # ---------------------------------------------------------- layers
    def test_layers_stack_order_toggle(self):
        gb = self.rom("a.gb", make_gb())
        r1, r2 = self.recipe(gb, "nightmare", 1), self.recipe(gb, "smash", 2)
        res, rec = M.mash_layers(M.load_source(gb), [M.load_source(r1), M.load_source(r2)])
        self.assertEqual([L["on"] for L in rec["layers"]], [True, True])
        out, rp = self.roundtrip(res, rec, "stack.gb")
        self.assertTrue(gb_ok(out))
        self.assertEqual(out[:0x134], gb.read_bytes()[:0x134])  # logo + entry untouched
        # order matters when layers overlap: a reversed stack can differ, and its recipe says which came first
        res_r, rec_r = M.mash_layers(M.load_source(gb), [M.load_source(r2), M.load_source(r1)])
        self.assertEqual([L["from"] for L in rec_r["layers"]], [r2.name, r1.name])
        # toggling layer 2 off == only layer 1
        res_t, rec_t = M.toggle(json.loads(rp.read_text()), 2)
        only1, _ = M.mash_layers(M.load_source(gb), [M.load_source(r1)])
        self.assertEqual(bytes(res_t), bytes(only1))
        self.assertEqual(rec_t["mash"]["off"], [2])
        self.assertTrue(gb_ok(res_t))
        # an --off at build time is the same as toggling afterwards, and replays
        res_o, rec_o = M.mash_layers(M.load_source(gb), [M.load_source(r1), M.load_source(r2)], off=[2])
        self.assertEqual(bytes(res_o), bytes(res_t))
        self.roundtrip(res_o, rec_o, "off.gb")

    def test_layers_cross_rom_mapped_by_zone(self):
        a = self.rom("a.nes", make_nes(2, 1))
        b = self.rom("b.nes", make_nes(1, 1)[:16] + make_nes(2, 1)[16 + 16384:])  # PRG 16 KB, different CHR offset
        r = self.recipe(a, "smash", 4, zone="chr")
        res, rec = M.mash_layers(M.load_source(b), [M.load_source(r)])
        fb = detect(b.read_bytes())
        cs, ce = fb.zones["chr"]
        for u in rec["layers"][0]["units"]:
            self.assertTrue(cs <= u["addr"] < ce)  # CHR units from A land in B's CHR
        out, _ = self.roundtrip(res, rec, "mapped.nes")
        self.assertEqual(out[:16], b.read_bytes()[:16])
        self.assertNotEqual(out, b.read_bytes())

    # ---------------------------------------------------------- graft
    def test_graft_zone_nes(self):
        a = self.rom("a.nes", make_nes(2, 1))
        b = self.rom("b.nes", make_nes(1, 1))
        ra = self.recipe(a, "tileflip", 5, zone="chr")
        donor = M.load_source(ra)
        res, rec = M.mash_graft(donor, M.load_source(b), "chr")
        fa, fb = detect(donor["glitched"]), detect(b.read_bytes())
        (as_, ae), (bs, be) = fa.zones["chr"], fb.zones["chr"]
        self.assertEqual(bytes(res[bs:be]), donor["glitched"][as_:ae])  # glitched CHR of A is now B's CHR
        self.assertEqual(bytes(res[:bs]), b.read_bytes()[:bs])            # header + PRG of B untouched
        self.roundtrip(res, rec, "graft.nes")

    def test_graft_pieces_gb_checksum_and_header(self):
        a = self.rom("a.gb", make_gb())
        bdat = bytearray(make_gb())
        bdat[0x150:0x2000] = bytes(0x2000 - 0x150)
        from romrot.formats import _fix_gb
        _fix_gb(bdat)
        b = self.rom("b.gb", bytes(bdat))
        res, rec = M.mash_graft(M.load_source(self.recipe(a, "nightmare", 3)), M.load_source(b), "all", seed=9, pieces=12, chunk=512)
        self.assertEqual(len(rec["layers"][-1]["units"]), 12)
        self.assertTrue(gb_ok(res))
        self.assertEqual(bytes(res[:0x14D]), bytes(bdat[:0x14D]))
        out, _ = self.roundtrip(res, rec, "graft.gb")
        res2, _ = M.mash_graft(M.load_source(self.recipe(a, "nightmare", 3)), M.load_source(b), "all", seed=10, pieces=12, chunk=512)
        self.assertNotEqual(bytes(res2), out)  # the seed decides where the chunks go

    def test_graft_cross_console_by_role_never_hits_header(self):
        nes = self.rom("a.nes", make_nes(2, 1))
        gba = self.rom("b.gba", make_gba())
        res, rec = M.mash_graft(M.load_source(nes), M.load_source(gba), "chr")
        self.assertEqual(bytes(res[:0xBD]), gba.read_bytes()[:0xBD])
        self.assertEqual(res[0xBD], gba_complement(res))
        self.roundtrip(res, rec, "x.gba")

    # ---------------------------------------------------------- breed
    def test_breed_seeded_parents_kept(self):
        gb = self.rom("a.gb", make_gb())
        pa, pb = self.recipe(gb, "nightmare", 11, intensity=60), self.recipe(gb, "smash", 12, intensity=60)
        A, B = M.load_source(pa), M.load_source(pb)
        res, rec = M.mash_breed(A, B, seed=7, mutate=0.2)
        res2, rec2 = M.mash_breed(M.load_source(pa), M.load_source(pb), seed=7, mutate=0.2)
        self.assertEqual(bytes(res), bytes(res2))
        res3, _ = M.mash_breed(A, B, seed=8, mutate=0.2)
        self.assertNotEqual(bytes(res3), bytes(res))
        m = rec["mash"]
        self.assertEqual([s["layers"] for s in m["sources"]], [A["layers"], B["layers"]])  # parents kept in full
        self.assertGreater(m["from_a"] + m["from_b"], 0)
        self.assertGreater(m["mutated"], 0)
        self.assertTrue(gb_ok(res))
        self.roundtrip(res, rec, "child.gb")
        res_u, rec_u = M.mash_breed(A, B, seed=7, cross="uniform", mutate=0.0)
        both = {(u["addr"], u["data"]) for u in M.flat(A["layers"]) + M.flat(B["layers"])}
        self.assertTrue(all((u["addr"], u["data"]) in both for u in rec_u["layers"][0]["units"]))
        self.roundtrip(res_u, rec_u, "child-u.gb")

    def test_breed_across_roms_onto_b(self):
        a = self.rom("a.nes", make_nes(2, 1))
        b = self.rom("b.nes", make_nes(1, 1))
        res, rec = M.mash_breed(M.load_source(self.recipe(a, "tileflip", 1, zone="chr")),
                                M.load_source(self.recipe(b, "smash", 2, zone="chr")), onto=1, seed=3)
        self.assertEqual(rec["rom"]["sha1"], sha1(b.read_bytes()))
        self.assertEqual(bytes(res[:16]), b.read_bytes()[:16])
        self.roundtrip(res, rec, "child.nes")

    def test_breed_needs_rom_changes(self):
        gb = self.rom("a.gb", make_gb())
        with self.assertRaises(ValueError):
            M.mash_breed(M.load_source(gb), M.load_source(gb))

    # ---------------------------------------------------------- sources + CLI
    def test_sources_stash_and_piece_folders(self):
        gb = self.rom("a.gb", make_gb())
        r = self.recipe(gb, "nightmare", 1)
        stash = self.d / "stockpile" / "s1"
        stash.mkdir(parents=True)
        (stash / "recipe.json").write_text(r.read_text())
        piece = self.d / "harvest" / "session-x" / "piece-01-a"
        piece.mkdir(parents=True)
        live = {"romrot_live": 1, "rom": {"path": str(gb), "name": gb.name, "sha1": sha1(gb.read_bytes()), "size": 1, "core": "x"},
                "rom_layer": json.loads(r.read_text())}
        (piece / "recipe.live.json").write_text(json.dumps(live))
        (piece / "meta.json").write_text("{}")
        s1, s2 = M.load_source(stash), M.load_source(piece)
        self.assertEqual(s1["glitched"], s2["glitched"])
        self.assertEqual(s2["name"], "session-x/piece-01-a")
        ram_only = dict(live)
        ram_only.pop("rom_layer")
        (piece / "recipe.live.json").write_text(json.dumps(ram_only))
        self.assertEqual(M.load_source(piece)["glitched"], gb.read_bytes())

    def test_cli_round_trip(self):
        gb = self.rom("a.gb", make_gb())
        pa, pb = self.recipe(gb, "nightmare", 1), self.recipe(gb, "smash", 2)
        out = self.d / "kid.gb"
        self.assertEqual(main(["mash", "breed", str(pa), str(pb), "--seed", "4", "--out", str(out)]), 0)
        rp = recipe_path_for(out)
        self.assertEqual(main(["mash", "replay", str(rp)]), 0)
        self.assertEqual(main(["mash", "layers", str(gb), str(pa), str(pb), "--out", str(self.d / "st.gb")]), 0)
        self.assertEqual(main(["mash", "toggle", str(recipe_path_for(self.d / "st.gb")), "--off", "1"]), 0)
        self.assertFalse(json.loads(recipe_path_for(self.d / "st.gb").read_text())["layers"][0]["on"])
        self.assertEqual(main(["mash", "graft", str(pa), str(gb), "--zone", "banked", "--pieces", "3", "--out", str(self.d / "g.gb")]), 0)
        self.assertEqual(main(["replay", str(recipe_path_for(self.d / "g.gb")), "--out", str(self.d / "g2.gb")]), 0)
        self.assertEqual(main(["mash", "breed", str(gb), str(gb), "--out", str(self.d / "x.gb")]), 2)


if __name__ == "__main__":
    unittest.main()
