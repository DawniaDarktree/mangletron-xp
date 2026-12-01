"""`romrot gallery`: the signature moment. Corrupt a ROM many ways (stacked blast layers), play each headlessly,
score the results automatically, then render the strongest as 4x stills + 10 s MP4s with an INDEX.md.

Scoring (no ML, all numpy): a candidate is rejected if it is blank/frozen or looks like the original; otherwise
score = change-from-original (peaks at a moderate amount, so it still reads as the art) x colour variety x structure
(edge density, so flat fills and white noise both lose) x motion. Each candidate plays in its own subprocess
(the libretro host supports one core per process)."""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .corrupt import ENGINES, corrupt, make_recipe, save_recipe, sha1
from .formats import detect
from .frames import save_png, write_mp4

FRAMES = 600  # 10 s at 60 fps
SAMPLE = [60, 90, 150, 240, 300, 330, 420, 510, 560, 599]
GBC_OPTIONS = {"sameboy_color_correction_mode": "off"}
# engines that make pleasant (not just destructive) glitches get picked more often
ENGINE_POOL = ["nightmare", "nightmare", "hellgenie", "distortion", "freeze", "pipe", "vector", "cluster", "lerp", "smash", "shift", "swap"]


def play_frames(rom, n=FRAMES):
    from .emu import Emu
    gb = str(rom).lower().endswith((".gb", ".gbc"))
    e = Emu(str(rom), options=GBC_OPTIONS if gb else None)
    skip = 200 if gb else 0  # the GB core's boot logo is not part of the art
    out = [e.step() for _ in range(n + skip)][skip:]
    e.close()
    last = np.zeros((e.size[1], e.size[0], 3), np.uint8)
    for i, f in enumerate(out):
        if f is None:
            out[i] = last
        last = out[i]
    return out, round(e.fps) or 60


def _worker(args):
    """args: rom out_npz [json opts]. Saves sampled frames; opts: full=<npz of all frames>, mp4=<path>, pngdir=<dir>,
    ref=<full npz of the clean original> (stills are then taken from corrupted moments only). Prints json."""
    rom, npz = args[0], args[1]
    opts = json.loads(args[2]) if len(args) > 2 else {}
    frames, fps = play_frames(rom)
    np.savez_compressed(npz, frames=np.stack([frames[t] for t in SAMPLE]))
    if opts.get("full"):
        np.savez_compressed(opts["full"], frames=np.stack(frames))
    times = [90, 300, 560]
    if opts.get("ref"):
        times = still_times(frames, np.load(opts["ref"])["frames"])
    if opts.get("mp4"):
        write_mp4(frames, opts["mp4"], fps=fps, scale=4)
    for t in times if opts.get("pngdir") else []:
        im = Image.fromarray(frames[t]).resize((frames[t].shape[1] * 4, frames[t].shape[0] * 4), Image.NEAREST)
        im.save(Path(opts["pngdir"]) / ("f%03d.png" % t))
    print(json.dumps({"fps": fps, "times": times}))


def still_times(frames, ref):
    """3 moments (one per third of the clip) where the picture is visibly damaged, at a typical damage level."""
    d = np.array([np.abs(f.astype(np.int16) - r.astype(np.int16)).mean() for f, r in zip(frames, ref)])
    out = []
    for lo in (0, 200, 400):
        seg = d[lo:lo + 200]
        ok = np.nonzero(seg > 3.0)[0]
        if len(ok):
            tgt = np.percentile(seg[ok], 75)
            out.append(lo + int(ok[np.argmin(np.abs(seg[ok] - tgt))]))
        else:
            out.append(lo + int(np.argmax(seg)))
    return out


def run_worker(rom, npz, opts=None, timeout=240):
    cmd = [sys.executable, "-m", "romrot", "_gplay", str(rom), str(npz)] + ([json.dumps(opts)] if opts else [])
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
    if p.returncode != 0:
        sys.stderr.write(p.stderr[-300:])
        return None
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}


def _edges(f):
    g = f.astype(np.float32).mean(2)
    return float((np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean()) / 2)


def score(frames, ref):
    """-> (score, detail dict). frames/ref: (7,H,W,3) uint8 at the same moments."""
    f, r = frames.astype(np.float32), ref.astype(np.float32)
    blank = float(np.mean([x.std() < 3 for x in frames]))
    diff = float(np.abs(f - r).mean())
    q = (frames >> 4).reshape(len(frames), -1, 3)
    colours = float(np.mean([len(np.unique(x[:, 0].astype(np.int32) * 256 + x[:, 1] * 16 + x[:, 2])) for x in q]))
    edge = float(np.mean([_edges(x) for x in frames]))
    motion = float(np.mean([np.abs(frames[i + 1].astype(np.float32) - frames[i]).mean() for i in range(len(frames) - 1)]))
    ref_edge = float(np.mean([_edges(x) for x in ref]))
    flat = float(np.mean([_edges(x) < 0.25 * ref_edge for x in frames]))  # share of moments reduced to a plain fill
    chg = min(diff / 12.0, 1.0) * (1.0 if diff < 70 else max(0.2, 1 - (diff - 70) / 60))  # moderate change wins
    col = min(colours / 40.0, 1.0)
    struct = min(edge / max(ref_edge, 1e-3), 1.5) / 1.5 * (1.0 if edge < 2.5 * max(ref_edge, 1) else 0.4)  # white noise loses
    mot = 0.7 + 0.3 * min(motion / 4.0, 1.0)
    s = (1 - blank) * chg * (0.4 + 0.6 * col) * (0.3 + 0.7 * struct) * mot
    per = np.abs(f - r).reshape(len(f), -1).mean(1)
    coverage = float(np.mean(per > 3.0))  # share of sampled moments that are visibly corrupted
    if diff < 1.0 or edge < 0.25 * ref_edge or flat >= 0.2:  # unchanged, or flattened to a plain fill
        s = 0.0
    return s, dict(blank=blank, coverage=round(coverage, 2), diff=round(diff, 2), colours=round(colours, 1), edge=round(edge, 2), motion=round(motion, 2))


SIG_MOMENTS = [SAMPLE.index(t) for t in (150, 330, 510)]  # moments used for the look-alike signature


def signature(frames):
    """Perceptual signature of a candidate: per moment a 8x8 difference hash (structure) + 4x4 colour thumbnail."""
    hs, cs = [], []
    for i in SIG_MOMENTS:
        im = Image.fromarray(frames[i])
        g = np.asarray(im.convert("L").resize((9, 8), Image.BILINEAR), np.float32)
        hs.append((g[:, 1:] > g[:, :-1]).ravel())
        cs.append(np.asarray(im.resize((4, 4), Image.BILINEAR), np.float32).ravel() / 255.0)
    return np.concatenate(hs), np.concatenate(cs)


def sig_dist(a, b):
    """0 = look-alike .. ~1 = unrelated: structure bits that differ + colour layout difference."""
    return float(np.mean(a[0] != b[0]) * 0.6 + np.abs(a[1] - b[1]).mean() * 1.6)


COVERAGE_MIN = 0.35  # video ROMs: share of sampled moments that must show damage
MIN_DIST = 0.12  # picks closer than this to an earlier pick (or to the clean original) are look-alikes


def pick_distinct(cands, ref_sig, n, min_dist=MIN_DIST, floor=0.0):
    """Greedy max-min selection: each pick maximises score x distance-to-everything-already-chosen (capped), so the
    result is a spread of different 'families'. Candidates within min_dist of the original or an earlier pick are dropped."""
    chosen, anchors = [], [ref_sig]
    pool = [c for c in cands if c["score"] > floor]
    while pool and len(chosen) < n:
        best, bv = None, 0.0
        for c in pool:
            d = min(sig_dist(c["sig"], a) for a in anchors)
            if d < min_dist:
                continue
            v = c["score"] * min(d / 0.4, 1.0)
            if v > bv:
                best, bv = c, v
        if best is None:
            break
        chosen.append(best)
        anchors.append(best["sig"])
        pool.remove(best)
    return chosen


# carts with named parts (Mega Drive picture show, PlayStation mesh/relief, GBA synesthesia): aim at one named
# region at a time. name -> (weight, intensity choices); regions not in the cart's map are skipped.
REGION_AIMS = {
    "md": {"tiles": (4, [20, 100, 400, 1500]), "map": (3, [10, 60, 300]), "palette": (2, [4, 16, 40]),
           "hscroll": (1, [4, 20, 80]), "vscroll": (1, [2, 8, 30]), "regs": (1, [1, 2])},
    "psx": {"verts": (3, [3, 12, 60]), "faces": (3, [6, 30, 150]), "order": (2, [20, 200, 2000]), "xy": (1, [4, 20]),
            "texture": (4, [60, 600, 5000]), "frames": (1, [4, 20])},
    "syn": {"samples": (4, [100, 1000, 8000, 40000]), "palette": (2, [4, 20, 80]), "header": (1, [1, 2])},
}
LADDER_REGION = {"md": "tiles", "psx": "texture", "syn": "samples"}


def region_layers(rom, rom_kind, rng):
    """1-3 stacked layers, each on one named region of the cart."""
    from .hunt import region_zones
    zones = region_zones(rom, rom_kind)
    aims = {k: v for k, v in REGION_AIMS[rom_kind].items() if k in zones}
    if not aims:
        return None
    names = sorted(aims)
    layers = []
    for _ in range(rng.choice([1, 2, 2, 3])):
        name = rng.choices(names, [aims[n][0] for n in names])[0]
        lo, hi = zones[name]
        eng = rng.choice(ENGINE_POOL)
        layers.append(dict(engine=eng, mode=rng.choice(["random", "random-tilt", "tilt"]) if eng == "nightmare" else "random",
                           start=lo, end=hi, step=1, intensity=rng.choice(aims[name][1]),
                           radius=rng.choice(["spread", "chunk", "burst"]), seed=rng.randrange(1, 1 << 31),
                           length=rng.choice([8, 16, 64])))
    return layers


def make_layers(data, rom_kind, rng, idx, rom=None):
    """1-3 stacked blast layers aimed mostly at picture data (not the program), with the odd whole-ROM one."""
    if rom_kind in REGION_AIMS and rom is not None:
        got = region_layers(rom, rom_kind, rng)
        if got:
            return got
    fmt = detect(data)
    n = len(data)
    if rom_kind == "nes":
        _, pe = fmt.zones["prg"]
        zones = [(16, 16 + 16384, "first bank"), (16, 16 + 16384, "first bank"), (16, pe - 16384, "image banks"), (16, pe, "all prg")]
        ints = [30, 150, 600, 2500]
    elif tile_cart(data, rom_kind):
        return tile_layers(data, rng, rom_kind)
    elif rom_kind == "gba":
        vis = min(n, 0x2100 + 6_000_000)  # the 10 s window shows ~150 frames of ~39 KB
        zones = [(0x2100, vis, "frames"), (0x2100, vis, "frames"), (0xC0, vis, "all")]
        ints = [300, 3000, 20000, 80000]
    else:
        vis = min(n, 0x4000 + 76 * 0x4000)  # the 10 s window only reaches the first ~76 banks
        zones = [(0x4000, vis, "frame banks"), (0x4000, vis, "frame banks"), (0x150, vis, "all")]
        ints = [100, 600, 3000, 12000]
    layers = []
    for _ in range(rng.choice([1, 2, 2, 3])):
        lo, hi, _name = rng.choice(zones)
        span = hi - lo
        a = rng.randrange(lo, hi - span // 8)
        b = min(hi, a + rng.choice([span // 8, span // 3, span]))
        eng = rng.choice(ENGINE_POOL)
        layers.append(dict(engine=eng, mode=rng.choice(["random", "random-tilt", "tilt"]) if eng == "nightmare" else "random",
                           start=a, end=b, step=rng.choice([1, 1, 2, 4]), intensity=rng.choice(ints),
                           radius=rng.choice(["spread", "chunk", "burst"]), seed=rng.randrange(1, 1 << 31),
                           length=rng.choice([8, 16, 64])))
    return layers


# gba-tiles / gbc-tiles carts: units go to one structure at a time; per ladder unit of "intensity", this many
# bytes hit each structure (regs only from the upper steps, since one register byte can scroll / mosaic the whole screen)
TILE_SHARE = {"map": 1.0, "tiles": 1.0, "palette": 0.15, "regs": 0.01}
GBC_TILE_SHARE = {"map": 1.0, "attr": 0.5, "tiles": 1.0, "palette": 0.3, "regs": 0.01}  # 64 B of colours, 6 B of regs


def tile_cart(data, kind):
    """The tile-cart module (gbatiles / gbctiles) if this ROM is one, else None."""
    from . import gbatiles, gbctiles
    m = {"gba": gbatiles, "gbc": gbctiles}.get(kind)
    return m if m is not None and m.is_tiles_rom(data) else None


def tile_layers(data, rng, kind="gba"):
    """1-3 layers, each aimed at ONE structure (regs / palette / map / [attr] / tiles) of one screen shown in the 10 s
    window."""
    zs = tile_cart(data, kind).zones(data)
    ints = {"regs": [1, 2, 4], "palette": [4, 16, 60], "map": [20, 80, 300], "attr": [10, 40, 150], "tiles": [30, 150, 600]}
    pool = ["map", "map", "tiles", "tiles", "palette", "regs"] + (["attr", "attr"] if "attr" in zs else [])
    layers = []
    for _ in range(rng.choice([1, 2, 2, 3])):
        z = rng.choice(pool)
        lo, hi = rng.choice(zs[z])
        eng = rng.choice(ENGINE_POOL)
        layers.append(dict(engine=eng, mode=rng.choice(["random", "random-tilt", "tilt"]) if eng == "nightmare" else "random",
                           start=lo, end=hi, step=rng.choice([1, 1, 2]) if z != "regs" else 1, intensity=rng.choice(ints[z]),
                           radius=rng.choice(["spread", "chunk", "burst"]), seed=rng.randrange(1, 1 << 31),
                           length=rng.choice([2, 8, 16])))
    return layers


def tile_ladder_layers(data, engine, intensity, seed=11, kind="gba"):
    """Ladder step for a tile cart: the same engine on every structure of every shown screen, scaled by TILE_SHARE."""
    share = GBC_TILE_SHARE if kind == "gbc" else TILE_SHARE
    layers = []
    for z, ranges in tile_cart(data, kind).zones(data).items():
        n = int(intensity * share[z] / len(ranges))
        if n < 1:
            continue
        for k, (lo, hi) in enumerate(ranges):
            layers.append(dict(engine=engine, mode="random", start=lo, end=hi, step=1, intensity=n, radius="spread",
                               seed=seed + 101 * k + 7 * len(layers), length=4))
    return layers


def build_candidate(rom, data, layers):
    buf, recs = bytearray(data), []
    for L in layers:
        buf, rec = corrupt(bytes(buf), zone="all", **L)
        recs.append(rec)
    return buf, recs


LADDER_ENGINES = ["nightmare", "hellgenie", "shift", "swap", "cluster", "vector", "smash", "lerp", "distortion", "pipe"]
LADDER_LOW, LADDER_TOP = 2.0, 40.0  # mean pixel change vs the original: mildest step, and the severity cap
# the GBC tile cart's 4-colour tiles hide a change of 2 at 160x144; start its ladder where steps 1-2 already show
GBC_TILES_LOW = 4.0


def ladder_layer(data, kind, engine, intensity, seed=11, rom=None):
    if kind in LADDER_REGION and rom is not None:
        from .hunt import region_zones
        z = region_zones(rom, kind).get(LADDER_REGION[kind])
        if z:
            return dict(engine=engine, mode="random", start=z[0], end=z[1], step=1, intensity=intensity, radius="spread",
                        seed=seed, length=16)
    fmt_zone = {"nes": None, "gbc": (0x4000, min(len(data), 0x4000 + 76 * 0x4000)),
                "gba": (0x2100, min(len(data), 0x2100 + 6_000_000))}.get(kind, (0, len(data)))
    if fmt_zone is None:
        _, pe = detect(data).zones["prg"]
        fmt_zone = (16, pe)
    return dict(engine=engine, mode="random", start=fmt_zone[0], end=fmt_zone[1], step=1, intensity=intensity,
                radius="spread", seed=seed, length=16)


def build_ladder(rom, data, kind, ref, work, log, label):
    """5 steps of ONE engine, mild -> severe, aiming at LADDER_TARGETS change so the art is still readable at step 1.
    Tries each ladder engine over a geometric intensity grid and keeps the engine whose steps best hit the targets."""
    grid = sorted({int(10 * 1.6 ** k) for k in range(26)})
    best = None
    for eng in LADDER_ENGINES:
        got = []
        for k, it in enumerate(grid):
            layers = tile_ladder_layers(data, eng, it, kind=kind) if tile_cart(data, kind) else [ladder_layer(data, kind, eng, it, rom=rom)]
            if not layers:
                continue
            try:
                buf, recs = build_candidate(rom, data, layers)
            except ValueError:
                continue
            cp = work / ("l-%s-%d%s" % (eng, it, rom.suffix))
            cp.write_bytes(buf)
            if run_worker(cp, work / "l.npz") is None:
                continue
            fr = np.load(work / "l.npz")["frames"]
            sc, d = score(fr, ref)
            if d["blank"] >= 0.3:
                break # a plain fill (the flat grey NES step 5) is not a ladder step; stronger only stays flat
            got.append(dict(it=it, diff=d["diff"], detail=d, recs=recs, buf=buf, rom=cp, sig=signature(fr), score=sc))
            if d["diff"] > LADDER_TOP * 1.3:
                break
        hi = min(max((g["diff"] for g in got), default=0), LADDER_TOP)
        if hi < 12:
            continue
        low = GBC_TILES_LOW if kind == "gbc" and tile_cart(data, kind) else LADDER_LOW
        targets = [low * (hi / low) ** (k / 4.0) for k in range(5)]  # geometric, mild -> as severe as it gets
        steps = []
        for t in targets:
            c = min((g for g in got if not any(g is x for x in steps)), key=lambda g: abs(g["diff"] - t), default=None)
            if c is not None:
                steps.append(c)
        steps.sort(key=lambda g: g["diff"])
        if len(steps) < 5:
            continue
        err = sum(abs(np.log((g["diff"] + 0.5) / (t + 0.5))) for g, t in zip(steps, targets)) + (LADDER_TOP - hi) / 20.0
        err += 0.8 * sum(1 for a_, b_ in zip(steps, steps[1:]) if b_["diff"] < 1.4 * a_["diff"])  # evenly spread severity
        err += 0.3 * sum(1 for a_, b_ in zip(steps, steps[1:]) if sig_dist(a_["sig"], b_["sig"]) < 0.05)  # steps must differ
        log("%s ladder %s: diffs %s err %.2f" % (label, eng, [g["diff"] for g in steps], err))
        if best is None or err < best[0]:
            best = (err, eng, steps)
    return (best[1], best[2]) if best else (None, [])


def make_gallery(roms, out, count=36, picks_per_rom=16, seed=7, log=print, presets=None, presets_per_rom=4):
    """roms: [(label, path, kind)] kind in nes|gbc|gba|md|psx|syn. Per ROM: original first, a 5-step intensity ladder (one engine,
    mild -> severe), then distinct picks (no look-alikes of the original or each other). presets: a --preset spec
    (favourites | all | name,name); each ROM also gets up to `presets_per_rom` presets of its console (favourites likelier,
    rejects never; named ones all) played on it as extra entries. Returns the INDEX.md path."""
    out = Path(out)
    (out / "recipes").mkdir(parents=True, exist_ok=True)
    index = ["# Gallery v2: the art, corrupted - distinct picks + intensity ladders", "",
             "Per ROM: **00 original**, an intensity ladder **L1..L5** (one engine, mild -> severe; L1-L2 keep the art readable),",
             "then **P..** picks chosen to look different from the original and from each other (perceptual signature, greedy max-min).",
             "Each is a stack of RTC-style blast layers, played headlessly 10 s, 4x nearest-neighbour. GBC/GBA stills come only from damaged moments.",
             "Re-render any pick: `python3 -m romrot replay <recipe> --out x.rom` (source ROM path/sha1 are inside the recipe).", ""]
    summary = {}
    for label, rom, kind in roms:
        rom = Path(rom).resolve()
        data = rom.read_bytes()
        rng = random.Random(seed)
        with tempfile.TemporaryDirectory(prefix="romrot-gallery-") as work_td:
            work = Path(work_td)
            full = work / "orig-full.npz"
            info = run_worker(rom, work / "orig.npz", dict(full=str(full)))
            if info is None:
                raise RuntimeError("could not play %s" % rom)
            ref = np.load(work / "orig.npz")["frames"]
            ref_sig = signature(ref)
            cands = []
            for i in range(count):
                layers = make_layers(data, kind, rng, i, rom=rom)
                try:
                    buf, recs = build_candidate(rom, data, layers)
                except ValueError:
                    continue
                cp = work / ("c%02d%s" % (i, rom.suffix))
                cp.write_bytes(buf)
                if run_worker(cp, work / ("c%02d.npz" % i)) is None:
                    log("%s #%d: crashed" % (label, i))
                    continue
                fr = np.load(work / ("c%02d.npz" % i))["frames"]
                s, d = score(fr, ref)
                if kind in ("gbc", "gba") and not tile_cart(data, kind) and d["coverage"] < COVERAGE_MIN:
                    s = 0.0  # video ROMs: only moments where the damage actually shows
                log("%s #%02d score %.3f %s %s" % (label, i, s, d, "+".join(r["engine"] for r in recs)))
                cands.append(dict(i=i, score=s, detail=d, recs=recs, rom=cp, buf=buf, sig=signature(fr)))
            eng, ladder = build_ladder(rom, data, kind, ref, work, log, label)
            n_free = picks_per_rom - 1 - len(ladder)
            picks = pick_distinct(cands, ref_sig, n_free)
            # also keep picks apart from the ladder steps
            summary[label] = dict(rom=str(rom), candidates=len(cands), picked=len(picks), ladder_engine=eng, ladder_diffs=[g["diff"] for g in ladder])
            index += ["## %s (%s; %d candidates, %d distinct picks, ladder engine: %s)" % (label, rom.name, len(cands), len(picks), eng), ""]
            entries = [("00-original", "ORIGINAL (clean)", rom, None, None)]
            for k, g in enumerate(ladder, 1):
                entries.append(("L%d-%s" % (k, eng), "LADDER %d/5 %s" % (k, eng), g["rom"], g, g["buf"]))
            for k, c in enumerate(picks, 1):
                entries.append(("P%02d" % k, "PICK %02d" % k, c["rom"], c, c["buf"]))
            if presets:
                from . import presets as PR
                named = presets.strip().lower() not in ("all", "favourites", "favorites")
                pool = PR.resolve(presets, kind, log=log)
                favs, rejs = PR.lists()
                chosen = pool if named else (PR.pick(random.Random(seed), pool, favs, rejs, presets_per_rom) if pool else [])
                entries += [("X%02d-%s" % (k, x["slug"]), "PRESET %s" % x["name"], rom, x, None) for k, x in enumerate(chosen, 1)]
            tiles = []
            summary[label]["entries"] = []
            for name, title, path, c, buf in entries:
                d = out / label / name
                d.mkdir(parents=True, exist_ok=True)
                if name.startswith("X") and c is not None and "romrot_preset" in c:
                    from . import presets as PR
                    try:
                        PR.render(c, rom, d / "clip.mp4", d, work=work)
                    except (RuntimeError, ValueError) as e:
                        log("preset %s failed on %s: %s" % (c["slug"], rom.name, e))
                        continue
                    stills = sorted(p.name for p in d.glob("f*.png"))
                    tiles.append((title, d / stills[len(stills) // 2]))
                    (out / "recipes").mkdir(exist_ok=True)
                    rel = "recipes/%s-%s.preset.json" % (label, name)
                    (out / rel).write_text(json.dumps(c, indent=1) + "\n", encoding="utf-8")
                    summary[label]["entries"].append(dict(name=name, title=title, dir="%s/%s" % (label, name), stills=stills,
                                                          video="%s/%s/clip.mp4" % (label, name), recipe=rel, stack=c["description"],
                                                          changed=None, damaged=None, preset=c["slug"]))
                    index.append("- **%s** (%s, %s): %s" % (title, c["slug"], c["look"], c["description"]))
                    index.append("  - preset `%s`; video `%s/%s/clip.mp4`; stills %s" % (rel, label, name, " ".join(stills)))
                    log("rendered %s %s" % (label, name))
                    continue
                res = run_worker(path, work / "p.npz", dict(mp4=str(d / "clip.mp4"), pngdir=str(d),
                                                            **({"ref": str(full)} if c and kind in ("gbc", "gba", "syn") and name.startswith("P") else {})))
                if res is None:
                    log("render failed for %s" % name)
                    continue
                stills = sorted(p.name for p in d.glob("f*.png"))
                tiles.append((title, d / stills[len(stills) // 2]))
                ent = dict(name=name, title=title, dir="%s/%s" % (label, name), stills=stills, video="%s/%s/clip.mp4" % (label, name),
                           recipe=None, stack="", changed=None, damaged=None)
                summary[label]["entries"].append(ent)
                if c is None:
                    index.append("- **%s**: the clean ROM. video: `%s/%s/clip.mp4`; stills: `%s`" % (title, label, name, " ".join(stills)))
                    continue
                rpath = out / "recipes" / ("%s-%s.recipe.json" % (label, name))
                grec = make_recipe(rom, data, c["recs"], buf)
                save_recipe(rpath, grec)
                (d / ("corrupted" + rom.suffix)).write_bytes(buf)
                from .prov import stamp_recipe # stills + clip carry the record
                stamp_recipe(rpath, grec, kind="gallery", piece="%s-%s" % (label, name),
                             outputs=[d / "clip.mp4", d / ("corrupted" + rom.suffix)] + [d / x for x in stills])
                stack = " + ".join("%s/%s(%d)" % (r["engine"], r["radius"], r["intensity"]) for r in c["recs"])
                ent.update(recipe="recipes/%s-%s.recipe.json" % (label, name), stack=stack, changed=c["detail"]["diff"],
                           damaged=c["detail"]["coverage"], rom="%s/%s/corrupted%s" % (label, name, rom.suffix))
                index.append("- **%s** (changed %.1f, %d%% of moments damaged): %s" % (title, c["detail"]["diff"], round(100 * c["detail"]["coverage"]), stack))
                index.append("  - recipe `recipes/%s-%s.recipe.json`; video `%s/%s/clip.mp4`; stills %s" % (label, name, label, name, " ".join(stills)))
                log("rendered %s %s" % (label, name))
        contact_sheet(tiles, out / ("contact-%s.png" % label))
        index.append("")
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (out / "INDEX.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    return out / "INDEX.md"


def contact_sheet(tiles, path, cols=4, tile_w=400):
    """Labelled grid of one still per entry."""
    from PIL import ImageDraw
    ims = []
    for title, p in tiles:
        im = Image.open(p).convert("RGB")
        im = im.resize((tile_w, int(im.height * tile_w / im.width)), Image.NEAREST)
        ims.append((title, im))
    if not ims:
        return
    th = max(i.height for _, i in ims)
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tile_w + 8) + 8, rows * (th + 30) + 8), (24, 24, 28))
    dr = ImageDraw.Draw(sheet)
    for n, (title, im) in enumerate(ims):
        x, y = 8 + (n % cols) * (tile_w + 8), 8 + (n // cols) * (th + 30)
        dr.text((x, y + 4), title, fill=(240, 240, 240))
        sheet.paste(im, (x, y + 22))
    sheet.save(path)
