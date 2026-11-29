#!/usr/bin/env python3
"""Hand-assembled tiny GBA ROM (no toolchain needed): mode 3, fills the screen with a colour ramp.
Proves the mgba core path until arm-none-eabi-gcc is wired in. Usage: python3 build.py"""
import struct
from pathlib import Path

code = [
    0xE3A00404,  # mov r0,#0x04000000
    0xE3A01B01,  # mov r1,#0x400
    0xE3811003,  # orr r1,r1,#3        ; DISPCNT = mode 3 + BG2
    0xE5801000,  # str r1,[r0]
    0xE3A02406,  # mov r2,#0x06000000  ; VRAM
    0xE3A03000,  # mov r3,#0
    0xE3A04C96,  # mov r4,#0x9600      ; 240*160 pixels
    0xE0C230B2,  # loop: strh r3,[r2],#2
    0xE2833001,  # add r3,r3,#1
    0xE2544001,  # subs r4,r4,#1
    0x1AFFFFFB,  # bne loop
    0xEAFFFFFE,  # b .
]
rom = bytearray(0x400)
struct.pack_into("<I", rom, 0, 0xEA00002E)  # b 0xC0
rom[0xA0:0xAC] = b"HELLOGBA\0\0\0\0"
rom[0xAC:0xB0] = b"HELO"
rom[0xB2] = 0x96
struct.pack_into("<%dI" % len(code), rom, 0xC0, *code)
rom[0xBD] = (-(sum(rom[0xA0:0xBD]) + 0x19)) & 0xFF
Path(__file__).with_name("hello.gba").write_bytes(rom)
