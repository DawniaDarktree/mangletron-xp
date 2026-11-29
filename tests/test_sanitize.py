"""romrot sanitize finds the one byte that matters in a synthetic recipe; stockpile round-trips."""
import random
import tempfile
from pathlib import Path

from romrot.corrupt import make_recipe, run_layers, save_recipe, replay, sha1
from romrot.sanitize import ddmin, sanitize, stockpile_add, stockpile_list, stockpile_render

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "hello" / "nes" / "hello.nes"
CULPRIT = 16 + 32768 + 3  # CHR tile 0 (the blank background tile): filling a row shows on every cell


def synthetic(tmp):
    d = NES.read_bytes()
    rng = random.Random(1)
    units = [{"addr": rng.randrange(16 + 0x400, 16 + 0x3000), "data": "%02x" % rng.randrange(1, 256)} for _ in range(40)]
    units.insert(23, {"addr": CULPRIT, "data": "ff"})
    layer = {"engine": "synthetic", "mode": "x", "radius": "x", "zone": "all", "start": 0, "end": 0, "step": 1,
             "intensity": 41, "seed": 0, "params": {}, "units": units}
    out = run_layers(d, [layer])
    f = Path(tmp) / "syn.recipe.json"
    save_recipe(f, make_recipe(NES, d, [layer], out))
    return f


def test_ddmin_finds_pair_without_emulator():
    need = {7, 31}
    got = ddmin(list(range(50)), lambda s: need <= set(s), goal=0)
    assert set(got) == need


def test_sanitize_finds_the_one_byte_and_stockpile_round_trips():
    with tempfile.TemporaryDirectory() as tmp:
        f = synthetic(tmp)
        rec, rep = sanitize(f, out=Path(tmp) / "min.recipe.json")
        assert rep["from_units"] == 41 and rep["to_units"] == 1
        assert rep["kept"] == [(CULPRIT, "ff")]
        # the minimal recipe replays byte-identically and still differs from the clean ROM
        res, ok = replay(Path(tmp) / "min.recipe.json")
        assert ok and sha1(res) != sha1(NES.read_bytes())
        # stockpile round trip
        root = Path(tmp) / "stock"
        stockpile_add(root, "tile0", Path(tmp) / "min.recipe.json", frame=90, note="blank tile")
        names = [m["name"] for m in stockpile_list(root)]
        assert names == ["tile0"]
        assert (root / "tile0" / "state.sav").stat().st_size > 1000 and (root / "tile0" / "thumb.png").exists()
        assert (root / "tile0" / "recipe.json").read_text() == (Path(tmp) / "min.recipe.json").read_text()
        n = stockpile_render(root, "tile0", Path(tmp) / "r.mp4", frames=20)
        assert n == 20 and (Path(tmp) / "r.mp4").stat().st_size > 0


def test_sanitize_refuses_recipe_that_changes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        d = NES.read_bytes()
        layer = {"engine": "x", "mode": "x", "radius": "x", "zone": "all", "start": 0, "end": 0, "step": 1, "intensity": 1,
                 "seed": 0, "params": {}, "units": [{"addr": 16 + 0x2000, "data": "%02x" % d[16 + 0x2000]}]}
        f = Path(tmp) / "n.recipe.json"
        save_recipe(f, make_recipe(NES, d, [layer], run_layers(d, [layer])))
        try:
            sanitize(f)
        except ValueError as e:
            assert "nothing to sanitize" in str(e)
        else:
            raise AssertionError("expected ValueError")
