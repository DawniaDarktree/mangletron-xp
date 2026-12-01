"""GENERATIONS: a photocopy of a photocopy, across consoles.

    python3 -m romrot generations art.png --steps 5 --chain nes,gbc,md,psx,gba --seed 7 --out DIR
    python3 -m romrot generations art.png --sound --steps 4 --seed 7 --out DIR     # a sound chain (GBA)

Each generation makes a cart from the previous generation's output through the front door (romrot/ways.py),
corrupts it lightly (one seeded hit on that cart's picture/sample region), plays it headlessly in its own process
and keeps one frame. That frame is the next generation's source. A sound chain records the cart's real audio
(Emu.capture_audio) and feeds it in as the next cart's samples; the first generation of a sound chain may start
from a picture (a "picture you can hear" cart).

DIR gets one folder per generation (cart, recipe, frame[, sound], each with provenance), generations.json (the
chain + sha1 of every cart, frame and sound: two runs with the same seed and source give the same file), and
the becoming-style story: DIR/generations.gif, .mp4 and .strip.png (the contact strip).
Everything is deterministic from the seed."""
import hashlib
import json
import random
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import prov, ways
from .corrupt import corrupt_ranges, make_recipe, sha1

FRAME_AT = 300           # every picture cart shows its picture well before this (GBC boot logo is gone by ~170)
SOUND_SECONDS = 4.0      # length of each sound generation
# region hit in each kind of cart, first one present wins
AIM = ("tiles", "texture", "samples", "frames", "pixels")
ENGINES = ("nightmare", "shift", "lerp")
MILD = 300               # one byte in MILD of the region is touched


def _parse_chain(chain):
    cs = [c.strip().lower() for c in (chain.split(",") if isinstance(chain, str) else chain) if c.strip()]
    bad = [c for c in cs if c not in ways.CONSOLE_WORDS]
    if not cs or bad:
        raise ValueError("--chain takes consoles from %s (got %s)" % (",".join(ways.CONSOLE_WORDS), chain))
    return cs


def _sha(p):
    return hashlib.sha1(Path(p).read_bytes()).hexdigest()


def play(rom, frame, out_png, audio_wav=None, audio_frames=0, td=None):
    """Play `rom` in a fresh process: keep frame `frame` as a PNG (and the first `audio_frames` frames of sound)."""
    from .runtime import resource_root, worker_command
    p = subprocess.run(worker_command("_genplay", rom, out_png, frame, audio_wav or "-", audio_frames),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=300,
                       cwd=str(resource_root()))
    if p.returncode != 0 or not Path(out_png).exists():
        raise RuntimeError("could not play %s: %s" % (Path(rom).name, p.stderr[-300:]))


def _play_worker(args):
    """_genplay ROM OUT.png FRAME AUDIO.wav|- AUDIO_FRAMES  (one libretro core per process)."""
    from .emu import Emu
    rom, out, frame, wav, afr = args[0], args[1], int(args[2]), args[3], int(args[4])
    e = Emu(rom)
    if wav != "-":
        e.capture_audio()
    last = None
    for i in range(max(frame, afr) + 1):
        f = e.step()
        if f is not None:
            last = f
        if i == frame:
            Image.fromarray(np.asarray(last, np.uint8)).save(out)
        if wav != "-" and i == afr:
            pcm = e.take_audio()
            e.capture_audio(False)
            with wave.open(wav, "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(int(round(e.sample_rate)))
                w.writeframes(pcm)
    e.close()
    return 0


def mild(rom, seed):
    """Corrupt `rom` in place, lightly: one seeded engine over its picture/sample region. Returns the layers."""
    from .hood import regions
    regs = regions(rom)
    name = next((a for a in AIM if a in regs), None)
    if name is None:  # a cart with no picture region: everything but the first 1/8 (headers, code)
        n = Path(rom).stat().st_size
        name, rng_ = "body", [(n // 8, n)]
    else:
        rng_ = [tuple(r) for r in regs[name]["ranges"]]
    r = random.Random(seed)
    engine = r.choice(ENGINES)
    total = sum(e - s for s, e in rng_)
    data = Path(rom).read_bytes()
    buf, layers = corrupt_ranges(data, rng_, engine, intensity=max(4, total // MILD), seed=r.randrange(1, 1 << 31))
    for L in layers:
        L["aim"] = name
    Path(rom).write_bytes(bytes(buf))
    return data, bytes(buf), layers, name, engine


def generations(source, out, steps=5, chain="nes,gbc,md,psx,gba", seed=1, sound=False, log=print):
    """Run the chain. Returns the generations.json dict (paths relative to `out`)."""
    from .becoming import Story, render
    src = Path(source)
    if not src.exists():
        raise ValueError("no such file: %s" % source)
    kind = ways.sniff([src])
    sound = sound or kind == "sound"
    if kind not in ("picture", "sound"):
        raise ValueError("generations start from a picture or a sound (got %s)" % ways.KIND_WORDS[kind])
    cons = ["gba"] if sound else _parse_chain(chain)
    if steps < 1:
        raise ValueError("--steps must be 1 or more")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    story_dir = out / "generations.becoming"
    if story_dir.exists():
        shutil.rmtree(str(story_dir))
    story = Story(story_dir, piece="generations")
    story.set(seed=seed, sources=[src.name], chain=cons, sound=sound)
    if kind == "picture":
        story.add("starter", ImageOps.contain(Image.open(src).convert("RGB"), (480, 480)), "source")
    else:
        story.add("starter (a sound)", Image.new("RGB", (240, 160), (14, 10, 18)), "source")
    rng = random.Random(seed)
    cur, cur_kind, parent = src, kind, None
    gens, pstep = [], []
    for i in range(steps):
        c = cons[i % len(cons)]
        gseed = rng.randrange(1, 1 << 31)
        gdir = out / ("g%02d-%s" % (i + 1, c))
        if gdir.exists():
            shutil.rmtree(str(gdir))
        gdir.mkdir()
        if sound:
            way = "gba-seen-sound" if cur_kind == "sound" else "gba-heard-picture"
        else:
            way = ways.choose("picture", c)[0]
        cart = gdir / ("cart" + ways.EXT[c])
        ways.make([cur], out=cart, way=way, seconds=SOUND_SECONDS if sound else None)
        clean, hit, layers, aim, engine = mild(cart, gseed)
        recipe = make_recipe(cart, clean, layers, hit)
        recipe["rom"]["path"] = ""
        (gdir / "recipe.json").write_text(json.dumps(recipe, indent=1) + "\n", encoding="utf-8")
        frame = gdir / "frame.png"
        wav = gdir / "sound.wav" if sound else None
        play(cart, 120 if sound else FRAME_AT, frame, str(wav) if wav else None,
             int(SOUND_SECONDS * 60) + 30 if sound else 0)
        step = "%s, %s/%s x%d" % (c.upper(), engine, aim, sum(L["intensity"] for L in layers))
        pstep.append(dict(tool="%s -> %s/%s" % (way, engine, aim), console=c, seed=gseed))
        piece = "%s/%s" % (out.name, gdir.name)
        rec = prov.record("generation", [{"tool": way}, dict(tool="%s/%s" % (engine, aim), seed=gseed)],
                          seed=gseed, sources=[Path(cur).name], parent=parent, piece=piece,
                          params={"console": c, "generation": i + 1, "chain_seed": seed},
                          recipe={"rom_sha1": sha1(clean), "output_sha1": sha1(hit)})
        hashes = {"cart_sha1": _sha(cart), "recipe_sha1": _sha(gdir / "recipe.json"), "frame_sha1": _sha(frame)}
        if wav:
            hashes["sound_sha1"] = _sha(wav)
        prov.stamp([cart, gdir / "recipe.json", frame] + ([wav] if wav else []), rec)  # (embeds a timestamp: hash first)
        story.add("gen %d: %s" % (i + 1, step), Image.open(frame).convert("RGB"), "gen-%d-%s" % (i + 1, c),
                  params={"console": c, "way": way, "seed": gseed})
        log("gen %d: %s (%s)" % (i + 1, step, way))
        g = {"generation": i + 1, "console": c, "way": way, "seed": gseed, "aim": aim, "engine": engine,
             "source": Path(cur).name, "cart": str(cart.relative_to(out)),
             "frame": str(frame.relative_to(out)), **hashes}
        if wav:
            g["sound"] = str(wav.relative_to(out))
        gens.append(g)
        cur, cur_kind, parent = (wav if sound else frame), ("sound" if sound else "picture"), piece
    rec = prov.record("generations", pstep, seed=seed, sources=[src.name], piece=out.name,
                      params={"chain": cons, "steps": steps, "sound": sound})
    story.set(record=rec)
    res = render(story, out / "generations", log=log)
    meta = {"romrot_generations": 1, "source": src.name, "seed": seed, "chain": cons, "steps": steps, "sound": sound,
            "generations": gens, "strip": Path(res["strip"]).name, "gif": Path(res["gif"]).name,
            "mp4": Path(res["mp4"]).name}
    (out / "generations.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    prov.stamp(out / "generations.json", rec)
    return meta
