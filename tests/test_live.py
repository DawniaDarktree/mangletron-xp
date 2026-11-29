"""romrot live: deterministic per seed, recipe replays frame for frame, restore returns clean frames.
Each emulator run is its own process (one libretro core per process)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"
GBC = ROOT / "roms" / "thirdparty" / "cgb-acid2.gbc"


def live(*args):
    out = subprocess.check_output([sys.executable, "-m", "romrot", "live"] + [str(a) for a in args], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return out.strip().splitlines()[-1].split("frames sha1 ")[1].split(",")[0]


def test_same_seed_same_frames_other_seed_differs():
    a = ["--engine", "nightmare", "--domain", "ram", "--intensity", "16", "--every", "20", "--frames", "300"]
    h1, h2, h3 = live(NES, *a, "--seed", 4), live(NES, *a, "--seed", 4), live(NES, *a, "--seed", 5)
    clean = live(NES, "--intensity", "0", "--frames", "300")
    assert h1 == h2 and h1 != h3 and h1 != clean


def test_infinite_engine_and_rom_pointer_deterministic():
    a = ["--engine", "hellgenie", "--domain", "vram", "--intensity", "4", "--every", "10", "--frames", "200", "--seed", "2"]
    assert live(GBC, *a) == live(GBC, *a)
    b = ["--engine", "nightmare", "--domain", "bank0", "--intensity", "8", "--every", "15", "--frames", "200", "--seed", "3"]
    assert live(GBC, *b) == live(GBC, *b)  # (whether bank-0 hits show is covered by the restore test)


def test_saved_recipe_replays_identically(tmp_path):
    rec = tmp_path / "x.live.json"
    h = live(NES, "--engine", "freeze", "--domain", "ram", "--intensity", "6", "--every", "25", "--frames", "240", "--seed", "9",
             "--events", "120:engine=nightmare,120:domain=chr,120:intensity=30,200:stop", "--save", rec)
    data = json.loads(rec.read_text())
    assert data["blasts"] and data["rom_layer"]["layers"][0]["units"]  # CHR was changed, so a static layer came along
    assert (tmp_path / "x.rom.recipe.json").exists()
    assert live("--recipe", rec) == h


RESTORE = """
import hashlib, json, os, sys
sys.path.insert(0, %r)
from romrot.live import Live
lv = Live(%r, seed=3, domain=%r, engine=%r, intensity=%d, every=10)
out = []
for i in range(400):
    if %r and i == 100:
        lv.start()
    if %r and i == 250:
        lv.stop()
        lv.restore()
    out.append(hashlib.sha1(lv.frame().tobytes()).hexdigest())
print(json.dumps(out))
sys.stdout.flush()
os._exit(0)
"""


def frames(rom, domain, engine, intensity, corrupt):
    src = RESTORE % (str(ROOT), str(rom), domain, engine, intensity, corrupt, corrupt)
    out = subprocess.check_output([sys.executable, "-c", src], stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def check_restore(rom, domain, engine, intensity):
    clean = frames(rom, domain, engine, intensity, False)
    hit = frames(rom, domain, engine, intensity, True)
    assert hit[:100] == clean[:100]
    assert hit[100:250] != clean[100:250]  # the corruption showed
    assert hit[250:] == clean[100:250]     # rewound to the clean savestate taken at start: frames match the clean run


def test_restore_returns_clean_frames_nes_chr_reload():
    check_restore(NES, "chr", "nightmare", 40)


def test_restore_returns_clean_frames_palette_hellgenie():
    check_restore(NES, "palette", "hellgenie", 2)


def test_restore_returns_clean_frames_gb_rom_pointer():
    check_restore(GBC, "bank0", "nightmare", 20)
