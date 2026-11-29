# GBA video: `romrot gba-video`

    python3 -m romrot gba-video clip.mp4 --out clip.gba [--fps 15] [--mode 4|5] [--seconds S] [--start S]
                                [--dither none|fs] [--palette frame|clip] [--preview what-it-shows.mp4]

## What it builds

| | mode 4 (default) | mode 5 |
|---|---|---|
| Picture | 240×160, full screen | 160×128, stretched to 240×160 by the BG2 affine matrix (PA 171, PD 205) |
| Colour | 256 of 32768 per frame (Pillow median-cut on 15-bit-snapped pixels); `--palette clip` = one palette for the whole clip; `--dither fs` = Floyd-Steinberg | direct 15-bit, no palette |
| Bytes per frame | 512 palette + 38,400 pixels = 38,912 | 40,960 |
| 32 MB holds | 862 frames = 57.7 s at 15 fps, 28.9 s at 30 | 819 frames = 54.8 s at 15 fps |

`--fps` picks whole VBlanks per frame (59.73 / n: 60, 30, 20, 15, 12, 10 ...). No audio.

ROM layout: `0x0000` ARM branch + 192-byte header (game code `RVID`, complement fixed) and the player; `0x2000` clip header (`RVID`, mode, frames, frame size, VBlanks per frame, palette bytes, pixel bytes, PA, PD); `0x2100` frames back to back. `<out>.map.json` lists every frame's offset (palette first in mode 4).

The player (`romrot/gba/crt0.s`, `player.c`, `gba.ld`; 556 bytes) is compiled on each build with brew **arm-none-eabi-gcc 16.2.0** (RESEARCH.md's pick; no devkitPro). It runs from ROM with no IRQs and no BIOS calls: DMA3 copies the next frame's pixels into the hidden bitmap page, it counts N VBlank starts on VCOUNT, then DMAs the palette and flips DISPCNT's page bit inside VBlank. The copy fits inside one frame: the 60 fps test shows a new frame every VBlank. The screen is white (forced blank) for the first 5 frames.

## Verified

`tests/test_gbavideo.py` (8 tests): deterministic build, header/layout, encode/decode for both modes, corruption keeps the clip header, and the mgba libretro core shows every converted frame **pixel-exactly** (compared at 5 bits per channel), in order, for exactly N VBlanks, then loops: mode 4 at 15 fps, mode 5 at 15 fps, and mode 4 at 60 fps (fs dither + clip palette). On the 16 s clip (`_sources/rw6-clip.mp4`) all 239 frames matched in all three variants (`previews/rom-workshop//REPORT.txt`).

## Corrupting it

`formats.detect` recognises these ROMs by the `RVID` clip header (they have no Nintendo logo) and protects 0x0-0xBF plus the clip header 0x2000-0x20FF. Zones: `frames` (pixels + palettes), `player` (the code: expect freezes and crashes), `all`. Because frames are uncompressed, one byte = one pixel (mode 4) or half a pixel (mode 5); a hit in a mode 4 palette recolours a whole frame. Engines that move bytes between frames (`swap`, `shift`, `cluster`) are the strongest: pixels from one frame land under another frame's palette. Examples with recipes: `previews/rom-workshop//corrupt/`.

## Compared with the GBA Video paks (2004-2007)

| | GBA Video paks | `romrot gba-video` |
|---|---|---|
| Picture | 240×160 (Shrek/Shark Tale double pak 240×112) | 240×160 (mode 4) or 160×128 stretched (mode 5) |
| Codec | DC Studios' codec (Majesco), Actimagine Mobiclip (Pokémon, Movie Paks): heavy compression, visible blocking and colour bleed | none: every frame stored whole |
| Length per cart | up to ~45 min of episodes or a 90-min film; 32 MB (64 MB with a special chipset) | about 1 minute in 32 MB, roughly 45-90× less |
| Sound | yes | no |
| Runs on | real hardware | mgba (and other emulators). **Not real hardware**: we don't put the Nintendo logo in the header, and the BIOS refuses carts without it. |

Sources: the Wikipedia article and homebrew players cited in `docs/RESEARCH.md` section (c).

Decision: uncompressed bitmaps first, because the point of this ROM is to be corrupted: an uncompressed byte hit stays a local pixel glitch you can aim with `map.json`, and frames can be played back pixel-exactly against the converter. A compressed stream (BIOS LZ77/RLE, or difference frames like CryZe's and CompuMaxx's players) would hold several times more video and glitch differently: one hit smears until the next keyframe. Revisit as a `--codec lz77` option if she wants longer clips or that smear look.
