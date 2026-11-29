/* gba-video player. Reads the clip header that romrot/gbavideo.py puts at ROM 0x2000 and plays
 * the frames after it forever: each frame's pixels are DMA'd from ROM into the hidden bitmap page,
 * then, at the start of the N-th VBlank, its palette (mode 4) is written and the pages are flipped.
 * Mode 4: 240x160, 256 colours per frame. Mode 5: 160x128 15-bit colour, stretched to full screen
 * by the BG2 affine matrix. No IRQs, no BIOS calls, no globals. */
typedef unsigned int u32;
typedef unsigned short u16;

#define REG16(a) (*(volatile u16 *)(a))
#define REG32(a) (*(volatile u32 *)(a))
#define DISPCNT REG16(0x04000000)
#define VCOUNT REG16(0x04000006)
#define BG2PA REG16(0x04000020)
#define BG2PB REG16(0x04000022)
#define BG2PC REG16(0x04000024)
#define BG2PD REG16(0x04000026)
#define BG2X REG32(0x04000028)
#define BG2Y REG32(0x0400002C)
#define DMA3SAD REG32(0x040000D4)
#define DMA3DAD REG32(0x040000D8)
#define DMA3CNT REG32(0x040000DC)
#define WAITCNT REG16(0x04000204)

typedef struct {
    u32 magic, mode, frames, frame_size, vblanks, pal_bytes, pix_bytes, pa, pd;
} Header;

#define HDR ((const volatile Header *)0x08002000)
#define DATA ((const unsigned char *)0x08002100)
#define PAGE0 0x06000000u
#define PAGE1 0x0600A000u

static void dma32(u32 src, u32 dst, u32 words)
{
    DMA3SAD = src;
    DMA3DAD = dst;
    DMA3CNT = words | 0x84000000u; /* enable, 32-bit, immediate: the CPU waits until it is done */
}

static void wait_vblank_start(void)
{
    while (VCOUNT >= 160) {}
    while (VCOUNT < 160) {}
}

int main(void)
{
    u32 mode = HDR->mode, n = HDR->frames, fsz = HDR->frame_size, v = HDR->vblanks;
    u32 pb = HDR->pal_bytes, xb = HDR->pix_bytes, page = 0, i, k;
    const unsigned char *f;

    WAITCNT = 0x4317; /* ROM 3/1 wait states + prefetch: the usual fast cartridge timing */
    DISPCNT = 0x80;   /* forced blank until the first frame is ready */
    if (mode == 5) {
        BG2PA = HDR->pa;
        BG2PB = 0;
        BG2PC = 0;
        BG2PD = HDR->pd;
        BG2X = 0;
        BG2Y = 0;
    }
    for (;;) {
        f = DATA;
        for (i = 0; i < n; i++, f += fsz) {
            dma32((u32)f + pb, page ? PAGE0 : PAGE1, xb >> 2);
            for (k = 0; k < v; k++)
                wait_vblank_start();
            if (pb)
                dma32((u32)f, 0x05000000u, pb >> 2);
            page ^= 1;
            DISPCNT = mode | 0x400 | (page ? 0x10 : 0);
        }
    }
    return 0;
}
