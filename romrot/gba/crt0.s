@ Minimal GBA start-up for the gba-video player: the 192-byte cartridge header is
@ reserved here and filled in by romrot/gbavideo.py; then set stacks and jump to main.
    .section .text.start, "ax"
    .arm
    .global _start
_start:
    b       reset
    .space  0xC0 - 4            @ header (title, game code, 0x96, complement), written by Python
reset:
    mov     r0, #0x12           @ IRQ mode stack
    msr     cpsr_c, r0
    ldr     sp, =0x03007FA0
    mov     r0, #0x1F           @ system mode stack
    msr     cpsr_c, r0
    ldr     sp, =0x03007F00
    ldr     r0, =main
    mov     lr, pc
    bx      r0
1:  b       1b
    .pool
