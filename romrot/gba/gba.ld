/* gba-video player: code runs straight from cartridge ROM; no .data/.bss (the player keeps no globals). */
ENTRY(_start)
MEMORY { rom (rx) : ORIGIN = 0x08000000, LENGTH = 0x2000 }
SECTIONS
{
    .text : { KEEP(*(.text.start)) *(.text*) *(.rodata*) } > rom
    /DISCARD/ : { *(.ARM.attributes) *(.comment) *(.ARM.exidx*) }
}
