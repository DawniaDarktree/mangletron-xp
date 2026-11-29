/* gba-tiles player. Reads the slideshow header that romrot/gbatiles.py puts at ROM 0x2000 and shows
 * each screen for N VBlanks, forever. A screen is stored the way the GBA itself draws a tiled background:
 *   regs (32 B)  : DISPCNT, BG0CNT, HOFS, VOFS, scroll drift X/Y per VBlank, MOSAIC, palette-rotate speed
 *   palette (512 B), tilemap (32x32 entries, 2 KB), tiles (256 x 8bpp 8x8, 16 KB)
 * so a corrupted byte hits ONE structure: a register, a colour, a map entry (tile number / flip), or a tile
 * that repeats wherever the map uses it. Two VRAM buffers (charblock 0 + screenblock 28, charblock 1 +
 * screenblock 29) are swapped at VBlank by XOR-ing BG0CNT, so the next screen loads without tearing.
 * The registers are re-read from ROM every VBlank (the "shadow"), so live corruption shows at once.
 * No IRQs, no BIOS calls, no globals. */
typedef unsigned int u32;
typedef unsigned short u16;
typedef short s16;

#define REG16(a) (*(volatile u16 *)(a))
#define REG32(a) (*(volatile u32 *)(a))
#define DISPCNT REG16(0x04000000)
#define VCOUNT REG16(0x04000006)
#define BG0CNT REG16(0x04000008)
#define BG0HOFS REG16(0x04000010)
#define BG0VOFS REG16(0x04000012)
#define MOSAIC REG16(0x0400004C)
#define DMA3SAD REG32(0x040000D4)
#define DMA3DAD REG32(0x040000D8)
#define DMA3CNT REG32(0x040000DC)
#define WAITCNT REG16(0x04000204)
#define PALRAM ((volatile u16 *)0x05000000)

typedef struct {
    u32 magic, screens, screen_size, vblanks, regs_at, pal_at, map_at, tiles_at, tile_bytes;
} Header;

typedef struct {
    u16 dispcnt, bgcnt, hofs, vofs;
    s16 dx, dy;
    u16 mosaic, palrot;
} Regs;

#define HDR ((const volatile Header *)0x08002000)
#define DATA ((const unsigned char *)0x08002100)

static void dma32(u32 src, u32 dst, u32 words)
{
    DMA3SAD = src;
    DMA3DAD = dst;
    DMA3CNT = words | 0x84000000u; /* enable, 32-bit, immediate */
}

static void wait_vblank_start(void)
{
    while (VCOUNT >= 160) {}
    while (VCOUNT < 160) {}
}

int main(void)
{
    u32 n = HDR->screens, ssz = HDR->screen_size, v = HDR->vblanks;
    u32 ra = HDR->regs_at, pa = HDR->pal_at, ma = HDR->map_at, ta = HDR->tiles_at, tb = HDR->tile_bytes;
    u32 buf = 0, i, k, j, ph;
    u16 hx, vy;
    const unsigned char *s;
    const volatile Regs *r;
    const volatile u16 *pal;

    WAITCNT = 0x4317;
    DISPCNT = 0x80; /* forced blank until the first screen is loaded */
    for (;;) {
        s = DATA;
        for (i = 0; i < n; i++, s += ssz) {
            /* load into the hidden buffer: charblock buf^1, screenblock 28 + (buf^1) */
            dma32((u32)s + ta, 0x06000000u + ((buf ^ 1) << 14), tb >> 2);
            dma32((u32)s + ma, 0x0600E000u + ((buf ^ 1) << 11), 2048 >> 2);
            buf ^= 1;
            r = (const volatile Regs *)(s + ra);
            pal = (const volatile u16 *)(s + pa);
            hx = r->hofs;
            vy = r->vofs;
            ph = 0;
            for (k = 0; k < v; k++) {
                wait_vblank_start();
                if (r->palrot) {
                    ph += r->palrot;
                    for (j = 0; j < 256; j++)
                        PALRAM[j] = pal[(j + (ph >> 4)) & 255];
                } else {
                    dma32((u32)pal, 0x05000000u, 512 >> 2);
                }
                BG0CNT = r->bgcnt ^ (buf ? 0x0104 : 0); /* buffer 1 = charblock 1 + screenblock 29 */
                BG0HOFS = hx;
                BG0VOFS = vy;
                MOSAIC = r->mosaic;
                DISPCNT = (r->dispcnt & ~0x80) | 0x0100; /* never forced-blank; BG0 always on */
                hx += r->dx;
                vy += r->dy;
            }
        }
    }
    return 0;
}
