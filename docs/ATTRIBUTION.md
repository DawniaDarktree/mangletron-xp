# Attribution

Every third-party ROM, tool or code idea we use, with licence and URL.

## Third-party test-ROM shelf (, 2026-10-15)

Built from source by `python3 -m romrot shelf` (= `roms/thirdparty/build.sh`, pinned commits). Built ROMs + `SHA1SUMS` live in `roms/thirdparty/`.

| ROM | Repo | Commit | Licence | sha1 |
|---|---|---|---|---|
| dmg-acid2.gb | https://github.com/mattcurrie/dmg-acid2 (+ submodule https://github.com/mattcurrie/mgblib @ 5d829bf) | 8a98ce731f96dde032ffb22ec36dc985d78fdb18 | MIT (Matt Currie) | e04b6f1b754fca299bea97fc54d00763a6f6b3ef |
| cgb-acid2.gbc | https://github.com/mattcurrie/cgb-acid2 | 04c6ca40cf75b6a93513fe596de4ab797efaff97 | MIT (Matt Currie) | c2514e74e80e10b5a6294ff49ece4ac58ca2ef0d |
| nrom-template.nes | https://github.com/pinobatch/nrom-template | d5ce5d898a32b8ef8b20b2d417f1f32b0530faa8 | GNU all-permissive (Damian Yerrick, README "Legal") | 48ca8aab712fb735052eb46e31258273abf06ac2 |

Build tool: rgbds v0.4.2 (https://github.com/gbdev/rgbds @ ede982b, MIT), built locally in `~/.cache/romrot/src` because the acid2 sources use pre-1.0 syntax that brew's rgbds 1.0.4 rejects. Needs `brew install pkgconf libpng`.
Skipped: super-tilt-bro (not attempted this run, bigger toolchain); christopherpow/nes-test-roms (no licence, never used).

## RTCV engine ideas (, 2026-10-15)

`romrot/corrupt.py` re-implements, in Python, the *behaviour* of the Real-Time Corruptor's corruption engines (Nightmare RANDOM/RANDOMTILT/TILT, Hellgenie, Distortion, Freeze, Pipe, Vector, Cluster) and its blast-radius modes (SPREAD/CHUNK/BURST) and BlastLayer idea (a recorded list of units, replayable and stackable). Source studied: RTCV, https://github.com/redscientistlabs/RTCV, MIT licence, (c) Red Scientist Labs. Lerp, smash, shift and swap are our own additions.

## GBC video player ideas (, 2026-10-15)

`romrot/gb/gbvideo.asm` and `romrot/gbvideo.py` are our own code (no third-party code copied). Ideas taken from prior art surveyed in docs/RESEARCH.md (c):
- LIJI32/GBVideoPlayer2, https://github.com/LIJI32/GBVideoPlayer2 (MIT): full-colour GBC video streamed from a large MBC5 cartridge, with palettes changed per frame. We use its "stream raw frames from MBC5" idea only; its LCD-timing tricks (hundreds of colours per frame) are not used.
- jbshelton/GBC-2bpp-Video, https://github.com/jbshelton/GBC-2bpp-Video (no licence, so ideas only): filling an 8 MiB MBC5 with uncompressed tile frames and copying them with HDMA.
- Pan Docs (https://gbdev.io/pandocs/CGB_Registers.html, https://gbdev.io/pandocs/Tile_Data.html, https://gbdev.io/pandocs/Palettes.html): HDMA, VRAM banks, BG attributes, the $8000/$8800 tile addressing that lets two screen buffers share VRAM.


## App starter carts (, 2026-11-05)

`roms/starters/favourites.nes`, `favourites.gbc` and `favourites.gba` are the
project's own art players containing Dawnia Darkstone / Letsglitchit's ten
favourite artworks recovered as `fav0.png` through `fav9.png`. The artwork remains
Dawnia's copyright; this entry does not grant a general third-party reuse licence.
The owner requested these demo art ROMs for the app. No commercial game or console
BIOS is included and no new ROM was downloaded.

Copied read-only inputs (relative to
`previews//`):

- NES: `from-art/roms/art.nes` and its map (own ca65/ld65 slideshow player).
- GBC: `gbc-tiles/art.gbc` and its map (own RGBDS tile player).
- GBA: `from-art/roms/art.gba` and its map (own ARM tile player).

The ROM binaries are byte-for-byte copies. Maps keep the original conversion
settings but replace absolute source filenames with basenames so the app does not
ship the developer's home-folder paths. SHA-256s and source origins are in
`roms/starters/manifest.json`. Originals and recovered source pictures were not
modified. These are three console versions of the existing favourites selection,
not three newly selected sets of artworks.

### Prebuilt GBA players (follow-up, 2026-11-05)

`roms/players/gba/video.bin` and `tiles.bin` are compiled from this project's
unchanged `romrot/gba/crt0.s`, `player.c`, `tiles.c` and `gba.ld`. They contain no
artwork, commercial game, console BIOS or downloaded player code. They are small
cartridge-code templates, not runnable Mac executables. Their source and output
hashes are in the adjacent manifest; `scripts/build_gba_players.py` reproduces
them. The build uses `-nostdlib` with no library link arguments. No GCC/binutils
executable is shipped with these assets. This records provenance, not a new licence
grant for the project; the release licence decision remains open in APP-LICENCES.md.

### Prebuilt NES slideshow banks (follow-up, 2026-11-05)

`roms/players/nes/slideshow.bin.zlib` contains 89 compressed fixed banks from this
project's unchanged `romrot/nes/slideshow.s` and `slideshow.cfg`. They contain only
our cartridge player, generated image-address tables and padding: no artwork,
commercial game, BIOS or downloaded player. The build assembles and links these
files without external libraries. `scripts/build_nes_players.py` reproduces the
collection and adjacent source/tool/output manifest; ca65/ld65 themselves are not
included. This is provenance, not a new project licence grant. The final bundle's
Python/zlib dependencies still need their own notices and binary inventory.

### Prebuilt GBC players (follow-up, 2026-11-05)

`roms/players/gbc/players.bin.zlib` contains three bank templates from the unchanged
project assembly `romrot/gb/gbvideo.asm` and `tiles.asm`, plus the existing standard
cartridge header populated by rgbfix. They contain no artwork, commercial game,
console BIOS or downloaded player. No external libraries are linked and no RGBDS
executable is included. `scripts/build_gbc_players.py` reproduces the templates
and their source/tool/output/operand manifest with RGBDS 1.0.4. This records
provenance, not a new project licence grant; final app redistribution clearance
and Python/zlib notices remain open in APP-LICENCES.md.
