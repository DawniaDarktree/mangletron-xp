"""PS1 slideshow EXE cycles through images; cap and errors."""
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from romrot.cores import core_path
from romrot.ps1show import MAX_SLIDES, build_exe, list_images, make_slideshow

ROOT = Path(__file__).resolve().parent.parent


def test_cap_and_empty(tmp_path):
    with pytest.raises(ValueError):
        build_exe([b"\0" * 122880] * (MAX_SLIDES + 1), 60)
    with pytest.raises(ValueError):
        list_images(tmp_path)
    exe, offs = build_exe([b"\0" * 122880] * MAX_SLIDES, 60)
    assert len(offs) == MAX_SLIDES and len(exe) < 2 * 1024 * 1024


def test_slides_change_on_screen(tmp_path):
    if not core_path("pcsx_rearmed").exists():
        pytest.skip("pcsx_rearmed core not cached")
    for n, c in (("a", (220, 30, 30)), ("b", (30, 30, 220))):
        Image.new("RGB", (80, 60), c).save(tmp_path / (n + ".png"))
    make_slideshow(tmp_path, tmp_path / "s.exe", seconds=0.5, log=lambda m: None)
    code = ("import os,sys;from romrot.emu import Emu\n"
            "e=Emu(sys.argv[1]);e.run(30)\n"
            "f=[e.step()[120,128].astype(int) for _ in range(75)]\n"
            "print(int(any(x[0]>x[2] for x in f)), int(any(x[2]>x[0] for x in f)));sys.stdout.flush();os._exit(0)\n")
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path / "s.exe")], cwd=str(ROOT), capture_output=True, text=True, timeout=90)
    assert out.stdout.split()[-2:] == ["1", "1"]
