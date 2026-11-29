"""romrot window: key handling (no emulator) and a scripted run under SDL's dummy video driver."""
import os
import subprocess
import sys
from pathlib import Path

from romrot.window import cycle, handle_key

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"


class FakeLive:
    def __init__(self):
        self.s = dict(engine="nightmare", domain="ram", intensity=8, every=30)
        self.domains = {"ram": 1, "vram": 1}
        self.active, self.ev = False, []

    def event(self, e):
        self.ev.append(e)
        k, _, v = e.partition("=")
        if k == "start":
            self.active = True
        elif k == "stop":
            self.active = False
        elif v:
            self.s[k] = int(v) if v.isdigit() else v


def test_keys_map_to_events():
    lv = FakeLive()
    assert handle_key(lv, "space") == "start" and lv.active
    handle_key(lv, "up")
    handle_key(lv, "down")
    handle_key(lv, "down")
    handle_key(lv, "d")
    handle_key(lv, "right")
    assert lv.s["intensity"] == 4 and lv.s["domain"] == "vram" and lv.s["every"] == 60
    assert handle_key(lv, "r") == "restored" and lv.ev[-1] == "restore"
    assert handle_key(lv, "q") == "quit" and handle_key(lv, "zzz") is None
    assert cycle(["a", "b", "c"], "a", -1) == "c"


def test_scripted_window_run_records_and_stashes(tmp_path):
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    mp4 = tmp_path / "w.mp4"
    subprocess.check_call([sys.executable, "-m", "romrot", "window", str(NES), "--start", "--every", "10", "--max-frames", "120",
                           "--keys", "40:e,60:s,70:shift+3,90:3,100:b", "--auto-rewind", "--record", str(mp4), "--stash-dir", str(tmp_path / "st")],
                          cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert mp4.stat().st_size > 1000
    assert list((tmp_path / "st").glob("*.live.json"))
