import subprocess
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
HELLO = ROOT / "roms" / "hello"


@pytest.fixture(scope="session", autouse=True)
def built_roms():
    subprocess.check_call(["make", "-C", str(HELLO)], stdout=subprocess.DEVNULL)
    subprocess.check_call(["python3", str(HELLO / "gba" / "build.py")])


def test_hello_roms_have_valid_headers():
    nes = (HELLO / "nes" / "hello.nes").read_bytes()
    assert nes[:4] == b"NES\x1a" and len(nes) == 16 + 32768 + 8192
    gb = (HELLO / "gb" / "hello.gb").read_bytes()
    assert gb[0x104:0x108] == bytes([0xCE, 0xED, 0x66, 0x66]) and len(gb) == 32768
    assert (HELLO / "gba" / "hello.gba").stat().st_size == 0x400


# libretro cores keep global state, so each emulator run gets its own process
SCRIPT = """
import sys, hashlib
sys.path.insert(0, %r)
from romrot.emu import Emu
f = Emu(%r).run(%d)
print(hashlib.sha1(f[-1].tobytes()).hexdigest(), f[-1].shape, int(f[-1].std() > 1))
"""


def run_rom(rel, n):
    out = subprocess.check_output(["python3", "-c", SCRIPT % (str(ROOT), str(HELLO / rel), n)],
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return out.strip().splitlines()[-1]


@pytest.mark.parametrize("rel,n,shape", [("nes/hello.nes", 20, "(240, 256, 3)"), ("gb/hello.gb", 300, "(144, 160, 3)"),
                                         ("gba/hello.gba", 5, "(160, 240, 3)")])
def test_frames_nonblank_and_deterministic(rel, n, shape):
    a, b = run_rom(rel, n), run_rom(rel, n)
    assert a == b
    assert shape in a and a.endswith(" 1")  # has variance, so not blank


def test_rom_patch_and_reload_changes_frame():
    from romrot.emu import Emu
    from romrot.probe import GLYPH_H
    e = Emu(str(HELLO / "nes" / "hello.nes"))
    base = e.run(20)[-1]
    raw = bytearray(e.rom)
    at = bytes(raw).find(GLYPH_H)
    raw[at:at + 8] = b"\xFF" * 8
    e.load(raw)
    assert not np.array_equal(base, e.run(20)[-1])


def test_cli_writes_pngs_and_mp4(tmp_path):
    subprocess.check_call(["python3", "-m", "romrot", "frames", str(HELLO / "nes" / "hello.nes"), "--frames", "6",
                           "--out", str(tmp_path / "f"), "--mp4", str(tmp_path / "o.mp4")], cwd=str(ROOT),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert len(list((tmp_path / "f").glob("*.png"))) == 6
    assert (tmp_path / "o.mp4").stat().st_size > 500


# third-party test-ROM shelf (rebuilt from pinned source by `romrot shelf`)
SHELF = ROOT / "roms" / "thirdparty"


@pytest.mark.parametrize("rom,shape", [("dmg-acid2.gb", "(144, 160, 3)"), ("cgb-acid2.gbc", "(144, 160, 3)"),
                                       ("nrom-template.nes", "(240, 256, 3)")])
def test_shelf_roms_render_nonblank_frame_120(rom, shape):
    assert (SHELF / rom).exists()
    out = subprocess.check_output(["python3", "-c", SCRIPT % (str(ROOT), str(SHELF / rom), 120)],
                                  stderr=subprocess.DEVNULL, universal_newlines=True).strip().splitlines()[-1]
    assert shape in out and out.endswith(" 1")


def test_shelf_sha1s_match_recorded():
    import hashlib
    for line in (SHELF / "SHA1SUMS").read_text().splitlines():
        digest, name = line.split()
        assert hashlib.sha1((SHELF / name).read_bytes()).hexdigest() == digest
