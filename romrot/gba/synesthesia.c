/* SYNESTHESIA player: one block of bytes in the cartridge is shown as pixels AND played as sound.
 * The view is a 240x160, 256-colour bitmap (mode 4) copied from the data at the view cursor every refresh;
 * the sound is the same data fed to the Direct Sound A FIFO by DMA 1, clocked by timer 0.
 * Header at ROM 0x2000 (written by romrot/synesthesia.py), palette at 0x2100, data from 0x2400.
 *   vblanks    refreshes in one pass through the data, then everything restarts
 *   timer      timer 0 reload: 65536 - CPU cycles per sample
 *   n          bytes the sound eats per refresh (280896 / cycles per sample: a whole number by construction)
 *   view_step  bytes the view cursor moves per refresh
 *   snap       the view only ever sits on a multiple of this (240 = scroll by rows, 38400 = flip whole pages)
 *   flags      bit 0: re-seat the sound at the top of the current view every refresh, with a playhead that
 *              scans down the page (for video: you hear the frame that is on screen)
 * No IRQs, no BIOS calls, no globals, no division. Header and palette are re-read on every pass. */
typedef unsigned int u32;
typedef unsigned short u16;

#define REG16(a) (*(volatile u16 *)(a))
#define REG32(a) (*(volatile u32 *)(a))
#define DISPCNT REG16(0x04000000)
#define VCOUNT REG16(0x04000006)
#define SOUNDCNT_H REG16(0x04000082)
#define SOUNDCNT_X REG16(0x04000084)
#define DMA1SAD REG32(0x040000BC)
#define DMA1DAD REG32(0x040000C0)
#define DMA1CNT_H REG16(0x040000C6)
#define DMA3SAD REG32(0x040000D4)
#define DMA3DAD REG32(0x040000D8)
#define DMA3CNT REG32(0x040000DC)
#define TM0CNT_L REG16(0x04000100)
#define TM0CNT_H REG16(0x04000102)
#define WAITCNT REG16(0x04000204)

typedef struct {
    u32 magic, vblanks, timer, n, view_step, snap, flags;
} Header;

#define HDR ((const volatile Header *)0x08002000)
#define PAL 0x08002100u
#define DATA 0x08002400u
#define PAGE 38400u
#define PAGE0 0x06000000u
#define PAGE1 0x0600A000u
#define FIFO_A 0x040000A0u

static void dma32(u32 src, u32 dst, u32 words)
{
    DMA3SAD = src;
    DMA3DAD = dst;
    DMA3CNT = words | 0x84000000u;
}

static void wait_vblank_start(void)
{
    while (VCOUNT >= 160) {}
    while (VCOUNT < 160) {}
}

static void sound_from(u32 addr)
{
    DMA1CNT_H = 0;
    DMA1SAD = addr;
    DMA1DAD = FIFO_A;
    DMA1CNT_H = 0xB640; /* enable, FIFO timing, repeat, 32-bit, destination fixed */
}

int main(void)
{
    u32 page = 0;

    WAITCNT = 0x4317;
    DISPCNT = 0x80;
    SOUNDCNT_X = 0x80; /* sound master on */
    for (;;) {
        u32 vbl = HDR->vblanks, n = HDR->n, view = HDR->view_step, snap = HDR->snap, flags = HDR->flags;
        u32 k, off = 0, acc = 0, scan = 0;

        if (!snap)
            snap = 1;
        TM0CNT_H = 0;
        SOUNDCNT_H = 0x0B0F; /* Direct Sound A: full volume, left+right, timer 0, FIFO reset */
        sound_from(DATA);
        TM0CNT_L = HDR->timer;
        TM0CNT_H = 0x80;
        for (k = 0; k < vbl; k++) {
            dma32(DATA + off, page ? PAGE0 : PAGE1, PAGE >> 2);
            wait_vblank_start();
            if (flags & 1) {
                sound_from(DATA + off + scan);
                scan += n;
                if (scan + n > PAGE)
                    scan = 0;
            }
            dma32(PAL, 0x05000000u, 512 >> 2);
            page ^= 1;
            DISPCNT = 4 | 0x400 | (page ? 0x10 : 0);
            acc += view;
            while (acc >= snap) {
                off += snap;
                acc -= snap;
            }
        }
    }
    return 0;
}
