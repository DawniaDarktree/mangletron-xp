# Under the hood

Mangletron XP is meant to work without reading any of this. This page is for people who want to get past the knobs:
which bytes live where in a cartridge, how to aim at exactly one structure, how to type your own formula, and how to
drop in an engine of your own. Everything here is also what the Workbench does when you turn a knob.

## 1. Parts of a cartridge (regions)

Every cartridge made here gets a `<rom>.map.json` beside it. `romrot map <rom>` prints its parts in plain words:

```
$ python3 -m romrot map relief.exe
  frames     3840 bytes   camera path: per frame a 3x3 rotation matrix and x, y, z position
  verts      5000 bytes   the model: x, y, z per corner
  faces     41472 bytes   one GPU packet per triangle: command+colour, corner slot, texture u,v (x3)
  order    276960 bytes   per frame: triangle numbers in drawing order
  texture  131072 bytes   the picture, 256x256, 15-bit colour
  ...
```

Aim any engine at one part with `--region`. Damage stays inside it, so the little program that plays the art is
never hit and the cartridge keeps running:

```
python3 -m romrot corrupt relief.exe --region verts --engine nightmare --step 2 --intensity 60 --out spiky.exe
python3 -m romrot corrupt show.gen   --region map   --engine nightmare --mode tilt --step 2 --intensity 900
python3 -m romrot corrupt song.gba   --region samples --engine shift --length 4096 --intensity 12
```

A part that repeats (one palette per slide, say) is several ranges; the hits are shared out by size and the recipe
records one layer per range, so `romrot replay` rebuilds the same file.

Carts made before this page existed (`nes-art`, `gbc-tiles`, `gba-tiles`, the video carts) have older map files;
`romrot map` reads those too. Every converter now writes a `regions` key too (old keys kept).

Live too: `romrot live cart.gen --region hscroll` (control-bus param `region`, `region=hscroll` in an event
script) aims every blast at one part. A part with a `ram_regions` entry is hit in work RAM (domain `ram`); any other
part is hit in the ROM file, and the domain switches to the ROM for you. The blast log and recipe record the part
name. In the Workbench, the PART selector (top-left of the video well, hidden when a cart has no map) steps through
ALL and the cart's parts, and the LCD shows the part's one-line description.

A ROM from elsewhere gets the parts its format honestly shows (NES header/prg/chr, GB bank0/header/code0/banked,
Mega Drive vectors/header/body, GBA header/body, PlayStation EXE header/body), so `romrot map` is never empty.

### What the parts are, per kind of cart

| Cart | Parts | Notes |
|---|---|---|
| NES picture show | tiles, nametable, attributes, palette | per slide |
| GBC tile pictures | regs, palette, map, attr, tiles | per slide |
| GBA tile pictures | regs, palette, map, tiles | per slide |
| GBA / GBC video | frames, palette, pixels (GBA) / attr, tiles (GBC) | `frames` = the whole run, `unit` = bytes per frame; the others are one range per frame |
| PlayStation slideshow | code, slides | `slides` is also in RAM (`ram_regions`) |
| **Mega Drive picture show** | vars, regs, palette, vscroll, hscroll, tiles, map | the first five are also copied to work RAM and re-sent to the video chip every refresh: corrupt them live (`ram_regions` in the map gives the RAM offsets) |
| **PlayStation model / relief** | pre, lens, timing, frames, verts, faces, order, texture | all of it lives in RAM while it runs; RAM offset = file offset - 0x800 + 0x10000 (`ram_regions`) |
| **Synesthesia (GBA)** | samples, palette, header | `samples` is the block that is both the picture and the sound |

### The map file format (for new converters)

```json
{"kind": "md-art", "console": "md",
 "regions": {
   "palette": {"ranges": [[2048, 2176], [40326, 40454]], "unit": 2, "what": "64 colours, 2 bytes each"},
   "verts":   {"offset": 6804, "length": 5000, "unit": 8, "what": "x, y, z per corner"}},
 "ram_regions": {"hscroll": [282, 1178]}}
```

`ranges` (list of `[start, end)` file offsets) or `offset` + `length`; `unit` = bytes per item (a tile, a colour, a
triangle packet); `what` = one plain sentence. `ram_regions` is optional: where the same part sits in the console's
work RAM, for live corruption. `romrot/hood.py` reads this; nothing else is needed for `--region` to work.

## 2. Type a formula (the `expr` engine)

```
python3 -m romrot corrupt song.gba --region samples --engine expr --length 100000 --intensity 1 \
        --expr "(t*(t>>5|t>>8))&255 if (t>>13)&1 else b"
```

The formula is run once per byte of each run and its result (low 8 bits) replaces the byte.

| Name | Meaning |
|---|---|
| `b` | the byte as it is now |
| `t` | its position counted from the start of the range (so patterns line up across runs) |
| `i` | its position inside this run |
| `n` | the run length (`--length`) |
| `r` | one random byte, new for each run (seeded) |

Arithmetic, bit operations, comparisons, `x if cond else y`, and `abs min max int sin cos`. Nothing else gets in
(no names, attributes, strings or `**`), so a formula in a shared recipe is safe to run. A byte whose formula fails
(divide by zero) is left alone. Some to try: `b ^ (t >> 3)` (default), `255 - b`, `b & 0xF0` (crush),
`(b + 128 * sin(t / 40)) % 256`, `b if t % 16 < 8 else r`. On a synesthesia cart a bytebeat formula is literally
music you can see.

## 3. Drop in your own engine

`romrot hood` prints the engines folder (`~/Library/Application Support/Mangletron XP/Engines/`, or any folders
in the `ROMROT_ENGINES` environment variable). Put a Python file there:

```python
NAME = "zipper"
ABOUT = "neighbouring bytes trade places"

def blast(buf, lo, hi, rng, p):
    """buf: the ROM (read only). lo, hi: the range you may touch. rng: a seeded random.Random.
    p: the knob values (length, step, delay, chunks, op, values, limiter).
    Return a list of (address, bytes) writes."""
    a = rng.randrange(lo, hi - p["length"])
    run = bytearray(buf[a:a + p["length"]])
    for k in range(0, len(run) - 1, 2):
        run[k], run[k + 1] = run[k + 1], run[k]
    return [(a, bytes(run))]
```

Restart, and `zipper` is in every engine list: `corrupt --engine zipper`, `live`, the Workbench ENGINE selector.
It is called once per unit of INTENSITY. Writes outside `lo..hi` or into a protected header are dropped. The writes
themselves are stored in the recipe, so a piece made with your engine replays on a machine that doesn't have it.
A file that fails to load is skipped and listed by `romrot hood`; it never stops the app.

## 4. The console's own sound

`romrot frames <rom> --audio --mp4 out.mp4` (or `--wav out.wav`) keeps what the console's sound chip actually
played. In Python: `emu.capture_audio()`, run frames, `emu.take_audio()` (16-bit stereo at `emu.sample_rate`).
Off by default, so every older output is unchanged.

## 5. Adding a way in

One entry in `WAYS` in `romrot/ways.py` (id, console, what it takes, plain name, one-line promise, builder function)
makes a converter show up in `romrot make`, `romrot make --list` and the Workbench's drag-and-drop. Write a
`regions` map and it gets `--region` for free. Hand-written players: `romrot/mipsasm.py` (PlayStation, with labels
and the geometry-engine instructions), `M68` in `romrot/mdart.py` (Mega Drive), C for the GBA in `romrot/gba/`
(built once into `roms/players/gba/`, so making a cart never needs a compiler).

A pattern worth copying (the Mega Drive cart does it): keep everything the player sends to the video or sound chip
in a table in RAM and re-send it every refresh. Each table is then a live, named thing to corrupt, and with a
"roll" switch a single wrong value travels across the screen instead of sitting still.

## Header lies and `--as`

Two ways to tell the machine something false about the cart, both recorded so a piece replays.

**`romrot lie ROM --about FIELD --to VALUE|random --seed N [--out X]`** rewrites ONE header field and re-makes the
checksums (GB header + global, GBA complement, Mega Drive ROM sum) so the cart still gets past the boot logo. The
recipe (`<out>.recipe.json`) holds the byte writes as a layer marked `"lie": true`, so `romrot replay` rebuilds it
byte for byte (a normal blast layer may never write the protected header; a lie layer may). `romrot lie ROM --list`
prints the fields. Fields, and what the libretro core really does with each (measured by `scripts/lie_sweep.py`
on our art carts + the three test ROMs; sheets in `previews/rom-workshop//`):

| Console | Field (`--about`) | Header bytes | Source | What the core does |
|---|---|---|---|---|
| NES | `mapper` | byte 6 hi nibble + byte 7 hi nibble | nesdev iNES "Flags 6/7" | **reads it**: mapper 0,3,5,7... on a UNROM cart blank it; 9, 21, 23, 25, 206 give garbled pictures; 1, 2, 4, 10, 71, 78 happen to look identical |
| NES | `mirroring`, `fourscreen`, `battery` | byte 6 bits 0, 3, 1 | nesdev | read, but invisible on a CHR-RAM slideshow (a scrolling game would show mirroring) |
| NES | `prgsize` / `chrsize` | bytes 4 / 5 | nesdev | **reads them**: a short PRG count blanks the cart; any CHR count > 0 on a CHR-RAM cart replaces the picture with a wrong-bank (empty) CHR-ROM |
| GB/GBC | `carttype` `romsize` `ramsize` | $147 $148 $149 | Pan Docs "The Cartridge Header" | SameBoy reads them; the slideshow stays in bank 0 for its first seconds, so most lies look identical at frame 260. MBC7 / HuC1 / HuC3 / pocket camera (hardware that is not there) blank the cart |
| GB/GBC | `cgbflag` | $143 | Pan Docs | **reads it**: a colour-only cart told it is plain DMG shows nothing |
| GB/GBC | `sgbflag`, `region` | $146, $14A | Pan Docs | **ignored by SameBoy** (no visible change on the 3 test ROMs) |
| Mega Drive | `region` `ramrange` `devices` `romend` | $1F0 $1B0 $190 $1A4 | plutiedev ROM header, Sega header notes | BlastEm boots all of them, no visible change on a slideshow cart; `region` would change PAL/NTSC and the language of real games |
| GBA | `gamecode` `unitcode` `version` | $AC $B3 $BC | GBATEK cartridge header | **ignored by mGBA** for our carts (it only looks the game code up for a few special-hardware games); listed anyway, with the complement byte re-made |

**`--as PRESET`** (`frames`, `live`, and the Workbench `AS` selector beside PART) answers the core's own option
variables with a preset: a Game Boy cart as GBC or plain DMG or Super Game Boy (SameBoy `sameboy_model`), PAL / Dendy
/ NTSC timing, sprite limit off, overclock, random power-on RAM (FCEUmm), 68000 clock divider and forced region
(BlastEm), LCD ghosting / colour correction / frameskip (mGBA). `romrot frames ROM --as list` prints what a core
offers. The core publishes its option list at start-up (`Emu.core_options`); each preset is checked against it, and a
renamed or dropped option is a plain error, never a silent no-op. A `live --save` recipe stores `rom.as`, and
`live --recipe` replays it. In the Workbench, changing AS restarts the cart (core options only take at load), so
corruption already running is cleared.
