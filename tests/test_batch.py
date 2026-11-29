"""the no-LLM factory: plan, preset rotation, one real piece, resumable batch, producer JSON shape."""
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from romrot import batch as BT
from romrot import provenance as P

ROOT = Path(__file__).resolve().parent.parent


def pic(tmp, i=0):
    rng = np.random.RandomState(i)
    a = np.kron(rng.randint(0, 255, (12, 16, 3)), np.ones((20, 20, 1))).astype(np.uint8)
    p = Path(tmp) / ("p%d.png" % i)
    Image.fromarray(a).save(p)
    return p


def test_plan_is_deterministic_and_rotates_consoles(tmp_path):
    srcs = [pic(tmp_path, i) for i in range(5)]
    a, b = BT.plan(srcs, 8, 7), BT.plan(srcs, 8, 7)
    assert a == b and a != BT.plan(srcs, 8, 8)
    assert len({r["console"] for r in a[:3]}) == 3
    assert len(a[3]["sources"]) == 3 and len(a[0]["sources"]) == 1  # every 4th piece is a mash-up
    assert len(BT.plan(srcs, 8, 7, singles_only=True)[3]["sources"]) == 1


def test_pick_preset_rotates_by_seed_and_never_rejected():
    seen = {BT.pick_preset("nes", s)["slug"] for s in range(12)}
    assert len(seen) > 3
    assert BT.pick_preset("nes", 4)["slug"] == BT.pick_preset("nes", 4)["slug"]
    assert BT.pick_preset("gbc", 0)["console"] == "gbc"


def test_find_sources_skips_previews_and_errors_when_empty(tmp_path):
    pic(tmp_path, 1)
    Image.new("RGB", (4, 4)).save(tmp_path / "x-preview.png")
    assert [p.name for p in BT.find_sources(tmp_path)] == ["p1.png"]
    try:
        BT.find_sources(tmp_path / "nope")
    except ValueError:
        pass
    else:
        raise AssertionError("empty source list should raise")


def test_one_piece_and_resumable_batch(tmp_path):
    (tmp_path / "src").mkdir()
    [pic(tmp_path / "src", i) for i in range(2)]
    tmp_src, tmp_path = tmp_path / "src", tmp_path
    out = tmp_path / "out"
    msgs = []
    meta = BT.batch([tmp_src], 1, out, seed=3, consoles=("nes",), log=msgs.append)
    assert meta["made"] == 1 and not meta["failed"]
    for f in ("01-nes.png", "01-nes.gif", "01-nes.mp4", "01-nes.strip.png", "01-nes.recipe.json", "contact-sheet.png", "index.html", "batch.json"):
        assert (out / f).exists(), f
    assert Image.open(out / "01-nes.png").size == (960, 1200)
    assert (out / "01-nes.gif").stat().st_size < 8 * 1024 * 1024
    rec = json.loads((out / "01-nes.recipe.json").read_text())
    assert rec["preset"] and rec["output_sha1"]
    for f in ("01-nes.png", "01-nes.gif", "01-nes.mp4", "01-nes.strip.png"):
        assert P.read(out / f)["module"].startswith("nes-quantize -> chr-pack -> nes-cart -> preset/"), f
        assert P.check(out / f) == []
    px = np.asarray(Image.open(out / "01-nes.png")).tobytes()
    meta2 = BT.batch([tmp_src], 1, out, seed=3, consoles=("nes",), log=msgs.append)  # resume
    assert meta2["made"] == 1 and any("already made" in m for m in msgs)
    out2 = tmp_path / "out2"
    BT.batch([tmp_src], 1, out2, seed=3, consoles=("nes",), log=lambda m: None)
    assert np.asarray(Image.open(out2 / "01-nes.png")).tobytes() == px  # same command, same picture


