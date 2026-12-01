; Mangletron XP GBC video player. Assembled by romrot/gbvideo.py with a generated video.inc.
;
; Every video frame is stored uncompressed in ROMX (MBC5, frames never cross a 16 KB bank):
;   [64 B BG palettes][ROWS x 32 B attribute map][tiles for VRAM bank 0][tiles for VRAM bank 1]
; Two screen buffers share VRAM: A = map $9800 + tiles $8000-$8BFF ($8000 addressing),
; B = map $9C00 + tiles $8C00-$97FF ($8800 addressing), each using both VRAM banks. The player
; copies the next frame into the hidden buffer with general-purpose HDMA, only during VBlank,
; following a schedule table that gbvideo.py splits to fit the VBlank time; then it writes the
; 8 palettes and flips LCDC in one VBlank, so the picture never tears.

INCLUDE "video.inc"   ; NUM_FRAMES, FRAMES_PER_BANK, FRAME_SIZE, FIRST_BANK, LCDC_A, LCDC_B, Schedule, MapInit

DEF rP1   EQU $FF00
DEF rIF   EQU $FF0F
DEF rLCDC EQU $FF40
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

DEF OP_DMA  EQU 0
DEF OP_WAIT EQU 1
DEF OP_SWAP EQU 2
DEF OP_END  EQU 3

SECTION "HRAM", HRAM
hBaseLo: ds 1
hBaseHi: ds 1
hBankLo: ds 1
hBankHi: ds 1
hIdx:    ds 1          ; frame number inside the current bank
hLeftLo: ds 1          ; frames left before looping
hLeftHi: ds 1
hBuf:    ds 1          ; buffer being written: 0 = A, 1 = B

SECTION "Header", ROM0[$100]
    nop
    jp Start
    ds $150 - @, 0              ; rgbfix fills the header

SECTION "Main", ROM0[$150]
Start:
    di
    ld sp, $FFFE
    ; double speed: the CPU parts of VBlank (palettes, bookkeeping) take half the time
    ld a, $30
    ldh [rP1], a
    xor a
    ldh [rIE], a
    ldh [rIF], a
    ; CGB mode only: SameBoy's boot ROM runs a colour cart in DMG mode when a button is held during its
    ; logo; there KEY1 reads $FF and STOP would wait for a button press forever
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
    ; clear VRAM in both banks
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
    ; tile maps: bank 0 = tile numbers, bank 1 = attributes (VRAM bank bit, letterbox palette 7)
    ld de, MapInit
    ld hl, $9800                ; MapInit = A map, A attrs, B map, B attrs (576 B each)
    xor a
    ldh [rVBK], a
    call CopyMap               ; A tiles
    ld a, 1
    ldh [rVBK], a
    ld hl, $9800
    call CopyMap               ; A attrs
    xor a
    ldh [rVBK], a
    ld hl, $9C00
    call CopyMap               ; B tiles
    ld a, 1
    ldh [rVBK], a
    ld hl, $9C00
    call CopyMap               ; B attrs
    ; palettes all black
    ld a, $80
    ldh [rBCPS], a
    ld b, 64
    xor a
.pal0:
    ldh [rBCPD], a
    dec b
    jr nz, .pal0
    call Rewind
    ld a, 1
    ldh [hBuf], a               ; A is shown, B is written first
    ld a, LCDC_A
    ldh [rLCDC], a
    ld a, 1
    ldh [rIE], a                ; VBlank wakes HALT (IME stays 0: no handler)

FrameLoop:
    ldh a, [hBankLo]
    ld [$2000], a
    ldh a, [hBankHi]
    ld [$3000], a
    ld hl, Schedule
.next:
    ld a, [hl+]
    cp OP_WAIT
    jp z, .wait
    cp OP_SWAP
    jp z, .swap
    cp OP_END
    jp z, .end
    ; OP_DMA: dw offset, db vbank, dw destA, dw destB, db blocks-1
    ld a, [hl+]
    ld e, a
    ld a, [hl+]
    ld d, a
    ldh a, [hBaseLo]
    add e
    ldh [rHDMA2], a
    ldh a, [hBaseHi]
    adc d
    ldh [rHDMA1], a
    ld a, [hl+]
    ldh [rVBK], a
    ldh a, [hBuf]
    or a
    jr z, .destA
    inc hl
    inc hl
    ld a, [hl+]
    ldh [rHDMA4], a
    ld a, [hl+]
    ldh [rHDMA3], a
    jr .len
.destA:
    ld a, [hl+]
    ldh [rHDMA4], a
    ld a, [hl+]
    ldh [rHDMA3], a
    inc hl
    inc hl
.len:
    ld a, [hl+]
    ldh [rHDMA5], a             ; general-purpose DMA: CPU waits until the copy is done
    jp .next
.wait:
    xor a
    ldh [rIF], a
    halt
    nop
    jp .next
.swap:
    push hl
    ldh a, [hBaseLo]
    ld l, a
    ldh a, [hBaseHi]
    ld h, a
    ld a, $80
    ldh [rBCPS], a
    ld c, LOW(rBCPD)
    REPT 64
    ld a, [hl+]
    ldh [c], a
    ENDR
    pop hl
    ldh a, [hBuf]
    or a
    ld a, LCDC_A
    jr z, .showA
    ld a, LCDC_B
.showA:
    ldh [rLCDC], a
    ldh a, [hBuf]
    xor 1
    ldh [hBuf], a
    jp .next
.end:
    ; next frame: same bank or the next one; loop the clip at the end
    ldh a, [hLeftLo]
    sub 1
    ldh [hLeftLo], a
    ldh a, [hLeftHi]
    sbc 0
    ldh [hLeftHi], a
    ld b, a
    ldh a, [hLeftLo]
    or b
    jr nz, .more
    call Rewind
    jp FrameLoop
.more:
    ldh a, [hIdx]
    inc a
    cp FRAMES_PER_BANK
    jr z, .newbank
    ldh [hIdx], a
    ldh a, [hBaseLo]
    add LOW(FRAME_SIZE)
    ldh [hBaseLo], a
    ldh a, [hBaseHi]
    adc HIGH(FRAME_SIZE)
    ldh [hBaseHi], a
    jp FrameLoop
.newbank:
    xor a
    ldh [hIdx], a
    ldh [hBaseLo], a
    ld a, $40
    ldh [hBaseHi], a
    ldh a, [hBankLo]
    add 1
    ldh [hBankLo], a
    ldh a, [hBankHi]
    adc 0
    ldh [hBankHi], a
    jp FrameLoop

Rewind:
    xor a
    ldh [hIdx], a
    ldh [hBaseLo], a
    ld a, $40
    ldh [hBaseHi], a
    ld a, LOW(FIRST_BANK)
    ldh [hBankLo], a
    ld a, HIGH(FIRST_BANK)
    ldh [hBankHi], a
    ld a, LOW(NUM_FRAMES)
    ldh [hLeftLo], a
    ld a, HIGH(NUM_FRAMES)
    ldh [hLeftHi], a
    ret

; copy 576 bytes from de to hl (LCD is off)
CopyMap:
    ld bc, 32 * 18
.c:
    ld a, [de]
    ld [hl+], a
    inc de
    dec bc
    ld a, b
    or c
    jr nz, .c
    ret
