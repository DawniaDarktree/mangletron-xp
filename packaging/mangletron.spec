# PyInstaller spec for Mangletron XP.app. Run through scripts/build_app.sh, which sets the MXP_* variables.
# PyInstaller onedir + BUNDLE (see docs/APP-BUILD.md).
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

REPO = Path(os.environ["MXP_REPO"])
CORES = Path(os.environ["MXP_CORES"])
FFMPEG = os.environ.get("MXP_FFMPEG", "")
VERSION = os.environ.get("MXP_VERSION", "2.0.05")

# Libretro cores the Workbench loads (romrot/cores.py DEFAULT_CORE). Never genesis_plus_gx (non-commercial licence).
CORE_NAMES = ("fceumm", "sameboy", "mgba", "pcsx_rearmed", "blastem")

# Presets and starter carts go in through a scrubbed staging copy (no home-folder paths, no internal notes).
import sys
import tempfile
sys.path.insert(0, str(REPO / "scripts"))
from stage_bundle_data import stage  # noqa: E402

STAGE = stage(REPO, tempfile.mkdtemp(prefix="mxp-stage-"))

datas = [
    (str(REPO / "romrot" / "skins"), "romrot/skins"),
    (str(REPO / "romrot" / "assets"), "romrot/assets"),
    (str(STAGE / "presets"), "presets"),
    (str(STAGE / "roms" / "starters"), "roms/starters"),
    (str(REPO / "roms" / "players"), "roms/players"),
    (str(REPO / "docs" / "APP-CREDITS.txt"), "docs"),
    # Full licence texts + SOURCES.txt (the GPL source offer, rendered by scripts/pin_sources.py).
    (str(REPO / "packaging" / "licences"), "licences"),
]
# Mach-O files go in as binaries so PyInstaller rewrites their library paths and signs each one.
binaries = [(str(CORES / ("%s_libretro.dylib" % n)), "cores") for n in CORE_NAMES]
if FFMPEG:
    binaries.append((FFMPEG, "bin"))

a = Analysis(
    [str(REPO / "packaging" / "mangletron_main.py")],
    pathex=[str(REPO)],
    binaries=binaries,
    datas=datas,
    # Workbench modules are imported lazily (drops, MAKE FOR, HARVEST worker); collect the whole package.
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
    target_arch="arm64",
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Mangletron XP")
app = BUNDLE(
    coll,
    name="Mangletron XP.app",
    icon=str(REPO / "packaging" / "MangletronXP.icns"),
    bundle_identifier="com.dawnsoft.mangletronxp",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "Mangletron XP",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.entertainment",
    },
)
