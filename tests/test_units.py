"""the units engine moves whole items (tiles, colours, frames, triangles), never parts of them."""
import json
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from romrot.corrupt import ENGINES, UNIT_OPS, corrupt, corrupt_ranges, replay, run_layers

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"
HDR = b"NES\x1a" + bytes([2, 1, 0, 0]) + bytes(8)


def rom(seed=1):
    r = random.Random(seed)
    return HDR + bytes(r.randrange(256) for _ in range(2 * 16384 + 8192))


def items(buf, lo, hi, u):
    return [bytes(buf[a:a + u]) for a in range(lo, lo + (hi - lo) // u * u, u)]


def test_registered_last_and_old_engines_untouched():
    names = list(ENGINES)
    assert names.index("units") == names.index("expr") + 1  # appended after the old built-ins (drop-ins may follow)
    d = rom()
    for eng in ("cluster", "tileflip", "swap", "shift"):
        a, la = corrupt(d, eng, zone="chr", intensity=20, seed=4)
        b, lb = corrupt(d, eng, zone="chr", intensity=20, seed=4, unit=None)
        assert a == b and la == lb and "unit" not in la["params"]


@pytest.mark.parametrize("op", UNIT_OPS + ("any",))
@pytest.mark.parametrize("unit", [2, 16, 36])
def test_every_op_moves_whole_items_and_replays(op, unit):
    d = rom()
    out, layer = corrupt(d, "units", zone="chr", intensity=12, seed=7, op=op, unit=unit, chunks=5)
    lo, hi = layer["start"], layer["end"]
    assert layer["params"]["unit"] == unit and layer["units"]
    assert out != bytearray(d)
    for u in layer["units"]:  # every write is exactly one item on the item grid
        assert (u["addr"] - lo) % unit == 0 and len(u["data"]) == 2 * unit
    before, after = items(d, lo, hi, unit), items(out, lo, hi, unit)
    assert set(after) <= set(before)  # nothing new is invented: every item that is there was there before
    if op in ("shuffle", "reverse", "rotate", "sort", "swap"):
        assert Counter(after) == Counter(before)  # pure moves: the same items, in another order
    assert bytes(out[:lo]) == d[:lo] and bytes(out[lo + (hi - lo) // unit * unit:]) == d[lo + (hi - lo) // unit * unit:]
    assert run_layers(d, [layer]) == out


def test_op_shapes():
    d = bytes(HDR) + bytes(i for i in range(64) for _ in range(4)) + bytes(16384 * 2 + 8192 - 256)
    lo, hi, u = 16, 16 + 256, 4
    out, L = corrupt(d, "units", start=lo, end=hi, intensity=1, seed=1, op="reverse", unit=u, chunks=8)
    a = L["units"][0]["addr"]
    k = (a - lo) // u
    got = [out[lo + (k + i) * u] for i in range(8)]
    assert sorted(got, reverse=True) == got  # one run of 8 items, back to front
    out, L = corrupt(d, "units", start=lo, end=hi, intensity=1, seed=2, op="hold", unit=u, chunks=3)
    first = min(x["addr"] for x in L["units"]) - u
    held = bytes(out[first:first + u])
    assert [bytes(out[first + i * u:first + (i + 1) * u]) for i in range(4)] == [held] * 4 and len(L["units"]) == 3
    r = random.Random(3)
    d2 = bytes(HDR) + bytes(r.randrange(256) for _ in range(256)) + bytes(16384 * 2 + 8192 - 256)
    out, L = corrupt(d2, "units", start=lo, end=hi, intensity=1, seed=3, op="sort", unit=u, chunks=6)
    first, last = [(f(x["addr"] for x in L["units"]) - lo) // u for f in (min, max)]
    sums = [sum(out[x:x + u]) for x in range(lo, hi, u)]
    assert any(sums[g:g + 6] == sorted(sums[g:g + 6]) for g in range(max(0, last - 5), first + 1))
    out, L = corrupt(d2, "units", start=lo, end=hi, intensity=1, seed=4, op="swap", unit=u)
    assert len(L["units"]) == 2


def test_rejects_bad_values():
    d = rom()
    with pytest.raises(ValueError):
        corrupt(d, "units", zone="chr", intensity=4, seed=1, unit=0)
    with pytest.raises(ValueError):
        corrupt(d, "units", zone="chr", intensity=4, seed=1, op="hflip")
    with pytest.raises(ValueError):
        corrupt(d, "nightmare", zone="chr", intensity=4, seed=1, unit=16)


def test_corrupt_ranges_keeps_each_range_on_its_own_grid():
    d = rom()
    out, layers = corrupt_ranges(d, [(100, 100 + 40 * 6), (5000, 5000 + 40 * 9)], "units", 20, 11, op="shuffle", unit=40)
    for L, lo in zip(layers, (100, 5000)):
        assert all((u["addr"] - lo) % 40 == 0 and len(u["data"]) == 80 for u in L["units"])
    assert run_layers(d, layers) == out


def _cli(*a):
    return subprocess.run([sys.executable, "-m", "romrot"] + [str(x) for x in a], cwd=str(ROOT), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True)


def test_cli_region_unit_comes_from_the_map_and_replays(tmp_path):
    src = tmp_path / "cart.gba"
    r = random.Random(5)
    data = bytes(0xC0) + bytes(r.randrange(256) for _ in range(0x4000))
    src.write_bytes(data)
    (tmp_path / "cart.gba.map.json").write_text(json.dumps({"regions": {
        "frames": {"ranges": [[0x200, 0x200 + 12 * 0x300]], "unit": 0x300, "what": "frames"}}}))
    for op in UNIT_OPS:
        out = tmp_path / ("o-%s.gba" % op)
        p = _cli("corrupt", src, "--region", "frames", "--engine", "units", "--op", op, "--intensity", 2, "--seed", 3,
                 "--out", out)
        assert p.returncode == 0, p.stdout
        rec = json.loads((tmp_path / ("o-%s.recipe.json" % op)).read_text())
        L = rec["layers"][0]
        assert L["params"]["unit"] == 0x300 and L["units"]
        assert all((u["addr"] - 0x200) % 0x300 == 0 and len(u["data"]) == 2 * 0x300 for u in L["units"])
        res, ok = replay(tmp_path / ("o-%s.recipe.json" % op))
        assert ok and res == out.read_bytes()
    p = _cli("corrupt", src, "--engine", "units", "--unit", 64, "--op", "swap", "--intensity", 3, "--seed", 1,
             "--start", 0x400, "--end", 0x2400, "--out", tmp_path / "plain.gba")
    assert p.returncode == 0, p.stdout
    assert json.loads((tmp_path / "plain.recipe.json").read_text())["layers"][0]["params"]["unit"] == 64


def _live(*args):
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live"] + [str(a) for a in args], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return out.strip().splitlines()[-1].split("frames sha1 ")[1].split(",")[0]


def test_live_units_on_chr_tiles_deterministic_and_replays(tmp_path):
    a = ["--engine", "units", "--domain", "chr", "--unit", 16, "--op", "shuffle", "--chunks", 6, "--intensity", 20,
         "--every", 20, "--frames", 200, "--seed", 6]
    rec = tmp_path / "u.live.json"
    h1 = _live(NES, *a, "--save", rec)
    clean = _live(NES, "--intensity", 0, "--frames", 200)
    assert h1 == _live(NES, *a) and h1 != clean
    data = json.loads(rec.read_text())
    assert data["initial"]["unit"] == 16 and data["initial"]["op"] == "shuffle"
    assert _live("--recipe", rec) == h1
