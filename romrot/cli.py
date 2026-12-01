"""romrot command line."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from .emu import Emu
from .corrupt import (ENGINES, MODES, RADII, corrupt, make_recipe, recipe_path_for, replay, save_recipe, sha1, stack)
from .formats import detect
from .frames import dump_frames, write_mp4


def _main(argv=None):
    ap = argparse.ArgumentParser(prog="romrot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("frames", help="run a ROM headlessly and dump frames")
    f.add_argument("rom")
    f.add_argument("--frames", type=int, default=60)
    f.add_argument("--out", required=True, help="output directory for PNGs")
    f.add_argument("--core", help="libretro core name (default by extension)")
    f.add_argument("--mp4", help="also write an MP4 here")
    f.add_argument("--every", type=int, default=1, help="save every Nth frame as PNG")
    f.add_argument("--audio", action="store_true", help="keep the console's real sound: the MP4 gets a sound track")
    f.add_argument("--wav", help="also write the console's sound here as a .wav")
    f.add_argument("--as", dest="as_", help="run the cart as the WRONG machine (core option preset, e.g. dmg, gbc, pal, nosprites, overclock; 'list' shows them)")
    c = sub.add_parser("corrupt", help="RTC-style static corruption of a ROM file (writes <out>.recipe.json)")
    c.add_argument("rom")
    c.add_argument("--engine", choices=sorted(ENGINES), help="; ".join("%s: %s" % kv for kv in sorted(ENGINES.items())))
    c.add_argument("--mode", default="random", choices=MODES, help="nightmare flavour")
    c.add_argument("--zone", default="all", help="all | prg | chr (NES) | bank0 | banked (GB)")
    c.add_argument("--start", type=lambda x: int(x, 0), help="file offset (0x ok); narrows the zone")
    c.add_argument("--end", type=lambda x: int(x, 0))
    c.add_argument("--step", type=int, default=1, help="alignment / unit width in bytes: 1-256, powers of two (wide = chunky)")
    c.add_argument("--intensity", type=int, default=10, help="number of units; 0 = untouched copy")
    c.add_argument("--seed", type=int)
    c.add_argument("--radius", default="spread", choices=RADII, help="blast radius: spread / chunk (one area) / burst (clusters of 8)")
    c.add_argument("--length", type=int, default=16, help="bytes per unit for freeze/pipe/lerp/smash/shift/swap")
    c.add_argument("--delay", type=int, default=50, help="distortion offset")
    c.add_argument("--op", default="any", choices=["any", "shuffle", "reverse", "rotate", "hflip", "vflip", "planeswap", "invert", "hold", "sort", "swap"],
                   help="cluster operation (shuffle/reverse/rotate), tileflip operation (hflip/vflip/planeswap/invert) or "
                        "units operation (shuffle/reverse/rotate/hold/sort/swap)")
    c.add_argument("--chunks", type=int, default=4, help="cluster segments per unit; units: items per move (hold: items the held one covers)")
    c.add_argument("--unit", type=int, help="units engine: bytes per whole item (default: the --region's own item size, else 16)")
    c.add_argument("--limiter", help="vector limiter list, hex bytes e.g. '00 ff'")
    c.add_argument("--values", help="vector value list, hex bytes")
    c.add_argument("--stride", type=int, help="nightmare/shift/lerp/swap: hit only every N-th byte of the zone (e.g. 16 = one row per NES tile)")
    c.add_argument("--offset", type=int, default=0, help="with --stride: which byte of each N (0..N-1)")
    c.add_argument("--bitmask", type=lambda x: int(x, 0), help="nightmare/shift/lerp/swap: change only these bits, e.g. 0x0F")
    c.add_argument("--out", help="output ROM (default ./<name>.<engine>-<seed>.<ext>)")
    c.add_argument("--preset", help="apply a preset's static layers (slug/name) instead of --engine; see `romrot presets list`")
    c.add_argument("--expr", help="with --engine expr: the formula, e.g. \"b ^ (t >> 3)\" (b byte, t position in range, "
                   "i position in run, n run length, r random byte per run)")
    c.add_argument("--region", help="a named part of a cart made here (tiles, palette, map, verts, faces, samples, ...); "
                   "`romrot map <rom>` lists them. Damage stays inside it, so the player code is never hit")
    r = sub.add_parser("replay", help="rebuild a corrupted ROM from its recipe (byte-identical)")
    r.add_argument("recipe")
    r.add_argument("--rom", help="source ROM if it moved")
    r.add_argument("--out")
    k = sub.add_parser("stack", help="apply several recipes in order to the first recipe's ROM")
    k.add_argument("recipes", nargs="+")
    k.add_argument("--rom")
    k.add_argument("--out", required=True)
    sh = sub.add_parser("sheet", help="corrupt a ROM N ways, play each headlessly, build a labelled contact sheet + MP4s")
    sh.add_argument("rom")
    sh.add_argument("--recipes", type=int, default=12)
    sh.add_argument("--frames-at", default="60,180,600", help="comma list of frame numbers to capture")
    sh.add_argument("--seed", type=int, default=1, help="seed for the choice of recipes")
    sh.add_argument("--out", required=True)
    sh.add_argument("--start", type=lambda x: int(x, 0), help="aim every recipe at file offsets START..END (e.g. an art ROM's tiles)")
    sh.add_argument("--end", type=lambda x: int(x, 0))
    na = sub.add_parser("nes-art", help="convert images into a NES slideshow ROM (UNROM + CHR-RAM)")
    na.add_argument("images", nargs="+")
    na.add_argument("--out", required=True)
    na.add_argument("--dither", default="none", choices=["none", "ordered", "diffusion"])
    na.add_argument("--strength", type=float, default=1.0, help="dither strength (1 = default)")
    na.add_argument("--seconds", type=float, default=4.0, help="auto-advance time per image; 0 = buttons only")
    na.add_argument("--previews", help="write what-the-NES-shows PNGs here")
    gv = sub.add_parser("gb-video", help="convert a video into a Game Boy Color ROM (MBC5, up to 8 MB) that plays it")
    gv.add_argument("video")
    gv.add_argument("--out", required=True)
    gv.add_argument("--fps", type=float, default=15.0, help="30 / 20 / 15 / 12 / 10 ... (60 / whole VBlanks); faster = fewer rows")
    gv.add_argument("--rows", type=int, help="tile rows of picture (1-18, 18 = full 144 px); default = most that fit the fps")
    gv.add_argument("--seconds", type=float, help="clip length; loops a shorter source (default: whole video)")
    gv.add_argument("--start", type=float, default=0.0, help="start time in the source (s)")
    gv.add_argument("--dither", default="none", choices=["none", "ordered"])
    gv.add_argument("--preview", help="also write an MP4 of exactly what the ROM will show")
    gba = sub.add_parser("gba-video", help="convert a video into a Game Boy Advance bitmap-video ROM (up to 32 MB) that plays it")
    gba.add_argument("video")
    gba.add_argument("--out", required=True)
    gba.add_argument("--fps", type=float, default=15.0, help="60 / 30 / 20 / 15 / 12 / 10 ... (60 / whole VBlanks)")
    gba.add_argument("--mode", type=int, default=4, choices=[4, 5], help="4 = 240x160 256 colours/frame (default); 5 = 160x128 15-bit colour, stretched")
    gba.add_argument("--seconds", type=float, help="clip length; loops a shorter source (default: whole video)")
    gba.add_argument("--start", type=float, default=0.0, help="start time in the source (s)")
    gba.add_argument("--dither", default="none", choices=["none", "fs"], help="mode 4: Floyd-Steinberg dithering")
    gba.add_argument("--palette", default="frame", choices=["frame", "clip"], help="mode 4: a palette per frame, or one for the clip")
    gba.add_argument("--preview", help="also write an MP4 of exactly what the ROM will show")
    gt = sub.add_parser("gba-tiles", help="stills -> a Game Boy Advance TILE-mode slideshow ROM (tiles + tilemap + palette + registers kept apart, so corruption hits each separately)")
    gt.add_argument("images", nargs="+")
    gt.add_argument("--out", required=True)
    gt.add_argument("--seconds", type=float, default=4.0, help="time per picture")
    gt.add_argument("--tiles", type=int, default=256, help="unique 8x8 tiles per picture (1-256; fewer = blockier, more repeats)")
    gt.add_argument("--previews", help="write what-the-GBA-shows PNGs here")
    gt.add_argument("--packing", default="legacy", choices=["legacy", "rows", "columns", "hilbert"], help="tile-bank order: legacy (default, unchanged bytes), rows/columns (first occurrence across/down), hilbert (space-filling). Same picture, different damage")
    gct = sub.add_parser("gbc-tiles", help="stills -> a Game Boy Color TILE-mode slideshow ROM (tiles + map + attributes + palettes + scroll registers kept apart, so corruption hits each separately)")
    gct.add_argument("images", nargs="+")
    gct.add_argument("--out", required=True)
    gct.add_argument("--seconds", type=float, default=4.0, help="time per picture")
    gct.add_argument("--tiles", type=int, default=192, help="unique 8x8 tiles per picture (1-256; fewer = blockier, more repeats)")
    gct.add_argument("--previews", help="write what-the-GBC-shows PNGs here")
    ga = sub.add_parser("gallery", help="corrupt art ROMs many ways, auto-score, render the best as 4x stills + 10 s MP4s + INDEX.md")
    ga.add_argument("--nes", help="NES art ROM")
    ga.add_argument("--gbc", help="GBC video ROM")
    ga.add_argument("--gba", help="GBA video ROM")
    ga.add_argument("--md", help="Mega Drive picture cart")
    ga.add_argument("--psx", help="PlayStation mesh / relief cart")
    ga.add_argument("--syn", help="GBA synesthesia cart: pictures you can hear / a sound you can see")
    ga.add_argument("--out", required=True)
    ga.add_argument("--candidates", type=int, default=48, help="recipes tried per ROM")
    ga.add_argument("--picks", type=int, default=16, help="entries rendered per ROM (original + 5-step ladder + distinct picks)")
    ga.add_argument("--seed", type=int, default=7)
    ga.add_argument("--preset", help="also render presets on each ROM: favourites | all | name,name (a few per ROM, favourites likelier)")
    fa = sub.add_parser("from-art", help="the art (folder of stills and/or a video) -> NES/GBC/GBA ROMs -> v2 gallery -> out/index.html")
    fa.add_argument("source", help="folder of images/videos, or one image/video")
    fa.add_argument("--out", required=True)
    fa.add_argument("--candidates", type=int, default=40, help="recipes tried per ROM")
    fa.add_argument("--picks", type=int, default=12, help="entries per ROM (original + 5-step ladder + distinct picks)")
    fa.add_argument("--seed", type=int, default=7)
    fa.add_argument("--seconds", type=float, default=10.0, help="video clip length for the GBC/GBA carts")
    fa.add_argument("--preset", help="also render presets on each ROM: favourites | all | name,name (a few per ROM, favourites likelier)")
    ps = sub.add_parser("ps1-slideshow", help="folder of images -> one PS1 EXE that cycles through them (up to 14, 2 MB RAM)")
    ps.add_argument("source", help="folder of images, or one image")
    ps.add_argument("--out", required=True, help="EXE to write")
    ps.add_argument("--seconds", type=float, default=3.0, help="seconds per slide")
    ps.add_argument("--preview", help="also run it in the emulator and write show.mp4 + sheet.png into this folder")
    pm = sub.add_parser("ps1-mesh", help="3D -> PS1: an .obj model, or a picture pushed into relief, spun on the real "
                        "PlayStation geometry engine; verts / camera / faces / draw order / texture each corrupt separately")
    pm.add_argument("source", nargs="?", help="a Wavefront .obj, or a picture (becomes a relief unless --shape is given)")
    pm.add_argument("--out", required=True, help="EXE to write (a .map.json with the named regions lands beside it)")
    pm.add_argument("--texture", help="picture wrapped on the model (default: the source picture, else a test checker)")
    pm.add_argument("--shape", choices=["relief", "torus", "sphere", "knot", "sheet"], help="built-in model instead of an .obj")
    pm.add_argument("--frames", type=int, default=120, help="animation frames in the loop (1-360)")
    pm.add_argument("--path", default="spin", choices=["spin", "tumble", "wobble", "orbit"], help="camera move")
    pm.add_argument("--fps", type=float, default=30, help="animation speed (60 / whole refreshes)")
    pm.add_argument("--max-faces", type=int, default=1200, help="simplify bigger models down to this many triangles (max 2400)")
    pm.add_argument("--detail", type=int, default=24, help="grid fineness of built-in shapes (4-34)")
    pm.add_argument("--depth", type=float, default=0.45, help="relief height")
    pm.add_argument("--cull", action="store_true", help="skip triangles facing away (cleaner solid models; off = see-through tangles)")
    pm.add_argument("--preview", help="also run it and write mesh.mp4 + mesh-sheet.png into this folder")
    mk = sub.add_parser("make", help="THE FRONT DOOR: pictures, a video, a sound or a 3D model -> a cartridge. Picks a sensible "
                        "way in, tells you the others; `romrot make --list` shows every way")
    mk.add_argument("sources", nargs="*", help="pictures (or a folder), OR one video, OR one sound, OR one .obj (plus a texture picture)")
    mk.add_argument("--for", dest="console", choices=["nes", "gbc", "gba", "md", "psx"], help="which console's cartridge")
    mk.add_argument("--way", help="exact way in (ids from --list)")
    mk.add_argument("--out", help="cartridge to write (default: ./<source name>.<way>.<ext>)")
    mk.add_argument("--seconds", type=float, help="seconds per picture, or how much of a video / sound to use")
    mk.add_argument("--texture", help="3D: picture wrapped on the model")
    mk.add_argument("--skip", type=int, help="any-*: header bytes to leave out")
    mk.add_argument("--stride", type=int, help="any-*: bytes between the ones used (corners: between corners, min 6)")
    mk.add_argument("--width", type=int, help="any-tiles: picture width in pixels (default 240)")
    mk.add_argument("--look", choices=["scope", "heat", "bone", "candy"], help="any-tiles: palette look")
    mk.add_argument("--list", action="store_true", help="show every way in, by what you have")
    mda = sub.add_parser("md-art", help="stills -> a Sega Mega Drive / Genesis slideshow cart whose registers, colours and "
                         "per-line / per-column scroll tables are re-sent from RAM every refresh (each a separate thing to corrupt)")
    mda.add_argument("images", nargs="+", help="pictures, or one folder of pictures (up to 96)")
    mda.add_argument("--out", required=True, help="ROM to write (.gen); a .map.json with the named regions lands beside it")
    mda.add_argument("--seconds", type=float, default=4.0, help="seconds per picture")
    mda.add_argument("--wave", type=int, default=0, help="start with a sine wobble this many pixels wide in the line-scroll table")
    mda.add_argument("--hroll", action="store_true", help="roll the line-scroll table every refresh (damage travels up the screen)")
    mda.add_argument("--vroll", action="store_true", help="roll the column-scroll table (damage travels sideways)")
    mda.add_argument("--cycle", action="store_true", help="colour cycling: roll the 64 colours")
    mda.add_argument("--previews", help="write what each converted picture should look like into this folder")
    sy = sub.add_parser("synesthesia", help="sound <-> picture (GBA): the same cartridge bytes are shown as pixels AND played "
                        "as sound. Audio in = a sound you can see; pictures in = pictures you can hear; video in = video that sings")
    sy.add_argument("sources", nargs="+", help="one audio file, one video, or pictures / a folder of pictures")
    sy.add_argument("--out", required=True, help="GBA ROM to write (a .map.json with the named regions lands beside it)")
    sy.add_argument("--rate", type=float, default=18157, help="sample rate in Hz; snapped to the nearest drift-free one "
                    "(10512, 13379, 15888, 18157, 21024, 26758, 31776)")
    sy.add_argument("--seconds", type=float, help="how much of the audio (default 60) or video (default 10) to use")
    sy.add_argument("--look", default="scope", choices=["scope", "heat", "bone", "candy"], help="sound in: colours for loudness")
    sy.add_argument("--palette-from", help="sound in: take the 256 colours from this picture instead of --look")
    sy.add_argument("--fps", type=float, default=12, help="video in: frames per second")
    sy.add_argument("--snap", type=int, help="UNDER THE HOOD: the view cursor sticks to multiples of this many bytes "
                    "(240 = scroll by rows, 38400 = whole pages; odd values shear the picture)")
    sy.add_argument("--preview", help="also run it and write synesthesia.mp4 (with the console's sound) into this folder")
    mp_ = sub.add_parser("map", help="UNDER THE HOOD: list a cart's named regions (what lives where), for --region")
    mp_.add_argument("rom")
    mp_.add_argument("--json", action="store_true", help="print the regions as JSON")
    li = sub.add_parser("lie", help="HEADER LIES: rewrite ONE header field (mapper, cart type, region, ...) and re-make the checksums so the cart still boots; recipe records it")
    li.add_argument("rom", nargs="?")
    li.add_argument("--about", help="the field to lie about (see --list)")
    li.add_argument("--to", default="random", help="the false value (a name from --list, a number, or random)")
    li.add_argument("--seed", type=int, default=1)
    li.add_argument("--out", help="ROM to write (default: <rom>.lie-<about>.<ext>); <out>.recipe.json lands beside it")
    li.add_argument("--list", action="store_true", help="list this cart's lie-able fields and values")
    sub.add_parser("hood", help="UNDER THE HOOD: where drop-in engines go, which ones loaded, and how to write one")
    lv = sub.add_parser("live", help="real-time corruption while the game runs headlessly (RTC-style); records MP4")
    lv.add_argument("rom", nargs="?", help="ROM to run (or give --recipe)")
    lv.add_argument("--engine", default="nightmare", choices=sorted(ENGINES), help="hellgenie/freeze/pipe hold their units every frame (max --max-infinite); distortion writes back after --delay frames")
    lv.add_argument("--mode", default="random", choices=MODES)
    lv.add_argument("--domain", default="ram", help="ram | vram | nametable | palette | oam | ewram | hram | rom | prg | chr | bank0 | banked (--list-domains)")
    lv.add_argument("--every", "--error-delay", dest="every", type=int, default=30, help="frames between blasts (RTC Error Delay)")
    lv.add_argument("--intensity", type=int, default=8, help="units per blast")
    lv.add_argument("--radius", default="spread", choices=RADII, help="RTC blast radius")
    lv.add_argument("--step", type=int, default=1, help="unit width / alignment: 1-256, powers of two (wide = chunky)")
    lv.add_argument("--length", type=int, default=4, help="bytes per unit for pipe/lerp/smash/shift/swap/freeze-like engines")
    lv.add_argument("--delay", type=int, default=50, help="distortion: frames before the backed-up bytes come back")
    lv.add_argument("--max-infinite", type=int, default=50, help="cap on live hellgenie/freeze/pipe units (RTC: 50)")
    lv.add_argument("--lo", type=lambda x: int(x, 0), help="narrow the domain: first offset (file offset for ROM domains)")
    lv.add_argument("--hi", type=lambda x: int(x, 0))
    lv.add_argument("--region", help="aim at one named part of the cart (see `romrot map`): its work-RAM copy if it has one, else its ROM range")
    lv.add_argument("--stride", type=int, help="nightmare/shift/lerp/swap: hit only every N-th byte of the domain (e.g. 16 = one row per NES tile)")
    lv.add_argument("--unit", type=int, default=16, help="units engine: bytes per whole item (16 = a 2bpp tile, 32 = a 4bpp tile, 2 = a colour)")
    lv.add_argument("--op", default="any", choices=["any", "shuffle", "reverse", "rotate", "hold", "sort", "swap"], help="units engine operation")
    lv.add_argument("--chunks", type=int, default=4, help="units engine: items per move")
    lv.add_argument("--offset", type=int, default=0, help="with --stride: which byte of each N (0..N-1)")
    lv.add_argument("--bitmask", type=lambda x: int(x, 0), help="nightmare/shift/lerp/swap: change only these bits, e.g. 0x0F")
    lv.add_argument("--seed", type=int, default=1)
    lv.add_argument("--frames", type=int, default=600)
    lv.add_argument("--start-at", type=int, default=0, help="frame where corruption starts (clean savestate taken here)")
    lv.add_argument("--events", help="timed controls, e.g. '300:stop,360:restore,400:engine=freeze,400:start,500:save=x.live.json'")
    lv.add_argument("--pad", default="script", choices=["script", "none"], help="scripted joypad (Start, walk, A/B) or nothing")
    lv.add_argument("--record", help="write the session as MP4")
    lv.add_argument("--audio", dest="audio", action="store_true", default=None,
                    help="put the console's sound in the --record MP4 (on by itself for synesthesia carts; --no-audio turns that off)")
    lv.add_argument("--no-audio", dest="audio", action="store_false")
    lv.add_argument("--scale", type=int, default=3)
    lv.add_argument("--save", help="write a live recipe at the end (stockpile; replay with --recipe)")
    lv.add_argument("--recipe", help="replay a saved live recipe frame for frame")
    lv.add_argument("--core")
    lv.add_argument("--as", dest="as_", help="run the cart as the WRONG machine (core option preset, e.g. dmg, gbc, pal, nosprites, overclock); recorded in the live recipe")
    lv.add_argument("--list-domains", action="store_true")
    lv.add_argument("--preset", help="play a preset (slug/name) on the ROM: its static layers, then its live layers (layer 0 + timed swaps)")
    lv.add_argument("--auto-rewind", action="store_true", help="when the game breaks (black / one colour / frozen), rewind to just before it (see --auto-rewind-mode)")
    lv.add_argument("--auto-rewind-mode", choices=["reseed", "stop"], default="reseed",
                     help="after an auto-rewind: reseed = keep corrupting with a new seed (3 breaks in ~10 s halve the intensity), stop = stop corrupting (default: reseed)")
    lv.add_argument("--metrics", help="write the break detector's per-frame metric as JSON lines")
    lv.add_argument("--wiggle", choices=["dirty", "sag", "tap"], help="wiggle the cart from --start-at to the end: transient damage that comes back clean "
                     "(dirty = random 1-6 frame bursts, sag = grows, tap = one knock a second). Blasts stay off unless you pass --start-at or a start event; "
                     "time it yourself with --events 'F:wiggle=on,F:wiggle=off,F:wiggle_tap'")
    lv.add_argument("--wiggle-amount", type=int, default=40, help="wiggle: how often and how bad, 1-100")
    lv.add_argument("--wiggle-domain", default="auto", help="what the flaky contact garbles (auto = vram, else nametable, else chr/rom)")
    lv.add_argument("--dirty-pins", default="", help="dirty cartridge contacts: tarnished cart pins from the first frame, e.g. "
                     "'A3+D5' (A0..An address lines, D0..D7 data lines); every ROM read through them flickers, re-rolled each second. "
                     "Change them on the way with --events 'F:dirty_pins=A7,F:dirty_pins=none'")
    lv.add_argument("--dirty-amount", type=int, default=40, help="dirty contacts: how often the tarnished pins misread, 1-100")
    lv.add_argument("--dirty-code", action="store_true", help="dirty contacts also hit the cart's program (authentic; usually crashes for good)")
    ss = sub.add_parser("state", help="FREEZE-FRAME SURGERY: stop at a frame, corrupt a stretch of the console's whole frozen "
                        "state (video RAM, chip registers, CPU, sound: see --map), load it back and keep playing; records MP4")
    ss.add_argument("rom")
    ss.add_argument("--map", action="store_true", help="list this console's state stretches (name, size, known-safe or worker-checked) and stop")
    ss.add_argument("--stretch", default="vram", help="which stretch: vram, cpu, sound, video, ram, all, ... (see --map)")
    ss.add_argument("--at", type=int, default=120, help="frame of the first surgery")
    ss.add_argument("--repeat", type=int, default=1, help="how many surgeries")
    ss.add_argument("--gap", type=int, default=30, help="frames between repeated surgeries")
    ss.add_argument("--engine", default="nightmare", choices=sorted(ENGINES), help="hellgenie / freeze / pipe are held every frame after the cut")
    ss.add_argument("--mode", default="random", choices=MODES)
    ss.add_argument("--intensity", type=int, default=64, help="units per surgery")
    ss.add_argument("--radius", default="spread", choices=RADII)
    ss.add_argument("--step", type=int, default=1)
    ss.add_argument("--length", type=int, default=4)
    ss.add_argument("--unit", type=int, default=16)
    ss.add_argument("--op", default="any", choices=["any", "shuffle", "reverse", "rotate", "hold", "sort", "swap"])
    ss.add_argument("--chunks", type=int, default=4)
    ss.add_argument("--max-infinite", type=int, default=50)
    ss.add_argument("--lo", type=lambda x: int(x, 0), help="narrow the stretch: first state offset")
    ss.add_argument("--hi", type=lambda x: int(x, 0))
    ss.add_argument("--seed", type=int, default=1)
    ss.add_argument("--frames", type=int, default=360)
    ss.add_argument("--pad", default="script", choices=["script", "none"])
    ss.add_argument("--out", help="MP4 of the session")
    ss.add_argument("--clean", help="also write the same run with no surgery to this MP4")
    ss.add_argument("--save", help="live recipe to write (default: beside --out); replay with `romrot live --recipe`")
    ss.add_argument("--scale", type=int, default=3)
    ss.add_argument("--core")
    sc_ = sub.add_parser("_statecheck")
    sc_.add_argument("args", nargs=4)
    wn = sub.add_parser("window", help="watch and steer a live corruption session in a window (keys: H for help); --record writes MP4")
    wn.add_argument("rom")
    wn.add_argument("--engine", default="nightmare", choices=sorted(ENGINES))
    wn.add_argument("--domain", default="ram")
    wn.add_argument("--every", type=int, default=30)
    wn.add_argument("--intensity", type=int, default=8)
    wn.add_argument("--seed", type=int, default=1)
    wn.add_argument("--scale", type=int, default=3)
    wn.add_argument("--stride", type=int, help="nightmare/shift/lerp/swap: hit only every N-th byte of the domain")
    wn.add_argument("--offset", type=int, default=0, help="with --stride: which byte of each N (0..N-1)")
    wn.add_argument("--bitmask", type=lambda x: int(x, 0), help="nightmare/shift/lerp/swap: change only these bits, e.g. 0x0F")
    wn.add_argument("--start", action="store_true", help="begin corrupting immediately (else press SPACE)")
    wn.add_argument("--record", help="write the session as MP4")
    wn.add_argument("--audio", dest="audio", action="store_true", default=None,
                    help="put the console's sound in the --record MP4 (on by itself for synesthesia carts; --no-audio turns that off)")
    wn.add_argument("--no-audio", dest="audio", action="store_false")
    wn.add_argument("--stash-dir", default="stockpile", help="where S saves live recipes")
    wn.add_argument("--max-frames", type=int, help="quit after N frames (default: until you quit)")
    wn.add_argument("--keys", help="scripted keypresses for demos/tests, e.g. '120:e,200:up,300:shift+d'")
    wn.add_argument("--core")
    wn.add_argument("--preset", help="start from a preset (slug/name): its static layers and its first live layer; keys still steer")
    wn.add_argument("--auto-rewind", action="store_true", help="when the game breaks (black / one colour / frozen), rewind to just before it (see --auto-rewind-mode)")
    wn.add_argument("--auto-rewind-mode", choices=["reseed", "stop"], default="reseed",
                     help="after an auto-rewind: reseed = keep corrupting with a new seed (3 breaks in ~10 s halve the intensity), stop = stop corrupting (default: reseed)")
    wn.add_argument("--wiggle", nargs="?", const="dirty", choices=["dirty", "sag", "tap"],
                     help="flaky cart: dirty/sag start wiggling at once; tap waits for W. Hold W to wiggle, Shift+W mode, [ ] amount")
    wn.add_argument("--wiggle-amount", type=int, default=40, help="wiggle: how often and how bad, 1-100")
    wn.add_argument("--wiggle-domain", default="auto", help="what the flaky contact garbles (auto = vram, else nametable, else chr/rom)")
    bn = sub.add_parser("bench", help="the Workbench: a gaudy 2002-plugin GUI around a live session (knobs, BLAST, REWIND, pads, presets, REC)")
    bn.add_argument("rom", nargs="?", help="ROM to load (default: the NES test cart; OPEN ROM or drag-and-drop swaps it)")
    bn.add_argument("--skin", default="chrome", help="skin folder under romrot/skins/ (chrome, hypercandy)")
    bn.add_argument("--engine", default="nightmare", choices=sorted(ENGINES))
    bn.add_argument("--domain", default="ram")
    bn.add_argument("--every", type=int, default=30)
    bn.add_argument("--intensity", type=int, default=8)
    bn.add_argument("--stride", type=int, help="nightmare/shift/lerp/swap: hit only every N-th byte of the domain")
    bn.add_argument("--offset", type=int, default=0, help="with --stride: which byte of each N (0..N-1)")
    bn.add_argument("--bitmask", type=lambda x: int(x, 0), help="nightmare/shift/lerp/swap: change only these bits, e.g. 0x0F")
    bn.add_argument("--seed", type=int, default=1)
    bn.add_argument("--core")
    bn.add_argument("--as", dest="as_", help="start the cart as the WRONG machine (core option preset; the AS selector changes it live)")
    bn.add_argument("--start", action="store_true", help="begin corrupting immediately (else press BLAST!)")
    bn.add_argument("--stash-dir", default="stockpile", help="where STASH saves live recipes")
    bn.add_argument("--rec-dir", default=str(Path.home() / "Movies" / "Mangletron XP" / "Recordings"), help="where REC writes MP4s (clean game frames)")
    bn.add_argument("--harvest-dir", default=str(Path.home() / "Movies" / "Mangletron XP" / "Harvest"), help="where HARVEST and MAKE ROM write their session folders (session-<time>/)")
    bn.add_argument("--session", help="session folder name inside --harvest-dir (default: session-<time>)")
    bn.add_argument("--max-frames", type=int, help="quit after N frames")
    bn.add_argument("--script", help="timed mouse/key events for demos/tests, e.g. '30:click:blast,60:drag:intensity:80,90:shiftclick:pad3,120:key:e,200:shot:a.png,300:quit'")
    bn.add_argument("--record-gui", help="write the whole Workbench window as MP4 (half frame rate)")
    bn.add_argument("--audio", dest="audio", action="store_true", default=None,
                    help="REC and HARVEST clips carry the console's sound (on by itself for synesthesia carts; --no-audio turns that off)")
    bn.add_argument("--no-audio", dest="audio", action="store_false")
    bn.add_argument("--log", help="write the session's control-bus log(s) as JSON (replays headlessly)")
    vj = sub.add_parser("vj", help="auto-VJ: cycle ROMs, drift corruption on LFOs + jumps, crossfade/cut, write a long MP4 + timeline JSON")
    vj.add_argument("roms", nargs="*")
    vj.add_argument("--minutes", type=float, default=2.0)
    vj.add_argument("--seed", type=int, default=1)
    vj.add_argument("--out", default="vj.mp4")
    vj.add_argument("--timeline", help="re-render a saved <out>.timeline.json exactly (ROMs from the file)")
    vj.add_argument("--presets", help="drift between sweet spots: favourites | all | name,name (ROMs optional: presets bring their own)")
    vj.add_argument("--window", action="store_true", help="also show it fullscreen while rendering (Esc closes; off by default)")
    vs = sub.add_parser("_vjseg")
    vs.add_argument("seg")
    vs.add_argument("npy")
    vs.add_argument("extra", type=int)
    sa = sub.add_parser("sanitize", help="shrink a recipe to the 1-3 byte writes that cause the look (RTC Sanitize Tool, automatic)")
    sa.add_argument("recipe")
    sa.add_argument("--rom")
    sa.add_argument("--out", help="minimal recipe (default <recipe>.min.recipe.json)")
    sa.add_argument("--frames-at", default="60,180,300", help="frames compared with the clean run")
    sa.add_argument("--threshold", type=float, help="fraction of pixels that must differ to count as glitched (default: the recipe's, else 0.01)")
    sa.add_argument("--keep", type=float, help="also require this share of the full recipe's difference (default 0.5)")
    sa.add_argument("--goal", type=int, default=3, help="stop once this few units remain")
    st = sub.add_parser("stockpile", help="keep stashes (recipe + savestate + thumbnail) in a folder")
    st.add_argument("action", choices=["add", "list", "render"])
    st.add_argument("name", nargs="?")
    st.add_argument("--dir", default="stockpile")
    st.add_argument("--recipe", help="add: static recipe json")
    st.add_argument("--rom")
    st.add_argument("--frame", type=int, default=240, help="add: frame for the savestate + thumbnail")
    st.add_argument("--note", default="")
    st.add_argument("--frames", type=int, default=300, help="render: frames to record")
    st.add_argument("--out", help="render: MP4 path")
    ma = sub.add_parser("mash", help="mash-ups: stack blast layers across stashes, graft zones from ROM A into B, breed two recipes (seeded, replayable)")
    ma.add_argument("mode", choices=["layers", "graft", "breed", "replay", "toggle"])
    ma.add_argument("inputs", nargs="+", help="layers: ONTO SRC...; graft: DONOR INTO; breed: A B; replay/toggle: a mash recipe "
                    "(an input is a ROM, *.recipe.json, *.live.json, a stockpile stash or a Workbench piece folder)")
    ma.add_argument("--out", help="output ROM (writes <out>.recipe.json); replay: optional; toggle: default rewrites in place")
    ma.add_argument("--off", default="", help="layers: comma list of layer numbers to switch off; toggle: the layer number to flip")
    ma.add_argument("--zone", default="chr", help="graft: source zone (chr, prg, frames, bank0, banked, all); mapped to the target's matching zone")
    ma.add_argument("--pieces", type=int, default=0, help="graft: N seeded random chunks instead of the whole zone")
    ma.add_argument("--chunk", type=int, default=256, help="graft: bytes per chunk with --pieces")
    ma.add_argument("--src-start", type=lambda x: int(x, 0), help="graft: offset inside the source zone")
    ma.add_argument("--len", dest="length", type=lambda x: int(x, 0), help="graft: bytes to copy")
    ma.add_argument("--dst-start", type=lambda x: int(x, 0), help="graft: offset inside the target zone (default = --src-start)")
    ma.add_argument("--seed", type=int, default=1)
    ma.add_argument("--cross", default="onepoint", choices=["onepoint", "uniform"], help="breed: crossover")
    ma.add_argument("--mutate", type=float, default=0.1, help="breed: chance each child unit mutates")
    ma.add_argument("--onto", type=int, default=0, choices=[0, 1], help="breed: child lives on parent A's ROM (0) or B's (1)")
    hu = sub.add_parser("hunt", help="sweet-spot hunter: search engine x domain x intensity for glitched-but-alive candidates (+ combos)")
    hu.add_argument("roms", nargs="*")
    hu.add_argument("--out", required=True, help="pool folder (index.json, cNNN/recipe.json + clip.mp4 + stills, sheet-*.png)")
    hu.add_argument("--budget", type=int, default=160, help="emulator probes per ROM for the single-engine search")
    hu.add_argument("--engines", help="comma list to limit engines")
    hu.add_argument("--domains", help="comma list: static zone / live domain names, or 'static' / 'live'")
    hu.add_argument("--combos", type=int, default=12, help="combo stacks tried per ROM")
    hu.add_argument("--jobs", type=int, default=6, help="emulator processes at once")
    hu.add_argument("--mutate", help="a candidate recipe.json: make --n seeded neighbours of it instead of hunting")
    hu.add_argument("--n", type=int, default=8)
    hu.add_argument("--reindex", action="store_true", help="rebuild --out's index.json + sheets from its cNNN/recipe.json")
    hu.add_argument("--seed", type=int, default=1, help="--mutate seed")
    hu.add_argument("--refresh", action="store_true", help="after hunting (or alone, on an existing --out pool) merge the new finds into presets/ without renaming or rewriting existing presets")
    hp = sub.add_parser("_hunt")
    hp.add_argument("args", nargs="+")
    pb = sub.add_parser("_probe")
    pb.add_argument("args", nargs=3)
    mg = sub.add_parser("_mashgrab")
    mg.add_argument("args", nargs=3)
    gp_ = sub.add_parser("_genplay")
    gp_.add_argument("args", nargs=5)
    gn = sub.add_parser("generations", help="GENERATIONS: a photocopy of a photocopy across consoles (cart -> light "
                        "corruption -> frame -> next console's cart ...): per-generation carts + recipes + frames, "
                        "a contact strip and a becoming GIF")
    gn.add_argument("source", help="a picture (or a sound, for a sound chain)")
    gn.add_argument("--steps", type=int, default=5, help="generations (default 5)")
    gn.add_argument("--chain", default="nes,gbc,md,psx,gba", help="consoles in turn, repeating (default nes,gbc,md,psx,gba)")
    gn.add_argument("--seed", type=int, default=1)
    gn.add_argument("--sound", action="store_true", help="a sound chain on the GBA: record each cart's audio and feed it "
                    "in as the next cart's samples (a picture source starts as a picture you can hear)")
    gn.add_argument("--out", required=True, help="output folder")
    ma_ = sub.add_parser("mash-art", help="mash 1-6 pictures into ONE art cartridge, corrupt it, keep one frame (960x1200 PNG + .recipe.json)")
    ma_.add_argument("pictures", nargs="+", help="1 to 6 stills of any size")
    ma_.add_argument("--seed", type=int, default=1)
    ma_.add_argument("--out", required=True, help="output PNG (the recipe lands beside it as <name>.recipe.json)")
    ma_.add_argument("--console", choices=["nes", "gba", "any"], default="any")
    ma_.add_argument("--json", action="store_true", help="print ONE line of JSON (image, recipe, console, desc) and nothing else")
    ma_.add_argument("--keep-rom", help="also write CLEAN/CORRUPTED ROMs here (so the recipe's replay command can run)")
    ob = sub.add_parser("onebyte", help="ONE BYTE WONDERS: try single-byte / single-bit edits in the tile, map, palette, register "
                        "and code zones, play each, keep the top N distinct looks (sheet.png + recipes + clips)")
    ob.add_argument("rom")
    ob.add_argument("--out", required=True, help="output folder (sheet.png, finds/, onebyte.json[, gallery.html])")
    ob.add_argument("--top", type=int, default=24, help="finds to keep (default 24)")
    ob.add_argument("--seed", type=int, default=1)
    ob.add_argument("--budget", type=int, default=160, help="edits to try, split across zones (default 160)")
    ob.add_argument("--jobs", type=int, help="ROMs played at once (default: CPU count, max 8)")
    ob.add_argument("--gallery", action="store_true", help="also write gallery.html (clips + replay commands)")
    lb = sub.add_parser("label", help="CART LABEL MAKER: title a finished piece (ROM header + checksums), render a cartridge "
                        "label, box front and sticker PNG beside it")
    lb.add_argument("piece", help="the piece: its base path, PNG or .recipe.json (a cart <base>.nes/.gbc/.gb/.gba beside it is retitled)")
    lb.add_argument("--title", help="your own title (default: from the word bank by seed)")
    lb.add_argument("--seed", type=int, help="title/serial/colours seed (default: the piece's seed)")
    lb.add_argument("--rom", help="retitle this ROM instead of the cart beside the piece (written as <base>.<ext>)")
    be = sub.add_parser("becoming", help="a piece's story step by step (starter -> quantize -> tiles -> clean cart -> each blast -> final): GIF + MP4 + filmstrip PNG")
    be.add_argument("target", nargs="+", help="a <piece>.becoming/ folder (re-render its kept steps), or art: one still, 2-6 stills (a mash-up cart) or one video (GBC)")
    be.add_argument("--out", help="output base: writes OUT.gif, OUT.mp4, OUT.strip.png (+ OUT.becoming/ steps, OUT.recipe.json)")
    be.add_argument("--console", choices=["nes", "gbc", "gba"], help="cart to build from art (default nes; gbc for video)")
    be.add_argument("--seed", type=int, default=1)
    be.add_argument("--layers", type=int, default=3, help="blast layers, one step each (default 3)")
    pc = sub.add_parser("piece", help="ONE factory piece: sources -> art cart -> a curated preset (favourites first, rotating by seed) -> PNG + recipe + provenance + becoming GIF/filmstrip")
    pc.add_argument("pictures", nargs="+", help="1-3 stills (png/jpg)")
    pc.add_argument("--console", choices=["nes", "gbc", "gba", "md", "psx", "syn"], default="nes")
    pc.add_argument("--seed", type=int, default=1)
    pc.add_argument("--preset", help="force a preset slug/name (default: pick for the console by seed)")
    pc.add_argument("--region", help="md/psx/syn carts: aim the damage at one named part of the cart (tiles, palette, verts, samples... see `romrot map`)")
    pc.add_argument("--size", default="960x1200", help="WIDTHxHEIGHT of the PNG")
    pc.add_argument("--out", required=True, help="output PNG; OUT.recipe.json/.gif/.mp4/.strip.png land beside it")
    pc.add_argument("--json", action="store_true", help="print ONE line of JSON and nothing else")
    bt = sub.add_parser("batch", help="unattended factory: N pieces from a folder of sources with presets, provenance, becoming GIFs, contact-sheet.png, index.html")
    bt.add_argument("sources", nargs="+", help="image files and/or folders (searched recursively)")
    bt.add_argument("--n", type=int, default=12)
    bt.add_argument("--seed", type=int, default=1)
    bt.add_argument("--out", required=True, help="output folder (re-running resumes: finished pieces are kept)")
    bt.add_argument("--consoles", default="nes,gbc,gba", help="comma list rotated through (default nes,gbc,gba; also md, psx, syn)")
    bt.add_argument("--singles", action="store_true", help="no 3-picture mash-up pieces")
    gp = sub.add_parser("_gplay")
    gp.add_argument("args", nargs="+")
    pl = sub.add_parser("_play")
    pl.add_argument("args", nargs=4)
    sub.add_parser("shelf", help="rebuild the third-party test-ROM shelf (roms/thirdparty) from pinned sources")
    ps_ = sub.add_parser("presets", help="the preset library: list | show | render | apply | pick")
    ps_.add_argument("action", choices=["list", "show", "render", "apply", "pick"])
    ps_.add_argument("name", nargs="?", help="preset slug or name (apply: then the ROM; pick: a console)")
    ps_.add_argument("rom", nargs="?")
    ps_.add_argument("--console", choices=["nes", "gbc", "gba"], help="list/pick: only this console")
    ps_.add_argument("--look", help="list: only this look")
    ps_.add_argument("--seed", type=int, default=1, help="pick: seed")
    ps_.add_argument("--from", dest="spec", default="all", help="pick: favourites | all | name,name (default all; favourites likelier either way)")
    ps_.add_argument("--out", help="apply: the corrupted ROM to write")
    ps_.add_argument("--mp4", help="render: write a 4 s MP4 here")
    ps_.add_argument("--stills", help="render: write f040/f120/f200 PNGs into this folder")
    pr = sub.add_parser("preset", help="curated presets (presets/<console>/<slug>.json): list them, or play one on its ROM or yours")
    pr.add_argument("name", nargs="?", help="preset slug or path (omit to list)")
    pr.add_argument("--rom", help="play it on this ROM instead (same console; static layers re-aimed at the same zone)")
    pr.add_argument("--mp4", help="write a 4 s MP4 here")
    pr.add_argument("--stills", help="write f040/f120/f200 PNGs into this folder")
    sc = sub.add_parser("save-cart", help="one image -> a NES cart that keeps its picture in its battery save (for graffiti)")
    sc.add_argument("image")
    sc.add_argument("--out", required=True)
    sc.add_argument("--dither", default="none", choices=["none", "ordered", "diffusion"])
    gf = sub.add_parser("graffiti", help="scribble on a game's battery save (.sav) and let the game draw the damage; writes OUT.sav + recipe")
    from .graffiti import GRAFFITI_ENGINES, ZONES
    gf.add_argument("rom")
    gf.add_argument("--out", required=True, help="the scribbled .sav to write (+ <out>.recipe.json)")
    gf.add_argument("--sav", help="the save to start from (default: boot the game on a blank save and take the save it writes)")
    gf.add_argument("--engine", default="spray", choices=sorted(GRAFFITI_ENGINES),
                    help="; ".join("%s: %s" % kv for kv in sorted(GRAFFITI_ENGINES.items())))
    gf.add_argument("--zone", default="all", choices=["all"] + list(ZONES), help="all, or (save-cart saves) picture | tiles | map | colours | palette")
    gf.add_argument("--intensity", type=int, default=10)
    gf.add_argument("--seed", type=int, default=0)
    gf.add_argument("--length", type=int, default=16, help="spray stroke length / bytes per unit")
    gf.add_argument("--width", type=int, default=32, help="spray: bytes per row (32 = a NES nametable row)")
    gf.add_argument("--frames", type=int, default=60, help="frames to play before the shot")
    gf.add_argument("--shot", help="PNG of the game running on the scribbled save")
    gf.add_argument("--before", help="PNG of the game running on the untouched save")
    gf.add_argument("--core", help="libretro core name (default by extension)")
    gf.add_argument("--retries", type=int, default=8, help="if the game draws a flat screen, try up to N derived seeds "
                    "and keep the first non-flat shot (tries land in the recipe; 0 = no retry, default 8)")
    la = sub.add_parser("logo-art", help="the picture/word (or a glitched old logo) -> the 48x8 boot logo in a GB/GBC cart header")
    la.add_argument("image", nargs="?", help="picture to turn into the 48x8 logo (dark = ink)")
    la.add_argument("--text", help="a word instead of a picture (3x5 letters, up to 12)")
    la.add_argument("--glitch", type=int, metavar="SEED", help="corrupt the logo the cart already holds (or the new one)")
    la.add_argument("--flips", type=int, default=24, help="--glitch: bit flips (plus 3 smeared bytes)")
    la.add_argument("--in", dest="inp", required=True, help="the .gb/.gbc cart to start from")
    la.add_argument("--out", required=True)
    la.add_argument("--fit", default="crop", choices=["crop", "squash"], help="crop = busiest 6:1 band, squash = whole picture")
    la.add_argument("--threshold", type=float, help="0-255 ink cut-off (default: the picture's mean)")
    la.add_argument("--invert", action="store_true")
    la.add_argument("--preview", help="PNG of the 48x8 logo at 8x")
    la.add_argument("--strip", help="PNG strip of the boot sequence in SameBoy")
    la.add_argument("--model", default="gbc", choices=["gbc", "dmg", "auto"],
                    help="--strip: gbc = SameBoy CGB boot (logo small under SAMEBOY), dmg = classic 2x scroll-down")
    a = ap.parse_args(argv)
    if a.cmd == "logo-art":
        from . import logoart as LA
        try:
            rom = Path(a.inp).read_bytes()
            if a.text is not None:
                logo = LA.encode(LA.from_text(a.text))
            elif a.image:
                logo = LA.encode(LA.from_image(a.image, a.fit, a.threshold, a.invert))
            elif a.glitch is not None:
                logo = LA.read_logo(rom)
            else:
                raise ValueError("give a picture, --text WORD or --glitch SEED")
            if a.glitch is not None:
                logo = LA.glitch(logo, a.glitch, a.flips)
            out = LA.patch(rom, logo)
        except (ValueError, OSError) as e:
            print("romrot logo-art: %s" % e, file=sys.stderr)
            return 2
        Path(a.out).write_bytes(out)
        from PIL import Image
        import numpy as np
        bits = LA.decode(logo)
        if a.preview:
            Image.fromarray(LA.preview(bits)).save(a.preview)
        if a.strip:
            fr = LA.boot_frames(out, a.model, path=a.out)
            Image.fromarray(np.concatenate(fr, axis=1)).save(a.strip)
        print("logo: %d of 384 pixels lit -> %s (header checksum 0x%02X, global 0x%04X)%s" % (
            int(bits.sum()), a.out, out[0x14D], (out[0x14E] << 8) | out[0x14F],
            "" if logo == LA.read_logo(rom) else "; real DMG/CGB hardware will refuse to boot it, SameBoy shows it"))
        return 0
    if a.cmd == "save-cart":
        from .graffiti import build_save_cart
        s = build_save_cart(a.image, a.out, a.dither)
        print("%s: %d tiles -> %s (picture kept in the battery save; first power-on writes it)" % (Path(a.image).name, s["tiles"], a.out))
        return 0
    if a.cmd == "graffiti":
        from .graffiti import run as graffiti_run
        kw = {"width": a.width} if a.engine == "spray" else {}
        try:
            rec = graffiti_run(a.rom, a.out, a.sav, a.engine, a.zone, a.intensity, a.seed, a.frames, a.shot, a.before,
                               core=a.core, retries=a.retries, log=lambda m: print(m, file=sys.stderr),
                               length=a.length, **kw)
        except ValueError as e:
            print("romrot graffiti: %s" % e, file=sys.stderr)
            return 2
        L = rec["layers"][0]
        tries = rec.get("tries") or []
        note = "" if len(tries) <= 1 else " (seed %d after %d flat tries)" % (L["seed"], len(tries) - 1)
        if rec.get("flat"):
            note = " (still flat after %d tries; kept seed %d)" % (len(tries), a.seed)
        print("%s %s x%d seed %d: %d byte writes in 0x%X-0x%X -> %s (+ .recipe.json)%s%s" % (
            a.engine, a.zone, a.intensity, a.seed, len(L["units"]), L["start"], L["end"], a.out,
            (", shot " + a.shot) if a.shot else "", note))
        return 0
    if a.cmd == "shelf":
        return subprocess.call(["sh", str(Path(__file__).resolve().parent.parent / "roms" / "thirdparty" / "build.sh")])
    if a.cmd == "_probe":
        from .sanitize import probe_worker
        probe_worker(a.args[0], [int(x) for x in a.args[1].split(",")], a.args[2])
        return 0
    if a.cmd == "sanitize":
        from .sanitize import sanitize
        out = a.out or str(Path(a.recipe).with_name(Path(a.recipe).name.replace(".recipe.json", "") + ".min.recipe.json"))
        try:
            rec, rep = sanitize(a.recipe, a.rom, [int(x) for x in a.frames_at.split(",")], a.threshold, a.goal, out,
                                log=lambda m: print(m, file=sys.stderr), keep=a.keep)
        except (ValueError, FileNotFoundError) as e:
            print("romrot sanitize: %s" % e, file=sys.stderr)
            return 2
        print("%d -> %d units in %d emulator runs (%.0fs); diff %.4f -> %.4f; kept %s -> %s" % (
            rep["from_units"], rep["to_units"], rep["emulator_runs"], rep["seconds"], rep["full_diff"], rep["kept_diff"],
            ", ".join("0x%X=%s" % k for k in rep["kept"]), out))
        return 0
    if a.cmd == "stockpile":
        from .sanitize import stockpile_add, stockpile_list, stockpile_render
        try:
            if a.action == "list":
                for m in stockpile_list(a.dir):
                    print("%-20s %-18s %5d units  frame %d  %s" % (m["name"], m["rom"], m["units"], m["frame"], m["note"]))
                return 0
            if not a.name:
                print("romrot stockpile %s: give a stash name" % a.action, file=sys.stderr)
                return 2
            if a.action == "add":
                if not a.recipe:
                    print("romrot stockpile add: --recipe required", file=sys.stderr)
                    return 2
                m = stockpile_add(a.dir, a.name, a.recipe, a.rom, a.frame, a.note)
                print("stashed %s (%d units) in %s/%s" % (m["name"], m["units"], a.dir, a.name))
            else:
                out = a.out or "%s.mp4" % a.name
                n = stockpile_render(a.dir, a.name, out, a.rom, a.frames)
                print("%d frames -> %s" % (n, out))
        except (ValueError, FileNotFoundError, FileExistsError) as e:
            print("romrot stockpile: %s" % e, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "mash":
        return _mash(a)
    if a.cmd == "_hunt":
        from . import hunt as H
        if a.args[0] == "domains":
            H.list_domains(a.args[1])
        else:
            H._worker(a.args)
        return 0
    if a.cmd == "hunt":
        from . import hunt as H
        lg = lambda m: print(m, file=sys.stderr)
        if a.reindex:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="romrot-hunt-") as td:
                idx = H.reindex(a.out, td, a.jobs, log=lg)
        elif a.mutate:
            idx = H.hunt_mutants(a.mutate, a.n, a.out, a.seed, a.jobs, log=lg)
        elif a.roms:
            idx = H.hunt(a.roms, a.out, a.budget, a.engines and a.engines.split(","), a.domains and a.domains.split(","),
                         a.combos, a.jobs, log=lg)
        elif a.refresh and (Path(a.out) / "index.json").exists():
            idx = None
        else:
            print("romrot hunt: give ROMs or --mutate <recipe.json> (or --refresh on an existing pool)", file=sys.stderr)
            return 2
        if idx:
            print(idx["totals"])
        if a.refresh:
            from . import presets as PR
            added = PR.refresh(a.out, log=lg)
            print("presets: %d new (%s)" % (len(added), ", ".join(added) or "nothing new"))
        return 0
    if a.cmd == "presets":
        return _presets(a)
    if a.cmd == "preset":
        from . import presets as PR
        if not a.name:
            for p, x in PR.all_presets():
                print("%-4s %-22s %-10s %s" % (x["console"], x["slug"], x["look"], x["description"]))
            return 0
        x = PR.load(a.name)
        try:
            info = PR.render(x, a.rom, a.mp4, a.stills)
        except (ValueError, RuntimeError) as e:
            print("romrot preset: %s" % e, file=sys.stderr)
            return 2
        print("%s on %s -> frames sha1 %s%s" % (x["name"], Path(a.rom).name if a.rom else x["made_on"]["name"], info["frames_sha1"],
                                                " (identical to the preset)" if info["identical"] else ""))
        return 0
    if a.cmd == "_mashgrab":
        from .mashart import _grab_worker
        return _grab_worker(a.args)
    if a.cmd == "_genplay":
        from .generations import _play_worker
        return _play_worker(a.args)
    if a.cmd == "generations":
        from .generations import generations
        try:
            m = generations(a.source, a.out, a.steps, a.chain, a.seed, a.sound, log=lambda x: print(x, file=sys.stderr))
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            print("generations: %s" % e, file=sys.stderr)
            return 1
        print("%d generations (%s) -> %s" % (len(m["generations"]), ",".join(m["chain"]), Path(a.out) / m["strip"]))
        return 0
    if a.cmd == "piece":
        from .batch import make_piece
        try:
            w, h = (int(x) for x in a.size.lower().split("x"))
            out = Path(a.out)
            res = make_piece(a.pictures, a.console, a.seed, out.with_suffix(""), preset=a.preset, size=(w, h),
                             log=lambda m: print(m, file=sys.stderr), region=a.region)
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            print("piece: %s" % e, file=sys.stderr)
            return 1
        print(__import__("json").dumps(res) if a.json else "%s (%s) -> %s" % (res["preset_name"], res["console"], out.with_suffix(".png")))
        return 0
    if a.cmd == "batch":
        from .batch import batch
        try:
            meta = batch(a.sources, a.n, a.out, a.seed, tuple(a.consoles.split(",")), a.singles)
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            print("batch: %s" % e, file=sys.stderr)
            return 1
        return 0 if not meta["failed"] else 3
    if a.cmd == "label":
        from .label import label
        try:
            r = label(a.piece, a.seed, a.title, a.rom)
        except (ValueError, OSError) as e:
            print("label: %s" % e, file=sys.stderr)
            return 1
        c = r.get("cart") or {}
        print("%s: \"%s\" (%s) -> %s%s" % (r["piece"], r["title"], r["serial"], ", ".join(r["files"].values()),
              ("; cart %s header \"%s\"" % (c["file"], c["header_title"])) if c.get("header_title") else
              ("; cart %s" % c["file"]) if c else "; no cart found (labels only)"))
        return 0
    if a.cmd == "onebyte":
        from .onebyte import onebyte
        try:
            m = onebyte(a.rom, a.out, a.top, a.seed, a.budget, a.jobs, a.gallery, log=lambda x: print(x, file=sys.stderr))
        except (ValueError, RuntimeError) as e:
            print("onebyte: %s" % e, file=sys.stderr)
            return 1
        print("%s: %d edits tried, %d usable, %d distinct kept -> %s" % (
            Path(a.rom).name, m["tried"], m["usable"], m["kept"], Path(a.out) / "sheet.png"))
        for f in m["finds"]:
            e = f["edit"]
            print("  #%02d 0x%05X %02X->%02X %-10s %-12s %5.1f%%" % (f["rank"], e["addr"], e["old"], e["new"], e["zone"], e["how"], 100 * f["score"]))
        return 0
    if a.cmd == "mash-art":
        from .mashart import mash_art
        try:
            res = mash_art(a.pictures, a.out, a.seed, a.console, a.keep_rom, log=lambda m: print(m, file=sys.stderr))
        except (ValueError, RuntimeError) as e:
            print("mash-art: %s" % e, file=sys.stderr)
            return 1
        print(__import__("json").dumps(res) if a.json else "%s\n%s -> %s (+ %s)" % (res["desc"], a.console, res["image"], Path(res["recipe"]).name))
        return 0
    if a.cmd == "becoming":
        from .becoming import becoming
        try:
            res = becoming(a.target if len(a.target) > 1 else a.target[0], a.out, a.console, a.seed, a.layers,
                           log=lambda m: print(m, file=sys.stderr))
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            print("becoming: %s" % e, file=sys.stderr)
            return 1
        print("\n".join(res[k] for k in ("gif", "mp4", "strip")))
        return 0
    if a.cmd == "_gplay":
        from .gallery import _worker as gw
        return gw(a.args) or 0
    if a.cmd == "ps1-mesh":
        from . import ps1mesh
        try:
            ps1mesh.make_mesh(a.source, a.out, a.texture, a.shape, a.frames, a.path, a.fps, a.max_faces, a.detail,
                              a.depth, a.cull, log=lambda m: print(m, file=sys.stderr))
            if a.preview:
                print(*ps1mesh.preview(a.out, a.preview, n=min(600, max(120, a.frames * 2))))
        except (ValueError, OSError) as e:
            print("romrot ps1-mesh: %s" % e, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "make":
        from . import ways
        if a.list or not a.sources:
            print("\n".join(ways.listing()))
            return 0
        try:
            out, used, others = ways.make(a.sources, a.out, a.console, a.way, log=lambda m: print(m, file=sys.stderr),
                                          seconds=a.seconds, texture=a.texture, skip=a.skip, stride=a.stride,
                                          width=a.width, look=a.look)
        except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as e:
            print("romrot make: %s" % e, file=sys.stderr)
            return 2
        name = [w for w in ways.table() if w["id"] == used][0]["name"]
        print("%s  (%s, %d KB)" % (out, name, out.stat().st_size // 1024))
        if others:
            print("other ways in for this: " + ", ".join(others) + "   (--way <id>)")
        print("next: romrot map %s   |   romrot bench %s" % (out, out))
        return 0
    if a.cmd == "md-art":
        from . import mdart
        try:
            mdart.make_art_rom(a.images, a.out, a.seconds, a.wave, a.hroll, a.vroll, a.cycle, a.previews,
                               log=lambda m: print(m, file=sys.stderr))
        except (ValueError, OSError) as e:
            print("romrot md-art: %s" % e, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "synesthesia":
        from . import synesthesia
        try:
            meta = synesthesia.make(a.sources, a.out, a.rate, a.seconds, a.look, a.palette_from, a.fps, a.snap,
                                    log=lambda m: print(m, file=sys.stderr))
        except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as e:
            print("romrot synesthesia: %s" % e, file=sys.stderr)
            return 2
        if a.preview:
            Path(a.preview).mkdir(parents=True, exist_ok=True)
            emu = Emu(a.out)
            emu.capture_audio()
            frames = emu.run(min(1800, meta["refreshes_per_pass"] + 30))
            sound, rate = emu.take_audio(), emu.sample_rate
            emu.close()
            print(write_mp4(frames, Path(a.preview) / "synesthesia.mp4", fps=emu.fps, audio=sound, rate=rate))
        return 0
    if a.cmd == "map":
        from . import hood
        if a.json:
            print(json.dumps(hood.regions(a.rom), indent=1))
        else:
            print("\n".join(hood.describe(a.rom)))
        return 0
    if a.cmd == "hood":
        from . import hood
        from .corrupt import USER_ENGINES, USER_ENGINE_PROBLEMS
        print("Drop-in engine folders (every one that exists is read):")
        for d in hood.engine_dirs():
            print("  %s%s" % (d, "" if d.is_dir() else "   (not created yet)"))
        print("\nLoaded: %s" % (", ".join("%s (%s)" % (n, Path(v[2]).name) for n, v in USER_ENGINES.items()) or "none"))
        for pr in USER_ENGINE_PROBLEMS:
            print("  skipped %s" % pr)
        print("\nHow to write one, and the region map format: docs/HOOD.md")
        return 0
    if a.cmd == "ps1-slideshow":
        from .ps1show import make_slideshow, preview
        try:
            files, _ = make_slideshow(a.source, a.out, a.seconds, log=lambda m: print(m, file=sys.stderr))
            if a.preview:
                print(*preview(a.out, a.preview, len(files), a.seconds))
        except (ValueError, OSError) as e:
            print("romrot ps1-slideshow: %s" % e, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "from-art":
        from .fromart import from_art
        try:
            print(from_art(a.source, a.out, a.candidates, a.picks, a.seed, a.seconds, log=lambda m: print(m, file=sys.stderr), presets=a.preset))
        except (ValueError, RuntimeError) as e:
            print("romrot from-art: %s" % e, file=sys.stderr)
            return 2
        return 0
    if a.cmd == "gallery":
        from .gallery import make_gallery
        roms = ([("nes", a.nes, "nes")] if a.nes else []) + ([("gbc", a.gbc, "gbc")] if a.gbc else []) \
            + ([("gba", a.gba, "gba")] if a.gba else []) \
            + ([("md", a.md, "md")] if a.md else []) + ([("psx", a.psx, "psx")] if a.psx else []) \
            + ([("syn", a.syn, "syn")] if a.syn else [])
        if not roms:
            print("romrot gallery: give --nes, --gbc, --gba, --md, --psx and/or --syn", file=sys.stderr)
            return 2
        print(make_gallery(roms, a.out, a.candidates, a.picks, a.seed, log=lambda m: print(m, file=sys.stderr), presets=a.preset))
        return 0
    if a.cmd == "live":
        return _live(a)
    if a.cmd == "_statecheck":
        from .statemap import worker_main
        return worker_main(a.args)
    if a.cmd == "state":
        return _state(a)
    if a.cmd == "window":
        return _window(a)
    if a.cmd == "bench":
        return _bench(a)
    if a.cmd == "_vjseg":
        import json, os
        from .vj import render_segment
        render_segment(json.loads(a.seg), a.npy, a.extra)
        sys.stdout.flush()
        os._exit(0)
    if a.cmd == "vj":
        from .vj import run_vj
        try:
            tl = run_vj(a.roms, a.minutes, a.out, a.seed, a.timeline, a.window, log=lambda m: print(m, file=sys.stderr), presets=a.presets)
        except (ValueError, RuntimeError) as e:
            print("romrot vj: %s" % e, file=sys.stderr)
            return 2
        print("%d frames, %d segments -> %s (+ %s.timeline.json)" % (tl["written_frames"], len(tl["segments"]), a.out, a.out))
        return 0
    if a.cmd == "_play":
        from .sheet import _worker
        return _worker(a.args) or 0
    if a.cmd == "nes-art":
        from .nesart import make_art_rom
        try:
            screens, meta = make_art_rom(a.images, a.out, a.dither, a.seconds, a.previews, a.strength)
        except ValueError as e:
            print("romrot nes-art: %s" % e, file=sys.stderr)
            return 2
        for s in screens:
            print("%s: %d unique tiles -> %d" % (Path(s["source"]).name, s["unique_tiles_before"], s["tiles"]))
        print("%d images -> %s (%d KB, map %s.map.json)" % (len(screens), a.out, Path(a.out).stat().st_size // 1024, Path(a.out).name))
        return 0
    if a.cmd == "gb-video":
        from .gbvideo import make_video_rom
        try:
            blobs, meta = make_video_rom(a.video, a.out, a.fps, a.rows, a.seconds, a.start, a.dither, a.preview,
                                         log=lambda m: print(m, file=sys.stderr))
        except ValueError as e:
            print("romrot gb-video: %s" % e, file=sys.stderr)
            return 2
        print("%d frames, 160x%d at %.2f fps -> %s (%d KB MBC5, map %s.map.json)" % (
            meta["frames"], meta["height"], meta["fps"], a.out, Path(a.out).stat().st_size // 1024, Path(a.out).name))
        return 0
    if a.cmd == "gba-video":
        from .gbavideo import make_video_rom as make_gba_video
        try:
            blobs, meta = make_gba_video(a.video, a.out, a.fps, a.mode, a.seconds, a.start, a.dither, a.palette, a.preview,
                                         log=lambda m: print(m, file=sys.stderr))
        except ValueError as e:
            print("romrot gba-video: %s" % e, file=sys.stderr)
            return 2
        print("%d frames, mode %d %dx%d at %.2f fps -> %s (%d KB, map %s.map.json)" % (
            meta["frames"], meta["mode"], meta["width"], meta["height"], meta["fps"], a.out,
            Path(a.out).stat().st_size // 1024, Path(a.out).name))
        return 0
    if a.cmd == "gba-tiles":
        from .gbatiles import make_tiles_rom
        try:
            blobs, meta = make_tiles_rom(a.images, a.out, a.seconds, a.previews, a.tiles, a.packing)
        except ValueError as e:
            print("romrot gba-tiles: %s" % e, file=sys.stderr)
            return 2
        print("%d pictures, %d tiles each, %.1f s per picture -> %s (%d KB, map %s.map.json)" % (
            meta["screens"], meta["tiles"], meta["seconds"], a.out, meta["rom_bytes"] // 1024, Path(a.out).name))
        return 0
    if a.cmd == "gbc-tiles":
        from .gbctiles import make_tiles_rom as make_gbc_tiles
        try:
            blobs, meta = make_gbc_tiles(a.images, a.out, a.seconds, a.previews, a.tiles)
        except ValueError as e:
            print("romrot gbc-tiles: %s" % e, file=sys.stderr)
            return 2
        print("%d pictures, %d tiles each, %.1f s per picture -> %s (%d KB, map %s.map.json)" % (
            meta["screens"], meta["tiles"], meta["seconds"], a.out, meta["rom_bytes"] // 1024, Path(a.out).name))
        return 0
    if a.cmd == "sheet":
        from .sheet import make_sheet
        sheet, res = make_sheet(a.rom, a.recipes, [int(x) for x in a.frames_at.split(",")], a.out, a.seed, a.start, a.end)
        print("%s: %d recipes, %d flagged" % (sheet, len(res) - 1, sum(1 for r in res[1:] if r["flags"])))
        return 0
    if a.cmd == "corrupt":
        rp = Path(a.rom)
        data = rp.read_bytes()
        if a.preset:
            return _apply_preset(a.preset, rp, a.out)
        if not a.engine:
            print("romrot corrupt: give --engine or --preset", file=sys.stderr)
            return 2
        if a.region:
            from .corrupt import corrupt_ranges
            from .hood import region_ranges
            try:
                rr = region_ranges(rp, a.region)
                unit = a.unit
                if a.engine == "units" and unit is None: # the region knows its own item size
                    from .hood import regions as _regions
                    unit = int(_regions(rp)[a.region].get("unit") or 1)
                buf, layers = corrupt_ranges(data, rr, a.engine, a.intensity, a.seed, mode=a.mode,
                                             step=a.step, radius=a.radius, length=a.length, delay=a.delay, op=a.op,
                                             chunks=a.chunks, limiter=a.limiter, values=a.values,
                                             stride=a.stride, offset=a.offset, bitmask=a.bitmask, expr=a.expr, unit=unit)
            except ValueError as e:
                print("romrot corrupt: %s" % e, file=sys.stderr)
                return 2
            seed = layers[0]["seed"] if layers else 0
            out = Path(a.out) if a.out else Path("%s.%s-%s%s" % (rp.stem, a.engine, seed, rp.suffix))
            out.write_bytes(buf)
            save_recipe(recipe_path_for(out), make_recipe(rp, data, layers, buf))
            print("%s: %d units in region %s (%s, seed %s, %d range%s) -> %s + %s" % (
                detect(data).name, sum(len(L["units"]) for L in layers), a.region, a.engine, seed, len(layers),
                "" if len(layers) == 1 else "s", out, recipe_path_for(out).name))
            return 0
        try:
            buf, layer = corrupt(data, a.engine, a.mode, a.zone, a.start, a.end, a.step, a.intensity, a.seed, a.radius,
                                 a.length, a.delay, a.op, a.chunks, a.limiter, a.values,
                                 stride=a.stride, offset=a.offset, bitmask=a.bitmask, expr=a.expr, unit=a.unit)
        except ValueError as e:
            print("romrot corrupt: %s" % e, file=sys.stderr)
            return 2
        out = Path(a.out) if a.out else Path("%s.%s-%s%s" % (rp.stem, a.engine, layer["seed"], rp.suffix))
        out.write_bytes(buf)
        save_recipe(recipe_path_for(out), make_recipe(rp, data, [layer], buf))
        print("%s: %d units (%s, seed %s, 0x%X-0x%X) -> %s + %s" % (detect(data).name, len(layer["units"]), a.engine,
              layer["seed"], layer["start"], layer["end"], out, recipe_path_for(out).name))
        return 0
    if a.cmd == "replay":
        res, ok = replay(a.recipe, a.out, a.rom)
        print("replay %s (sha1 %s)" % ("MATCHES recipe" if ok else "DOES NOT MATCH recipe", sha1(res)))
        return 0 if ok else 1
    if a.cmd == "stack":
        res, rec = stack(a.recipes, a.out, a.rom)
        print("stacked %d layers -> %s (sha1 %s)" % (len(rec["layers"]), a.out, rec["output_sha1"]))
        return 0
    if a.cmd == "lie":
        return _lie(a)
    if a.cmd == "frames":
        if a.as_ == "list":
            return _list_as(a.rom, a.core)
        try:
            emu = Emu(a.rom, core=a.core, as_=a.as_)
        except ValueError as e:
            print("romrot frames: %s" % e, file=sys.stderr)
            return 2
        if a.audio or a.wav:
            emu.capture_audio()
        frames = emu.run(a.frames)
        sound, rate = emu.take_audio(), emu.sample_rate
        emu.close()
        dump_frames([x for i, x in enumerate(frames) if i % a.every == 0], a.out)
        if a.wav:
            from .frames import write_wav
            write_wav(sound, rate, a.wav)
        if a.mp4 and a.audio:
            write_mp4(frames, a.mp4, fps=emu.fps, audio=sound, rate=rate)
        elif a.mp4:
            write_mp4(frames, a.mp4, fps=round(emu.fps))
        print("%d frames (%dx%d, core %s) -> %s" % (len(frames), frames[0].shape[1], frames[0].shape[0], emu.core_name, a.out))
    return 0


def _list_as(rom, core=None):
    from . import asmode
    from .cores import core_for_rom
    c = core or core_for_rom(rom)
    e = Emu(rom, core=c)
    try:
        print("core %s offers %d options; --as presets:" % (c, len(e.core_options)))
        for line in asmode.describe(c):
            print("  " + line)
    finally:
        e.close()
    return 0


def _lie(a):
    from . import lies
    from .corrupt import make_recipe
    if not a.rom:
        print("romrot lie: give a ROM", file=sys.stderr)
        return 2
    data = Path(a.rom).read_bytes()
    try:
        c, _ = lies.console_of(data)
        if a.list or not a.about:
            print("%s cart: fields you can lie about" % c)
            for line in lies.describe(c):
                print("  " + line)
            for k, v in lies.TABLES[c].items():
                print("  %s = %s" % (k, ", ".join(l for l, _ in v[1])))
            return 0
        out_data, layer = lies.lie(data, a.about, a.to, a.seed)
    except ValueError as e:
        print("romrot lie: %s" % e, file=sys.stderr)
        return 2
    out = Path(a.out) if a.out else Path(a.rom).with_name("%s.lie-%s%s" % (Path(a.rom).stem, a.about, Path(a.rom).suffix))
    out.write_bytes(out_data)
    rec = make_recipe(a.rom, data, [layer], out_data)
    save_recipe(recipe_path_for(out), rec)
    print("%s: %s -> %s (%d header byte(s) changed, checksums re-made; %s) -> %s" % (
        c, a.about, layer["to"], len(layer["units"]), layer["note"], out))
    return 0


def _mash(a):
    import json
    from . import mash as M
    try:
        if a.mode in ("replay", "toggle"):
            rec = json.loads(Path(a.inputs[0]).read_text(encoding="utf-8"))
            if "mash" not in rec:
                raise ValueError("%s is not a mash recipe" % a.inputs[0])
            if a.mode == "toggle":
                if not a.off.strip().isdigit():
                    raise ValueError("toggle needs --off N (the layer to flip)")
                res, rec = M.toggle(rec, int(a.off))
                out = a.out or str(Path(a.inputs[0]).with_name(Path(a.inputs[0]).name.replace(".recipe.json", "")))
                if not a.out and rec["rom"]["format"] and not Path(out).suffix:
                    out += Path(rec["rom"]["name"]).suffix
                print("%s -> %s" % (M.summary(rec), M.write(res, rec, out)))
                return 0
            res, new = M.rebuild(rec)
            ok = new["output_sha1"] == rec["output_sha1"]
            if a.out:
                M.write(res, new, a.out)
            print("mash replay: %s (%s)" % ("identical" if ok else "DIFFERENT", M.summary(new)))
            return 0 if ok else 1
        src = [M.load_source(x) for x in a.inputs]
        if a.mode == "layers":
            off = [int(x) for x in a.off.split(",") if x.strip()]
            res, rec = M.mash_layers(src[0], src[1:], off)
        elif a.mode == "graft":
            if len(src) != 2:
                raise ValueError("graft takes DONOR INTO")
            res, rec = M.mash_graft(src[0], src[1], a.zone, a.seed, a.pieces, a.chunk, a.src_start, a.length, a.dst_start)
        else:
            if len(src) != 2:
                raise ValueError("breed takes two parents")
            res, rec = M.mash_breed(src[0], src[1], a.onto, a.seed, a.cross, a.mutate)
        if not a.out:
            raise ValueError("--out required")
        print("%s -> %s" % (M.summary(rec), M.write(res, rec, a.out)))
        return 0
    except (ValueError, FileNotFoundError, KeyError) as e:
        print("romrot mash: %s" % e, file=sys.stderr)
        return 2


def _bench(a):
    import os
    from .bench import run_bench
    rom = a.rom or str(Path(__file__).resolve().parent.parent / "roms" / "thirdparty" / "nrom-template.nes")
    if os.environ.get("ROMROT_RESUME_ROM") and Path(os.environ["ROMROT_RESUME_ROM"]).exists():
        rom = os.environ["ROMROT_RESUME_ROM"]  # the supervisor reopening the cart that was loaded when it crashed
    if not (a.script or a.max_frames or a.record_gui or os.environ.get("ROMROT_SUPERVISED")
            or os.environ.get("SDL_VIDEODRIVER") == "dummy"):
        from .safety import supervise  # interactive window: run it as a child that is reopened if a core crashes
        sys.stdout.flush()
        os._exit(supervise(sys.argv[1:], a.rom) or 0)
    try:
        b = run_bench(rom, skin=a.skin, script=a.script, max_frames=a.max_frames, record_gui=a.record_gui, log_path=a.log,
                      start=a.start, seed=a.seed, core=a.core, stash_dir=a.stash_dir, rec_dir=a.rec_dir, harvest_dir=a.harvest_dir, session=a.session, engine=a.engine,
                      domain=a.domain, every=a.every, intensity=a.intensity, stride=a.stride, offset=a.offset, bitmask=a.bitmask, as_=a.as_, audio=a.audio)
    except ValueError as e:
        print("romrot bench: %s" % e, file=sys.stderr)
        return 2
    print("%d frames, %d bus changes%s" % (b.lv.n, sum(len(s["log"]) for s in b.sessions), (" -> " + a.record_gui) if a.record_gui else ""))
    sys.stdout.flush()
    os._exit(0)


def _window(a):
    import os
    from .window import run_window
    keys = []
    for part in (a.keys or "").split(","):
        if part.strip():
            f, _, k = part.partition(":")
            keys.append((int(f), k.strip().lower()))
    tmp, rom, extra = None, a.rom, {}
    if a.preset:
        from . import presets as PR
        import tempfile
        try:
            x = PR.load(a.preset)
            tmp = tempfile.TemporaryDirectory(prefix="romrot-preset-")
            rom = str(Path(tmp.name) / Path(a.rom).name)
            PR.materialize(x, a.rom, rom)
            st, _, _, seed = PR.live_plan(x)
            extra = dict(st, start=True)
            a.seed = seed
        except (ValueError, FileNotFoundError) as e:
            print("romrot window: %s" % e, file=sys.stderr)
            return 2
    try:
        if extra:
            for k in ("engine", "domain", "every", "intensity", "stride", "offset", "bitmask"):
                if k in extra:
                    setattr(a, k, extra[k])
            a.start = a.start or extra.get("start", False)
            extra = {k: v for k, v in extra.items() if k in ("mode", "radius", "step", "length")}
        lv = run_window(rom, seed=a.seed, record=a.record, stash_dir=a.stash_dir, scale=a.scale, max_frames=a.max_frames,
                        start=a.start, keys=keys, core=a.core, engine=a.engine, domain=a.domain, every=a.every, audio=a.audio,
                        intensity=a.intensity, auto_rewind=a.auto_rewind, auto_rewind_mode=a.auto_rewind_mode,
                        wiggle=bool(a.wiggle), wiggle_mode=a.wiggle or "dirty", wiggle_amount=a.wiggle_amount,
                        wiggle_domain=a.wiggle_domain, stride=a.stride, offset=a.offset, bitmask=a.bitmask, **extra)
    except ValueError as e:
        print("romrot window: %s" % e, file=sys.stderr)
        return 2
    finally:
        if tmp:
            tmp.cleanup()
    print("%d frames, %d blasts%s" % (lv.n, len(lv.log), (" -> " + a.record) if a.record else ""))
    sys.stdout.flush()
    os._exit(0)


def _state(a):
    """Freeze-frame surgery from the command line: a scripted live session whose only blasts are `surgery` events."""
    import os
    import subprocess
    from . import spawn, statemap
    from .live import Live, run_live
    if a.clean:  # before a core loads in this process (one core per process)
        subprocess.run([sys.executable, "-m", "romrot", "live", a.rom, "--frames", str(a.frames), "--start-at", str(a.frames + 1),
                        "--pad", a.pad, "--scale", str(a.scale), "--record", a.clean] + (["--core", a.core] if a.core else []),
                       check=True, stdout=subprocess.DEVNULL)
    spawn.start()  # the worker that test-loads risky states must be started before a PlayStation / Mega Drive core
    rc = 0
    try:
        if a.map:
            lv = Live(a.rom, core=a.core)
            for _ in range(3):
                lv.frame()
            core = lv.emu.core_name
            print("%s: savestate is %d bytes" % (core, lv.surgeon.size))
            for name, spans in lv.surgeon.map.items():
                print("  state:%-8s %8d bytes  %-14s %s" % (name, sum(h - l for l, h in spans),
                      "known-safe" if statemap.is_safe(core, name) else "worker-checked",
                      " ".join("%x-%x" % x for x in spans[:4]) + (" ..." if len(spans) > 4 else "")))
        else:
            dom = a.stretch if a.stretch.startswith("state") else "state:" + a.stretch
            evs = [(a.at + i * a.gap, "surgery") for i in range(max(1, a.repeat))]
            save = a.save or (str(Path(a.out).with_suffix(".live.json")) if a.out else None)
            lv, digest = run_live(a.rom, a.frames, seed=a.seed, events=evs, record=a.out, save=save, pad=a.pad, start_at=None,
                                  core=a.core, scale=a.scale, engine=a.engine, mode=a.mode, domain=dom, intensity=a.intensity,
                                  radius=a.radius, step=a.step, length=a.length, max_infinite=a.max_infinite, lo=a.lo, hi=a.hi,
                                  **({"unit": a.unit, "op": a.op, "chunks": a.chunks} if a.engine == "units" else {}))
            for r in lv.surgery_log:
                print("frame %d: %s, %d bytes, %s -> %s" % (r["frame"], "+".join(r["stretch"]), r["bytes"], r["checked"], r["verdict"]))
            if not lv.surgery_log:
                print("no surgery changed anything (try a higher --intensity)")
            print("frames sha1 %s" % digest)
            if save:
                print("recipe %s" % save)
    except (ValueError, KeyError) as e:
        print("romrot state: %s" % e, file=sys.stderr)
        rc = 2
    spawn.stop()
    sys.stdout.flush()
    os._exit(rc)  # skip retro_deinit, as `live` does


def _live(a):
    import os
    import tempfile
    with tempfile.TemporaryDirectory(prefix="romrot-preset-") as td:
        rc = _live_inner(a, td)
    sys.stdout.flush()
    os._exit(rc)  # skip retro_deinit: some cores crash on teardown after a reload


def _live_inner(a, td):
    import os
    from .live import Live, load_live_recipe, parse_events, run_live
    if a.recipe:
        rec = load_live_recipe(a.recipe)
        rom = a.rom or rec["rom"]["path"]
        if sha1(Path(rom).read_bytes()) != rec["rom"]["sha1"]:
            print("romrot live: %s is not the recipe's ROM (sha1 %s); pass it as the first argument" % (rom, rec["rom"]["sha1"][:10]), file=sys.stderr)
            return 2
        st = dict(rec["initial"])
        pad = st.pop("pad", "script")
        evs = [(f, e) for f, e in rec["events"] if not e.startswith("save=")]
        kw = dict(st, frames=a.frames if "--frames" in sys.argv else rec["frames"], events=evs, start_at=None, pad=pad,
                  core=rec["rom"].get("core"), as_=rec["rom"].get("as"))
    elif a.rom:
        rom = a.rom
        kw = dict(engine=a.engine, mode=a.mode, domain=a.domain, every=a.every, intensity=a.intensity, radius=a.radius, step=a.step,
                  length=a.length, delay=a.delay, max_infinite=a.max_infinite, lo=a.lo, hi=a.hi, region=a.region, seed=a.seed, frames=a.frames,
                  events=parse_events(a.events), start_at=a.start_at, pad=a.pad, core=a.core, as_=a.as_,
                  wiggle_amount=a.wiggle_amount, wiggle_domain=a.wiggle_domain,
                  stride=a.stride, offset=a.offset, bitmask=a.bitmask,
                  **({"unit": a.unit, "op": a.op, "chunks": a.chunks} if a.engine == "units" else {}),
                  dirty_pins=a.dirty_pins, dirty_amount=a.dirty_amount, dirty_code=a.dirty_code)
        if a.dirty_pins and "--start-at" not in sys.argv:
            kw["start_at"] = None  # dirty pins only: blasts wait for a start event
        if a.wiggle:
            f0 = a.start_at or 0
            kw["wiggle_mode"] = a.wiggle
            if a.wiggle == "tap":
                kw["events"] += [(f, "wiggle_tap") for f in range(f0, a.frames, 60)]
            else:
                kw["events"].append((f0, "wiggle=on"))
            if "--start-at" not in sys.argv:
                kw["start_at"] = None  # wiggle only: the corruptor waits for a start event
        if a.preset:
            from . import presets as PR
            try:
                x = PR.load(a.preset)
                rom = str(Path(td) / Path(a.rom).name)
                PR.materialize(x, a.rom, rom)
            except (ValueError, FileNotFoundError) as e:
                print("romrot live: %s" % e, file=sys.stderr)
                return 2
            st, evs, start, seed = PR.live_plan(x, a.frames)
            if not st:
                print("romrot live: %s has no live layers; its static layers are applied" % x["slug"], file=sys.stderr)
            kw.update(st, seed=seed, events=[(f, e) for f, e in evs] + list(kw["events"]),
                      start_at=start if start is not None else None)
            if start is None:
                kw["events"] = [(f, e) for f, e in kw["events"] if e != "start"]
                kw["start_at"] = None
    else:
        print("romrot live: give a ROM or --recipe", file=sys.stderr)
        return 2
    if a.list_domains:
        lv = Live(rom, core=kw["core"])
        for n, d in sorted(lv.domains.items()):
            print("%-10s %8d B  %s" % (n, d.hi - d.lo, "ROM, " + d.method if d.static else "live memory"))
        return 0
    try:
        mets = [] if a.metrics else None
        lv, h = run_live(rom, record=a.record, save=a.save, scale=a.scale, log=lambda m: print(m, file=sys.stderr),
                         audio=a.audio, auto_rewind=a.auto_rewind, auto_rewind_mode=a.auto_rewind_mode, metrics=mets, **kw)
        if a.metrics:
            Path(a.metrics).write_text("".join(json.dumps(m) + "\n" for m in mets), encoding="utf-8")
    except ValueError as e:
        print("romrot live: %s" % e, file=sys.stderr)
        return 2
    print("%d frames, %d blasts, %d units, %d live units, domain %s (%s) -> frames sha1 %s%s" % (
        lv.n, len(lv.log), sum(len(b["units"]) for b in lv.log), len(lv.infinite), lv.s["domain"],
        lv.domains[lv.s["domain"]].method if lv.domains[lv.s["domain"]].static else "memory", h,
        (", " + a.record) if a.record else ""))
    if lv.dirty_log or lv.s["dirty_pins"]:
        print("dirty contacts: %d bad reads (pins now: %s)" % (lv.dirty_total, lv.s["dirty_pins"] or "clean"))
    return 0


def main(argv=None):
    """Run a command; turn a missing file or failed ffmpeg into one plain line instead of a traceback."""
    try:
        return _main(argv)
    except FileNotFoundError as e:
        sys.exit("romrot: no such file: %s" % (e.filename or e))
    except subprocess.CalledProcessError as e:
        sys.exit("romrot: %s failed (exit %s); check the input file is a readable video/image" % (Path(str(e.cmd[0])).name, e.returncode))


if __name__ == "__main__":
    sys.exit(main())


def _apply_preset(name, rom, out):
    """`corrupt --preset`: the preset's static layers written to a ROM (+ a recipe next to it)."""
    from . import presets as PR
    try:
        x = PR.load(name)
        out = Path(out) if out else Path("%s.%s%s" % (rom.stem, x["slug"], rom.suffix))
        layers = PR.materialize(x, rom, out)
    except (ValueError, FileNotFoundError) as e:
        print("romrot corrupt: %s" % e, file=sys.stderr)
        return 2
    live = (x["recipe"].get("live") or {}).get("layers")
    print("%s: %d static layer(s)%s -> %s%s" % (x["name"], len(layers), "" if layers else " (this preset is live-only: nothing written to the file)",
                                              out, "; its live layers play with `romrot live %s --preset %s`" % (out, x["slug"]) if live else ""))
    return 0


def _presets(a):
    import random
    from . import presets as PR
    items = PR.all_presets()
    favs, rejs = PR.lists(PR.PRESET_DIR, items)
    try:
        if a.action == "list":
            for _, x in items:
                if (a.console and x["console"] != a.console) or (a.look and x["look"] != a.look):
                    continue
                mark = "x" if x["slug"] in rejs else ("*" if x["slug"] in favs else " ")
                print("%s %-4s %-22s %-10s %s" % (mark, x["console"], x["slug"], x["look"], x["description"]))
            print("(* favourite, x rejected: edit presets/FAVOURITES.txt and presets/REJECTED.txt)", file=sys.stderr)
            return 0
        if a.action == "pick":
            con = a.console or (a.name if a.name in PR.CONSOLES else None)
            pool = PR.resolve(a.spec, con, log=lambda m: print(m, file=sys.stderr))
            print(PR.pick(random.Random(a.seed), pool, favs, rejs)[0]["slug"])
            return 0
        if not a.name:
            print("romrot presets %s: give a preset name" % a.action, file=sys.stderr)
            return 2
        x = PR.load(a.name)
        if a.action == "show":
            r = x["recipe"]
            print("%s (%s, %s, %s)%s\n  %s" % (x["name"], x["slug"], x["console"], x["look"],
                  "  [favourite]" if x["slug"] in favs else "  [rejected]" if x["slug"] in rejs else "", x["description"]))
            print("  made on: %s (%s)" % (x["made_on"]["name"], x["made_on"]["sha1"][:10]))
            print("  recipe:  %s" % x["source"])
            print("  seed %s, %d frames, %d static layer(s), %d live layer(s), %d event(s)" % (
                r.get("seed"), r.get("frames", 0), len(r.get("static", [])), len((r.get("live") or {}).get("layers", [])), len(r.get("events", []))))
            return 0
        if a.action == "render":
            info = PR.render(x, a.rom, a.mp4, a.stills)
            print("%s on %s -> frames sha1 %s%s" % (x["name"], Path(a.rom).name if a.rom else x["made_on"]["name"], info["frames_sha1"],
                                                    " (identical to the preset)" if info["identical"] else ""))
            return 0
        if a.action == "apply":
            if not a.rom:
                print("romrot presets apply: give NAME ROM [--out FILE]", file=sys.stderr)
                return 2
            return _apply_preset(a.name, Path(a.rom), a.out)
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        print("romrot presets: %s" % e, file=sys.stderr)
        return 2
    return 0
