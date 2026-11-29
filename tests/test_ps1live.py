"""the --live PS1 EXE re-uploads RAM to VRAM every VBlank, so RAM writes show on screen."""
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from romrot.cores import core_path
from romrot.ps1live import fb_offset

ROOT = Path(__file__).resolve().parent.parent


def test_live_exe_shows_ram_writes(tmp_path):
    if not core_path("pcsx_rearmed").exists():
        pytest.skip("pcsx_rearmed core not cached")
    Image.new("RGB", (64, 64), (200, 40, 40)).save(tmp_path / "a.png")
    exe = tmp_path / "l.exe"
    subprocess.run([sys.executable, str(ROOT / "roms/hello/psx/mkexe.py"), str(tmp_path / "a.png"), str(exe), "--live"], check=True)
    off = fb_offset(exe)
    assert off == 0x100E0
    code = (
        "import os,sys;from romrot.emu import Emu\n"
        "e=Emu(sys.argv[1]);e.run(20);a=e.step().copy()\n"
        "e.write('ram',int(sys.argv[2])+512*100,b'\\xff\\x7f'*64);b=e.step()\n"
        "print(int((a!=b).any(axis=2).sum()));sys.stdout.flush();os._exit(0)\n")
    out = subprocess.run([sys.executable, "-c", code, str(exe), str(off)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert int(out.stdout.split()[-1]) >= 60
