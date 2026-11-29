"""PS1 slideshow EXE: a folder of the images -> one PS-X EXE that cycles through them.

    python3 -m romrot ps1-slideshow <folder-or-image> --out show.exe [--seconds 3] [--preview dir]

Every image is stored as a 256x240 15-bit framebuffer in the EXE (120 KB each); the whole EXE is loaded
into the PS1's 2 MB RAM, so the cap is 14 images. Images are centre-cropped to fill the screen. The EXE waits
for VBlanks (60 per second) between slides, so it also works with `romrot live` / RAM corruption.
CD-sector streaming (mkpsxiso) would lift the cap; see docs/BIG-CONSOLES.md."""
import os
import json
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

W, H = 256, 240
FB = W * H * 2
MAX_SLIDES = 14
BASE = 0x80010000
EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


def list_images(src):
    p = Path(src)
    if p.is_file():
        return [p]
    if not p.is_dir():
        raise ValueError("no such file or folder: %s" % src)
    files = sorted(f for f in p.iterdir() if f.suffix.lower() in EXTS and not f.name.startswith("."))
    if not files:
        raise ValueError("no images found in %s" % src)
    return files


def to_fb(path):
    im = ImageOps.fit(Image.open(path).convert("RGB"), (W, H), Image.LANCZOS)
    a = np.asarray(im, dtype=np.uint16)
    px = (a[..., 0] >> 3) | ((a[..., 1] >> 3) << 5) | ((a[..., 2] >> 3) << 10)
    return px.astype("<u2").tobytes()


def lui(rt, i): return (0x0F << 26) | (rt << 16) | (i & 0xFFFF)
def ori(rt, rs, i): return (0x0D << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def addiu(rt, rs, i): return (0x09 << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def andi(rt, rs, i): return (0x0C << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def lw(rt, off, rs): return (0x23 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def sw(rt, off, rs): return (0x2B << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def bne(rs, rt, off): return (0x05 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def beq(rs, rt, off): return (0x04 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def j(addr): return (0x02 << 26) | ((addr >> 2) & 0x3FFFFFF)


T0, T1, T2, T3, A0, A1, V0 = 8, 9, 10, 11, 4, 5, 2


def build_exe(fbs, hold_frames):
    """fbs: list of 122880-byte framebuffers. Returns (exe bytes, [RAM offset of each framebuffer])."""
    if not 1 <= len(fbs) <= MAX_SLIDES:
        raise ValueError("a PS1 slideshow holds 1-%d images (2 MB RAM), got %d" % (MAX_SLIDES, len(fbs)))
    code = []

    def li32(r, v): code.extend([lui(r, v >> 16), ori(r, r, v & 0xFFFF)])
    li32(T0, 0x1F801000)
    for cmd in (0x00000000, 0x08000000, 0x06C60260, 0x07040010, 0x05000000, 0x03000000):
        li32(T1, cmd); code.append(sw(T1, 0x814, T0))
    top = len(code)
    fixups = []
    for _ in fbs:
        for w in (0xA0000000, 0x00000000, (H << 16) | W):
            li32(T1, w); code.append(sw(T1, 0x810, T0))
        fixups.append(len(code)); li32(A0, 0)
        li32(A1, FB // 4)
        loop = len(code)
        code += [lw(V0, 0, A0), sw(V0, 0x810, T0), addiu(A0, A0, 4), addiu(A1, A1, -1)]
        code += [bne(A1, 0, loop - (len(code) + 1)), 0]
        li32(T3, hold_frames)
        wait = len(code)  # one VBlank: poll I_STAT bit 0, ack, count down
        code += [lw(T2, 0x070, T0), 0, andi(T2, T2, 1)]
        code += [beq(T2, 0, wait - (len(code) + 1)), 0]
        code += [sw(0, 0x070, T0), addiu(T3, T3, -1)]
        code += [bne(T3, 0, wait - (len(code) + 1)), 0]
    code += [j(BASE + top * 4), 0]
    addrs = [BASE + len(code) * 4 + k * FB for k in range(len(fbs))]
    for at, a in zip(fixups, addrs):
        code[at], code[at + 1] = lui(A0, a >> 16), ori(A0, A0, a & 0xFFFF)
    body = struct.pack("<%dI" % len(code), *code) + b"".join(fbs)
    body += b"\0" * (-len(body) % 2048)
    hdr = (b"PS-X EXE" + b"\0" * 8 + struct.pack("<IIIIIIIIII", BASE, 0, BASE, len(body), 0, 0, 0, 0, 0x801FFFF0, 0)).ljust(0x800, b"\0")
    return hdr + body, [a & 0x1FFFFF for a in addrs]


def write_map(out, exe, offs, n, seconds):
    """<out>.map.json: the player and the slides as named parts (file offsets), slides also as RAM offsets."""
    fo = [o - 0x10000 + 0x800 for o in offs]  # file offset = RAM offset - load address + header
    Path(str(out) + ".map.json").write_text(json.dumps({
        "kind": "ps1-slideshow", "console": "ps1", "slides": n, "seconds": seconds, "framebuffer_ram": offs,
        "regions": {"code": {"offset": 0x800, "length": fo[0] - 0x800, "unit": 4, "what": "the little player: GPU commands and a copy loop per slide"},
                    "slides": {"ranges": [[f, f + FB] for f in fo], "unit": 2, "what": "one 15-bit-colour framebuffer picture per slide"}},
        "ram_regions": {"slides": [offs[0], offs[-1] + FB]}}, indent=1) + "\n")


def make_slideshow(src, out, seconds=3.0, log=print):
    files = list_images(src)
    if len(files) > MAX_SLIDES:
        log("%d images found; using the first %d (2 MB RAM limit)" % (len(files), MAX_SLIDES))
        files = files[:MAX_SLIDES]
    exe, offs = build_exe([to_fb(f) for f in files], max(1, round(seconds * 60)))
    Path(out).write_bytes(exe)
    write_map(out, exe, offs, len(files), seconds)
    log("%s: %d slides, %.1f s each, %d KB; framebuffers at RAM offsets %s"
        % (out, len(files), seconds, len(exe) // 1024, " ".join("0x%X" % o for o in offs)))
    return files, offs


def _worker(exe, out_dir, n, hold):
    from .emu import Emu
    e = Emu(exe)
    e.run(30)
    frames = [e.step().copy() for _ in range(n * hold + 20)]
    np.save(Path(out_dir) / "frames.npy", np.stack(frames))
    sys.stdout.flush()
    os._exit(0)  # pcsx_rearmed stalls the process on close (see ps1live)


def preview(exe, out_dir, n, seconds):
    """Run the EXE in pcsx_rearmed; write show.mp4 and sheet.png (one frame mid-way through each slide)."""
    from .frames import write_mp4
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    hold = max(1, round(seconds * 60))
    subprocess.run([sys.executable, "-m", "romrot.ps1show", "--worker", str(exe), str(out), str(n), str(hold)],
                   check=True, stdin=subprocess.DEVNULL, cwd=str(Path(__file__).resolve().parent.parent))
    fr = np.load(out / "frames.npy")
    (out / "frames.npy").unlink()
    write_mp4(list(fr), out / "show.mp4", fps=60, scale=3)
    cols = min(n, 4)
    sheet = Image.new("RGB", (W * cols, H * ((n + cols - 1) // cols)), "black")
    for k in range(n):
        sheet.paste(Image.fromarray(fr[min(len(fr) - 1, 20 + k * hold + hold // 2)]), ((k % cols) * W, (k // cols) * H))
    sheet.save(out / "sheet.png")
    return out / "show.mp4", out / "sheet.png"


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--worker":
    _worker(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]))
