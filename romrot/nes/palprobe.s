; Palette probe: rendering off, so the PPU shows the backdrop colour; frame k shows NES colour (k - warmup) & $3F.
; Used once to measure the emulator's RGB for all 64 NES colours (romrot.nesart.measure_palette).
.segment "HEADER"
    .byte "NES", $1A, 2, 1, 0, 0

.segment "ZEROPAGE"
count: .res 1

.segment "CODE"
reset:
    sei
    cld
    ldx #$FF
    txs
    inx
    stx $2000
    stx $2001
    stx count
:   bit $2002
    bpl :-
:   bit $2002
    bpl :-
    lda #$80
    sta $2000
forever:
    jmp forever

nmi:
    pha
    lda #$3F
    sta $2006
    lda #$00
    sta $2006
    lda count
    sta $2007
    lda #$00
    sta $2006
    sta $2006
    inc count
    pla
irq:
    rti

.segment "VECTORS"
    .word nmi, reset, irq

.segment "CHARS"
    .res 16, 0
