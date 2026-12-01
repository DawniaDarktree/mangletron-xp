""" beat repeat: a held stutter loops the last N output frames (forward / reverse / half speed), release is live
again, and it replays identically from the bus log. One libretro core per process, so runs are subprocesses."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"

DIRECT = r'''
import sys, json, hashlib
from romrot.live import Live
rom, n, evs = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3])
lv = Live(rom, seed=3)
out = []
for i in range(n):
    for f, e in evs:
        if f == i:
            lv.event(e)
    out.append(hashlib.sha1(lv.frame().tobytes()).hexdigest())
print(json.dumps(out))
'''


def hashes(n, evs):
    out = subprocess.check_output([sys.executable, "-c", DIRECT, str(NES), str(n), json.dumps(evs)], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def test_stutter_loops_forward_reverse_half_and_releases():
    # a counter-like clean run: frames of the homebrew change as the script plays; compare against a clean run
    clean = hashes(160, [])
    fw = hashes(160, [(100, "stutter_len=8"), (100, "stutter=on"), (116, "stutter=off")])
    assert fw[:100] == clean[:100]
    loop = clean[92:100]
    assert fw[100:116] == loop + loop            # forward loop of the last 8 frames
    assert fw[116:] == clean[116:]               # release: live again, the game kept running underneath
    rv = hashes(160, [(100, "stutter_len=8"), (100, "stutter_reverse=1"), (100, "stutter=on"), (108, "stutter=off")])
    assert rv[100:108] == loop[::-1]
    hf = hashes(160, [(100, "stutter_len=4"), (100, "stutter_half=1"), (100, "stutter=on"), (108, "stutter=off")])
    last4 = clean[96:100]
    assert hf[100:108] == [h for h in last4 for _ in (0, 1)]


def test_stutter_replays_identically_and_early_hold_is_safe():
    evs = [(60, "stutter_len=16"), (60, "stutter=on"), (80, "stutter_reverse=1"), (90, "stutter=off")]
    assert hashes(120, evs) == hashes(120, evs)
    assert len(hashes(5, [(0, "stutter=on")])) == 5  # nothing to loop yet: ignored, no crash


def test_stutter_bus_names_are_stable_and_validated():
    from romrot.controls import PARAMS, TRIGGERS
    assert "stutter" in TRIGGERS and {"stutter_len", "stutter_reverse", "stutter_half"} <= set(PARAMS)
    out = subprocess.run([sys.executable, "-c",
                          "from romrot.live import Live;lv=Live(%r);\ntry:\n lv.event('stutter_len=99')\nexcept ValueError as e:\n print('bad')" % str(NES)],
                         cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True).stdout
    assert "bad" in out
