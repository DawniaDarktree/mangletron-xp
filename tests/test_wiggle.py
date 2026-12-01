""" wiggle the cart: transient damage shows, then every frame after it is identical to a clean run; bursts,
sag and taps replay from the recipe / bus log. Each emulator run is its own process (one libretro core per process)."""
import json
import subprocess
import sys
from pathlib import Path

from romrot.bench import Bench, layout
from romrot.controls import HashSink, replay
from romrot.live import wiggle_hits

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"
GBC = ROOT / "roms" / "thirdparty" / "cgb-acid2.gbc"

FRAMES = r'''
import sys, json, hashlib
from romrot.live import Live
rom, n, mode, evs = sys.argv[1], int(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4])
lv = Live(rom, seed=5, wiggle_mode=mode, wiggle_amount=70)
out = []
for i in range(n):
    for f, e in evs:
        if f == i:
            lv.event(e)
    out.append(hashlib.sha1(lv.frame().tobytes()).hexdigest())
print(json.dumps({"h": out, "dom": lv.wiggle_dom().name, "bursts": len(lv.wiggle_log)}))
'''


def frames(rom, n, mode="dirty", evs=()):
    out = subprocess.check_output([sys.executable, "-c", FRAMES, str(rom), str(n), mode, json.dumps(list(evs))], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def live(*args):
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live"] + [str(a) for a in args], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return out.strip().splitlines()[-1].split("frames sha1 ")[1].split(",")[0]


def _check(rom, mode, evs, last, n=220):
    clean, w = frames(rom, n)["h"], frames(rom, n, mode, evs)
    diff = [i for i, (a, b) in enumerate(zip(clean, w["h"])) if a != b]
    assert diff, (rom.name, mode, "no damage showed")
    assert diff[0] >= evs[0][0] and diff[-1] <= last, (rom.name, mode, diff[0], diff[-1])
    return w


def test_dirty_contact_bursts_then_exactly_clean():
    w = _check(NES, "dirty", [[40, "wiggle=on"], [130, "wiggle=off"]], 130)
    assert w["dom"] == "nametable" and w["bursts"] >= 3
    # after the boot logo: the CGB boot ROM reads VRAM back, so damage during the boot animation can linger
    w = _check(GBC, "dirty", [[200, "wiggle=on"], [260, "wiggle=off"]], 260, n=320)
    assert w["dom"] == "vram" and w["bursts"] >= 2


def test_slow_sag_grows_and_snaps_clean_on_release():
    w = _check(GBC, "sag", [[200, "wiggle=on"], [280, "wiggle=off"]], 280, n=320)
    assert w["bursts"] == 0  # sag is one growing pile, not bursts


def test_tap_is_one_short_hit_per_press():
    w = _check(NES, "tap", [[50, "wiggle_tap"], [120, "wiggle_tap"]], 120 + 1 + 70 // 20)
    assert w["bursts"] == 2


def test_cli_wiggle_recipe_replays_identically(tmp_path):
    rec = tmp_path / "w.live.json"
    a = ["--frames", "200", "--seed", "4"]
    clean = live(GBC, *a)  # (no --wiggle: blasts start at frame 0; the hash below must differ from it anyway)
    h = live(GBC, *a, "--wiggle", "dirty", "--wiggle-amount", "80", "--save", rec)
    data = json.loads(rec.read_text())
    assert data["wiggles"] and not data["blasts"] and "rom_layer" not in data  # wiggle alone: no blasts, ROM untouched
    assert data["initial"]["wiggle_amount"] == 80
    assert h != clean and live("--recipe", rec) == h
    assert live(GBC, *a, "--wiggle", "tap", "--events", "100:wiggle_mode=sag,100:wiggle=on") != h


def test_hits_scale_with_amount():
    assert wiggle_hits(1) == 1 and wiggle_hits(10) < wiggle_hits(40) < wiggle_hits(100) == 128


def test_bench_wiggle_button_is_bus_events_that_replay():
    b = Bench(str(NES), seed=3)
    plan = {10: [("wiggle_mode", 1)], 12: [("knob", 0.9)], 20: [("wiggle_down",)], 55: [("rewind_step",)], 70: [("wiggle_up",)],
            80: [("wiggle_mode", 1)], 90: [("wiggle_down",)], 95: [("wiggle_up",)]}
    h, seen = HashSink(), []
    for t in range(120):
        for a in plan.get(t, []):
            if a[0] == "knob":
                b.knob("wiggle_amount", a[1])
            else:
                b.act(*a)
        h.write(b.frame())
        seen.append(b.lv.wig_bytes)
    names = [(e["name"], e["value"]) for e in b.bus.log]
    assert ("wiggle_mode", "sag") in names and ("wiggle", "on") in names and ("wiggle", "off") in names
    assert ("wiggle_mode", "tap") in names and ("wiggle_tap", None) in names
    assert any(seen[20:70]) and not any(seen[71:90])
    log = b.bus.log
    b.close()
    h2 = HashSink()
    replay(str(NES), log, 120, [h2], seed=3).close()
    assert h2.each == h.each


def test_layout_has_wiggle_and_pads_dont_overlap_it():
    ws = layout()
    for wid in ("wiggle", "wiggle_mode", "wiggle_amount"):
        assert wid in ws
    assert ws["wiggle"].kind == "wiggle" and ws["wiggle_amount"].kind == "knob"
    x, y, w, h = ws["pad9"].rect
    assert x + w < ws["wiggle"].rect[0]
