"""Locate / fetch libretro cores (arm64 macOS buildbot). Cores are cached outside the repo."""
import os
import urllib.request
import zipfile
from pathlib import Path
from .runtime import frozen, resource_root

BUILDBOT = "https://buildbot.libretro.com/nightly/apple/osx/arm64/latest/"
CORE_DIR = Path(os.environ.get("ROMROT_CORES", Path.home() / ".romrot" / "cores"))

# console -> default core (docs/RESEARCH.md)
DEFAULT_CORE = {"nes": "fceumm", "gb": "sameboy", "gbc": "sameboy", "gba": "mgba", "psx": "pcsx_rearmed",
                "md": "blastem"}
EXT_CONSOLE = {".nes": "nes", ".gb": "gb", ".gbc": "gbc", ".gba": "gba", ".exe": "psx",
               ".gen": "md", ".md": "md"}


def core_path(name):
    directory = resource_root() / "cores" if frozen() else CORE_DIR
    return directory / ("%s_libretro.dylib" % name)


def fetch_core(name):
    """Return path to the core dylib, downloading it from the libretro buildbot if absent."""
    p = core_path(name)
    if p.exists():
        return p
    if frozen():
        raise FileNotFoundError("This app is missing its %s core. Reinstall the complete app." % name)
    CORE_DIR.mkdir(parents=True, exist_ok=True)
    zpath = CORE_DIR / (p.name + ".zip")
    urllib.request.urlretrieve(BUILDBOT + p.name + ".zip", str(zpath))
    with zipfile.ZipFile(str(zpath)) as z:
        z.extract(p.name, str(CORE_DIR))
    zpath.unlink()
    return p


def core_for_rom(rom):
    return DEFAULT_CORE[EXT_CONSOLE[Path(rom).suffix.lower()]]
