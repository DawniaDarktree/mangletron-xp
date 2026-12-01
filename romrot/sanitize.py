"""`romrot sanitize` (RTC's Sanitize Tool, automatic) and `romrot stockpile` (recipe + savestate + thumbnail stashes).

Sanitize flattens a static recipe into its byte-write units and searches for the 1-3 that cause the look
(delta debugging: halves first, then smaller chunks). A candidate "still looks glitched" when it differs from the
clean ROM's frames at the same frames by at least `threshold` (fraction of pixels that changed, worst frame).
Each judgement plays the ROM in its own subprocess (one libretro core per process)."""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from .corrupt import load_recipe, find_rom, run_layers, make_recipe, save_recipe, sha1, replay
from .formats import detect

DEFAULT_THRESHOLD = 0.01   # fraction of pixels that must differ (worst of the checked frames)
DEFAULT_FRAMES = (60, 180, 300)
DEFAULT_KEEP = 0.5          # a candidate must show at least this share of the full recipe's difference
PIXEL_TOL = 24             # summed RGB difference below this is not a changed pixel


# ------------------------------------------------------------------ judging
def probe_worker(rom, frames_at, out_npy):
    """Worker process: play ROM with the sheet's pad script, save the frames at `frames_at` as an npy."""
    from .emu import BUTTONS, Emu
    from .sheet import boot_quiet, button_timeline
    emu = Emu(rom)
    n = max(frames_at) + 1
    got, last = {}, None
    for i, b in enumerate(button_timeline(n, boot_quiet(emu.rom))):
        emu.buttons = (1 << BUTTONS[b]) if b else 0
        f = emu.step()
        last = f if f is not None else last
        if i in frames_at and last is not None:
            got[i] = last
    emu.close()
    np.save(out_npy, np.stack([got.get(t, np.zeros_like(last)) for t in frames_at]))


def play_frames(rom_bytes, name, frames_at, tmp):
    """Frames (len(frames_at), H, W, 3) of a ROM given as bytes. Crash -> None."""
    rom = Path(tmp) / name
    rom.write_bytes(bytes(rom_bytes))
    out = Path(tmp) / "probe.npy"
    if out.exists():
        out.unlink()
    p = subprocess.run([sys.executable, "-m", "romrot", "_probe", str(rom), ",".join(map(str, frames_at)), str(out)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=300)
    if p.returncode != 0 or not out.exists():
        return None
    return np.load(str(out))


def frame_diff(a, b):
    """Worst-frame fraction of pixels that differ between two frame stacks. A crash (None) counts as 1.0."""
    if a is None or b is None or a.shape != b.shape:
        return 1.0
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).sum(axis=3) > PIXEL_TOL
    return float(d.reshape(d.shape[0], -1).mean(axis=1).max())


# ------------------------------------------------------------------ search
def ddmin(units, test, goal=3, log=None):
    """Delta-debug `units` down to a 1-minimal subset for which test(subset) is True (stops early at <= goal).
    Tries each of n chunks alone, then each complement, doubling n when neither helps."""
    cur, n = list(units), 2
    while len(cur) > 1:
        if len(cur) <= goal and goal > 0 and n > 2:
            break
        size = max(1, -(-len(cur) // n))
        chunks = [cur[i:i + size] for i in range(0, len(cur), size)]
        hit = next((c for c in chunks if test(c)), None)
        if hit is not None:
            cur, n = hit, 2
        else:
            comp = None
            if len(chunks) > 2:
                for i in range(len(chunks)):
                    c = [u for j, ch in enumerate(chunks) if j != i for u in ch]
                    if test(c):
                        comp = c
                        break
            if comp is not None:
                cur, n = comp, max(n - 1, 2)
            elif n >= len(cur):
                break
            else:
                n = min(len(cur), n * 2)
        if log:
            log("  %d units left" % len(cur))
    return cur


def flatten(rec):
    return [dict(u) for L in rec["layers"] for u in L["units"]]


def build(data, units):
    return run_layers(data, [{"units": units}])


def sanitize(recipe_file, rom=None, frames_at=DEFAULT_FRAMES, threshold=None, goal=3, out=None, log=None, keep=None):
    """Returns (minimal recipe dict, report dict). Raises ValueError if the full recipe isn't glitched."""
    rec = load_recipe(recipe_file)
    rp = find_rom(rec, recipe_file, rom)
    data = rp.read_bytes()
    frames_at = list(frames_at)
    if threshold is None:
        threshold = (rec.get("sanitize") or {}).get("threshold", DEFAULT_THRESHOLD)
    if keep is None:
        keep = (rec.get("sanitize") or {}).get("keep", DEFAULT_KEEP)
    units = flatten(rec)
    calls = [0]
    cache = {}
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        suffix = rp.suffix
        clean = play_frames(data, "rom" + suffix, frames_at, tmp)
        if clean is None:
            raise ValueError("the clean ROM does not run headlessly")

        def score(us):
            key = tuple((u["addr"], u["data"]) for u in us)
            if key not in cache:
                calls[0] += 1
                cache[key] = frame_diff(clean, play_frames(build(data, us), "rom" + suffix, frames_at, tmp))
            return cache[key]

        full = score(units)
        if full < threshold:
            raise ValueError("the full recipe differs from the clean run by only %.4f (< threshold %.4f); nothing to sanitize"
                             % (full, threshold))
        if log:
            log("full recipe: %d units, diff %.4f (threshold %.4f)" % (len(units), full, threshold))
        need = max(threshold, keep * full)  # "still glitched": over the floor AND at least `keep` of the full look
        kept = ddmin(units, lambda us: score(us) >= need, goal, log)
        final = score(kept)
    layer = {"engine": "sanitized", "mode": "units", "radius": "none", "zone": "all", "start": min(u["addr"] for u in kept),
             "end": max(u["addr"] + len(bytes.fromhex(u["data"])) for u in kept), "step": 1, "intensity": len(kept),
             "seed": 0, "params": {}, "units": kept}
    res = build(data, kept)
    new = make_recipe(rp, data, [layer], res)
    new["sanitize"] = {"threshold": threshold, "keep": keep, "frames_at": frames_at, "from_units": len(units), "to_units": len(kept),
                       "full_diff": round(full, 5), "kept_diff": round(final, 5), "emulator_runs": calls[0]}
    if out:
        save_recipe(out, new)
    report = dict(new["sanitize"], seconds=round(time.time() - t0, 1), kept=[(u["addr"], u["data"]) for u in kept])
    return new, report


# ------------------------------------------------------------------ stockpile
def _entry_dir(root, name):
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("bad stash name %r" % name)
    return Path(root) / name


def stockpile_add(root, name, recipe_file, rom=None, frame=240, note=""):
    """Stash a static recipe: recipe.json + state.sav (savestate of the corrupted ROM at `frame`) + thumb.png + meta.json."""
    from .emu import BUTTONS, Emu
    from .frames import save_png
    from .sheet import boot_quiet, button_timeline
    rec = load_recipe(recipe_file)
    rp = find_rom(rec, recipe_file, rom)
    data = rp.read_bytes()
    res = run_layers(data, rec["layers"])
    d = _entry_dir(root, name)
    if d.exists():
        raise FileExistsError("stash %r already exists" % name)
    tmp = Path(tempfile.mkdtemp())
    try:
        romf = tmp / ("stash" + rp.suffix)
        romf.write_bytes(bytes(res))
        emu = Emu(romf)
        f = None
        for b in button_timeline(frame + 1, boot_quiet(emu.rom)):
            emu.buttons = (1 << BUTTONS[b]) if b else 0
            f = emu.step()
        state = emu.save_state()
        emu.close()
        d.mkdir(parents=True)
        (d / "state.sav").write_bytes(state)
        save_png(f, d / "thumb.png")
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
    shutil.copy2(str(recipe_file), str(d / "recipe.json"))
    meta = {"name": name, "rom": rec["rom"]["name"], "rom_sha1": rec["rom"]["sha1"], "units": sum(len(L["units"]) for L in rec["layers"]),
            "frame": frame, "output_sha1": rec["output_sha1"], "note": note, "added": time.strftime("%Y-%m-%d %H:%M:%S")}
    (d / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    return meta


def stockpile_list(root):
    out = []
    for m in sorted(Path(root).glob("*/meta.json")) if Path(root).is_dir() else []:
        out.append(json.loads(m.read_text(encoding="utf-8")))
    return out


def stockpile_render(root, name, out_mp4, rom=None, frames=300, scale=3):
    """Replay a stash's recipe to a ROM and record `frames` frames to MP4 (the ROM is rebuilt from the clean source)."""
    from .emu import BUTTONS, Emu
    from .frames import write_mp4
    from .sheet import boot_quiet, button_timeline
    d = _entry_dir(root, name)
    if not (d / "recipe.json").exists():
        raise FileNotFoundError("no stash %r in %s" % (name, root))
    res, ok = replay(d / "recipe.json", None, rom)
    if not ok:
        raise ValueError("stash %r no longer rebuilds byte-identically" % name)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    tmp = Path(tempfile.mkdtemp())
    try:
        romf = tmp / ("stash" + Path(meta["rom"]).suffix)
        romf.write_bytes(bytes(res))
        emu = Emu(romf)
        fr = []
        for b in button_timeline(frames, boot_quiet(emu.rom)):
            emu.buttons = (1 << BUTTONS[b]) if b else 0
            f = emu.step()
            fr.append(f if f is not None else (fr[-1] if fr else np.zeros((emu.size[1], emu.size[0], 3), np.uint8)))
        emu.close()
        write_mp4(fr, out_mp4, fps=round(emu.fps) or 60, scale=scale)
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
    return len(fr)
