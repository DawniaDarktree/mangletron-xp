#!/usr/bin/env python3
"""Prebuild NES slideshow banks; default verifies, --write refreshes assets.

The original assembly specializes on image count and on timer/button mode.
Keep those exact layouts: 45 counts, each with its original variants. Only the
two immediate timer bytes vary at runtime. zlib keeps the mostly-empty 16 KB
banks small; it is part of Python, not an additional runtime tool.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zlib


ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "romrot" / "nes"
ASSETS = ROOT / "roms" / "players" / "nes"
BASE_DELAY = 0x1234


def compile_player(count, delay, source_dir=SOURCES):
    """Original nesart compiler path, retained as an independent parity oracle."""
    bank, lo, hi = [], [], []
    for i in range(count):
        b, off = divmod(i, 3)
        addr = 0x8000 + off * 5136
        bank.append(b)
        lo.append(addr & 255)
        hi.append(addr >> 8)
    with tempfile.TemporaryDirectory(prefix="romrot-nes-player-") as td:
        inc = ["NUM_IMAGES = %d" % count, "DELAY = %d" % delay, '.segment "RODATA"']
        for name, values in (("img_bank", bank), ("img_lo", lo), ("img_hi", hi)):
            inc.append("%s: .byte %s" % (name, ", ".join(str(v) for v in values)))
        Path(td, "images.inc").write_text("\n".join(inc) + "\n")
        subprocess.run(["ca65", "-I", td, str(source_dir / "slideshow.s"),
                        "-o", str(Path(td, "s.o"))], check=True)
        subprocess.run(["ld65", "-C", str(source_dir / "slideshow.cfg"),
                        str(Path(td, "s.o")), "-o", str(Path(td, "fixed.bin"))], check=True)
        return Path(td, "fixed.bin").read_bytes()


def build():
    banks, entries = bytearray(), {}
    for count in range(1, 46):
        for timed in ((False,) if count == 1 else (False, True)):
            data = compile_player(count, BASE_DELAY if timed else 0)
            if len(data) != 16384:
                raise RuntimeError("NES fixed bank must be exactly 16 KB")
            patches = []
            if timed:
                other = compile_player(count, 0x5678)
                patches = [i for i, (a, b) in enumerate(zip(data, other)) if a != b]
                if (len(other) != len(data) or len(patches) != 2 or
                        [(data[i - 1], data[i], other[i]) for i in patches] !=
                        [(0xC9, 0x34, 0x78), (0xE9, 0x12, 0x56)]):
                    raise RuntimeError("Timer patch layout changed; review assembly before building")
            key = "%d-%s" % (count, "timed" if timed else "manual")
            entries[key] = dict(offset=len(banks), sha256=hashlib.sha256(data).hexdigest(),
                                delay_offsets=patches)
            banks.extend(data)
    packed = zlib.compress(bytes(banks), level=9)
    manifest = dict(
        schema=1, file="slideshow.bin.zlib", size=len(packed),
        sha256=hashlib.sha256(packed).hexdigest(), unpacked_size=len(banks),
        sources={name: hashlib.sha256((SOURCES / name).read_bytes()).hexdigest()
                 for name in ("slideshow.s", "slideshow.cfg")},
        tools={name: subprocess.check_output([name, "--version"], stderr=subprocess.STDOUT,
                                            text=True).strip() for name in ("ca65", "ld65")},
        base_delay=BASE_DELAY, players=entries)
    return {"slideshow.bin.zlib": packed,
            "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh checked-in player assets")
    args = parser.parse_args()
    generated = build()
    if args.write:
        ASSETS.mkdir(parents=True, exist_ok=True)
        for name, data in generated.items():
            (ASSETS / name).write_bytes(data)
        print("Wrote 89 NES player variants and source/tool manifest.")
    else:
        mismatches = [name for name, data in generated.items()
                      if not (ASSETS / name).is_file() or (ASSETS / name).read_bytes() != data]
        if mismatches:
            parser.exit(1, "NES assets differ: %s. Review tool/source changes before --write.\n" %
                        ", ".join(mismatches))
        print("All 89 NES players and their source/tool manifest reproduce byte-for-byte.")


if __name__ == "__main__":
    main()
