""" freeze-frame surgery: savestate stretches as live domains, poisonous states caught, replay-identical."""
import json
import subprocess
import sys
from pathlib import Path

from romrot import statemap

ROOT = Path(__file__).resolve().parent.parent
GBC = ROOT / "roms/starters/favourites.gbc"
NES = ROOT / "roms/starters/favourites.nes"

RUN = r"""
import sys, json, hashlib, os
from romrot.live import Live
from romrot import statemap
rom, n, settings, evs = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3]), json.loads(sys.argv[4])
trust = settings.pop("_trust", False)
lv = Live(rom, seed=5, pad="none", **settings)
if trust:  # pretend the worker said yes, so the poisonous state reaches the core in this process
    lv.surgeon.check = lambda *a: True
hs = []
for i in range(n):
    for f, e in evs:
        if f == i:
            lv.event(e)
    hs.append(hashlib.sha1(lv.frame().tobytes()).hexdigest())
core = lv.emu.core_name
print(json.dumps({"hashes": hs, "log": lv.surgery_log, "domains": sorted(lv.domains), "blasts": len(lv.log),
                  "map": {k: v for k, v in lv.surgeon.map.items()},
                  "vram_match": lv.emu.read("vram", 0, 64).hex() == lv.emu.save_state()[lv.surgeon.map["vram"][0][0]:][:64].hex()
                  if core == "sameboy" else None}))
sys.stdout.flush(); os._exit(0)
"""


def run(rom, n, settings=None, evs=()):
    out = subprocess.check_output([sys.executable, "-c", RUN, str(rom), str(n), json.dumps(settings or {}), json.dumps(list(evs))],
                                  cwd=str(ROOT), stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def test_gbc_state_stretches_and_vram_surgery_changes_the_picture():
    clean = run(GBC, 150)
    cut = run(GBC, 150, {"domain": "state:vram", "intensity": 300}, [(100, "surgery")])
    for d in ("state", "state:all", "state:vram", "state:cpu", "state:sound", "state:video", "state:ram"):
        assert d in cut["domains"]
    assert cut["vram_match"] is True  # the mapped stretch really is the core's video RAM
    assert cut["hashes"][:100] == clean["hashes"][:100] and cut["hashes"][100:] != clean["hashes"][100:]
    assert len(cut["log"]) == 1 and cut["log"][0]["verdict"] == "loaded" and cut["log"][0]["checked"] == "known-safe"
    assert cut["log"][0]["stretch"] == ["vram"] and cut["log"][0]["frame"] == 100
    assert run(GBC, 150, {"domain": "state:vram", "intensity": 300}, [(100, "surgery")])["hashes"] == cut["hashes"]


def test_surgery_event_can_name_the_stretch_and_infinite_units_hold():
    a = run(GBC, 140, {"engine": "hellgenie", "intensity": 20}, [(90, "surgery=vram")])
    assert a["log"][0]["stretch"] == ["vram"] and a["blasts"] == 1
    assert a["hashes"][90:] != run(GBC, 140)["hashes"][90:]


POISON = {"domain": "state:all", "engine": "smash", "lo": 0, "hi": 16, "intensity": 8, "length": 4, "step": 1}


def test_poisonous_state_is_caught_by_the_worker_and_the_game_carries_on():
    # smash the savestate's own header: fceumm refuses it; state:all is not known-safe, so a worker process tries first
    clean = run(NES, 130)
    bad = run(NES, 130, POISON, [(100, "surgery")])
    assert len(bad["log"]) == 1 and bad["log"][0]["checked"] == "worker"
    assert bad["log"][0]["verdict"].startswith("rejected: a test load in a worker")
    assert bad["hashes"] == clean["hashes"]  # nothing was loaded: the run is the clean run


def test_core_refusal_falls_back_to_the_previous_state():
    clean = run(NES, 130)
    bad = run(NES, 130, dict(POISON, _trust=True), [(100, "surgery")])
    assert bad["log"] and bad["log"][0]["verdict"] == "rejected: the core refused the state"
    assert bad["hashes"] == clean["hashes"]


def test_worker_check_accepts_a_good_state_and_rejects_garbage(tmp_path):
    code = ("import sys,os\nfrom romrot.emu import Emu\ne=Emu(sys.argv[1]); e.run(30)\n"
            "open(sys.argv[2],'wb').write(e.save_state()); sys.stdout.flush(); os._exit(0)")
    st = tmp_path / "s.bin"
    subprocess.check_call([sys.executable, "-c", code, str(NES), str(st)], cwd=str(ROOT), stderr=subprocess.DEVNULL)
    good = st.read_bytes()
    assert statemap.check_in_worker(NES.name, NES.read_bytes(), "fceumm", good) is True
    assert statemap.check_in_worker(NES.name, NES.read_bytes(), "fceumm", b"\0" * len(good)) is False
    m = statemap.locate("fceumm", good, {})
    assert m["ram"] == [(0x5D, 0x85D)] and "vram" in m and "sound" in m and m["all"] == [(0, len(good))]
    assert statemap.locate("fceumm", b"junk" * 100, {}) == {"all": [(0, 400)]}  # unknown layout: only the whole blob


def test_cli_state_writes_a_recipe_that_replays_identically(tmp_path):
    rec = tmp_path / "cut.live.json"
    out = subprocess.check_output([sys.executable, "-m", "romrot", "state", str(GBC), "--stretch", "video", "--at", "80",
                                   "--repeat", "2", "--gap", "20", "--frames", "140", "--intensity", "40", "--pad", "none",
                                   "--save", str(rec)], cwd=str(ROOT), stderr=subprocess.DEVNULL, universal_newlines=True)
    sha = [l.split()[-1] for l in out.splitlines() if l.startswith("frames sha1")][0]
    r = json.loads(rec.read_text())
    assert [e for _, e in r["events"]] == ["surgery", "surgery"] and len(r["surgeries"]) == 2
    out2 = subprocess.check_output([sys.executable, "-m", "romrot", "live", "--recipe", str(rec)], cwd=str(ROOT),
                                   stderr=subprocess.DEVNULL, universal_newlines=True)
    assert sha in out2
    listing = subprocess.check_output([sys.executable, "-m", "romrot", "state", str(GBC), "--map"], cwd=str(ROOT),
                                      stderr=subprocess.DEVNULL, universal_newlines=True)
    assert "state:vram" in listing and "known-safe" in listing and "worker-checked" in listing


# -- PlayStation / Mega Drive: these cores leave the process traced, so a signal stops it instead of killing it
def _need(core):
    import pytest
    from romrot import cores
    if not (Path(cores.CORE_DIR) / (core + "_libretro.dylib")).exists():
        pytest.skip("needs the %s core" % core)


def _ps1_cart(tmp_path):
    from romrot import ps1mesh
    exe = tmp_path / "mesh.exe"
    ps1mesh.make_mesh(None, exe, shape_name="torus", frames=24, detail=8, log=lambda *a: None)
    return exe


def _state_blob(cart, tmp_path, frames=150):
    code = ("import sys,os\nfrom romrot.emu import Emu\ne=Emu(sys.argv[1]); e.run(int(sys.argv[3]))\n"
            "open(sys.argv[2],'wb').write(e.save_state()); sys.stdout.flush(); os._exit(0)")
    st = tmp_path / "s.bin"
    subprocess.check_call([sys.executable, "-c", code, str(cart), str(st), str(frames)], cwd=str(ROOT),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return st.read_bytes()


def test_ps1_vram_surgery_records_without_freezing_and_replays(tmp_path):
    """The run used to stop dead (process state T) as soon as a helper process exited after the PlayStation core
    had loaded: `--map` hung in spawn.stop(), `--out` hung on ffmpeg. Emu now blocks SIGCHLD before loading a core."""
    import shutil
    _need("pcsx_rearmed")
    exe = _ps1_cart(tmp_path)
    listing = subprocess.check_output([sys.executable, "-m", "romrot", "state", str(exe), "--map"], cwd=str(ROOT),
                                      stderr=subprocess.DEVNULL, universal_newlines=True, timeout=60)
    assert "state:vram" in listing and "state:sound" in listing and "known-safe" in listing
    args = [sys.executable, "-m", "romrot", "state", str(exe), "--stretch", "vram", "--engine", "pipe", "--intensity", "200",
            "--max-infinite", "200", "--length", "512", "--at", "30", "--repeat", "2", "--gap", "20", "--frames", "80",
            "--pad", "none", "--save", str(tmp_path / "cut.live.json")]
    if shutil.which("ffmpeg"):
        args += ["--out", str(tmp_path / "cut.mp4"), "--clean", str(tmp_path / "clean.mp4")]
    out = subprocess.check_output(args, cwd=str(ROOT), stderr=subprocess.DEVNULL, universal_newlines=True, timeout=120)
    sha = [l.split()[-1] for l in out.splitlines() if l.startswith("frames sha1")][0]
    assert out.count(": vram, ") == 2 and out.count("-> loaded") == 2
    if shutil.which("ffmpeg"):
        assert (tmp_path / "cut.mp4").stat().st_size > 10000 and (tmp_path / "clean.mp4").stat().st_size > 10000
    out2 = subprocess.check_output([sys.executable, "-m", "romrot", "live", "--recipe", str(tmp_path / "cut.live.json")],
                                   cwd=str(ROOT), stderr=subprocess.DEVNULL, universal_newlines=True, timeout=120)
    assert sha in out2


def test_ps1_state_that_crashes_the_core_is_caught_fast_and_leaves_no_process(tmp_path):
    """A crash signal only STOPS a traced core process, and SIGKILL from the parent does not end it either.
    The check's supervisor must see the stop, end the child through ptrace, and answer at once (not after 20 s)."""
    import os
    import time
    _need("pcsx_rearmed")
    exe = _ps1_cart(tmp_path)
    clean = _state_blob(exe, tmp_path)
    lo, hi = statemap.locate("pcsx_rearmed", clean)["tail"][0]
    assert statemap.check_in_worker(exe.name, exe.read_bytes(), "pcsx_rearmed", clean, 30) is True
    bad = bytearray(clean)
    bad[lo:hi] = b"\xff" * (hi - lo)  # CD drive, movie decoder and timers all 0xFF: the core segfaults loading it
    (tmp_path / "bad.bin").write_bytes(bad)
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    rc = subprocess.run([sys.executable, "-m", "romrot", "_statecheck", str(exe), str(tmp_path / "bad.bin"), "pcsx_rearmed", "30"],
                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40).returncode
    assert rc == 5  # 5 = the child crashed or sat stopped by a signal (3 would be a polite refusal, 4 the time limit)
    t = time.time()
    assert statemap.check_in_worker(exe.name, exe.read_bytes(), "pcsx_rearmed", bytes(bad), 30) is False
    assert time.time() - t < 15
    left = subprocess.run(["pgrep", "-f", "_statecheck .*%s" % tmp_path.name], stdout=subprocess.PIPE).stdout
    assert not left.strip()
