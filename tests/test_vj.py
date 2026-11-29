"""romrot vj: the planner is pure/seeded; a tiny render is reproducible from its timeline and has the right length."""
import hashlib
import subprocess
import sys
from pathlib import Path

from romrot.vj import FPS, plan_timeline

ROOT = Path(__file__).resolve().parent.parent
NES = str(ROOT / "roms" / "thirdparty" / "nrom-template.nes")
GBC = str(ROOT / "roms" / "thirdparty" / "cgb-acid2.gbc")
DOMS = {NES: ["ram", "palette", "prg"], GBC: ["ram", "vram", "bank0"]}


def test_plan_is_seeded_covers_the_minutes_and_drifts():
    a = plan_timeline([NES, GBC], 1.0, seed=5, domains=DOMS)
    assert a == plan_timeline([NES, GBC], 1.0, seed=5, domains=DOMS)
    assert a != plan_timeline([NES, GBC], 1.0, seed=6, domains=DOMS)
    segs = a["segments"]
    assert sum(s["frames"] for s in segs) == a["frames"] == 60 * FPS
    assert {s["rom"] for s in segs} == {NES, GBC}
    assert any(e[1].startswith("intensity=") for s in segs for e in s["events"])  # LFO
    assert {s["transition"] for s in segs} <= {"fade", "cut"}
    assert all(e[1].split("=")[1] in DOMS[s["rom"]] for s in segs for e in s["events"] if e[1].startswith("domain="))


def _vj(*args):
    subprocess.check_call([sys.executable, "-m", "romrot", "vj"] + [str(x) for x in args], cwd=str(ROOT),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _frames_hash(mp4):
    raw = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", str(mp4), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    return len(raw), hashlib.sha1(raw).hexdigest()


def test_render_reproducible_from_timeline(tmp_path):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    _vj(NES, GBC, "--minutes", "0.2", "--seed", "2", "--out", a)
    _vj("--timeline", str(a) + ".timeline.json", "--out", b)
    assert _frames_hash(a) == _frames_hash(b)
    assert _frames_hash(a)[0] == 12 * FPS * 768 * 720 * 3
