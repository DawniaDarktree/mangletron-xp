; Mangletron XP save cart (NROM-256 + 8 KB CHR-RAM + 8 KB battery-backed PRG-RAM at $6000)..
; The picture lives in the battery save, not in the ROM: on power-up the cart checks the save for its
; signature; if it is missing (a blank or wiped save) it writes the factory picture from PRG into the save
; first, like a game creating a new save file. Then it draws whatever the save holds, so scribbling on the
; .sav file makes the cart draw the damage itself. Start re-reads the save (for live writes into save RAM).
; Save layout: $6000 4096 B tiles, $7000 960 B nametable + 64 B attributes, $7400 16 B palette,
; $7FF8 8 B signature "ROMWSAV1".
.segment "ZEROPAGE"
src:     .res 2
dst:     .res 2
pad:     .res 1
padold:  .res 1
frames:  .res 1

.segment "ART"
factory: .incbin "art.bin"

.segment "CODE"
reset:
    sei
    cld
    ldx #$40
    stx $4017
    ldx #$FF
    txs
    inx
    stx $2000
    stx $2001
    stx $4010
    stx padold
:   bit $2002
    bpl :-
:   bit $2002
    bpl :-
    ldx #7                  ; does the save carry our signature?
:   lda $7FF8,x
    cmp signature,x
    bne new_save
    dex
    bpl :-
    jmp have_save
new_save:                   ; factory picture -> save RAM (21 pages = 5376 B, covers the 5136 B picture)
    lda #<factory
    sta src
    lda #>factory
    sta src+1
    lda #$00
    sta dst
    lda #$60
    sta dst+1
    ldx #21
    ldy #0
:   lda (src),y
    sta (dst),y
    iny
    bne :-
    inc src+1
    inc dst+1
    dex
    bne :-
    ldx #7
:   lda signature,x
    sta $7FF8,x
    dex
    bpl :-
have_save:
    lda #$80                ; NMI on, nametable $2000, background tiles at $0000
    sta $2000
    jsr draw_save

main:
    jsr wait_nmi
    jsr read_pad
    lda pad
    eor padold
    and pad
    tax
    lda pad
    sta padold
    txa
    and #$10                ; Start: draw the save again
    beq main
    jsr draw_save
    jmp main

; copy the save's tiles, nametable + attributes and palette into the PPU
draw_save:
    jsr wait_nmi
    lda #0
    sta $2001
    sta src
    lda #$60
    sta src+1
    bit $2002
    lda #$00
    sta $2006
    sta $2006
    ldx #16                 ; 4096 B of tiles -> $0000
    jsr copy_pages
    lda #$20
    sta $2006
    lda #$00
    sta $2006
    ldx #4                  ; 960 B nametable + 64 B attributes -> $2000
    jsr copy_pages
    lda #$3F
    sta $2006
    lda #$00
    sta $2006
    ldy #0
:   lda (src),y
    sta $2007
    iny
    cpy #16
    bne :-
    jsr wait_nmi
    bit $2002
    lda #0
    sta $2005
    sta $2005
    lda #$80
    sta $2000
    lda #%00001010          ; background on, including the left 8 pixels
    sta $2001
    rts

copy_pages:                 ; X pages from (src) to $2007; leaves src after them
    ldy #0
:   lda (src),y
    sta $2007
    iny
    bne :-
    inc src+1
    dex
    bne :-
    rts

wait_nmi:
    lda frames
:   cmp frames
    beq :-
    rts

read_pad:                   ; pad bits: A B Select Start Up Down Left Right (bit 7 .. bit 0)
    lda #1
    sta $4016
    lda #0
    sta $4016
    ldx #8
:   lda $4016
    lsr a
    rol pad
    dex
    bne :-
    rts

nmi:
    inc frames
irq:
    rti

.segment "RODATA"
signature: .byte "ROMWSAV1"

.segment "VECTORS"
    .word nmi, reset, irq
