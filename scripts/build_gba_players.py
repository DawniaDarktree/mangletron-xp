#!/usr/bin/env python3
"""Build our two GBA players. Default: verify; --write explicitly refreshes assets.

Only Python's standard library and ARM GCC/binutils are required. Intermediate
ELF files live in TemporaryDirectory (respects TMPDIR) and are always removed.
No host binaries, libraries, commercial ROMs or BIOS are copied into the assets.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "romrot" / "gba"
ASSETS = ROOT / "roms" / "players" / "gba"
PLAYERS = {"player.c": "video.bin", "tiles.c": "tiles.bin", "synesthesia.c": "synesthesia.bin"}
FLAGS = ["-mcpu=arm7tdmi", "-marm", "-O2", "-ffreestanding", "-nostdlib", "-fno-builtin",
         "-fno-tree-loop-distribute-patterns", "-Wall", "-Werror"]


def compile_player(source, source_dir=SOURCES):
    """The pre-compiler command, retained as the independent build oracle."""
    if source not in PLAYERS:
        raise ValueError("unknown GBA player: %s" % source)
    with tempfile.TemporaryDirectory(prefix="romrot-gba-player-") as td:
        elf, binary = Path(td) / "p.elf", Path(td) / "p.bin"
        subprocess.run(["arm-none-eabi-gcc", *FLAGS, "-T", str(source_dir / "gba.ld"),
                        "-o", str(elf), str(source_dir / "crt0.s"), str(source_dir / source)], check=True)
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf), str(binary)], check=True)
        data = binary.read_bytes()
    if not 0 < len(data) <= 0x2000:
        raise RuntimeError("player must fit the reserved 8 KB")
    return data


def build():
    binaries = {name: compile_player(source) for source, name in PLAYERS.items()}
    manifest = {
        "schema": 1,
        "sources": {name: hashlib.sha256((SOURCES / name).read_bytes()).hexdigest()
                    for name in ("crt0.s", "gba.ld", *PLAYERS)},
        "tools": {name: subprocess.check_output([name, "--version"], text=True).splitlines()[0]
                  for name in ("arm-none-eabi-gcc", "arm-none-eabi-objcopy")},
        "flags": FLAGS,
        "players": {source: {"file": name, "size": len(binaries[name]),
                             "sha256": hashlib.sha256(binaries[name]).hexdigest()}
                    for source, name in PLAYERS.items()},
    }
    return {**binaries, "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh checked-in player assets")
    args = parser.parse_args()
    generated = build()
    if args.write:
        ASSETS.mkdir(parents=True, exist_ok=True)
        for name, data in generated.items():
            (ASSETS / name).write_bytes(data)
        print("Wrote GBA player assets and source/tool manifest.")
    else:
        mismatches = [name for name, data in generated.items()
                      if not (ASSETS / name).is_file() or (ASSETS / name).read_bytes() != data]
        if mismatches:
            parser.exit(1, "GBA assets differ: %s. Review tool/source changes before --write.\n" % ", ".join(mismatches))
        print("Both GBA players and their source/tool manifest reproduce byte-for-byte.")


if __name__ == "__main__":
    main()
