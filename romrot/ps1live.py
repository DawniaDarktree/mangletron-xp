"""PS1 live corruption demo: corrupt the framebuffer the EXE re-uploads every VBlank.

    python3 -m romrot.ps1live live.exe out_dir [--frames 300] [--seed 1]

Build the EXE with `python3 roms/hello/psx/mkexe.py image.png live.exe --live`; it prints the
framebuffer's RAM offset (also parsed here from the EXE: the data sits after the code).
Writes out_dir/live.mp4 and out_dir/sheet.png. Engines act on the pcsx_rearmed core's 2 MB RAM."""
import argparse
import os
import random
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from .emu import Emu
from .frames import write_mp4

W, H, ROW = 256, 240, 512


def fb_offset(exe):
    """RAM offset of the framebuffer: it is the last 122880 bytes before the 2 KB padding of the EXE body."""
    b = Path(exe).read_bytes()
    text_addr, text_size = struct.unpack_from("<II", b, 0x18)
    # code length = body length - framebuffer (padding is added after the data, rounded up to 2 KB)
    n = W * H * 2
    for pad in range(0, 2048, 4):
        code_len = text_size - pad - n
        # the code ends with `j self; nop` : opcode 0x08 in the top 6 bits of a word, then a zero word
        if code_len > 0 and code_len % 4 == 0:
            w1, w2 = struct.unpack_from("<II", b, 0x800 + code_len - 8)
            if w1 >> 26 == 2 and w2 == 0:
                return (text_addr + code_len) & 0x1FFFFF
    raise ValueError("not a --live EXE from mkexe.py")


def bitflip(ram, off, rng, n):
    for _ in range(n):
        a = off + rng.randrange(W * H * 2)
        ram[a] ^= 1 << rng.randrange(8)


def row_smear(ram, off, rng, n):  # copy one scanline over a few below it
    for _ in range(n):
        y = rng.randrange(H - 8)
        src = ram[off + y * ROW: off + (y + 1) * ROW]
        for k in range(1, rng.randrange(2, 8)):
            ram[off + (y + k) * ROW: off + (y + k + 1) * ROW] = src


def block_swap(ram, off, rng, n):
    for _ in range(n):
        ln = rng.choice((64, 256, 1024, 4096))
        a, b = (off + rng.randrange(W * H * 2 - ln) for _ in range(2))
        ram[a:a + ln], ram[b:b + ln] = ram[b:b + ln], ram[a:a + ln]


def channel_bleed(ram, off, rng, n):  # shift 15-bit colour: rotate bits of random pixel runs
    for _ in range(n):
        a = off + rng.randrange(W * H) * 2
        for i in range(a, min(a + 2 * rng.randrange(8, 200), off + W * H * 2 - 1), 2):
            v = ram[i] | (ram[i + 1] << 8)
            v = ((v << 5) | (v >> 10)) & 0x7FFF
            ram[i], ram[i + 1] = v & 255, v >> 8


ENGINES = [("flip", bitflip, 40), ("smear", row_smear, 2), ("swap", block_swap, 3), ("bleed", channel_bleed, 3)]


def run(exe, out_dir, frames=300, seed=1, burst_every=10):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    off = fb_offset(exe)
    e = Emu(exe)
    rng = random.Random(seed)
    e.run(30)
    picked = [e.step()]
    seen = []
    for i in range(frames):
        # stage by time: each quarter of the clip adds one more engine, so it escalates from flips to full melt
        stage = 1 + i * len(ENGINES) // frames
        if i % burst_every == 0:
            ram = bytearray(e.read("ram", off, W * H * 2))
            for _, fn, n in ENGINES[:stage]:
                fn(ram, 0, rng, n)
            e.write("ram", off, bytes(ram))
        f = e.step()
        seen.append(f)
    np.save(out / "frames.npy", np.stack(seen))
    np.save(out / "clean.npy", picked[0])
    # no e.close(): pcsx_rearmed leaves the process in a state where ffmpeg/Popen.wait() stalls, so the
    # emulation runs in its own process (see render) and exits hard right after saving frames.
    sys.stdout.flush()
    os._exit(0)


def render(exe, out_dir, frames=300, seed=1):
    """Emulate in a child process, then encode the MP4 and contact sheet here."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "romrot.ps1live", "--worker", str(exe), str(out), "--frames", str(frames),
                    "--seed", str(seed)], check=True, stdin=subprocess.DEVNULL, cwd=str(Path(__file__).resolve().parent.parent))
    seen = np.load(out / "frames.npy")
    clean = np.load(out / "clean.npy")
    write_mp4(list(seen), out / "live.mp4", fps=60, scale=3)
    step = len(seen) // 8
    sheet = Image.new("RGB", (W * 3, H * 3), "black")
    for k, f in enumerate([clean] + [seen[(i + 1) * step - 1] for i in range(8)]):
        sheet.paste(Image.fromarray(f), ((k % 3) * W, (k // 3) * H))
    sheet.save(out / "sheet.png")
    (out / "frames.npy").unlink()
    (out / "clean.npy").unlink()
    return out / "live.mp4", out / "sheet.png"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("exe")
    ap.add_argument("out_dir")
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.worker:
        run(a.exe, a.out_dir, a.frames, a.seed)
    print(*render(a.exe, a.out_dir, a.frames, a.seed))


if __name__ == "__main__":
    main()
