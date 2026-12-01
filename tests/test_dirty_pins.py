""" dirty cartridge contacts: tarnished address/data pins misread ROM bytes only for the frame they flicker in,
the cart's program is spared by default, every roll is a pure function of (seed, pin, frame), and the pin events in a
recipe / bench bus log replay identically. Each emulator run that needs a fresh core is its own process."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from romrot.bench import Bench, layout
from romrot.controls import PARAMS, HashSink, replay
from romrot.live import dirty_plan, parse_pins

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "starters" / "favourites.nes"   # UNROM art cart: player in the last 16 KB of PRG
GBC = ROOT / "roms" / "starters" / "favourites.gbc"

PROBE = r'''
import sys, json, numpy as np
from romrot.live import Live
lv = Live(sys.argv[1], seed=9, dirty_pins=sys.argv[2], dirty_amount=100, dirty_code=sys.argv[3] == "1")
for _ in range(5):
    lv.frame()
orig = np.frombuffer(lv.rom.orig, np.uint8)
hit = set()
for _ in range(60):  # the bad reads of 60 frames, caught between apply and restore
    lv._dirty_apply()
    if lv._dirty_live:
        hit |= set(np.flatnonzero(lv._rom_view() != orig).tolist())
        lv._dirty_restore()
    lv.n += 1
lv.rom.flush()
print(json.dumps({"hit": sorted(hit), "code": lv._code_ranges(), "clean": lv.rom.current() == lv.rom.orig,
                  "pins": lv.pin_choices()}))
'''


def probe(rom, pins, code=False):
    out = subprocess.check_output([sys.executable, "-c", PROBE, str(rom), pins, "1" if code else "0"], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def live(*args):
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live"] + [str(a) for a in args], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return out.strip().splitlines()


def test_parse_pins():
    assert parse_pins("d5, a3+A3 a10") == "A3+A10+D5"
    assert parse_pins("") == parse_pins("none") == parse_pins("OFF") == ""
    for bad in ("D8", "B2", "A", "A40"):
        with pytest.raises(ValueError):
            parse_pins(bad)


def test_plan_is_pure_and_rerolls_each_second():
    a = [dirty_plan(4, "A3", n, 60, 70, 16, 65552) for n in range(240)]
    b = [dirty_plan(4, "A3", n, 60, 70, 16, 65552) for n in range(240)]
    assert all((x[0] is None and y[0] is None) or (x[0] == y[0]).all() for x, y in zip(a, b))
    levels = [a[s * 60][1] for s in range(4)]
    assert len(set(levels)) == 4 and all(a[s * 60 + 59][1] == levels[s] for s in range(4))
    held = sum(x[0] is None for x in a)
    assert 0 < held < 240  # flickers: some frames the contact holds, some it doesn't
    assert all(16 <= p.min() and p.max() < 65552 for p, _ in a if p is not None)
    other = dirty_plan(5, "A3", 0, 60, 70, 16, 65552)
    assert other[1] != a[0][1]


def test_bad_reads_spare_the_program_and_put_back_clean():
    r = probe(NES, "A3+D5")
    assert r["clean"] and r["hit"] and r["pins"][:2] == ["A0", "A1"] and r["pins"][-1] == "D7"
    (lo, hi), = r["code"]
    assert hi == 65552 and lo == 65552 - 0x4000  # the UNROM fixed bank
    assert not any(lo <= a < hi for a in r["hit"]) and min(r["hit"]) >= 16  # header and player untouched
    rc = probe(NES, "A3+D5", code=True)
    assert any(lo <= a < hi for a in rc["hit"])


def test_cli_dirty_pins_change_frames_and_recipe_replays(tmp_path):
    clean = live(GBC, "--frames", "420", "--seed", "3", "--events", "0:stop")[-1]  # no blasts; boot logo until ~250
    rec = tmp_path / "d.live.json"
    out = live(GBC, "--frames", "420", "--seed", "3", "--dirty-pins", "A9+D2", "--dirty-amount", "70",
               "--events", "300:dirty_pins=A2+A12+D6,380:dirty_pins=none", "--save", rec)
    h = out[-2].split("frames sha1 ")[1]
    assert out[-1].startswith("dirty contacts:") and "pins now: clean" in out[-1]
    assert h != clean.split("frames sha1 ")[1]
    data = json.loads(rec.read_text())
    assert data["initial"]["dirty_pins"] == "A9+D2" and not data["blasts"] and "rom_layer" not in data
    assert [d["pins"] for d in data["dirty_pins"]] == ["A2+A12+D6", ""]
    assert live("--recipe", rec)[-2].split("frames sha1 ")[1] == h


def test_bench_pin_picker_is_bus_events_that_replay():
    ws = layout()
    assert ws["pins"].kind == "toggle" and ws["pinA0"].kind == "pin" and ws["pinD7"].arg == "D7"
    assert PARAMS["dirty_pins"].kind == "text"
    b = Bench(str(NES), seed=3)
    plan = {10: [("pin", "A3")], 12: [("pin", "D5")], 14: [("dirty_amount", 10)], 40: [("pin", "A3")],
            60: [("dirty_code",)], 62: [("dirty_code",)], 80: [("pins_clean",)]}
    h, bad = HashSink(), []
    for t in range(100):
        for a in plan.get(t, []):
            b.act(*a)
        h.write(b.frame())
        bad.append(b.lv.dirty_bytes)
    names = [(e["name"], e["value"]) for e in b.bus.log]
    assert names[:3] == [("dirty_pins", "A3"), ("dirty_pins", "A3+D5"), ("dirty_amount", 50)]
    assert ("dirty_pins", "D5") in names and names[-1] == ("dirty_pins", "none")
    assert any(bad[12:80]) and not any(bad[81:])
    log = b.bus.log
    b.close()
    h2 = HashSink()
    replay(str(NES), log, 100, [h2], seed=3).close()
    assert h2.each == h.each
