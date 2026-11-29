"""`romrot sheet`: corrupt a ROM N ways, play each headlessly with scripted buttons, build a labelled contact sheet.

Each recipe is played in its own subprocess (the libretro host supports one core per process)."""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .corrupt import ENGINES, corrupt, make_recipe, recipe_path_for, save_recipe, sha1
from .formats import detect
from .frames import save_png, write_mp4

# (button, frames held) steps; a generic "press Start, then walk around and press A/B" script
SCRIPT = [("start", 6), (None, 24), ("start", 6), (None, 30), ("a", 6), (None, 20), ("right", 50), ("down", 40), ("left", 50),
          ("up", 40), ("a", 6), (None, 30), ("start", 6), (None, 30), ("right", 70), ("b", 6), ("down", 60), ("a", 6), (None, 60)]
INTENSITIES = [30, 300, 3000]
MODES_BY_ENGINE = {"nightmare": ["random", "random-tilt", "tilt"]}


BOOT_QUIET = 240  # frames; SameBoy's CGB boot logo hands over at ~170


def boot_quiet(rom):
    """Frames the pad script must stay off at power-on for this ROM (bytes or path). SameBoy's boot ROM starts a
    colour cart in DMG mode if any button is held during its logo, so our GBC carts (licensee "RW", set by
    gbvideo.build_rom) froze on the SameBoy screen in the window/Workbench. Other ROMs keep the old script."""
    data = rom if isinstance(rom, (bytes, bytearray)) else Path(rom).read_bytes()[:0x150]
    if len(data) >= 0x150 and data[0x14B] == 0x33 and bytes(data[0x144:0x146]) == b"RW":
        return BOOT_QUIET
    return 0


def button_timeline(n, quiet=0):
    """Per-frame held-button name (or None) for n frames, looping the script; nothing held for the first `quiet`."""
    out = []
    while len(out) < n:
        for b, k in SCRIPT:
            out += [b] * k
    out[:quiet] = [None] * min(quiet, len(out))
    return out[:n]


def pick_recipes(data, n, seed):
    """n varied (engine, zone, intensity, ...) specs: cycle engines, rotate zones and intensities."""
    fmt = detect(data)
    zones = [z for z in ("prg", "chr", "bank0", "banked", "all") if z in fmt.zones]
    zones = [z for z in zones if z == "all" or fmt.zones[z][1] > fmt.zones[z][0]] or ["all"]
    rng = random.Random(seed)
    engines = sorted(ENGINES)
    rng.shuffle(engines)
    specs = []
    for i in range(n):
        eng = engines[i % len(engines)]
        specs.append(dict(engine=eng, mode=rng.choice(MODES_BY_ENGINE.get(eng, ["random"])), zone=zones[(i + i // len(engines)) % len(zones)],
                          intensity=INTENSITIES[(i // 2 + i // len(engines)) % len(INTENSITIES)], step=rng.choice([1, 1, 2, 4]),
                          radius=rng.choice(["spread", "chunk", "burst"]), seed=rng.randrange(1, 1 << 31)))
    return specs


def blank_kind(f, ref=None):
    """Return 'black' / 'flat' for a (near) blank frame, else None."""
    a = np.asarray(f, dtype=np.float32)
    if a.std() < 3:
        return "black" if a.mean() < 12 else "flat"
    return None


def play(rom, frames_at, mp4, pngdir):
    """Run in a worker: play the ROM with the button script, save PNGs/MP4, return a stats dict."""
    from .emu import BUTTONS, Emu
    n = max(frames_at) + 1
    emu = Emu(rom)
    frames = []
    for b in button_timeline(n, boot_quiet(emu.rom)):
        emu.buttons = (1 << BUTTONS[b]) if b else 0
        f = emu.step()
        frames.append(f if f is not None else (frames[-1] if frames else np.zeros((emu.size[1], emu.size[0], 3), np.uint8)))
    emu.close()
    for t in frames_at:
        save_png(frames[t], Path(pngdir) / ("f%05d.png" % t))
    write_mp4(frames, mp4, fps=round(emu.fps) or 60, scale=max(1, 480 // frames[0].shape[1]))
    kinds = [blank_kind(frames[t]) for t in frames_at]
    tail = frames[-60:]
    frozen = all(np.array_equal(tail[0], x) for x in tail)
    return {"blank_at": {str(t): k for t, k in zip(frames_at, kinds)}, "frozen_tail": bool(frozen)}


def _worker(args):
    rom, frames_at, mp4, pngdir = args[0], [int(x) for x in args[1].split(",")], args[2], args[3]
    print(json.dumps(play(rom, frames_at, mp4, pngdir)))


def run_worker(rom, frames_at, mp4, pngdir, timeout=300):
    p = subprocess.run([sys.executable, "-m", "romrot", "_play", str(rom), ",".join(map(str, frames_at)), str(mp4), str(pngdir)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
    if p.returncode != 0:
        return {"crashed": True, "error": (p.stderr.strip().splitlines() or ["worker died (signal %d)" % -p.returncode])[-1][:160]}
    return json.loads(p.stdout.strip().splitlines()[-1])


def flags_for(stats, orig_pngs, my_pngs, frames_at, orig_frozen=False):
    fl = []
    if stats.get("crashed"):
        return ["CRASH: " + stats["error"][:60]]
    kinds = [stats["blank_at"][str(t)] for t in frames_at]
    if all(kinds):
        fl.append("BLANK (%s) at all frames" % kinds[-1])
    elif any(kinds):
        fl.append("blank at f%s" % ",".join(str(t) for t, k in zip(frames_at, kinds) if k))
    if stats["frozen_tail"] and not orig_frozen:
        fl.append("frozen at end")
    if all(np.array_equal(np.array(Image.open(a)), np.array(Image.open(b))) for a, b in zip(orig_pngs, my_pngs)):
        fl.append("looks identical to original")
    return fl


def tile_size(w, h):
    s = max(1, 256 // w)
    return w * s, h * s


def build_sheet(rows, frames_at, out_png):
    """rows: list of (label_lines, [png paths], flagged). Left label column, one tile per captured frame."""
    first = Image.open(rows[0][1][0])
    tw, th = tile_size(*first.size)
    lw, pad, hdr = 230, 4, 22
    W = lw + len(frames_at) * (tw + pad) + pad
    H = hdr + len(rows) * (th + pad) + pad
    sheet = Image.new("RGB", (W, H), (24, 24, 28))
    d = ImageDraw.Draw(sheet)
    for j, t in enumerate(frames_at):
        d.text((lw + j * (tw + pad) + pad, 6), "frame %d" % t, fill=(200, 200, 200))
    for i, (label, pngs, flagged) in enumerate(rows):
        y = hdr + i * (th + pad) + pad
        d.rectangle([0, y, lw - 4, y + th - 1], outline=(200, 60, 60) if flagged else (70, 70, 80))
        for k, line in enumerate(label):
            d.text((6, y + 4 + k * 13), line, fill=(255, 120, 120) if line.startswith(("CRASH", "BLANK", "blank", "frozen", "looks")) else (230, 230, 230))
        for j, p in enumerate(pngs):
            sheet.paste(Image.open(p).convert("RGB").resize((tw, th), Image.NEAREST), (lw + j * (tw + pad) + pad, y))
    sheet.save(str(out_png), optimize=True)
    return out_png


def make_sheet(rom, n, frames_at, out, seed=1, start=None, end=None):
    """start/end (file offsets) aim every recipe at one byte range, e.g. an art ROM's tiles (see its .map.json)."""
    rom, out = Path(rom), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    data = rom.read_bytes()
    name = rom.stem
    # (recipe JSONs are written next to the corrupted ROMs; ROMs live in a temp dir so previews hold only small files)
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        od = out / "original"
        od.mkdir(exist_ok=True)
        st = run_worker(rom, frames_at, out / ("%s.original.mp4" % name), od)
        ost = st
        opngs = [od / ("f%05d.png" % t) for t in frames_at]
        rows = [(["ORIGINAL", rom.name, detect(data).name] + (["CRASH"] if st.get("crashed") else []), opngs, bool(st.get("crashed")))]
        results.append({"id": "original", "stats": st})
        for i, spec in enumerate(pick_recipes(data, n, seed), 1):
            rid = "r%02d-%s" % (i, spec["engine"])
            if start is not None or end is not None:
                spec["zone"] = "all"
            try:
                buf, layer = corrupt(data, spec["engine"], spec["mode"], spec["zone"], start, end, spec["step"], spec["intensity"], spec["seed"], spec["radius"])
            except ValueError:
                spec["zone"] = "all"
                buf, layer = corrupt(data, spec["engine"], spec["mode"], "all", None, None, spec["step"], spec["intensity"], spec["seed"], spec["radius"])
            cr = tmp / (rid + rom.suffix)
            cr.write_bytes(buf)
            save_recipe(out / ("%s.%s.recipe.json" % (name, rid)), make_recipe(rom, data, [layer], buf))
            pd = out / rid
            pd.mkdir(exist_ok=True)
            st = run_worker(cr, frames_at, out / ("%s.%s.mp4" % (name, rid)), pd)
            pngs = [pd / ("f%05d.png" % t) for t in frames_at]
            fl = flags_for(st, opngs, pngs, frames_at, ost.get("frozen_tail", False)) if not st.get("crashed") else flags_for(st, [], [], frames_at)
            if st.get("crashed"):
                pngs = opngs  # no frames exist; tile shows the original greyed out via the CRASH label
            zone = "0x%X-0x%X" % (layer["start"], layer["end"]) if start is not None or end is not None else spec["zone"]
            label = ["%s %s" % (rid, spec["mode"] if spec["engine"] == "nightmare" else ""), "zone %s  step %d  x%d" % (zone, spec["step"], spec["intensity"]),
                     "%s seed %d" % (spec["radius"], spec["seed"])] + fl
            rows.append((label, pngs, bool(fl)))
            results.append({"id": rid, "spec": spec, "flags": fl, "stats": st, "output_sha1": sha1(buf)})
    sheet = build_sheet(rows, frames_at, out / ("%s.sheet.png" % name))
    (out / ("%s.sheet.json" % name)).write_text(json.dumps({"rom": str(rom), "rom_sha1": sha1(data), "frames_at": frames_at, "seed": seed, "range": [start, end], "results": results}, indent=1))
    return sheet, results
