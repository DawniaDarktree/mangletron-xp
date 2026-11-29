Python package for the ROM corruptor CLI. See docs/TOOLCHAIN.md.
- `emu.py` headless libretro host, `cores.py` core download/cache, `frames.py` PNG/MP4, `cli.py` (`python3 -m romrot frames ...`), `probe.py` memory-map probe.

## Static corruption

    python3 -m romrot corrupt game.gb --engine nightmare --mode random-tilt --zone all --intensity 200 --seed 7 --out glitched.gb
    python3 -m romrot corrupt game.nes --engine cluster --zone chr --radius burst --intensity 30
    python3 -m romrot replay glitched.recipe.json --out again.gb      # byte-identical
    python3 -m romrot stack a.recipe.json b.recipe.json --out both.gb  # layers applied in order

Engines: nightmare hellgenie distortion freeze pipe vector cluster (RTC) + lerp smash shift swap tileflip (ours; tileflip = whole 16-byte 2bpp tiles hflip/vflip/planeswap/invert via `--op`, in NES planar or Game Boy interleaved layout, file-offset aligned to 16, so it hits picture data and never code-shaped runs; on NES art ROMs aim it with `--start/--end` at the tile bytes from `.map.json`); `units` moves whole items of `--unit` bytes (with `--region`, the region's own item size: a tile, a colour, a video frame, a triangle packet) by `--op shuffle|reverse|rotate|hold|sort|swap`, `--chunks` items per move, also live (`live --engine units --unit/--op/--chunks`); recipes in docs/COOKBOOK.md 6b. `corrupt --help` lists each. `--step` is unit width/alignment (1,2,4,8). Zones: `all`, `prg`/`chr` (NES), `bank0`/`banked` (GB). Headers are never written (iNES 16 B, GB 0x0-0x14F, GBA 0xC0); GB header+global checksums are re-fixed whenever anything changed. Recipes store the resolved byte writes plus source ROM sha1, so replay doesn't depend on the RNG. `--intensity 0` gives an identical copy. Note: static versions of per-frame RTC engines (hellgenie/freeze/pipe/distortion) apply once, with the meanings in `ENGINES`.

## Contact sheets

    python3 -m romrot sheet game.nes --recipes 12 --frames-at 60,180,600 --out dir/

Makes N varied recipes (engines cycled, zones and intensities 30/300/3000 rotated), plays the original and each corrupted ROM headlessly with a scripted pad (Start, then walks right/down/left/up, A/B presses; `romrot/sheet.py SCRIPT`), and writes `<name>.sheet.png` (original first, labelled rows), one MP4 per recipe, each recipe JSON, and `<name>.sheet.json`. Flags (not hidden): CRASH, BLANK/blank (black or flat frame), frozen at end (only if the original isn't), looks identical to original. Each run is its own subprocess because the host supports one core per process. `Emu.buttons` is a bitmask (`emu.BUTTONS`) the core reads as joypad 1.

## Art to NES ROM

    python3 -m romrot nes-art a.png b.jpg c.jpg --out art.nes [--dither none|ordered|diffusion] [--seconds 4] [--previews dir/]
    python3 -m romrot sheet art.nes --start 16 --end 4112 --out dir/   # glitch only image 1's tiles (offsets from art.nes.map.json)

Each image is fitted (centre crop) to 256x240, then: shared backdrop + 4 palettes of 3 colours chosen from the NES palette (alternating fit/assign over the 240 16x16 attribute areas, OKLab distance, 4 backdrop candidates tried), optional Bayer-8 or serpentine Floyd-Steinberg dither inside each area's palette, then tiles deduped and, if over 256, merged by least colour error in each tile's own palette. `PAL_RGB` is fceumm's palette measured with `romrot/nes/palprobe.s`, so `render_screen()` previews match the emulator pixel for pixel. The ROM is UNROM (mapper 2) + 8 KB CHR-RAM: `romrot/nes/slideshow.s` (fixed bank) copies image data (4096 B tiles, 960 B nametable, 64 B attributes, 16 B palette; 3 per 16 KB bank, max 45 images) into the PPU. Timed advance (`--seconds`, 0 = off), A/Start/Right next, B/Left back. `<out>.map.json` lists each image's file offsets (tiles / nametable / attributes / palette) for targeted corruption. Uses verified prebuilt player banks in `roms/players/nes/`; `ca65`/`ld65` (brew cc65) are needed only to rebuild them with `python3 scripts/build_nes_players.py`, not for picture conversion.

## Video to Game Boy Color ROM

    python3 -m romrot gb-video clip.mp4 --out clip.gbc [--fps 15] [--rows 18] [--seconds 14] [--start 0] [--dither none|ordered] [--preview what-it-shows.mp4]
    # in SameBoy, don't hold a key while the SAMEBOY logo shows: it boots colour carts in DMG mode

ffmpeg centre-crops/scales the clip (looping it if `--seconds` is longer than the source). Colours: one clip-wide set of 15-bit candidates (k-means in OKLab, + black/white), then per frame 8 palettes of 4 colours, one per 8x8 tile (greedy fit/assign, warm-started from the previous frame when as good, which keeps colours steady). Every tile is stored (no dedupe), uncompressed: a frame is 64 B palettes + 32 B per tile row of attributes + 16 B per tile, never crossing a 16 KB bank; MBC5 up to 8 MB. The player (`romrot/gb/gbvideo.asm`, RGBDS) runs in double speed, keeps two screens in VRAM (A: map $9800, tiles $8000-$8BFF; B: map $9C00, tiles $8C00-$97FF, both VRAM banks) and copies the next frame into the hidden one with general-purpose HDMA only during VBlank, then writes the palettes and flips LCDC in one VBlank, so frames never tear. A schedule table built by `gbvideo.schedule()` splits each frame's copies over VBlanks (budget `BUDGET` = 120 x 16-byte blocks per VBlank, palettes cost 16). Trade-off: `--fps` picks VBlanks per frame (60/fps), and rows default to the most that fit: 10-15 fps = full 160x144, 20 fps = 160x120, 30 fps = 160x80 (letterboxed, palette 7 kept black). About 6.4 KB per full frame, so 8 MB holds ~68 s at 15 fps. No audio. `<out>.map.json` lists every frame's file offset (palettes first, then attributes, then tiles) for targeted corruption; MapInit (static tile maps, 4x576 B) in bank 0 is a fun target (tile-map scramble). Frames are checked with sameboy and `Emu(options=gbvideo.EMU_OPTIONS)` (colour correction off, so the emulator shows the stored 15-bit colours exactly; `stored_frames()` / `playback_indices()` compare).

## Video to Game Boy Advance ROM

    python3 -m romrot gba-video clip.mp4 --out clip.gba [--fps 15] [--mode 4|5] [--seconds S] [--start S] [--dither none|fs] [--palette frame|clip] [--preview what-it-shows.mp4]

Game Boy Advance bitmap video, up to 32 MB: mode 4 = 240x160 with 256 colours per frame (or one clip palette), mode 5 = 160x128 direct 15-bit colour stretched to full screen. Frames are stored uncompressed after a clip header at 0x2000; the player (`romrot/gba/`, built with brew arm-none-eabi-gcc) page-flips in VBlank, so mgba shows every frame pixel-exactly. Corruption zones `frames` / `player` / `all`. Details and the GBA Video pak comparison: `docs/GBA-VIDEO.md`.

## Stills to a Game Boy Advance TILE-mode ROM

    python3 -m romrot gba-tiles a.png b.jpg ... --out art.gba [--seconds 4] [--tiles 256] [--previews dir]

A slideshow stored the way GBA games draw backgrounds (mode 0, BG0, 8bpp 8x8 tiles), so corruption hits one structure at a time instead of one pixel of one bitmap frame. Per picture (18,976 B, after a header at 0x2000, screens from 0x2100): **regs** (32 B: DISPCNT, BG0CNT, scroll X/Y, scroll drift X/Y per VBlank, MOSAIC, palette-rotate speed; all 0 = still picture), **palette** (512 B), **tilemap** (32x32 entries, tile number + flip bits; 30x20 shown), **tiles** (256 unique tiles; k-means merges the picture's ~600 tiles down to 256, so tiles repeat like on a NES and one corrupted tile shows in several places). The player (`romrot/gba/tiles.c`) double-buffers two charblock+screenblock pairs and re-reads the regs/palette from ROM every VBlank (a live "shadow"), never forced-blanks and keeps BG0 on. Map numbers past 255 read the other buffer's tiles (real hardware behaviour). `gbatiles.zones(rom)` lists each structure's byte ranges for the screens in the first 10 s; the gallery aims its random layers at one structure each and its ladder at all four (`TILE_SHARE`: map/tiles 1x, palette 0.15x, regs 0.01x, so registers join only at the upper steps). `from-art` builds `roms/art.gba` from the stills next to the NES cart. Checked pixel-exact in mgba (`tests/test_gbatiles.py`).

## Stills to a Game Boy Color TILE-mode ROM

    python3 -m romrot gbc-tiles a.png b.jpg ... --out art.gbc [--seconds 4] [--tiles 192] [--previews dir]

The GBC twin of `gba-tiles` (the `gb-video` cart stores every tile once, so a corrupted byte only touched one spot of one frame). MBC5, colour-only; the player (`romrot/gb/tiles.asm`, RGBDS) is in bank 0 with an info block at $3F00 (`RGBT`, screens, VBlanks per screen, screen size); two $1900-byte screens per ROMX bank. Per picture: **regs** (16 B: SCX, SCY, scroll drift X/Y per VBlank, palette-rotate speed, LCDC xor limited to map select + tile addressing; all 0 = still picture), **palettes** (8 x 4 15-bit colours), **tile map** (32x32; the 20x18 picture wraps, so scroll glitches show more of the art), **attributes** (32x32: palette, VRAM bank, h/v flip), **tiles** (up to 256 2bpp tiles; each palette is brightness-sorted, then k-means merges the picture's 360 tiles to 192 by default, so tiles repeat and one corrupted tile shows in several places). Two buffers (A = VRAM bank 0 tiles + $9800, B = bank 1 tiles + $9C00); the next picture loads into the hidden one with VBlank-only HDMA over 6 VBlanks and LCDC flips, so there is no blank frame between pictures. An attribute whose VRAM-bank bit gets corrupted pulls that tile from the other picture. Regs and palettes are re-read from ROM every VBlank. Gallery: random layers hit one structure each, the ladder hits all five (`GBC_TILE_SHARE`) and starts at a mean change of 4 (`GBC_TILES_LOW`) because a change of 2 is invisible on 4-colour tiles. `from-art` builds `roms/art.gbc` from the stills. Checked pixel-exact in SameBoy (`tests/test_gbctiles.py`).

## Gallery

    python3 -m romrot gallery --nes art.nes --gbc clip.gbc --out dir/ --candidates 40 --picks 6

Tries N stacked-layer recipes per ROM (1-3 blast layers, engines/zones/intensities drawn from a seed, aimed at the picture data that the first 10 s actually shows), plays each for 600 frames headlessly (GB cores skip 200 boot frames), scores them (`romrot/gallery.py score`: not blank, not identical, moderate change from the original, colour variety, edge structure that isn't white noise, motion), keeps the top picks with distinct engine stacks, and writes per pick a 4x nearest-neighbour MP4 + 3 stills + corrupted ROM, plus `recipes/<pick>.recipe.json` (replayable with `romrot replay`) and `INDEX.md`.

## Live corruption

    python3 -m romrot live game.nes --engine hellgenie --domain palette --every 30 --intensity 2 --seed 1 --frames 900 --record out.mp4
    python3 -m romrot live clip.gbc --domain banked --lo 0x4000 --hi 0x1E1900 --intensity 3000 --start-at 240 --events "1200:stop,1200:restore" --save x.live.json
    python3 -m romrot live --recipe x.live.json --record again.mp4   # same frames, bit for bit
    python3 -m romrot live game.gb --list-domains

The game runs headlessly (pad: the `sheet` script, or `--pad none`); once started, every `--every` frames (RTC Error Delay) a blast of `--intensity` units hits `--domain` with `--radius` spread/chunk/burst. One-shot engines reuse `corrupt.py`; hellgenie/freeze/pipe are held every frame as RTC infinite units (`--max-infinite`, default 50, oldest dropped); distortion writes the backed-up bytes back `--delay` frames later. Domains: `ram`, `vram`, descriptors named `nametable`/`palette`/`oam` (fceumm), `ewram`/`palette`/`oam` (mgba, map appears after frame 1), `oam`/`hram` (sameboy); ROM zones `rom`/`prg`/`chr`/`bank0`/`banked` go through the core's ROM buffer when it holds the whole image (sameboy: bank-0 map pointer = whole ROM, checked at start; mgba when its map covers the file), else patch + `Emu.load` + savestate kept (fceumm). Infinite units on ROM apply once. `--lo/--hi` narrow the domain (file offsets for ROM). `--events "F:action,..."` drives the controls headlessly: `start`, `stop`, `restore` (clean savestate taken when corruption first started + clean ROM bytes), `clear` (drop held units), `save=path`, and `engine=`/`domain=`/`intensity=`/`every=`/`radius=`/`step=`/`length=`/`delay=`/`mode=`/`max_infinite=`/`lo=`/`hi=`. `--save` / `save=` writes a live recipe (initial settings, events, every blast and its units) and, if the ROM changed, `<name>.rom.recipe.json` for `romrot replay`. The stdout line ends with the sha1 of every frame, which the tests use. API: `romrot.live.Live(rom, seed, pad, **settings)` with `.frame()`, `.start()`, `.stop()`, `.restore()`, `.set(...)`, `.save(path)` (for 's window).

## Sanitize + stockpile

    python3 -m romrot sanitize glitched.recipe.json [--frames-at 60,180,300] [--threshold 0.01] [--keep 0.5] [--goal 3] [--out min.recipe.json]
    python3 -m romrot stockpile add NAME --recipe min.recipe.json [--dir stockpile] [--frame 240] [--note "..."]
    python3 -m romrot stockpile list [--dir stockpile]
    python3 -m romrot stockpile render NAME [--dir stockpile] --out NAME.mp4 [--frames 300]

`sanitize` is RTC's Sanitize Tool, automatic: the recipe's layers are flattened to byte-write units and delta-debugged (`romrot/sanitize.py ddmin`: each half/chunk alone, then each complement, smaller chunks when neither works) until `--goal` (3) or fewer remain. "Still glitched" = the candidate ROM, played with the `sheet` pad script, differs from the clean ROM at the same `--frames-at` frames in at least `--threshold` of the pixels (worst frame; pixels count when summed RGB differs by >24) AND at least `--keep` (0.5) of the full recipe's difference, so a bunch of faint hits can't hide the one strong one. A crash counts as glitched. Both settings are written into the minimal recipe's `sanitize` block (with unit counts, emulator runs) and reused if you sanitize it again. Static recipes only; each judgement is one subprocess run (~0.3 s on an NES ROM). A diffuse recipe (40 faint tile hits) can't be shrunk below the threshold: it reports what's left (9 units) rather than lying. `stockpile add` keeps recipe.json + state.sav (libretro savestate of the corrupted ROM at `--frame`) + thumb.png + meta.json per stash folder; `render` rebuilds the ROM from the clean source (checks the recipe still reproduces byte-identically) and records an MP4. Live recipes (`--save`) are still replayed with `romrot live --recipe`; not yet stockpile entries.

## Visible live window
`python3 -m romrot window <rom> [--start] [--engine --domain --every --intensity --seed --scale --record out.mp4 --stash-dir DIR]`
opens a pygame window running the same `Live` session as `romrot live`. Keys: SPACE start/stop, E/D (+Shift = back) engine/domain,
UP/DOWN intensity, LEFT/RIGHT blast interval, R restore clean state, C clear held units, S stash (live recipe, replay with
`romrot live --recipe`), P pause, H help, Q/Esc quit. The MP4 is the clean game (HUD is window-only). `--keys '120:e,200:up'`
injects scripted presses for demos/tests. Needs `pip3 install pygame`.

## `romrot vj` (auto-VJ seed)
`romrot vj <roms...> --minutes N [--seed S] [--out vj.mp4] [--window]` plans a seeded timeline (ROM per segment, 8-16 s;
intensity / Error Delay breathe on sine LFOs; ~1 jump per 5 s changes engine, domain or restores; crossfade or hard cut
between segments), renders each segment in its own process and mixes one 768x720 MP4. `<out>.timeline.json` records the
whole recipe; `romrot vj --timeline <out>.timeline.json --out again.mp4` re-renders it identically. `--window` also
shows it fullscreen (Esc closes; off by default). Code: `romrot/vj.py`, tests: `tests/test_vj.py`.

## from-art

`python3 -m romrot from-art <folder-or-video> --out dir/` : no flags needed. Stills in the folder -> `roms/art.nes` (first 8, diffusion dither, 4 s each);
first video -> `roms/video.gbc` + `roms/video.gba` (10 s clip, 15 fps). Then the v2 gallery runs on each (40 candidates, 12 entries: original + 5-step ladder + distinct picks)
into `gallery/`, and `index.html` is the contact page: thumbnails (click = 10 s MP4), stack, recipe path, and the `romrot replay` command per pick.
Tune with `--candidates --picks --seed --seconds`. A folder with both stills and a video builds all three carts.

## ps1-slideshow

`python3 -m romrot ps1-slideshow <folder-or-image> --out show.exe [--seconds 3] [--preview dir/]`: up to 14 images (centre-cropped to 256x240, 15-bit) become one PS1 EXE that cycles through them, 60 VBlanks per second. Limit is the PS1's 2 MB RAM (120 KB per slide). `--preview` runs it in pcsx_rearmed and writes `show.mp4` + `sheet.png`. The EXE keeps every slide in RAM, so the RAM engines in `ps1live` can corrupt it. Video / more slides would need CD-sector streaming via mkpsxiso (not built yet).

## Sweet-spot hunter, part 1: the candidate machine

`python3 -m romrot hunt <rom...> --out hunts/<name>/ [--budget 160] [--engines a,b] [--domains chr,ram|static|live] [--combos 12] [--jobs 6]`

No ML, no LLM, fully seeded (`romrot/hunt.py`). Per ROM it plays the clean game once (4 s, GB boot logo skipped), then for engine x domain pairs (static ROM zones such as `chr`/`prg`/`bank0`/`banked`/`frames`, and live `ram`/`vram`/`nametable`/`palette`/`oam`/`ewram`/`hram`/`rom`) it bisects intensity on a log2 scale (4 probes, 1..4096 static units or 1..512 per live blast) toward the highest level that is still **alive**: visibly changed (mean pixel change >= 2, damage on most judged moments), related to the clean frames (change <= 75, gallery `score` > 0: not blank, not flattened to a fill, not white noise), still moving if the clean game moves, and not crashed / black / flat / frozen per the break detector. One more probe samples just under each edge with another blast radius / rate. Live probes use the rewind ring: when the detector fires, the session rewinds to before the break and halves the live intensities (at most twice); those events are stored in the candidate so a replay needs no detector. Then **combos**: 2-4 layer stacks of alive singles across domains (mostly a static base + live drift; several live layers take turns every 30 frames), backed off once if they break.

Output folder: `index.json` (every candidate: tile number, ROM, type single/combo, recipe text, metrics, the edge it sits on), `cNNN/recipe.json` (self-contained `romrot_hunt` recipe: source ROM path + sha1, static layers, live layers, rewind/back-off events, frame hash), `cNNN/clip.mp4` (4 s, 3x) + `f040/f120/f200.png` (2x), `<rom>-original/`, and labelled `sheet-<rom>-NN.png` contact sheets (original first, then 23 tiles labelled `#tile type look`). Every candidate is re-rendered from its JSON in a fresh process for its MP4; `rerender_identical` in the index says the frame hash matched the hunt.

`python3 -m romrot hunt --mutate hunts/<name>/c042/recipe.json --n 8 --out hunts/<name>-c042-mutants/` makes K seeded neighbours (each layer's intensity x 2^[-1..1], fresh seeds, sometimes another radius / rate), judges them, and writes the same kind of pool (alive ones only).

## Preset library

    python3 -m romrot preset                                   # list: console, slug, look, one-line description
    python3 -m romrot preset quilt --mp4 quilt.mp4 --stills dir/  # play it on the ROM it was made on (identical frames)
    python3 -m romrot preset shutters --rom mygame.gb             # play it on your ROM (same console)

39 named starting points in `presets/<console>/<slug>.json` (NES 21, GB/GBC 11, GBA 7; looks subtle / melty / shattered / rhythmic / chaos), picked by eye from the hunt pools, their `--mutate` neighbours and hand-made stacks. A preset is a `romrot hunt` candidate plus `name`, `description`, `look`, `suits` (nes-art, nes-game, gb-art, gb-game, gba-video), `made_on` (ROM name, sha1, path; repo-relative when the ROM is in the repo), `frames_sha1`, `metrics` and `"origin": "curated"` (`romrot/presets.py`). On its own ROM it replays bit-identically, rewind events included; on another ROM the live layers carry over and static layers are re-aimed at the same zone (`chr`<->`bank0` for CHR-RAM art ROMs, `frames`->`all` on GBA), events dropped. Every value in the JSON is editable. `tests/test_presets.py` replays every preset. Why each one is in, and notes on which engines/domains reliably work per console: `presets/CURATION.md` (internal; not provenance).

## Save-file graffiti
- `python3 -m romrot save-cart IMAGE --out cart.nes`: a NES cart (NROM-256, CHR-RAM, battery) that keeps its picture in its 8 KB battery save. First power-up on a blank save writes the factory picture there (tiles $6000, nametable+attributes $7000, palette $7400, signature `ROMWSAV1` at $7FF8); every power-up draws whatever the save holds; Start redraws it.
- `python3 -m romrot graffiti ROM --out OUT.sav [--sav IN.sav] --engine spray|<any corrupt engine> --zone all|picture|tiles|map|colours|palette --intensity N --seed S [--length L] [--before b.png] [--shot a.png]`: scribbles on the save (no `--sav`: the game boots on a blank save and its own save is used), writes `OUT.sav` + `OUT.sav.recipe.json` (before/after save sha1 + every byte write, replayable with `graffiti.replay`), and powers the game on with each save for the shots. `spray` = random-walk strokes of one byte value, rows `--width` (32) bytes wide: on a save-cart `map` that paints strokes of one tile across the picture. Zones other than `all` need a save-cart save; the signature is never written. Works on any ROM whose core shows save RAM (the own game + .sav included).
- Tests: `tests/test_graffiti.py` (the emulator frame equals the NES render of the save bytes, before and after).


## Generations
- `/usr/bin/python3 -m romrot generations ART --steps 5 --chain nes,gbc,md,psx,gba --seed N --out DIR`: a photocopy of a photocopy. Each generation makes a cart from the last one's frame through the front door (`ways.py`, the console's first picture way), hits it lightly (one seeded nightmare/shift/lerp pass over ~1/300 of its `tiles`/`texture`/`samples` region), plays it headlessly in its own process (frame 300) and feeds that frame to the next console. The chain repeats when `--steps` is longer than it.
- `--sound` (or a sound file as the source): a GBA sound chain. Each cart's real audio is recorded (`Emu.capture_audio`, 4 s) and becomes the next cart's samples; a picture source starts as a "picture you can hear".
- DIR: `gNN-<console>/` (cart + map, `recipe.json`, `frame.png`[, `sound.wav`], each with provenance whose `parent` is the previous generation), `generations.json` (chain + sha1 of every cart, recipe, frame and sound, hashed before the timestamped provenance goes in: same seed and source = identical file), and `generations.gif` / `.mp4` / `.strip.png` (the contact strip), via `becoming.render`.
- Tests: `tests/test_generations.py` (2-step picture chain hash-identical twice; 2-step sound chain carries real audio forward).
