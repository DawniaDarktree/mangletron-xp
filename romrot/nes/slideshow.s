; Mangletron XP art slideshow (UNROM / mapper 2, CHR-RAM). This is the fixed 16 KB bank at $C000.
; romrot.nesart writes images.inc (NUM_IMAGES, DELAY, img_bank/img_lo/img_hi) and puts the image data
; in the switchable banks: per image 4096 B tiles, 960 B nametable, 64 B attributes, 16 B palette.
; A / Start / Right = next image, B / Left = previous, and every DELAY frames it advances (0 = buttons only).
; Loading turns rendering off for ~2 frames (black flash) while 5 KB goes into the PPU.
.include "images.inc"

.segment "ZEROPAGE"
ptr:     .res 2
cur:     .res 1
timer:   .res 2
pad:     .res 1
padold:  .res 1
newpad:  .res 1
frames:  .res 1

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
    stx cur
    stx padold
:   bit $2002
    bpl :-
:   bit $2002
    bpl :-
    lda #$80                ; NMI on, nametable $2000, background tiles at $0000
    sta $2000
    jsr load_image

main:
    jsr wait_nmi
    jsr read_pad
    lda pad
    eor padold
    and pad
    sta newpad
    lda pad
    sta padold
.if NUM_IMAGES > 1
    lda newpad
    and #$91                ; A, Start, Right
    bne next
    lda newpad
    and #$42                ; B, Left
    bne prev
.if DELAY > 0
    inc timer
    bne :+
    inc timer+1
:   lda timer
    cmp #<DELAY
    lda timer+1
    sbc #>DELAY
    bcc main
    jmp next
.endif
.endif
    jmp main

next:
    inc cur
    lda cur
    cmp #NUM_IMAGES
    bcc show
    lda #0
    sta cur
    jmp show
prev:
    dec cur
    bpl show
    lda #NUM_IMAGES-1
    sta cur
show:
    jsr load_image
    jmp main

; load image `cur` into CHR-RAM, nametable 0 and the palette
load_image:
    jsr wait_nmi
    lda #0
    sta $2001
    sta timer
    sta timer+1
    ldy cur
    ldx img_bank,y
    txa
    sta banktable,x         ; UNROM bank switch; value matches ROM byte (bus-conflict safe)
    lda img_lo,y
    sta ptr
    lda img_hi,y
    sta ptr+1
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
:   lda (ptr),y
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

copy_pages:                 ; X pages from (ptr) to $2007; leaves ptr after them
    ldy #0
:   lda (ptr),y
    sta $2007
    iny
    bne :-
    inc ptr+1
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
banktable: .byte 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15

.segment "VECTORS"
    .word nmi, reset, irq
