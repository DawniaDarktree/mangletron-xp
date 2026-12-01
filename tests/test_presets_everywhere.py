"""the preset library everywhere: presets list|show|render|apply|pick, --preset on corrupt/live/window/vj/gallery/
from-art, favourites/rejects weighting, hunt --refresh, the Glitch Collective wrapper."""
import io
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from romrot import presets as PR
from romrot import vj
from romrot.cli import main

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "hello" / "nes" / "hello.nes"


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main([str(a) for a in args])
    return rc, out.getvalue(), err.getvalue()


def lib_copy(td):
    d = Path(td) / "presets"
    shutil.copytree(PR.PRESET_DIR, d)
    return d


class WeightingTests(unittest.TestCase):
    def test_lists_parse_names_comments_and_conflicts(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            d = lib_copy(td)
            (d / "FAVOURITES.txt").write_text("# c\ncarnival\nVelvet Room  # display name works\nnope-not-real\nquilt\n")
            (d / "REJECTED.txt").write_text("quilt\n\n")
            favs, rejs = PR.lists(d)
            self.assertEqual(favs, {"carnival", "velvet-room"})  # quilt is in both: rejected wins
            self.assertEqual(rejs, {"quilt"})

    def test_pick_favours_favourites_and_skips_rejects(self):
        pool = [x for _, x in PR.all_presets() if x["console"] == "nes"]
        fav, rej = pool[0]["slug"], pool[1]["slug"]
        rng = random.Random(5)
        c = Counter(PR.pick(rng, pool, {fav}, {rej})[0]["slug"] for _ in range(4000))
        self.assertEqual(c[rej], 0)
        others = [v for k, v in c.items() if k != fav]
        avg = sum(others) / len(others)
        self.assertGreater(c[fav], 3 * avg)  # nominally FAV_WEIGHT x
        self.assertLess(c[fav], 8 * avg)
        self.assertEqual(len(PR.pick(rng, pool, {fav}, {rej}, k=5)), 5)  # distinct picks
        with self.assertRaises(ValueError):
            PR.pick(rng, pool[:1], set(), {pool[0]["slug"]})

    def test_resolve_specs(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            d = lib_copy(td)
            (d / "FAVOURITES.txt").write_text("carnival\nvelvet-room\n")
            (d / "REJECTED.txt").write_text("quilt\n")
            self.assertEqual({x["slug"] for x in PR.resolve("favourites", d=d)}, {"carnival", "velvet-room"})
            self.assertEqual({x["slug"] for x in PR.resolve("favourites", "gba", d=d)} - {x["slug"] for x in PR.resolve("all", "gba", d=d)}, set())
            allp = {x["slug"] for x in PR.resolve("all", d=d)}
            self.assertNotIn("quilt", allp)
            self.assertEqual({x["slug"] for x in PR.resolve("quilt,carnival", d=d)}, {"quilt", "carnival"})  # naming overrides reject
            with self.assertRaises(ValueError):
                PR.resolve("no-such-preset", d=d)
            (d / "FAVOURITES.txt").write_text("")
            msgs = []
            self.assertEqual({x["slug"] for x in PR.resolve("favourites", d=d, log=msgs.append)}, allp)  # empty -> all, says so
            self.assertTrue(msgs)

    def test_shipped_lists_exist_and_name_real_presets(self):
        for f in ("FAVOURITES.txt", "REJECTED.txt"):
            self.assertTrue((PR.PRESET_DIR / f).exists(), f)
            for n in PR.read_names(PR.PRESET_DIR / f):
                self.assertIsNotNone(PR.find(n), n)


class SubcommandTests(unittest.TestCase):
    def test_list_show_pick(self):
        rc, out, _ = cli("presets", "list", "--console", "gba")
        self.assertEqual(rc, 0)
        self.assertIn("blue-hour", out)
        self.assertNotIn("carnival", out)
        rc, out, _ = cli("presets", "list", "--look", "subtle")
        self.assertIn("ghost-swap", out)
        rc, out, _ = cli("presets", "show", "carnival")
        self.assertEqual(rc, 0)
        self.assertIn("2 live layer(s)", out)
        rc, out, _ = cli("presets", "pick", "nes", "--seed", "3")
        self.assertEqual(rc, 0)
        self.assertEqual(out, cli("presets", "pick", "nes", "--seed", "3")[1])  # seeded
        self.assertEqual(PR.find(out.strip())["console"], "nes")
        self.assertEqual(cli("presets", "show", "nope")[0], 2)

    def test_apply_matches_corrupt_preset_and_replays(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            a, b = Path(td) / "a.nes", Path(td) / "b.nes"
            self.assertEqual(cli("presets", "apply", "venetian-blinds", NES, "--out", a)[0], 0)
            self.assertEqual(cli("corrupt", NES, "--preset", "venetian-blinds", "--out", b)[0], 0)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertNotEqual(a.read_bytes(), NES.read_bytes())
            rc, out, err = cli("presets", "apply", "venetian-blinds", ROOT / "roms" / "hello" / "gb" / "hello.gb", "--out", Path(td) / "c.gb")
            self.assertEqual(rc, 2)  # wrong console
            rc, out, _ = cli("corrupt", NES, "--out", Path(td) / "d.nes")
            self.assertEqual(rc, 2)  # neither --engine nor --preset

    def test_render_subcommand(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            rc, out, _ = cli("presets", "render", "ghost-swap", "--mp4", Path(td) / "x.mp4")
            self.assertEqual(rc, 0)
            self.assertIn("identical to the preset", out)
            self.assertGreater((Path(td) / "x.mp4").stat().st_size, 1000)

    def test_live_with_preset_swaps_layers(self):
        x = PR.load("carnival")
        st, evs, start, seed = PR.live_plan(x, 120)
        self.assertEqual((st["engine"], st["domain"]), ("hellgenie", "palette"))
        self.assertEqual(start, 20)
        self.assertEqual(evs[0][0], 35)  # first swap one `swap` (15 frames) after the start
        self.assertIn((35, "engine=freeze"), evs)
        self.assertTrue(all(f < 120 for f, _ in evs))
        self.assertEqual(PR.live_plan(PR.load("ledger-lines"), 100)[2], None)  # static-only: no live session
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            rc, out, _ = self._live(td)
            self.assertEqual(rc, 0, out)

    def _live(self, td):  # `romrot live` ends with os._exit, so run it as a process
        p = subprocess.run([sys.executable, "-m", "romrot", "live", str(NES), "--preset", "carnival", "--frames", "90",
                            "--record", str(Path(td) / "l.mp4")], cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True)
        self.assertIn("domain palette", p.stdout)
        self.assertGreater((Path(td) / "l.mp4").stat().st_size, 1000)
        return p.returncode, p.stdout, ""

    def test_window_with_preset(self):
        p = subprocess.run([sys.executable, "-m", "romrot", "window", str(NES), "--preset", "carnival", "--max-frames", "50"],
                           cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           env=dict(__import__("os").environ, SDL_VIDEODRIVER="dummy"))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertRegex(p.stdout, r"50 frames, [1-9]\d* blasts")


class VjTests(unittest.TestCase):
    def test_plan_uses_presets_by_weight_and_never_rejects(self):
        roms = {"nes": str(NES)}
        pool = [x for _, x in PR.all_presets() if x["console"] == "nes"]
        fav, rej = pool[0]["slug"], pool[1]["slug"]
        n_fav = n = 0
        for seed in range(30):
            tl = vj.plan_timeline([roms["nes"]], 2, seed, presets={roms["nes"]: pool}, favs={fav}, rejs={rej})
            for s in tl["segments"]:
                self.assertNotEqual(s["preset"]["slug"], rej)
                n += 1
                n_fav += s["preset"]["slug"] == fav
        self.assertGreater(n_fav / n, 2.5 / len(pool))  # well above the 1/len(pool) of a flat pick
        a = vj.plan_timeline([roms["nes"]], 1, 4, presets={roms["nes"]: pool})
        self.assertEqual(a, vj.plan_timeline([roms["nes"]], 1, 4, presets={roms["nes"]: pool}))  # seeded
        self.assertTrue(all(s["preset"]["live"] or s["preset"]["static"] for s in a["segments"]))

    def test_vj_presets_renders(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            out = Path(td) / "v.mp4"
            rc, o, e = cli("vj", NES, "--presets", "carnival,ledger-lines", "--minutes", "0.1", "--seed", "2", "--out", out)
            self.assertEqual(rc, 0, e)
            tl = json.loads(Path(str(out) + ".timeline.json").read_text())
            self.assertTrue(all(s["preset"]["slug"] in ("carnival", "ledger-lines") for s in tl["segments"]))
            self.assertGreater(out.stat().st_size, 1000)
            rc, o, e = cli("vj", "--presets", "no-such-thing", "--out", out)
            self.assertEqual(rc, 2)


class RefreshTests(unittest.TestCase):
    def test_refresh_adds_new_finds_and_leaves_existing_alone(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            d = lib_copy(td)
            pool = Path(td) / "pool"
            base = PR.load("ghost-swap")
            made = PR.rom_path(base)

            def cand(i, sha):
                c = {"romrot_hunt": 1, "rom": {"path": str(made), "name": made.name, "sha1": base["made_on"]["sha1"], "size": base["made_on"]["size"],
                                               "kind": "nes"}, "frames": 240, "warm": 0, "seed": 9 + i, "static": [], "events": [],
                     "live": base["recipe"]["live"], "frames_sha1": sha, "static_sha1": None, "id": "c%03d" % i, "tile": i}
                (pool / c["id"]).mkdir(parents=True)
                (pool / c["id"] / "recipe.json").write_text(json.dumps(c))
                return {"id": c["id"], "rerender_identical": True, "recipe": "%s/recipe.json" % c["id"]}
            entries = [cand(1, "a" * 40), cand(2, base["frames_sha1"]), cand(3, "b" * 40)]  # #2 is already in the library
            entries[2]["rerender_identical"] = False  # a find that did not replay is never merged
            (pool / "index.json").write_text(json.dumps({"candidates": entries}))
            before = {p.name: p.read_bytes() for p in d.glob("*/*.json")}
            added = PR.refresh(pool, d, log=lambda m: None)
            self.assertEqual(added, ["hunt-nes-aaaaaa"])
            for p in d.glob("*/*.json"):
                if p.name in before:
                    self.assertEqual(p.read_bytes(), before[p.name], p.name)  # nothing renamed or rewritten
            self.assertEqual(len(list(d.glob("*/*.json"))), len(before) + 1)
            self.assertEqual(PR.refresh(pool, d, log=lambda m: None), [])  # idempotent
            self.assertEqual(json.loads((d / "nes" / "hunt-nes-aaaaaa.json").read_text())["origin"], "hunted")
            (d / "REJECTED.txt").write_text("hunt-nes-cccccc\n")  # a rejected slug is not re-added
            entries.append(cand(4, "c" * 40))
            (pool / "index.json").write_text(json.dumps({"candidates": entries}))
            self.assertEqual(PR.refresh(pool, d, log=lambda m: None), [])

    def test_hunt_refresh_flag_runs_on_existing_pool(self):
        with tempfile.TemporaryDirectory(prefix="romrot-presets-") as td:
            (Path(td) / "index.json").write_text(json.dumps({"candidates": []}))
            rc, out, _ = cli("hunt", "--out", td, "--refresh")
            self.assertEqual(rc, 0)
            self.assertIn("presets: 0 new", out)


class ProducerTests(unittest.TestCase):
    def test_wrapper_declares_preset_flag(self):
        src = (ROOT / "integration" / "glitch-collective" / "rom_workshop.py").read_text()
        self.assertIn("--preset", src)
        compile(src, "rom_workshop.py", "exec")


if __name__ == "__main__":
    unittest.main()
