import struct, sys
from PIL import Image
src, out = sys.argv[1], sys.argv[2]
LIVE = "--live" in sys.argv  # re-upload the RAM framebuffer to VRAM every VBlank, so RAM corruption shows
im = Image.open(src).convert("RGB").resize((256, 240))
px = []
for r, g, b in im.getdata():
    px.append((r >> 3) | ((g >> 3) << 5) | ((b >> 3) << 10))
data = struct.pack("<%dH" % len(px), *px)
BASE = 0x80010000
def lui(rt, i): return (0x0F << 26) | (rt << 16) | (i & 0xFFFF)
def ori(rt, rs, i): return (0x0D << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def addiu(rt, rs, i): return (0x09 << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def lw(rt, off, rs): return (0x23 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def sw(rt, off, rs): return (0x2B << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def bne(rs, rt, off): return (0x05 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
def j(addr): return (0x02 << 26) | ((addr >> 2) & 0x3FFFFFF)
T0, T1, A0, A1, V0 = 8, 9, 4, 5, 2
code = []
def li32(r, v): code.extend([lui(r, v >> 16), ori(r, r, v & 0xFFFF)])
li32(T0, 0x1F801000)
for cmd in (0x00000000, 0x08000000, 0x06C60260, 0x07040010, 0x05000000, 0x03000000):
    li32(T1, cmd); code.append(sw(T1, 0x814, T0))
for w in (0xA0000000, 0x00000000, (240 << 16) | 256):
    li32(T1, w); code.append(sw(T1, 0x810, T0))
DATA_AT = 0  # patched below
def andi(rt, rs, i): return (0x0C << 26) | (rs << 21) | (rt << 16) | (i & 0xFFFF)
def beq(rs, rt, off): return (0x04 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
T2 = 10
if LIVE:
    top = len(code)  # frame loop: wait for VBlank (I_STAT bit0), ack it, then redo GP0 0xA0 upload from RAM
    wait = len(code)
    code += [lw(T2, 0x070, T0), 0, andi(T2, T2, 1)]
    code += [beq(T2, 0, wait - (len(code) + 1)), 0]
    code += [sw(0, 0x070, T0)]  # I_STAT = 0 acks all pending IRQs
    for w in (0xA0000000, 0x00000000, (240 << 16) | 256):
        li32(T1, w); code.append(sw(T1, 0x810, T0))
li_a0_idx = len(code); li32(A0, 0)
li32(A1, len(data) // 4)
loop = len(code)
code += [lw(V0, 0, A0), sw(V0, 0x810, T0), addiu(A0, A0, 4), addiu(A1, A1, -1)]
code.append(bne(A1, 0, loop - (len(code) + 1))); code.append(0)
if LIVE:
    code += [j(BASE + top * 4), 0]
else:
    endp = len(code); code += [j(BASE + endp * 4), 0]
data_addr = BASE + len(code) * 4
code[li_a0_idx] = lui(A0, data_addr >> 16); code[li_a0_idx + 1] = ori(A0, A0, data_addr & 0xFFFF)
body = struct.pack("<%dI" % len(code), *code) + data
body += b"\0" * (-len(body) % 2048)
hdr = b"PS-X EXE" + b"\0" * 8 + struct.pack("<IIIIIIIIII", BASE, 0, BASE, len(body), 0, 0, 0, 0, 0x801FFFF0, 0)
hdr = hdr.ljust(0x800, b"\0")
open(out, "wb").write(hdr + body)
if LIVE:  # where the framebuffer sits in the 2 MB main RAM (the pcsx_rearmed core's RAM region)
    print("framebuffer RAM offset 0x%X, %d bytes" % (data_addr & 0x1FFFFF, len(data)))
