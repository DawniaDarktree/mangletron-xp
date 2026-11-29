"""Control bus, rewind ring, savestate slots and the break detector.
Emulator runs are subprocesses (one libretro core per process)."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

from romrot.breaks import BreakDetector
from romrot.controls import PARAMS, AutoRewind, ControlBus, KeyboardInput, ScriptedInput

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"


class FakeLive:
    def __init__(self):
        self.s = dict(engine="nightmare", domain="ram", intensity=8, every=30)
        self.domains = {"ram": 1, "vram": 1}
        self.active, self.ev, self.n = False, [], 0

    def event(self, e):
        self.ev.append(e)
        k, _, v = e.partition("=")
        if k in ("start", "stop"):
            self.active = k == "start"
        elif k in self.s:
            self.s[k] = int(v) if v.isdigit() else v


def test_params_normalize_and_bus_logs_every_change():
    lv = FakeLive()
    t = [100.0]
    bus = ControlBus(lv, clock=lambda: t[0])
    for name in ("intensity", "every", "engine", "domain"):
        for x in (0.0, 0.3, 1.0):
            p = PARAMS[name]
            v = p.denorm(x, lv)
            assert p.denorm(p.norm(v, lv), lv) == v
            if x in (0.0, 1.0) or p.kind == "int":
                assert abs(p.norm(v, lv) - x) < 0.05
    bus.set_norm("intensity", 1.0)
    assert lv.s["intensity"] == 4096 and bus.norm("intensity") == 1.0
    t[0] = 101.5
    lv.n = 42
    KeyboardInput().press(bus, "space")
    bus.set("active", False, source="midi")
    assert lv.ev == ["intensity=4096", "start", "stop"]
    assert [(e["frame"], e["time"], e["source"], e["name"]) for e in bus.log] == [
        (0, 0.0, "api", "intensity"), (42, 1.5, "keyboard", "start"), (42, 1.5, "midi", "stop")]
    lv2, bus2 = FakeLive(), None
    bus2 = ControlBus(lv2)
    lv2.n = 50
    ScriptedInput(bus.log).poll(bus2)
    assert lv2.ev == lv.ev


# -- break detector on synthetic frames
def _frames(kind, n):
    rng = np.random.RandomState(0)
    for i in range(n):
        if kind == "moving":
            yield rng.randint(0, 255, (16, 16, 3)).astype(np.uint8)
        elif kind == "black":
            yield np.zeros((16, 16, 3), np.uint8) + 3
        elif kind == "flat":
            yield np.full((16, 16, 3), (90, 30, 200), np.uint8)
        elif kind == "still":
            yield np.arange(16 * 16 * 3, dtype=np.uint8).reshape(16, 16, 3)


def _feed(det, seq, armed=True):
    hits = [det.update(f, armed=armed) for f in seq]
    return [h for h in hits if h]


def test_break_detector_frozen_black_flat():
    det = BreakDetector(hold=30)
    assert _feed(det, _frames("moving", 50)) == []
    assert _feed(det, _frames("still", 40)) == [(50, "frozen")]
    assert det.metric["runs"]["frozen"] == 39 and det.metric["score"] == 1.0
    det = BreakDetector(hold=30)
    _feed(det, _frames("moving", 50))
    assert _feed(det, _frames("black", 35)) == [(50, "black")]
    det = BreakDetector(hold=30)
    _feed(det, _frames("moving", 10))
    assert _feed(det, _frames("flat", 35)) == [(10, "flat")]
    det = BreakDetector(hold=30)
    assert [det.update(f, advanced=False) for f in _frames("moving", 30)][-1] == (0, "stalled")


def test_break_detector_ignores_still_screens_and_unarmed_time():
    det = BreakDetector(hold=30)
    assert _feed(det, _frames("still", 200)) == []  # a test card never moved: not a crash
    det = BreakDetector(hold=30)
    _feed(det, _frames("moving", 50))
    assert _feed(det, _frames("still", 40), armed=False) == []  # boot logo stops before corruption starts
    assert _feed(det, _frames("still", 40)) == []  # ... and stays still once armed: still not a crash
    det = BreakDetector(hold=30)
    assert _feed(det, _frames("black", 60), armed=False) == []
    assert det.metric["score"] == 0.0


# -- emulator: rewind, slots, replay, real crash
def _py(code):
    out = subprocess.check_output([sys.executable, "-c", "import os, sys\nsys.path.insert(0, %r)\n" % str(ROOT) + code +
                                   "\nsys.stdout.flush()\nos._exit(0)\n"], cwd=str(ROOT), stderr=subprocess.DEVNULL,
                                  universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


REWIND = """
import hashlib, json
from romrot.live import Live
H = lambda f: hashlib.sha1(f.tobytes()).hexdigest()
lv = Live(%r, seed=5, engine=%r, domain=%r, intensity=6, every=7)
hs = []
for i in range(240):
    if i == 30:
        lv.start()
    if i == 100:
        lv.save_slot(3)
    hs.append(H(lv.frame()))
back = lv.rewind_to(150)                          # ring snapshot at 150 (every 15 frames)
shown = H(lv.last_frame)
again = [H(lv.frame()) for _ in range(40)]
secs = lv.rewind(1.0)                             # ~60 frames back from output frame 280
ok_slot = lv.load_slot(3)
slot = [H(lv.frame()) for _ in range(40)]
print(json.dumps(dict(back=back, shown=shown == hs[149], again=again == hs[150:190], secs=secs, n=lv.n,
                      slot=ok_slot and slot == hs[100:140], empty=lv.load_slot(9), ring=len(lv.ring), maxlen=lv.ring.maxlen)))
"""


def test_rewind_and_slots_return_exact_earlier_frames():
    for engine, domain in (("hellgenie", "ram"), ("nightmare", "chr")):  # held units / ROM bytes both come back
        r = _py(REWIND % (str(NES), engine, domain))
        assert r["back"] == 150 and r["shown"] and r["again"], (engine, r)
        assert r["secs"] is not None and r["secs"] <= 280 - 60 and r["n"] == 320
        assert r["slot"] and r["empty"] is False
        assert r["maxlen"] == 81  # ~20 s of 60 fps NES at one snapshot per 15 frames


SESSION = """
import json
from romrot.live import Live
from romrot.controls import ControlBus, HashSink, KeyboardInput, ScriptedInput, run
lv = Live(%r, seed=7, every=9)
bus = ControlBus(lv)
kb = KeyboardInput()
class Keys:
    plan = {20: [("space", False)], 60: [("e", False), ("up", False)], 90: [("shift+3", True)], 130: [("d", False)],
            170: [("b", False)], 200: [("3", False)], 230: [("right", False), ("c", False)]}
    def poll(self, bus):
        for k, shift in self.plan.get(bus.live.n, []):
            kb.press(bus, k.split("+")[-1], shift)
hs = HashSink()
run(bus, 300, [Keys(), ScriptedInput([(110, "intensity", 40), (250, "load_slot", 3)])], [hs])
print(json.dumps(dict(log=bus.log, sha=hs.hexdigest())))
"""
REPLAY = """
import json
from romrot.controls import HashSink, replay
log = json.loads(%r)
hs = HashSink()
replay(%r, log, 300, [hs], seed=7, every=9)
print(json.dumps(dict(sha=hs.hexdigest())))
"""


def test_bus_log_replays_to_identical_frames():
    a = _py(SESSION % str(NES))
    names = [e["name"] for e in a["log"]]
    assert {"start", "engine", "intensity", "save_slot", "domain", "rewind", "load_slot", "every", "clear"} <= set(names)
    assert {e["source"] for e in a["log"]} == {"keyboard", "script"}
    b = _py(REPLAY % (json.dumps(a["log"]), str(NES)))
    assert b["sha"] == a["sha"]


def test_real_crash_is_found_and_auto_rewound(tmp_path):
    """nrom-template (CC0 homebrew) with its code corrupted (seed 2) locks up at frame 156: one picture forever.
    --auto-rewind goes back to before it, stops corrupting, and the game moves again; the recipe replays the same."""
    rec, mets = tmp_path / "c.live.json", tmp_path / "m.jsonl"
    args = [sys.executable, "-m", "romrot", "live", str(NES), "--engine", "nightmare", "--domain", "prg", "--intensity", "20",
            "--every", "10", "--seed", "2", "--start-at", "120", "--frames", "420"]
    p = subprocess.run(args + ["--auto-rewind", "--auto-rewind-mode", "stop", "--save", str(rec), "--metrics", str(mets)], cwd=str(ROOT),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    assert "broke at frame 156 (frozen)" in p.stderr
    m = [json.loads(x) for x in mets.read_text().splitlines()]
    assert len(m) == 420 and m[246]["runs"]["frozen"] == 90
    assert sum(not x["same"] for x in m[260:420]) > 10  # moving again after the rewind
    sha = p.stdout.split("frames sha1 ")[1].split(",")[0].strip()
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live", "--recipe", str(rec)], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    assert out.split("frames sha1 ")[1].split(",")[0].strip() == sha


class RewindLive(FakeLive):
    """FakeLive that understands the events AutoRewind fires."""

    def __init__(self):
        super().__init__()
        self.s["seed"] = 5
        self.active = True
        self.emu = type("E", (), {"fps": 60})()

    def event(self, e):
        k, _, v = e.partition("=")
        if k == "rewind_to":
            self.ev.append(e)
            self.last_rewind = int(v)
        elif k == "reseed":
            self.ev.append(e)
            self.s["seed"] = int(v)
        else:
            super().event(e)


class Det:
    def __init__(self, broke):
        self.broke = (broke, "frozen")

    def reset(self, frame=0):
        pass


def _breaks(ar, bus, frames):
    for f in frames:
        bus.live.n = f + 100
        ar.handle(bus, Det(f))


def test_reseed_gives_new_deterministic_seeds_and_logs_them():
    seeds = []
    for _ in range(2):
        lv = RewindLive()
        bus = ControlBus(lv)
        ar = AutoRewind("reseed")
        _breaks(ar, bus, [1000, 5000, 9000])
        seeds.append([e["value"] for e in bus.log if e["name"] == "reseed"])
        assert lv.active and all(e["source"] == "break-detector" for e in bus.log)
        assert ar.events[0].startswith("rewind_to=") and ar.events[1].startswith("reseed=")
    assert seeds[0] == seeds[1] and len(set(seeds[0] + [5])) == 4  # same every time, all different from each other and the base


def test_repeated_breaks_step_intensity_down_and_calm_ones_do_not():
    lv = RewindLive()
    bus = ControlBus(lv)
    ar = AutoRewind("reseed")
    _breaks(ar, bus, [1000, 3000, 5000])  # 3 breaks within 10 s (600 frames): no, spread over 80 s -> no step
    assert lv.s["intensity"] == 8
    lv = RewindLive()
    bus = ControlBus(lv)
    ar = AutoRewind("reseed")
    _breaks(ar, bus, [1000, 1200, 1400])  # 3 within ~3 s
    assert lv.s["intensity"] == 4
    assert [e["value"] for e in bus.log if e["name"] == "intensity"] == [4]
    lv.s["intensity"] = 8  # a later rewind to a snapshot with the old intensity gets stepped down again
    _breaks(ar, bus, [1600])
    assert lv.s["intensity"] == 4


def test_stop_mode_is_unchanged():
    lv = RewindLive()
    bus = ControlBus(lv)
    _breaks(AutoRewind("stop"), bus, [1000, 1100, 1200])
    assert [e["name"] for e in bus.log[:2]] == ["rewind_to", "stop"] and not lv.active
    assert "reseed" not in [e["name"] for e in bus.log] and lv.s["intensity"] == 8 and lv.s["seed"] == 5


def test_reseed_session_replays_frame_identically(tmp_path):
    rec = tmp_path / "r.live.json"
    args = [sys.executable, "-m", "romrot", "live", str(NES), "--engine", "nightmare", "--domain", "prg", "--intensity", "20",
            "--every", "10", "--seed", "2", "--start-at", "120", "--frames", "420"]
    p = subprocess.run(args + ["--auto-rewind", "--save", str(rec)], cwd=str(ROOT),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    assert "broke at frame 156 (frozen)" in p.stderr and "reseeded" in p.stderr
    sha = p.stdout.split("frames sha1 ")[1].split(",")[0].strip()
    script = json.loads(rec.read_text())["events"]
    assert any(e.startswith("reseed=") for _, e in script) and not any(e == "stop" for _, e in script[1:])
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live", "--recipe", str(rec)], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    assert out.split("frames sha1 ")[1].split(",")[0].strip() == sha
