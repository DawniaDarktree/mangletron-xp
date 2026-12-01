"""`romrot graffiti` / `romrot save-cart`: scribble on a game's battery save so the game draws the damage itself.

A battery save (.sav) is the cartridge's own memory: the game reads it back on power-up and builds its screen from it.
Graffiti writes into those bytes (RTC engines from corrupt.py, or `spray`: random-walk strokes of one byte value),
then boots the game with the scribbled save and keeps a frame. Nothing is filtered: the console draws what it reads.

`save-cart` builds a NES cart (romrot/nes/savecart.s) whose picture lives in its battery save: tiles, nametable,
attributes and palette sit at known save offsets (ZONES), so graffiti can aim at shapes, layout or colours.
Any other ROM works too (the core must expose save RAM): pass its .sav, or let the game boot and make one.
"""
import json
import random
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .corrupt import ENGINES, corrupt, run_layers, sha1

NES_DIR = Path(__file__).resolve().parent / "nes"
SAVE_SIZE = 8192
SIGNATURE = b"ROMWSAV1"
SIG_AT = 0x1FF8
# save-cart offsets (save RAM $6000 = offset 0)
ZONES = {
    "picture": (0x0000, 0x1410),   # everything the cart draws from
    "tiles": (0x0000, 0x1000),     # the 8x8 shapes
    "map": (0x1000, 0x13C0),       # which shape goes where (32 x 30 grid)
    "colours": (0x13C0, 0x1410),   # attribute table + palette
    "palette": (0x1400, 0x1410),
}
GRAFFITI_ENGINES = dict(ENGINES, spray="ours: --intensity random-walk strokes of --length bytes, each painted with one "
                                       "value already in the zone (on a save-cart map zone: strokes of one tile across "
                                       "the picture); rows are --width bytes wide")
RECIPE_VERSION = 1
RETRIES = 8 # flat-frame retries after the asked seed: 9 tries in all, like mash-art


def is_save_cart_save(sav):
    return len(sav) >= SAVE_SIZE and bytes(sav[SIG_AT:SIG_AT + 8]) == SIGNATURE


def build_save_cart(image, out, dither="none", strength=1.0):
    """Image -> NES save cart ROM (NROM-256, CHR-RAM, battery PRG-RAM). Returns the screen dict."""
    from .nesart import convert, screen_blob
    s = convert(image, dither, strength)
    with tempfile.TemporaryDirectory() as td:
        Path(td, "art.bin").write_bytes(screen_blob(s))
        subprocess.run(["ca65", "--bin-include-dir", td, str(NES_DIR / "savecart.s"), "-o", str(Path(td, "s.o"))], check=True)
        subprocess.run(["ld65", "-C", str(NES_DIR / "savecart.cfg"), str(Path(td, "s.o")), "-o", str(Path(td, "prg.bin"))],
                       check=True)
        prg = Path(td, "prg.bin").read_bytes()
    header = b"NES\x1a" + bytes([2, 0, 0x03, 0, 1]) + bytes(7)  # mapper 0, CHR-RAM, battery, vertical mirroring, 8 KB PRG-RAM
    Path(out).write_bytes(header + prg)
    return s


def _emu(rom, core=None):
    from .emu import Emu
    e = Emu(str(rom), core)
    try:
        e._region("save_ram")
    except KeyError:
        e.close()
        raise ValueError("this core shows no battery save for %s (the cartridge header has no save RAM)" % Path(rom).name)
    return e


def boot_save(rom, frames=30, core=None):
    """Power the game on with a blank (zeroed) save and return the save it writes."""
    e = _emu(rom, core)
    try:
        size = e._region("save_ram")[1]
        e.write("save_ram", 0, bytes(size))
        e.run(frames)
        return e.read("save_ram", 0, size)
    finally:
        e.close()


def play_save(rom, sav, frames=60, core=None):
    """Power the game on with `sav` in its battery RAM, run `frames` frames, return the last frame (H, W, 3)."""
    e = _emu(rom, core)
    try:
        size = e._region("save_ram")[1]
        e.write("save_ram", 0, (bytes(sav) + bytes(size))[:size])
        last = e.run(frames)[-1]
        return np.array(last, dtype=np.uint8)
    finally:
        e.close()


def _spray(sav, lo, hi, intensity, length, width, rng):
    buf = bytearray(sav)
    units = []
    n = hi - lo
    width = max(1, min(width, n))
    rows = max(1, n // width)
    dirs = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
    for _ in range(max(0, int(intensity))):
        paint = buf[lo + rng.randrange(n)] if rng.random() < 0.7 else rng.randrange(256)
        x, y = rng.randrange(width), rng.randrange(rows)
        d = rng.randrange(8)
        thick = rng.random() < 0.4
        for _ in range(max(2, length)):
            for ox in ((0, 1) if thick else (0,)):
                a = lo + y * width + (x + ox) % width
                if a < hi and buf[a] != paint:
                    buf[a] = paint
                    units.append({"addr": a, "data": "%02x" % paint})
            r = rng.random()
            if r < 0.2:
                d = (d + 1) % 8
            elif r < 0.4:
                d = (d - 1) % 8
            x = (x + dirs[d][0]) % width
            y = min(rows - 1, max(0, y + dirs[d][1]))
    return buf, units


def scribble(sav, engine="spray", zone="all", intensity=10, seed=0, length=16, width=32, **kw):
    """Return (scribbled bytearray, layer dict). Zones other than `all` need a save-cart save; the cart's signature
    is never touched (wiping it would only make the cart write a fresh factory save)."""
    if engine not in GRAFFITI_ENGINES:
        raise ValueError("unknown engine %r" % engine)
    if zone == "all":
        lo, hi = 0, len(sav)
        if is_save_cart_save(sav):
            hi = SIG_AT
    elif zone in ZONES:
        if not is_save_cart_save(sav):
            raise ValueError("zone %r only exists in a save-cart save (romrot save-cart); use --zone all" % zone)
        lo, hi = ZONES[zone]
    else:
        raise ValueError("zone must be all or one of %s" % ", ".join(ZONES))
    if engine == "spray":
        buf, units = _spray(sav, lo, hi, intensity, length, width, random.Random(seed))
        layer = {"engine": "spray", "zone": zone, "start": lo, "end": hi, "intensity": intensity, "seed": seed,
                 "params": {"length": length, "width": width}, "units": units}
    else:
        buf, layer = corrupt(bytes(sav), engine, start=lo, end=hi, intensity=intensity, seed=seed, length=length, **kw)
        layer["zone"] = zone
    return buf, layer


def make_recipe(rom, before, layers, after, frames):
    return {"romrot_graffiti": RECIPE_VERSION,
            "rom": {"path": str(Path(rom).resolve()), "name": Path(rom).name, "sha1": sha1(Path(rom).read_bytes())},
            "save_before_sha1": sha1(before), "layers": layers, "save_after_sha1": sha1(after), "frames": frames}


def replay(recipe, before):
    """Re-apply a graffiti recipe's writes to the original save; checks both hashes."""
    if sha1(before) != recipe["save_before_sha1"]:
        raise ValueError("this is not the save the recipe was made from")
    out = run_layers(bytes(before), recipe["layers"])
    if sha1(out) != recipe["save_after_sha1"]:
        raise ValueError("replay does not match the recorded save")
    return out


def attempt_seeds(seed, retries=RETRIES):
    """The asked seed, then `retries` derived ones (same derivation as mash-art)."""
    from .mashart import derive
    return [seed] + [derive(seed, "graffiti-retry", i) for i in range(1, retries + 1)]


def run(rom, out, sav=None, engine="spray", zone="all", intensity=10, seed=0, frames=60, shot=None, before_shot=None,
        boot_frames=30, core=None, retries=RETRIES, log=None, **kw):
    """The whole tool: read or make the save, scribble on it, write OUT.sav + OUT.sav.recipe.json (+ PNG shots).

    Flat-frame retry: the scribbled save is powered on; if the game draws a flat screen (one colour, black,
    or mostly one colour that the clean save does not show) the next derived seed is tried, up to `retries` more.
    The first non-flat shot is kept; every try is in the recipe under `tries`. If all are flat, the asked seed's
    save is kept and the recipe says `"flat": true`. `retries=0` = the old single shot (no extra boots)."""
    from .breaks import flat_reason
    from .frames import save_png
    before = Path(sav).read_bytes() if sav else boot_save(rom, boot_frames, core)
    clean = play_save(rom, before, frames, core) if (retries > 0 or before_shot) else None
    tries, first, frame = [], None, None
    for s in attempt_seeds(seed, max(0, retries)):
        after, layer = scribble(before, engine, zone, intensity, s, **kw)
        if first is None:
            first = (after, layer)
        if retries <= 0:
            break
        frame = play_save(rom, after, frames, core)
        why = flat_reason(frame, clean)
        tries.append({"seed": s, "rejected": why})
        if log:
            log("graffiti try %d (seed %d): %s" % (len(tries), s, why or "kept"))
        if why is None:
            break
    else:
        after, layer = first
        frame = None
    out = Path(out)
    out.write_bytes(bytes(after))
    rec = make_recipe(rom, before, [layer], after, frames)
    rec["save_before"] = str(Path(sav).resolve()) if sav else "made by booting the ROM %d frames on a blank save" % boot_frames
    if tries:
        rec["seed_asked"] = seed
        rec["used_seed"] = layer["seed"]
        rec["tries"] = tries
        rec["flat"] = all(t["rejected"] for t in tries)
    Path(str(out) + ".recipe.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    if before_shot:
        save_png(clean, before_shot)
    if shot:
        save_png(frame if frame is not None else play_save(rom, after, frames, core), shot)
    return rec
