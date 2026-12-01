# PyInstaller spec for Mangletron XP on Windows x64. Run through scripts/build_app_win.ps1, which sets the MXP_* variables.
# onedir + windowed: dist/Mangletron XP/Mangletron XP.exe, with cores in _internal/cores and ffmpeg.exe in _internal/bin.
import os
import sys
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

REPO = Path(os.environ["MXP_REPO"])
CORES = Path(os.environ["MXP_CORES"])
FFMPEG = os.environ.get("MXP_FFMPEG", "")
VERSION = os.environ.get("MXP_VERSION", "2.0.04")

# Same cores as the Mac build (romrot/cores.py DEFAULT_CORE). Never genesis_plus_gx (non-commercial licence).
CORE_NAMES = ("fceumm", "sameboy", "mgba", "pcsx_rearmed", "blastem")

sys.path.insert(0, str(REPO / "scripts"))
from stage_bundle_data import stage  # noqa: E402

STAGE = stage(REPO, tempfile.mkdtemp(prefix="mxp-stage-"))

# Same data as the Mac spec.
datas = [
    (str(REPO / "romrot" / "skins"), "romrot/skins"),
    (str(REPO / "romrot" / "assets"), "romrot/assets"),
    (str(STAGE / "presets"), "presets"),
    (str(STAGE / "roms" / "starters"), "roms/starters"),
    (str(REPO / "roms" / "players"), "roms/players"),
    (str(REPO / "docs" / "APP-CREDITS.txt"), "docs"),
    (str(REPO / "packaging" / "licences"), "licences"),
]
binaries = [(str(CORES / ("%s_libretro.dll" % n)), "cores") for n in CORE_NAMES]
if FFMPEG:
    binaries.append((FFMPEG, "bin"))

a = Analysis(
    [str(REPO / "packaging" / "mangletron_main.py")],
    pathex=[str(REPO)],
    binaries=binaries,
    datas=datas,
    hiddenimports=collect_submodules("romrot"),
    excludes=["tkinter", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Mangletron XP",
    console=False,
    icon=str(REPO / "packaging" / "icon" / "icon-fullbleed-1024.png"),  # PyInstaller converts it with Pillow
)
coll = COLLECT(exe, a.binaries, a.datas, name="Mangletron XP")
