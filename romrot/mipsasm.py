"""A very small MIPS I assembler (little-endian R3000, PS1) with labels, enough to hand-write players.

    a = Asm(0x80010000)
    a.li(T0, 0x1F801000)
    a.label("spin"); a.lw(T1, 0x70, T0); a.nop(); a.beq(T1, ZERO, "spin"); a.nop()
    a.la(A0, "table")            # address of a label that is defined later (code or data)
    a.label("table"); a.words([1, 2, 3]); a.data(b"...")
    blob = a.assemble()          # bytes; a.addr("table") gives the absolute address

Nothing is automatic: branch delay slots and load delays are written out by hand, as on the real CPU.
Labels may be used before they are defined; they are resolved in assemble(). Also carries the PS1's
coprocessor 2 (GTE) moves so a player can use the real geometry engine.
"""
import struct

ZERO, AT, V0, V1, A0, A1, A2, A3 = range(8)
T0, T1, T2, T3, T4, T5, T6, T7 = range(8, 16)
S0, S1, S2, S3, S4, S5, S6, S7 = range(16, 24)
T8, T9, K0, K1, GP, SP, FP, RA = range(24, 32)


class Asm:
    def __init__(self, base):
        self.base = base
        self.items = []     # ("w", int) | ("br", op, rs, rt, label) | ("j", op, label) | ("hi"/"lo", r, label) | ("raw", bytes)
        self.size = 0
        self.labels = {}

    # -- layout
    def label(self, name):
        if name in self.labels:
            raise ValueError("label %r defined twice" % name)
        self.labels[name] = self.base + self.size

    def addr(self, name):
        return self.labels[name]

    def _w(self, item):
        if self.size % 4:
            raise ValueError("code must be word aligned (call align() after data)")
        self.items.append(item)
        self.size += 4

    def word(self, v):
        self._w(("w", v & 0xFFFFFFFF))

    def words(self, vs):
        for v in vs:
            self.word(v)

    def data(self, b):
        self.items.append(("raw", bytes(b)))
        self.size += len(b)

    def align(self, n=4):
        self.data(b"\0" * (-self.size % n))

    # -- instructions
    def _i(self, op, rs, rt, imm):
        self.word((op << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF))

    def _r(self, rs, rt, rd, sh, fn):
        self.word((rs << 21) | (rt << 16) | (rd << 11) | (sh << 6) | fn)

    def nop(self): self.word(0)
    def lui(self, rt, imm): self._i(0x0F, 0, rt, imm)
    def ori(self, rt, rs, imm): self._i(0x0D, rs, rt, imm)
    def andi(self, rt, rs, imm): self._i(0x0C, rs, rt, imm)
    def addiu(self, rt, rs, imm): self._i(0x09, rs, rt, imm)
    def lw(self, rt, off, rs): self._i(0x23, rs, rt, off)
    def sw(self, rt, off, rs): self._i(0x2B, rs, rt, off)
    def lhu(self, rt, off, rs): self._i(0x25, rs, rt, off)
    def lbu(self, rt, off, rs): self._i(0x24, rs, rt, off)
    def sll(self, rd, rt, sh): self._r(0, rt, rd, sh, 0x00)
    def srl(self, rd, rt, sh): self._r(0, rt, rd, sh, 0x02)
    def addu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x21)
    def subu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x23)
    def or_(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x25)
    def and_(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x24)
    def sltu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x2B)
    def move(self, rd, rs): self.addu(rd, rs, ZERO)

    def li(self, r, v):
        """Always two words (lui + ori), so code size never depends on the value."""
        v &= 0xFFFFFFFF
        self.lui(r, v >> 16)
        self.ori(r, r, v & 0xFFFF)

    def la(self, r, label):
        self._w(("hi", r, label))
        self._w(("lo", r, label))

    def beq(self, rs, rt, label): self._w(("br", 0x04, rs, rt, label))
    def bne(self, rs, rt, label): self._w(("br", 0x05, rs, rt, label))
    def j(self, label): self._w(("j", 0x02, label))

    # -- coprocessor 0 (status register) and coprocessor 2 (the PS1 geometry engine)
    def mfc0(self, rt, rd): self.word(0x40000000 | (rt << 16) | (rd << 11))
    def mtc0(self, rt, rd): self.word(0x40800000 | (rt << 16) | (rd << 11))
    def mtc2(self, rt, rd): self.word(0x48800000 | (rt << 16) | (rd << 11))   # GTE data register
    def ctc2(self, rt, rd): self.word(0x48C00000 | (rt << 16) | (rd << 11))   # GTE control register
    def mfc2(self, rt, rd): self.word(0x48000000 | (rt << 16) | (rd << 11))
    def lwc2(self, rd, off, rs): self._i(0x32, rs, rd, off)                   # memory -> GTE data register
    def swc2(self, rd, off, rs): self._i(0x3A, rs, rd, off)                   # GTE data register -> memory
    def cop2(self, cmd): self.word(0x4A000000 | (cmd & 0x1FFFFFF))

    # -- output
    def assemble(self):
        out = bytearray()
        for it in self.items:
            pc = self.base + len(out)
            k = it[0]
            if k == "raw":
                out += it[1]
                continue
            if k == "w":
                w = it[1]
            elif k == "br":
                off = (self._need(it[4]) - (pc + 4)) >> 2
                if not -32768 <= off < 32768:
                    raise ValueError("branch to %r is out of range" % it[4])
                w = (it[1] << 26) | (it[2] << 21) | (it[3] << 16) | (off & 0xFFFF)
            elif k == "j":
                w = (it[1] << 26) | ((self._need(it[2]) >> 2) & 0x3FFFFFF)
            elif k == "hi":
                w = (0x0F << 26) | (it[1] << 16) | (self._need(it[2]) >> 16)
            else:  # lo
                w = (0x0D << 26) | (it[1] << 21) | (it[1] << 16) | (self._need(it[2]) & 0xFFFF)
            out += struct.pack("<I", w)
        return bytes(out)

    def _need(self, name):
        if name not in self.labels:
            raise ValueError("undefined label %r" % name)
        return self.labels[name]
