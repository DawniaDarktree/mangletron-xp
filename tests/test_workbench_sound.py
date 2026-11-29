"""the Workbench hears the console. Sound in live --record / REC / HARVEST clips (on by itself for synesthesia
carts, opt-in elsewhere), the window speaker (a no-op under SDL_AUDIODRIVER=dummy), MUTE / VOLUME on the control bus,
and no stale sound after REWIND / RESTORE / BEAT REPEAT."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from romrot import synesthesia
from romrot.controls import PARAMS, ControlBus, KeyboardInput, speaker_state
from romrot.frames import find_ffmpeg, wants_sound

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_expansion import _py, _wav  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "hello" / "nes" / "hello.nes"
need_ff = pytest.mark.skipif(not find_ffmpeg(), reason="ffmpeg missing")


def _syn(tmp_path):
    rom = tmp_path / "s.gba"
    synesthesia.make([_wav(tmp_path / "t.wav", seconds=3.0)], rom, log=lambda m: None)
    return rom


def _streams(path):
    ff = find_ffmpeg()
    probe = str(Path(ff).with_name("ffprobe"))
    out = subprocess.run([probe, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                         stdout=subprocess.PIPE, universal_newlines=True).stdout
    return sorted(x.strip() for x in out.split() if x.strip())


def _decode(path, rate):
    raw = subprocess.run([find_ffmpeg(), "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "2", "-ar", str(rate), "-"],
                         stdout=subprocess.PIPE, check=True).stdout
    return np.frombuffer(raw, "<i2").reshape(-1, 2)[:, 0].astype(float)


def test_wants_sound_reads_the_map(tmp_path):
    rom = _syn(tmp_path)
    assert wants_sound(rom) is True
    assert wants_sound(NES) is False and wants_sound(tmp_path / "nothing.gba") is False


@need_ff
def test_recorded_track_correlates_with_take_audio(tmp_path):
    """live --record on a synesthesia cart: the MP4's sound track is the core's own take_audio() stream."""
    rom = _syn(tmp_path)
    mp4 = tmp_path / "rec.mp4"
    meta = json.loads(_py("""
import sys, json, os
from romrot.live import run_live
lv, h = run_live(sys.argv[1], 240, record=sys.argv[2], start_at=None)
print(json.dumps({"rate": lv.emu.sample_rate, "fps": lv.emu.fps}))
sys.stdout.flush(); os._exit(0)
""", rom, mp4))
    ref = tmp_path / "ref.s16"
    _py("""
import sys, os
from romrot.emu import Emu
e = Emu(sys.argv[1]); e.capture_audio(); e.run(240)
open(sys.argv[2], 'wb').write(e.take_audio())
sys.stdout.flush(); os._exit(0)
""", rom, ref)
    assert _streams(mp4) == ["audio", "video"]
    want = np.frombuffer(ref.read_bytes(), "<i2").reshape(-1, 2)[:, 0].astype(float)
    declared = int(round(meta["rate"] * round(meta["fps"]) / meta["fps"]))  # sound stretched to the file's whole fps
    got = _decode(mp4, declared)
    assert abs(len(got) - len(want)) < 0.05 * len(want)  # same length as the picture: no drift
    n = min(len(got), len(want)) - 3000
    best = max(np.corrcoef(got[lag:lag + n], want[:n])[0, 1] for lag in range(0, 2500, 1))
    assert best > 0.9, best


@need_ff
def test_other_carts_stay_silent_unless_asked(tmp_path):
    out = _py("""
import sys, os
from romrot.live import run_live
run_live(sys.argv[1], 90, record=sys.argv[2], start_at=None)
sys.stdout.flush(); os._exit(0)
""", NES, tmp_path / "quiet.mp4")
    assert _streams(tmp_path / "quiet.mp4") == ["video"]
    _py("""
import sys, os
from romrot.live import run_live
run_live(sys.argv[1], 90, record=sys.argv[2], start_at=None, audio=True)
sys.stdout.flush(); os._exit(0)
""", NES, tmp_path / "loud.mp4")
    assert _streams(tmp_path / "loud.mp4") == ["audio", "video"]


@need_ff
def test_bench_rec_and_harvest_carry_synesthesia_sound(tmp_path):
    rom = _syn(tmp_path)
    out = _py("""
import sys, os, json
from pathlib import Path
from romrot.bench import Bench
b = Bench(sys.argv[1], rec_dir=sys.argv[2] + '/rec', harvest_dir=sys.argv[2] + '/hv', stash_dir=sys.argv[2] + '/st')
b.rec_toggle(); b.harvest(seconds=1)
b.act('blast')
for i in range(90):
    b.frame()
p = b.rec_toggle()
b.close()
print(json.dumps({"rec": str(b.rec_path), "clip": str(next(Path(sys.argv[2], 'hv').glob('session-*/piece-*/clip.mp4')))}))
sys.stdout.flush(); os._exit(0)
""", rom, tmp_path)
    d = json.loads(out.strip().splitlines()[-1])
    assert _streams(d["rec"]) == ["audio", "video"]
    assert _streams(d["clip"]) == ["audio", "video"]


def test_no_stale_sound_after_rewind_restore_and_beat_repeat(tmp_path):
    rom = _syn(tmp_path)
    out = _py("""
import sys, os, json
import numpy as np
from romrot.live import Live
lv = Live(sys.argv[1], seed=3)
lv.hear(True)
for i in range(40):
    lv.frame()
r = {"chunk": len(lv.last_audio), "recent": len(lv.recent_audio)}
j = lv.audio_jumps
lv.emu.audio += b'\\x01\\x02\\x03\\x04' * 50          # sound the core still holds from the old timeline
lv.rewind_to(15)
r["rewind"] = [lv.audio_jumps - j, len(lv.emu.audio), len(lv.recent_audio)]
lv.frame(); lv.frame()
r["after_rewind"] = len(lv.last_audio)
lv.event('start')
for i in range(10):
    lv.frame()
j = lv.audio_jumps
lv.emu.audio += b'\\x09' * 400
lv.restore()
r["restore"] = [lv.audio_jumps - j, len(lv.emu.audio), len(lv.recent_audio)]
for i in range(8):
    lv.frame()
keep = list(lv.recent_audio)[-4:]
lv.s['stutter_len'] = 4
j = lv.audio_jumps
lv.stutter(True)
loop = []
for i in range(8):
    lv.frame(); loop.append(lv.last_audio)
r["stutter"] = [lv.audio_jumps - j, loop[:4] == keep, loop[4:] == keep]
lv.s['stutter_reverse'] = True
lv.frame()
rev = np.frombuffer(lv.last_audio, '<u4')
r["reverse"] = rev.tobytes() in [np.frombuffer(k, '<u4')[::-1].tobytes() for k in keep]
lv.stutter(False)
r["stop_jump"] = lv.audio_jumps - j
print(json.dumps(r))
sys.stdout.flush(); os._exit(0)
""", rom)
    r = json.loads(out.strip().splitlines()[-1])
    assert r["chunk"] > 0 and r["recent"] == 40
    assert r["rewind"] == [1, 0, 0] and r["after_rewind"] > 0
    assert r["restore"] == [1, 0, 0]
    assert r["stutter"] == [1, True, True] and r["reverse"] is True and r["stop_jump"] == 2


class _FakeLive:
    def __init__(self):
        self.s, self.n, self.active = {"engine": "nightmare"}, 7, False
        self.events = []

    def event(self, ev):
        self.events.append(ev)


def test_mute_and_volume_are_bus_params_outside_the_recipe():
    lv = _FakeLive()
    bus = ControlBus(lv)
    assert {"mute", "volume"} <= set(PARAMS)
    assert bus.get("volume") == 80 and bus.get("mute") is False
    bus.set("volume", 150, "test")
    bus.set("mute", "on", "test")
    assert speaker_state(lv) == {"mute": True, "volume": 100}
    assert lv.events == [] and "volume" not in lv.s and "volume" not in bus.state()  # never reaches the core/recipe
    assert [(e["name"], e["value"]) for e in bus.log] == [("volume", 100), ("mute", True)]
    kb = KeyboardInput()
    assert kb.press(bus, "m") == "sound on"
    assert kb.press(bus, "-") == "volume 90"
    bus2 = ControlBus(_FakeLive())
    for e in bus.log:  # a saved bench log replays the speaker too
        bus2.apply(e)
    assert speaker_state(bus2.live) == speaker_state(lv)


def test_speaker_is_a_noop_under_the_dummy_driver():
    out = _py("""
import os, sys
os.environ['SDL_AUDIODRIVER'] = 'dummy'; os.environ['SDL_VIDEODRIVER'] = 'dummy'
import pygame
pygame.init()
from romrot.bench import Speaker
sp = Speaker(pygame)
sp.feed(b'\\x00\\x10' * 2000, 32768, 59.7, 80, False, 0)
print(sp.ok, len(sp.buf))
sys.stdout.flush(); os._exit(0)
""", env={"SDL_AUDIODRIVER": "dummy", "SDL_VIDEODRIVER": "dummy"})
    assert out.split()[-2:] == ["False", "0"]


NOTES = (253, 225, 200, 189, 168, 150, 133, 126)  # NES pulse periods: A4 B4 C#5 D5 E5 F#5 G#5 A5 (f = 1789773 / 16 / (t + 1))


def tone_nes(path, table=None):
    """A tiny NES test cart that really plays the sound chip: pulse 1 at full volume, one period byte per frame read
    from a 256-byte table in PRG (so blasting the cart changes the notes). The picture stays black. Test-only."""
    code = bytes([0x78, 0xD8,                    # SEI, CLD
                  0xA9, 0x01, 0x8D, 0x15, 0x40,  # pulse 1 on
                  0xA9, 0xBF, 0x8D, 0x00, 0x40,  # duty 50%, length halt, constant volume 15
                  0xA9, 0x08, 0x8D, 0x01, 0x40,  # no sweep
                  0xA9, 0x00, 0x8D, 0x03, 0x40,  # period high = 0
                  0xA2, 0x00,                    # LDX #0
                  0x2C, 0x02, 0x20,              # wait: BIT $2002
                  0x10, 0xFB,                    # BPL wait (once per frame)
                  0xE8,                          # INX
                  0xBD, 0x00, 0xC1,              # LDA $C100,X
                  0x8D, 0x02, 0x40,              # STA $4002
                  0x4C, 0x18, 0xC0,              # JMP wait
                  0x40])                         # RTI (NMI / IRQ)
    prg = bytearray(b"\xEA" * 0x4000)
    prg[:len(code)] = code
    tab = table or [NOTES[(i // 16) % len(NOTES)] for i in range(256)]
    prg[0x100:0x200] = bytes(tab)
    rti = 0xC000 + len(code) - 1
    prg[0x3FFA:0x4000] = bytes([rti & 0xFF, rti >> 8, 0x00, 0xC0, rti & 0xFF, rti >> 8])
    Path(path).write_bytes(b"NES\x1a\x01\x00\x00\x00" + b"\x00" * 8 + bytes(prg))
    return Path(path)


@need_ff
def test_nes_sound_chip_reaches_the_recording(tmp_path):
    rom = tone_nes(tmp_path / "tone.nes", table=[253] * 256)  # a steady A4 (440 Hz)
    _py("""
import sys, os
from romrot.live import run_live
run_live(sys.argv[1], 120, record=sys.argv[2], start_at=None, audio=True)
sys.stdout.flush(); os._exit(0)
""", rom, tmp_path / "tone.mp4")
    a = _decode(tmp_path / "tone.mp4", 48000)[4800:]
    assert a.std() > 1000
    spec = np.abs(np.fft.rfft(a * np.hanning(len(a))))
    peak = np.argmax(spec[20:]) + 20
    assert abs(peak * 48000.0 / len(a) - 440.4) < 6
