#!/usr/bin/env python3
"""Reproduce GBC player templates; --write explicitly refreshes checked-in assets.

Only this developer tool invokes RGBDS. The compiler functions retain the old
generated includes as an independent oracle for cartridge parity tests.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from romrot.gbvideo import BANK, OP_DMA, frame_size, map_init, schedule

SOURCES = ROOT / "romrot" / "gb"
ASSETS = ROOT / "roms" / "players" / "gbc"


def assemble(source, include, text, title, map_bytes=None):
    with tempfile.TemporaryDirectory(prefix="romrot-gbc-player-") as td:
        td = Path(td)
        (td / include).write_text(text)
        if map_bytes is not None:
            (td / "map.bin").write_bytes(map_bytes)
        subprocess.run(["rgbasm", "-I", str(td), "-o", str(td / "p.o"),
                        str(SOURCES / source)], check=True)
        subprocess.run(["rgblink", "-n", str(td / "p.sym"), "-o", str(td / "p.gbc"),
                        str(td / "p.o")], check=True)
        subprocess.run(["rgbfix", "-v", "-C", "-m", "0x19", "-k", "RW", "-l", "0x33",
                        "-t", title[:11], str(td / "p.gbc")], check=True,
                       stdout=subprocess.DEVNULL)
        symbols = {}
        for line in (td / "p.sym").read_text().splitlines():
            if line and not line.startswith(";"):
                address, name = line.split()
                if address.startswith("00:"):
                    symbols[name] = int(address[3:], 16)
        return (td / "p.gbc").read_bytes()[:BANK], symbols


def compile_video(count, rows, vblanks, title="ROMROT VIDEO", overrides=None, extra_waits=0):
    fsz = frame_size(rows)
    defs = dict(NUM_FRAMES=count, FRAMES_PER_BANK=BANK // fsz, FRAME_SIZE=fsz,
                FIRST_BANK=1, LCDC_A=0x91, LCDC_B=0x89)
    defs.update(overrides or {})
    lines = ["DEF %s EQU %d" % pair for pair in defs.items()]
    lines += ['SECTION "VideoData", ROM0', "Schedule:"]
    for op in schedule(rows, vblanks):
        if op[0] == OP_DMA:
            _, off, vbk, da, db, k = op
            lines.append("    db 0\n    dw $%04X\n    db %d\n    dw $%04X, $%04X\n    db %d" %
                         (off, vbk, da, db, k - 1))
        else:
            lines.append("    db %d" % op[0])
    lines += ["    ds %d, 1" % extra_waits, 'MapInit: INCBIN "map.bin"']
    return assemble("gbvideo.asm", "video.inc", "\n".join(lines) + "\n", title, map_init(rows))


def compile_tiles(count, vblanks, title="ROMROT TILE"):
    inc = "DEF NUM_SCREENS EQU %d\nDEF VBLANKS EQU %d\nDEF SSZ EQU $1900\n" % (count, vblanks)
    return assemble("tiles.asm", "tiles.inc", inc, title)[0]


def patches(base, other, old, new, widths, ranges):
    """Locate operands by controlled compiler differences, not byte searches."""
    positions = [i for start, end in ranges for i in range(start, end) if base[i] != other[i]]
    result = []
    for shift, expected_count in widths:
        found = [i for i in positions if base[i] == (old >> shift) & 255 and
                 other[i] == (new >> shift) & 255]
        if len(found) != expected_count:
            raise RuntimeError("GBC operand layout changed; review the player assembly")
        result.extend(dict(offset=i, shift=shift, original=base[i]) for i in found)
    if len({p["offset"] for p in result}) != len(positions):
        raise RuntimeError("Unexpected GBC compiler differences")
    return result


def build():
    banks, entries = bytearray(), {}
    base, symbols = compile_video(0x1234, 18, 4)
    start, map_at = symbols["Schedule"], symbols["MapInit"]
    if not 0x150 < start < map_at < BANK - 2304:
        raise RuntimeError("Unexpected GBC video data placement")
    fields = {}
    for name, constant, old, new, widths in (
            ("count", "NUM_FRAMES", 0x1234, 0x5678, [(0, 1), (8, 1)]),
            ("frame_size", "FRAME_SIZE", frame_size(18), 0x5678, [(0, 1), (8, 1)]),
            ("per_bank", "FRAMES_PER_BANK", BANK // frame_size(18), 0x37, [(0, 1)])):
        other, _ = compile_video(0x1234, 18, 4, overrides={constant: new})
        fields[name] = patches(base, other, old, new, widths, [(0x150, start)])
    other, relocated = compile_video(0x1234, 18, 4, extra_waits=0x111)
    if relocated["Schedule"] != start or relocated["MapInit"] != map_at + 0x111:
        raise RuntimeError("Unexpected GBC data relocation")
    fields["map_at"] = patches(base, other, map_at, map_at + 0x111,
                               [(0, 1), (8, 1)], [(0x150, start)])
    # The runtime regenerates only these data tables; machine code is untouched.
    template = bytearray(base)
    template[start:] = bytes(BANK - start)
    entries["video"] = dict(offset=0, sha256=hashlib.sha256(template).hexdigest(),
                            data_at=start, patches=fields)
    banks.extend(template)
    for key, count in (("tiles-single", 1), ("tiles-multi", 0x23)):
        base = compile_tiles(count, 0x1234)
        ranges = [(0x150, BANK)]
        fields = {"delay": patches(base, compile_tiles(count, 0x5678), 0x1234, 0x5678,
                                   [(0, 1 if count == 1 else 2), (8, 1 if count == 1 else 2)], ranges)}
        if count > 1:
            fields["count"] = patches(base, compile_tiles(0x67, 0x1234), count, 0x67, [(0, 2)], ranges)
        entries[key] = dict(offset=len(banks), sha256=hashlib.sha256(base).hexdigest(), patches=fields)
        banks.extend(base)
    if len(banks) != 3 * BANK:
        raise RuntimeError("GBC templates must be exactly three 16 KB banks")
    packed = zlib.compress(bytes(banks), 9)
    manifest = dict(schema=1, file="players.bin.zlib", size=len(packed),
                    sha256=hashlib.sha256(packed).hexdigest(), unpacked_size=len(banks),
                    sources={name: hashlib.sha256((SOURCES / name).read_bytes()).hexdigest()
                             for name in ("gbvideo.asm", "tiles.asm")},
                    tools={name: subprocess.check_output([name, "--version"], text=True).strip()
                           for name in ("rgbasm", "rgblink", "rgbfix")}, players=entries)
    return {"players.bin.zlib": packed, "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    generated = build()
    if args.write:
        ASSETS.mkdir(parents=True, exist_ok=True)
        for name, data in generated.items():
            (ASSETS / name).write_bytes(data)
        print("Wrote three GBC templates and source/tool/operand manifest.")
    else:
        mismatches = [name for name, data in generated.items()
                      if not (ASSETS / name).is_file() or (ASSETS / name).read_bytes() != data]
        if mismatches:
            parser.exit(1, "GBC assets differ: %s; review source/tools before --write.\n" % ", ".join(mismatches))
        print("All GBC templates and their manifest reproduce byte-for-byte.")


if __name__ == "__main__":
    main()
