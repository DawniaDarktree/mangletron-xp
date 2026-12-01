"""`romrot mash-art`: 1-6 pictures -> ONE art cartridge -> corrupt it -> play to a settled frame -> keep that frame.

Built for D.I.C.K.'s Breeding pen (Combine). Everything is seeded: the console (when `any`), the preset the look is
borrowed from (biased to presets/FAVOURITES.txt), the picture that is on screen, where and how hard the cart is
smashed, and the retry seeds. The working ROMs live in a TemporaryDirectory. One still comes out, 960x1200, with
the pixels kept crisp (nearest-neighbour), plus OUT.recipe.json (a normal romrot recipe + a `mash_art` block)."""
import hashlib
import json
import random
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .breaks import flat_reason
from .corrupt import ENGINES, corrupt, make_recipe, save_recipe, sha1

OUT_W, OUT_H = 960, 1200
SECONDS = 3.0  # per picture on the cart
PER = int(SECONDS * 60)
TRIES = 9  # the first seed + 8 derived ones
CONSOLE_WEIGHTS = {"nes": 5, "gba": 3}  # GBC waits for its video-cart fix; its tile cart is not offered here
MIN_DIFF = 3.0  # mean pixel change vs the clean frame below which the cart "looks untouched"
MAX_DIFF = 110.0
NES_BOOT = 0  # the slideshow draws picture 0 at once
ENGINE_FALLBACK = ["nightmare", "hellgenie", "smash", "shift", "cluster", "swap", "lerp"]
NOUN = {"tiles": "tile data", "map": "tile layout", "palette": "colours", "regs": "screen settings",
        "nametable": "tile layout", "attributes": "colour map", "pal": "colours", "blob": "picture data"}
VERB = {"nightmare": "scrambled", "hellgenie": "scrambled", "smash": "smashed", "shift": "shifted", "cluster": "shuffled",
        "swap": "swapped around", "lerp": "smeared", "freeze": "smeared", "distortion": "echoed", "pipe": "copied over"}


def derive(seed, *parts):
    h = hashlib.sha1(("|".join(map(str, (seed,) + parts))).encode()).hexdigest()
    return int(h[:8], 16) or 1


def attempt_seeds(seed):
    return [seed] + [derive(seed, "retry", i) for i in range(1, TRIES)]


def pick_console(seed, console):
    if console in ("nes", "gba"):
        return console
    rng = random.Random(derive(seed, "console"))
    return rng.choices(list(CONSOLE_WEIGHTS), list(CONSOLE_WEIGHTS.values()))[0]


def build_rom(console, pictures, path):
    """-> (zones, n) where zones[k] = {name: (lo, hi)} for picture k."""
    pics = [str(p) for p in pictures]
    if console == "nes":
        from .nesart import make_art_rom
        _, meta = make_art_rom(pics, str(path), "diffusion", SECONDS)
        return [{"tiles": tuple(l["tiles"]), "nametable": tuple(l["nametable"]), "attributes": tuple(l["attributes"]),
                 "pal": tuple(l["palette"])} for l in meta["images"]]
    from .gbatiles import make_tiles_rom, zones
    make_tiles_rom(pics, str(path), SECONDS)
    zs = zones(Path(path).read_bytes(), seconds=SECONDS * len(pics))
    return [{z: tuple(zs[z][k]) for z in zs} for k in range(len(pics))]


def _preset_look(rng, console):
    """(slug, engine, mode, radius, step, length) borrowed from a preset for this console, favourites likelier."""
    from . import presets as P
    items = P.all_presets()
    favs, rejs = P.lists(presets=items)
    pool = [x for _, x in items if x["console"] == console] or [x for _, x in items if x["console"] == "nes"]
    slug, L = None, {}
    if pool:
        x = P.pick(rng, pool, favs, rejs)[0]
        slug = x["slug"]
        layers = x["recipe"].get("static") or (x["recipe"].get("live") or {}).get("layers") or [{}]
        L = layers[0]
    engine = L.get("engine") if L.get("engine") in ENGINES else rng.choice(ENGINE_FALLBACK)
    radius = L.get("radius") if L.get("radius") in ("spread", "chunk", "burst") else "spread"
    mode = L.get("mode") if L.get("mode") in ("random", "random-tilt", "tilt") else "random"
    return slug, engine, mode, radius, int(L.get("step", 1)) if int(L.get("step", 1)) in (1, 2, 4) else 1, int(L.get("length", 8) or 8)


def plan(console, zones, aseed):
    """Seeded corruption plan for one attempt -> (picture index, [layer kwargs for corrupt()], preset slug, label)."""
    rng = random.Random(derive(aseed, "plan"))
    k = rng.randrange(len(zones))
    slug, engine, mode, radius, step, length = _preset_look(rng, console)
    z = zones[k]
    if console == "nes":
        names = ["tiles", "tiles", "tiles", "nametable", "pal", "attributes"]
        ints = {"tiles": [20, 60, 200, 600], "nametable": [10, 40, 120], "pal": [2, 6, 16], "attributes": [4, 16, 60]}
    else:
        names = ["map", "map", "tiles", "tiles", "tiles", "palette", "palette"] + (["regs"] if rng.random() < 0.15 else [])
        ints = {"regs": [1, 2], "palette": [4, 16, 60], "map": [20, 80, 300], "tiles": [30, 150, 600]}
    layers, used = [], []
    for i in range(rng.choice([1, 2])):
        name = rng.choice(names)
        lo, hi = z[name]
        layers.append(dict(engine=engine if i == 0 else rng.choice([engine, engine, rng.choice(ENGINE_FALLBACK)]),
                           mode=mode, start=lo, end=hi, step=1 if name == "regs" else step, intensity=rng.choice(ints[name]),
                           radius=radius, seed=rng.randrange(1, 1 << 31), length=max(2, min(length, 16))))
        used.append(name)
    return k, layers, slug, used


def frame_for(k):
    """A settled moment late in picture k's slot."""
    return k * PER + int(PER * 0.7)


def grab(rom, frames, td):
    """Play `rom` in a fresh process (one libretro core per process) -> {frame: HxWx3 uint8}."""
    out = Path(td) / ("grab-%s.npz" % sha1(Path(rom).read_bytes())[:12])
    from .runtime import resource_root, worker_command
    p = subprocess.run(worker_command("_mashgrab", rom, out, ",".join(map(str, frames))),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=240,
                       cwd=str(resource_root()))  # source imports resolve even when launched from another directory
    if p.returncode != 0:
        raise RuntimeError("could not play %s: %s" % (Path(rom).name, p.stderr[-300:]))
    z = np.load(str(out))
    return {int(f): z["f%d" % f] for f in frames}


def _grab_worker(args):
    """_mashgrab ROM OUT.npz f1,f2,...  (runs inside its own process)."""
    from .emu import Emu
    rom, out, frames = args[0], args[1], sorted({int(x) for x in args[2].split(",")})
    e = Emu(rom)
    got, last = {}, None
    for i in range(frames[-1] + 1):
        f = e.step()
        if f is not None:
            last = f
        if i in frames:
            got["f%d" % i] = np.asarray(last if last is not None else np.zeros((e.size[1], e.size[0], 3), np.uint8), np.uint8)
    e.close()
    np.savez_compressed(out, **got)
    return 0


def judge(frame, clean):
    """Reason to throw a frame away, or None: blank / black / one-colour crash grey / mostly one colour /
    untouched / wrecked to a fill."""
    why = flat_reason(frame, clean)
    if why:
        return why
    d = float(np.abs(frame.astype(np.float32) - clean.astype(np.float32)).mean())
    if d < MIN_DIFF:
        return "untouched"
    if d > MAX_DIFF:
        return "wrecked"
    return None


def fit(frame, w=OUT_W, h=OUT_H):
    """Cover-crop to w x h with nearest-neighbour upscaling (pixels stay crisp)."""
    im = Image.fromarray(np.asarray(frame, np.uint8))
    s = max(w / im.width, h / im.height)
    big = im.resize((max(w, round(im.width * s)), max(h, round(im.height * s))), Image.NEAREST)
    x, y = (big.width - w) // 2, (big.height - h) // 2
    return big.crop((x, y, x + w, y + h))


def describe(n, console, used, engine):
    cart = {"nes": "a NES", "gba": "a Game Boy Advance"}[console]
    what = " and ".join(dict.fromkeys(NOUN.get(u, "picture data") for u in used))
    return "%d picture%s burned into %s cartridge, then its %s %s and one frame kept" % (n, "" if n == 1 else "s", cart, what, VERB.get(engine, "smashed"))


def mash_art(pictures, out, seed=1, console="any", keep_rom=None, log=lambda m: None):
    """Returns dict(image, recipe, console, desc). Raises ValueError for bad input, RuntimeError if nothing usable came out."""
    pictures = [Path(p) for p in pictures]
    if not 1 <= len(pictures) <= 6:
        raise ValueError("mash-art takes 1 to 6 pictures (got %d)" % len(pictures))
    for p in pictures:
        if not p.is_file():
            raise ValueError("%s does not exist" % p)
        try:
            with Image.open(p) as im:
                im.verify()
        except Exception:
            raise ValueError("%s is not a picture I can open" % p)
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    cons = pick_console(seed, console)
    ext = {"nes": ".nes", "gba": ".gba"}[cons]
    with tempfile.TemporaryDirectory(prefix="romrot-mashart-") as td:
        td = Path(td)
        clean_path = td / ("mash" + ext)
        zones = build_rom(cons, pictures, clean_path)
        clean = clean_path.read_bytes()
        n = len(pictures)
        clean_frames = grab(clean_path, [frame_for(k) for k in range(n)], td)
        tries = []
        for i, aseed in enumerate(attempt_seeds(seed)):
            k, layers, slug, used = plan(cons, zones, aseed)
            buf, recs = bytearray(clean), []
            for L, aim in zip(layers, used):
                buf, rec = corrupt(bytes(buf), zone="all", **L)
                rec["aim"] = aim  # names the structure in the provenance chain (nightmare/tiles x60)
                recs.append(rec)
            cpath = td / ("bad%d%s" % (i, ext))
            cpath.write_bytes(buf)
            f = frame_for(k)
            frame = grab(cpath, [f], td)[f]
            why = judge(frame, clean_frames[f])
            log("attempt %d (seed %d): picture %d, %s -> %s" % (i, aseed, k + 1, "/".join(used), why or "kept"))
            tries.append({"seed": aseed, "rejected": why})
            if why is None:
                break
        else:
            raise RuntimeError("no usable frame after %d tries (%s)" % (TRIES, ", ".join(t["rejected"] for t in tries)))
        fit(frame).save(str(out))
        engine = recs[0]["engine"]
        desc = describe(n, cons, used, engine)
        rec = make_recipe(clean_path, clean, recs, buf)
        rec["rom"]["path"] = ""  # the working ROM is gone; replay needs --rom (rebuild it with the command below)
        rec["rom"]["name"] = "mash" + ext
        qs = shlex.quote
        picks = [str(p.resolve()) for p in pictures]
        rebuild = "python3 -m romrot mash-art %s --seed %d --console %s --out %s" % (" ".join(map(qs, picks)), seed, cons, qs(str(out)))
        rec["mash_art"] = {
            "console": cons, "seed": seed, "used_seed": aseed, "attempts": tries, "preset": slug,
            "picture_shown": k + 1, "frame": f,
            "sources": [{"name": p.name, "sha1": sha1(p.read_bytes())} for p in pictures],
            "rom_sha1": sha1(clean), "corrupted_rom_sha1": sha1(bytes(buf)), "image_sha1": sha1(out.read_bytes()),
            "layers": [{k2: L[k2] for k2 in ("engine", "mode", "radius", "step", "intensity", "seed", "start", "end")} for L in recs],
            "rebuild": rebuild,
            "replay": "python3 -m romrot replay %s --rom CLEAN%s --out CORRUPTED%s  (CLEAN = the cart `mash-art --keep-rom DIR` writes)" % (qs(str(out.with_name(out.stem + ".recipe.json"))), ext, ext),
            "frames": "python3 -m romrot frames CORRUPTED%s --frames %d --every %d --out DIR  (frame_%05d.png = the grabbed frame, before the 960x1200 fit)" % (ext, f + 1, f, f),
            "desc": desc}
        rpath = out.with_name(out.stem + ".recipe.json")
        save_recipe(rpath, rec)
        from .prov import stamp_recipe
        stamp_recipe(rpath, rec, outputs=[out]) # the PNG carries its record too
        rec["mash_art"]["image_sha1"] = sha1(out.read_bytes())
        save_recipe(rpath, rec)
        if keep_rom:
            kd = Path(keep_rom)
            kd.mkdir(parents=True, exist_ok=True)
            (kd / ("CLEAN" + ext)).write_bytes(clean)
            (kd / ("CORRUPTED" + ext)).write_bytes(buf)
    return {"image": str(out), "recipe": str(rpath), "console": cons, "desc": desc}
