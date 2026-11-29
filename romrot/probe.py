"""Dump each core's memory regions and test whether writes through them change the next frame.
Each scenario runs in a fresh subprocess (cores keep global state, so one core instance per process).
Usage: python3 -m romrot.probe [core]   (prints markdown for docs/TOOLCHAIN.md)"""
import hashlib
import subprocess
import sys

from .emu import Emu, MEMDESC_CONST

GLYPH_H = bytes([0xC6, 0xC6, 0xC6, 0xFE, 0xC6, 0xC6, 0xC6, 0x00])
GLYPH_H_GB = b"".join(bytes([b, b]) for b in GLYPH_H[:7])
ROMS = {"fceumm": ("roms/hello/nes/hello.nes", 20, GLYPH_H), "sameboy": ("roms/hello/gb/hello.gb", 300, GLYPH_H_GB),
        "mgba": ("roms/hello/gba/hello.gba", 5, None)}
FF8 = b"\xFF" * 8


def scenario(core, name):
    """Run in a child process; prints a frame hash (and for 'map' the tables)."""
    rom, n, needle = ROMS[core]
    e = Emu(rom, core=core)
    if name == "reload" and needle:  # Emu.load() swaps the image on the live core
        raw = bytearray(e.rom)
        at = bytes(raw).find(needle)
        raw[at:at + len(needle)] = b"\xFF" * len(needle)
        e.load(raw)
    if name == "desc" and needle:
        for i, d in enumerate(e.memmap):
            if d["ptr"] and d["len"] >= len(needle):
                off = e.read_desc(i, 0, d["len"]).find(needle)
                if off >= 0:
                    e.write_desc(i, off, b"\xFF" * len(needle))
                    print("desc=%d flags=%s off=0x%X" % (i, "CONST" if d["flags"] & MEMDESC_CONST else "writable", off))
                    break
        else:
            print("desc=none")
    frames = e.run(n)
    if name == "vram":
        e.write("vram", 0, b"\xFF" * 64)
        frames = e.run(1)
    if name == "map":
        print("sizes=" + ", ".join("%s=%d B" % (k, s) for k, (p, s) in e.region_sizes().items() if s))
        for i, d in enumerate(e.memmap):
            print("| %d | 0x%X | 0x%X | %s | %s | %s |" % (i, d["start"], d["len"], "CONST" if d["flags"] & MEMDESC_CONST else hex(d["flags"]),
                                                          d["addrspace"] or "-", "yes" if d["ptr"] else "NULL"))
    print("hash=" + hashlib.sha1(frames[-1].tobytes()).hexdigest()[:10])
    sys.stdout.flush()
    import os
    os._exit(0)  # skip retro_deinit: some cores crash on teardown after a reload


def run(core, name):
    p = subprocess.run([sys.executable, "-m", "romrot.probe", "--child", core, name], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, universal_newlines=True)
    return [l for l in p.stdout.splitlines() if l and not l.startswith(("Output", "Rumble"))]


def main(only=None):
    for core, (rom, n, needle) in ROMS.items():
        if only and core != only:
            continue
        out = run(core, "map")
        base = out[-1]
        print("\n### %s (%s, %d frames)\n" % (core, rom, n))
        print("retro_get_memory_data: " + [l for l in out if l.startswith("sizes=")][0][6:])
        print("\n| # | start | len | flags | addrspace | ptr |\n|---|---|---|---|---|---|")
        print("\n".join(l for l in out if l.startswith("| ")))
        print("\ndeterministic across fresh runs: %s" % (run(core, "plain")[-1] == base))
        if needle:
            d = run(core, "desc")
            print("ROM/CHR glyph write via descriptor (%s): next frames change = %s" % (d[0] if len(d) > 1 else "no descriptor holds it", len(d) > 1 and d[-1] != base))
            print("patched image + reload: next frames change = %s" % (run(core, "reload")[-1] != base))
        v = run(core, "vram")
        print("VRAM write via retro_get_memory_data: %s" % ("not exposed" if not v else "next frame changes = %s" % (v[-1] != base)))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        scenario(sys.argv[2], sys.argv[3])
    main(sys.argv[1] if len(sys.argv) > 1 else None)
