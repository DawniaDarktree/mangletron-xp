; ROM Workshop GBC tile-mode slideshow player. Assembled by romrot/gbctiles.py with a generated tiles.inc.
;
; Each picture ("screen", SSZ = $1900 bytes, two per 16 KB ROMX bank) is stored the way GBC games draw a background,
; in five separate structures, so a corrupted byte hits ONE of them:
;   +$000 regs (16 B)  SCX, SCY, scroll drift X/Y per VBlank, palette-rotate speed, LCDC xor (bits 3-4 only)
;   +$010 palettes     8 BG palettes x 4 colours, 15-bit (64 B)
;   +$050 tile map     32x32 tile numbers (1 KB; the picture wraps past its 20x18 visible part)
;   +$450 attributes   32x32: palette (bits 0-2), VRAM bank (bit 3: set = the OTHER picture's tiles), h/v flip (5/6)
;   +$850 tiles        256 x 2bpp 8x8 tiles (4 KB), repeated wherever the map uses them
; Two buffers: A = tiles in VRAM bank 0 + map $9800, B = tiles in VRAM bank 1 + map $9C00 (attributes in bank 1 of
; each map). The next picture is copied into the hidden buffer with VBlank-only HDMA over 6 VBlanks, then LCDC flips.
; Regs and palettes are re-read from ROM every VBlank, so live corruption shows at once. No interrupt handlers.

INCLUDE "tiles.inc"   ; NUM_SCREENS, VBLANKS, SSZ

DEF rP1   EQU $FF00
DEF rIF   EQU $FF0F
DEF rLCDC EQU $FF40
DEF rSCY  EQU $FF42
DEF rSCX  EQU $FF43
DEF rLY   EQU $FF44
DEF rKEY1 EQU $FF4D
DEF rVBK  EQU $FF4F
DEF rHDMA1 EQU $FF51
DEF rHDMA2 EQU $FF52
DEF rHDMA3 EQU $FF53
DEF rHDMA4 EQU $FF54
DEF rHDMA5 EQU $FF55
DEF rBCPS EQU $FF68
DEF rBCPD EQU $FF69
DEF rIE   EQU $FFFF

DEF LCDC_A EQU $91    ; LCD on, tiles $8000, map $9800, BG on
DEF LCDC_B EQU $99    ; same, map $9C00

SECTION "HRAM", HRAM
hCur:  ds 1           ; screen shown
hNxt:  ds 1           ; screen being loaded into the hidden buffer
hBuf:  ds 1           ; buffer shown: 0 = A, 1 = B
hStep: ds 1
hKLo:  ds 1           ; VBlanks this screen has been shown
hKHi:  ds 1
hOffX: ds 1           ; accumulated scroll drift
hOffY: ds 1
hPhLo: ds 1           ; palette-rotate phase (colour offset = phase >> 4)
hPhHi: ds 1

SECTION "WRAM", WRAM0, ALIGN[8]
wAttr: ds 1024        ; attributes staged with the buffer's VRAM bank bit applied

SECTION "Header", ROM0[$100]
    nop
    jp Start
    ds $150 - @, 0              ; rgbfix fills the header

SECTION "Main", ROM0[$150]
Start:
    di
    ld sp, $FFFE
    ld a, $30
    ldh [rP1], a
    xor a
    ldh [rIE], a
    ldh [rIF], a
    ; double speed (CGB mode only; see gbvideo.asm / )
    ldh a, [rKEY1]
    inc a
    jr z, .wv
    ld a, 1
    ldh [rKEY1], a
    stop
    nop
.wv:
    ldh a, [rLY]
    cp 144
    jr c, .wv
    xor a
    ldh [rLCDC], a              ; LCD off for setup
    ld b, 2
.clrbank:
    ld a, b
    dec a
    ldh [rVBK], a
    ld hl, $8000
.clr:
    xor a
    ld [hl+], a
    ld a, h
    cp $A0
    jr nz, .clr
    dec b
    jr nz, .clrbank
    ; first screen straight into buffer A (LCD off: HDMA works at any time)
    xor a
    ldh [hNxt], a
    ldh [hCur], a
    ld a, 1
    ldh [hBuf], a               ; "shown" = B, so the load targets A
    xor a
.first:
    push af
    call LoadChunk
    pop af
    inc a
    cp 6
    jr nz, .first
    xor a
    ldh [hBuf], a
    call BeginScreen
    call DoVBlank               ; palettes + LCDC: the LCD comes on showing A
    ld a, 1
    ldh [rIE], a                ; VBlank wakes HALT (IME stays 0: no handler)

Loop:
    xor a
    ldh [rIF], a
    halt
    nop
    call DoVBlank
IF NUM_SCREENS > 1
    ldh a, [hKHi]
    or a
    jr nz, .count
    ldh a, [hKLo]
    cp 6
    call c, LoadChunk
.count:
ENDC
    ldh a, [hKLo]
    add 1
    ldh [hKLo], a
    ldh a, [hKHi]
    adc 0
    ldh [hKHi], a
IF NUM_SCREENS > 1
    ldh a, [hKLo]
    cp LOW(VBLANKS)
    jr nz, Loop
    ldh a, [hKHi]
    cp HIGH(VBLANKS)
    jr nz, Loop
    ldh a, [hBuf]               ; the loaded buffer becomes the shown one at the next VBlank
    xor 1
    ldh [hBuf], a
    ldh a, [hNxt]
    ldh [hCur], a
    call BeginScreen
ENDC
    jr Loop

; a = screen index -> its ROMX bank mapped, h = screen base high byte, l = 0
MapScreen:
    ld b, a
    srl a
    inc a
    ld [$2000], a
    xor a
    ld [$3000], a
    ld hl, $4000
    bit 0, b
    ret z
    ld h, $40 + HIGH(SSZ)
    ret

; new screen shown: reset drift, phase and counter; pick the next screen to load
BeginScreen:
    xor a
    ldh [hOffX], a
    ldh [hOffY], a
    ldh [hPhLo], a
    ldh [hPhHi], a
    ldh [hKLo], a
    ldh [hKHi], a
    ldh a, [hCur]
    inc a
    cp NUM_SCREENS
    jr c, .ok
    xor a
.ok:
    ldh [hNxt], a
    ret

; VBlank work for the shown screen: scroll, LCDC, palettes (rotated), drift
DoVBlank:
    ldh a, [hCur]
    call MapScreen
    ld a, [hl+]                 ; SCX
    ld b, a
    ldh a, [hOffX]
    add a, b
    ldh [rSCX], a
    ld a, [hl+]                 ; SCY
    ld b, a
    ldh a, [hOffY]
    add a, b
    ldh [rSCY], a
    ld a, [hl+]                 ; drift X
    ld b, a
    ldh a, [hOffX]
    add a, b
    ldh [hOffX], a
    ld a, [hl+]                 ; drift Y
    ld b, a
    ldh a, [hOffY]
    add a, b
    ldh [hOffY], a
    ld a, [hl+]                 ; palette-rotate speed
    ld b, a
    ldh a, [hPhLo]
    add a, b
    ldh [hPhLo], a
    ldh a, [hPhHi]
    adc 0
    ldh [hPhHi], a
    ld a, [hl]                  ; LCDC xor: map select / tile addressing only
    and $18
    ld b, a
    ldh a, [hBuf]
    or a
    ld a, LCDC_A
    jr z, .la
    ld a, LCDC_B
.la:
    xor b
    ldh [rLCDC], a
    ; colour offset o = (phase >> 4) & 31
    ldh a, [hPhLo]
    swap a
    and $0F
    ld c, a
    ldh a, [hPhHi]
    swap a
    and $F0
    or c
    and 31
    ld b, a
    add a, a
    add a, $10
    ld l, a                     ; hl = palettes + 2o
    ld a, $80
    ldh [rBCPS], a
    ld a, 32
    sub b
    ld e, a
    ld c, LOW(rBCPD)
.p1:
    ld a, [hl+]
    ldh [c], a
    ld a, [hl+]
    ldh [c], a
    dec e
    jr nz, .p1
    ld l, $10
    ld a, b
    or a
    ret z
.p2:
    ld a, [hl+]
    ldh [c], a
    ld a, [hl+]
    ldh [c], a
    dec b
    jr nz, .p2
    ret

; a = step 0-5: copy 1 KB of screen hNxt into the hidden buffer (hBuf ^ 1), one step per VBlank
;   0-3 tiles, 4 tile map (then stage attributes in WRAM), 5 attributes
LoadChunk:
    ldh [hStep], a
    ldh a, [hNxt]
    call MapScreen
    ld d, h                     ; d = screen base high byte
    ldh a, [hBuf]
    xor 1
    ld b, a                     ; b = target buffer
    ldh a, [hStep]
    cp 4
    jr nc, .maps
    add a, a
    add a, a
    ld c, a                     ; step * 4 = high-byte offset of this 1 KB of tiles
    add a, $80
    ld h, a
    ld l, 0                     ; hl = $8000 + step * $400
    ld a, d
    add a, $08
    add a, c
    ld d, a
    ld e, $50                   ; de = screen + $850 + step * $400
    ld a, b
    ldh [rVBK], a               ; buffer A tiles in VRAM bank 0, B in bank 1
    ld c, 63
    jr Hdma
.maps:
    ld hl, $9800
    bit 0, b
    jr z, .mA
    ld h, $9C
.mA:
    ldh a, [hStep]
    cp 4
    jr nz, .attr
    xor a
    ldh [rVBK], a
    ld e, $50
    ld c, 63
    call Hdma
    jr StageAttrs
.attr:
    ld a, 1
    ldh [rVBK], a
    ld de, wAttr
    ld c, 63
    ; fall through

; general-purpose HDMA: de = source, hl = destination, c = 16-byte blocks - 1
Hdma:
    ld a, d
    ldh [rHDMA1], a
    ld a, e
    ldh [rHDMA2], a
    ld a, h
    ldh [rHDMA3], a
    ld a, l
    ldh [rHDMA4], a
    ld a, c
    ldh [rHDMA5], a
    ret

; d = screen base high byte (bank mapped), b = target buffer: attributes -> wAttr with bit 3 = the buffer's bank
StageAttrs:
    ld a, b
    add a, a
    add a, a
    add a, a
    ld b, a
    ld a, d
    add a, $04
    ld h, a
    ld l, $50
    ld de, wAttr
    ld c, 4
.l:
    ld a, [hl+]
    xor b
    ld [de], a
    inc e
    jr nz, .l
    inc d
    dec c
    jr nz, .l
    ret

SECTION "Info", ROM0[$3F00]
    db "RGBT"
    db NUM_SCREENS
    dw VBLANKS
    dw SSZ
