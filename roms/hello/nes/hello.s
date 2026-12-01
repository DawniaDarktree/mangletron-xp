; Mangletron XP hello-world NES ROM: NROM-256, CHR-ROM, prints "HELLO" on a blue backdrop.
.segment "HEADER"
    .byte "NES", $1A, 2, 1, 0, 0

.segment "CODE"
reset:
    sei
    cld
    ldx #$FF
    txs
    inx
    stx $2000
    stx $2001
:   bit $2002
    bpl :-
    ; palette
    lda #$3F
    sta $2006
    lda #$00
    sta $2006
    ldx #0
:   lda palette,x
    sta $2007
    inx
    cpx #4
    bne :-
    ; clear nametable 0 (tile 0 = blank)
    lda #$20
    sta $2006
    lda #$00
    sta $2006
    lda #0
    ldx #4
    ldy #0
:   sta $2007
    iny
    bne :-
    dex
    bne :-
    ; write HELLO at row 13, col 13
    lda #$21
    sta $2006
    lda #$AD
    sta $2006
    ldx #0
:   lda msg,x
    sta $2007
    inx
    cpx #5
    bne :-
    lda #0
    sta $2005
    sta $2005
    lda #%00001010
    sta $2001
forever:
    jmp forever

nmi:
irq:
    rti

.segment "RODATA"
palette: .byte $11, $30, $30, $30
msg:     .byte 1, 2, 3, 3, 4

.segment "VECTORS"
    .word nmi, reset, irq

.segment "CHARS"
    .res 16, 0
    ; H
    .byte $C6,$C6,$C6,$FE,$C6,$C6,$C6,$00, 0,0,0,0,0,0,0,0
    ; E
    .byte $FE,$C0,$C0,$FC,$C0,$C0,$FE,$00, 0,0,0,0,0,0,0,0
    ; L
    .byte $C0,$C0,$C0,$C0,$C0,$C0,$FE,$00, 0,0,0,0,0,0,0,0
    ; O
    .byte $7C,$C6,$C6,$C6,$C6,$C6,$7C,$00, 0,0,0,0,0,0,0,0
