; Mangletron XP hello-world GB ROM: tiles for "HELLO" drawn on the background.
SECTION "Header", ROM0[$100]
    nop
    jp Start
    ds $150 - @, 0          ; rgbfix fills the header

SECTION "Main", ROM0[$150]
Start:
    di
    ld sp, $FFFE
.waitvbl:
    ldh a, [$FF44]
    cp 144
    jr c, .waitvbl
    xor a
    ldh [$FF40], a          ; LCD off
    ; palette
    ld a, %11100100
    ldh [$FF47], a
    ; copy tiles to $8000
    ld hl, $8000
    ld de, Tiles
    ld bc, TilesEnd - Tiles
.copy:
    ld a, [de]
    ld [hli], a
    inc de
    dec bc
    ld a, b
    or c
    jr nz, .copy
    ; clear tilemap $9800 (1024 bytes)
    ld hl, $9800
    ld bc, 1024
.clr:
    xor a
    ld [hli], a
    dec bc
    ld a, b
    or c
    jr nz, .clr
    ; message at row 8, col 7
    ld hl, $9800 + 8*32 + 7
    ld de, Msg
    ld b, 5
.msg:
    ld a, [de]
    ld [hli], a
    inc de
    dec b
    jr nz, .msg
    ld a, %10010001         ; LCD on, BG on, tiles at $8000
    ldh [$FF40], a
.hang:
    halt
    jr .hang

Msg: db 1, 2, 3, 3, 4

Tiles:
    ds 16, 0
    ; H E L O: 2 bytes per row (plane0, plane1), both planes equal = darkest colour
MACRO Glyph
    db \1,\1, \2,\2, \3,\3, \4,\4, \5,\5, \6,\6, \7,\7, 0,0
ENDM
    Glyph $C6,$C6,$C6,$FE,$C6,$C6,$C6
    Glyph $FE,$C0,$C0,$FC,$C0,$C0,$FE
    Glyph $C0,$C0,$C0,$C0,$C0,$C0,$FE
    Glyph $7C,$C6,$C6,$C6,$C6,$C6,$7C
TilesEnd:
