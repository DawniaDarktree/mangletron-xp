import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from romrot import hunt as H
from romrot.corrupt import sha1

ROOT = Path(__file__).resolve().parent.parent
NROM = ROOT / "roms" / "thirdparty" / "nrom-template.nes"


def _ref():
    yy, xx = np.mgrid[0:48, 0:48]
    base = np.stack([(xx * 5) % 256, (yy * 5) % 256, ((xx + yy) * 3) % 256], -1).astype(np.uint8)
    return np.stack([np.roll(base, k, 1) for k in range(10)])


class HuntUnitTests(unittest.TestCase):
    def test_judge_none_alive_broke(self):
        ref = _ref()
        self.assertEqual(H.judge(ref.copy(), ref, {}, "nes")[0], "none")
        mod = ref.copy()
        mod[:, 10:30, 10:30] = 255 - mod[:, 10:30, 10:30]
        self.assertEqual(H.judge(mod, ref, {}, "nes")[0], "alive")
        self.assertEqual(H.judge(np.zeros_like(ref), ref, {}, "nes")[0], "broke")
        self.assertEqual(H.judge(mod, ref, {"broke": [50, "frozen"]}, "nes")[0], "broke")  # break detector wins
        self.assertEqual(H.judge(None, ref, None, "nes")[0], "broke")  # core crashed

    def test_pairs_and_probes_are_seeded(self):
        d = NROM.read_bytes()
        zones = H.static_zones(d, "nes")
        self.assertEqual(set(zones), {"chr", "prg"})
        p1 = H.plan_pairs("nes", zones, ["ram", "vram"], sha1(d))
        self.assertEqual(p1, H.plan_pairs("nes", zones, ["ram", "vram"], sha1(d)))
        self.assertEqual({p[0] for p in p1[:2]}, {"static", "live"})  # interleaved, so small budgets mix both
        base = H.base_cand(NROM, d, "nes", 1)
        a = H.make_probe(base, zones, p1[0], 5, ("x", 1))
        self.assertEqual(a, H.make_probe(base, zones, p1[0], 5, ("x", 1)))
        self.assertNotEqual(a["seed"], H.make_probe(base, zones, p1[0], 5, ("x", 2))["seed"])

    def test_mutate_is_seeded_and_scales_intensity(self):
        d = NROM.read_bytes()
        base = H.base_cand(NROM, d, "nes", 1)
        base["static"] = [H.static_layer((0x10, 0x4010), "smash", 64, 5, "spread", 1, "prg")]
        base["live"] = {"start_at": 20, "swap": 30, "layers": [H.live_layer("ram", "hellgenie", 16, 4, "spread", 1)]}
        m1, m2 = H.mutate(base, 5, seed=3), H.mutate(base, 5, seed=3)
        self.assertEqual(m1, m2)
        self.assertEqual(len(m1), 5)
        for c in m1:
            self.assertTrue(32 <= c["static"][0]["intensity"] <= 128)
            self.assertTrue(8 <= c["live"]["layers"][0]["intensity"] <= 32)
        self.assertGreater(len({c["seed"] for c in m1}), 1)


class HuntEmulatorTests(unittest.TestCase):
    def test_candidate_rerenders_identically_and_tiny_hunt(self):
        d = NROM.read_bytes()
        base = H.base_cand(NROM, d, "nes", 1)
        c = json.loads(json.dumps(base))
        c["static"] = [H.static_layer(H.static_zones(d, "nes")["chr"], "smash", 300, 9, "spread", 1, "chr")]
        c["live"] = {"start_at": 20, "swap": 30, "layers": [H.live_layer("nametable", "hellgenie", 32, 15, "spread", 1),
                                                            H.live_layer("ram", "nightmare", 2, 30, "chunk", 1)]}
        with tempfile.TemporaryDirectory() as td:
            f1, i1 = H.run_worker(c, td, "a", {"backoff": True})
            c["events"] = i1["events"]
            f2, i2 = H.run_worker(c, td, "b")
            self.assertEqual(i1["frames_sha1"], i2["frames_sha1"])
            self.assertTrue(np.array_equal(f1, f2))
            idx = H.hunt([NROM], Path(td) / "pool", budget=5, engines=["smash", "hellgenie"], domains=["chr", "nametable"],
                         combos=1, jobs=2, work=td, log=lambda m: None)
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()), ["pool"])  # no work files left behind
            pool = Path(td) / "pool"
            self.assertTrue((pool / "index.json").exists())
            self.assertTrue(list(pool.glob("sheet-*.png")))
            for e in idx["candidates"]:
                self.assertTrue(e["rerender_identical"], e["id"])
                self.assertTrue((pool / e["video"]).exists())
                self.assertEqual(json.loads((pool / e["recipe"]).read_text())["romrot_hunt"], H.HUNT_VERSION)


if __name__ == "__main__":
    unittest.main()
