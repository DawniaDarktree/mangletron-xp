"""`romrot becoming`: a piece's story, step by step.

starter image -> palette/quantize -> tile-packed -> clean ROM in the emulator -> each blast layer -> final.
Steps are kept as small PNG thumbs in `<out>.becoming/` (+ story.json) the moment they happen, so the story can be
re-rendered later without re-running anything (`romrot becoming <out>.becoming/`). Rendering writes
`<out>.gif` (kept under ~8 MB for a phone), `<out>.mp4` and a labelled filmstrip `<out>.strip.png`, each carrying
the provenance record (romrot/prov.py); the filmstrip also carries the recipe family tree.

A step is one picture (a still) or a short run of pictures (video, or a cart cycling through several pictures)."""
import json
import random
import re
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import platform, prov
from .corrupt import corrupt, make_recipe, sha1

GIF_LIMIT = 8 * 1024 * 1024
VIDEO_FRAMES = 12
THUMB_MAX = 480
CANVAS = (528, 552)  # a NES/GBA screen fits at 2x, a GBC screen at 3x
LABEL_H = 56
FONT = "/System/Library/Fonts/Menlo.ttc"
BG, INK, DIM = (14, 10, 18), (255, 236, 120), (150, 130, 170)


def _font(size):
    for f in [FONT] + platform.mono_fonts():
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:32] or "step"


class Story:
    """A folder of numbered step thumbs + story.json, written as steps happen."""

    def __init__(self, folder, piece=None):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "story.json"
        self.data = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {"version": 1, "piece": piece, "steps": []}
        if piece:
            self.data["piece"] = piece

    @property
    def steps(self):
        return self.data["steps"]

    def add(self, label, frames, process=None, params=None):
        """Keep one step: `frames` is an HxWx3 array / PIL image, or a list of them (played in order)."""
        frames = frames if isinstance(frames, (list, tuple)) else [frames]
        n = len(self.steps)
        names = []
        for k, f in enumerate(frames):
            im = f if isinstance(f, Image.Image) else Image.fromarray(np.asarray(f, np.uint8))
            im = im.convert("RGB")
            if max(im.size) > THUMB_MAX:
                im.thumbnail((THUMB_MAX, THUMB_MAX), Image.LANCZOS)
            name = "%02d-%s%s.png" % (n, _slug(process or label), "" if len(frames) == 1 else "-%02d" % k)
            im.save(self.dir / name)
            names.append(name)
        self.steps.append({"label": label, "process": process or label, "params": params or {}, "thumbs": names})
        self.save()
        return self

    def set(self, **kw):
        self.data.update(kw)
        self.save()

    def save(self):
        self.file.write_text(json.dumps(self.data, indent=1) + "\n", encoding="utf-8")

    def images(self, i):
        return [Image.open(self.dir / t).convert("RGB") for t in self.steps[i]["thumbs"]]

    def record(self):
        """Provenance record for the whole story (stored in story.json by the builder, or rebuilt from the steps)."""
        if self.data.get("record"):
            return self.data["record"]
        return prov.record("becoming", [dict(tool=s["process"], **s.get("params", {})) for s in self.steps],
                           seed=self.data.get("seed"), sources=self.data.get("sources") or [], piece=self.data.get("piece"))


# ---------------------------------------------------------------- rendering
def _place(im, box, scale_up=True):
    """Fit `im` into box (w, h): integer nearest-neighbour upscale for small pixel art, area downscale for big."""
    bw, bh = box
    s = min(bw / im.width, bh / im.height)
    if s >= 1 and scale_up:
        s = max(1, int(s))
        return im.resize((im.width * s, im.height * s), Image.NEAREST)
    return im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.LANCZOS)


def card(im, label, i, n, size=CANVAS):
    """One video frame: picture centred, step label + `i/n` along the bottom."""
    W, H = size
    c = Image.new("RGB", size, BG)
    p = _place(im, (W - 16, H - LABEL_H - 16))
    c.paste(p, ((W - p.width) // 2, 8 + (H - LABEL_H - 16 - p.height) // 2))
    d = ImageDraw.Draw(c)
    d.text((10, H - LABEL_H + 6), "%d/%d" % (i + 1, n), font=_font(14), fill=DIM)
    f = _font(18)
    words, lines = label.split(), [""]
    for w in words:  # wrap to two lines
        t = (lines[-1] + " " + w).strip()
        if d.textlength(t, font=f) > W - 70 and lines[-1]:
            lines.append(w)
        else:
            lines[-1] = t
    for k, ln in enumerate(lines[:2]):
        d.text((56, H - LABEL_H + 4 + 24 * k), ln, font=f, fill=INK)
    return c


def timeline(story, hold=0.9, final_hold=2.4, motion_fps=10.0):
    """[(PIL frame, seconds)] for the whole story."""
    out, n = [], len(story.steps)
    for i, s in enumerate(story.steps):
        ims = story.images(i)
        cards = [card(im, s["label"], i, n) for im in ims]
        for c in cards[:-1]:
            out.append((c, 1.0 / motion_fps))
        if len(cards) > 1:  # a moving step plays twice, then holds
            for c in cards[:-1]:
                out.append((c, 1.0 / motion_fps))
        out.append((cards[-1], final_hold if i == n - 1 else hold))
    return out


def write_gif(frames, path, limit=GIF_LIMIT):
    """Animated GIF under `limit` bytes (shrinks the frames until it fits)."""
    path = Path(path)
    for scale in (1.0, 0.8, 0.64, 0.5, 0.4):
        ims, durs = [], []
        for im, secs in frames:
            if scale != 1.0:
                im = im.resize((int(im.width * scale) // 2 * 2, int(im.height * scale) // 2 * 2), Image.LANCZOS)
            ims.append(im.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE))
            durs.append(int(round(secs * 1000)))
        ims[0].save(path, save_all=True, append_images=ims[1:], duration=durs, loop=0, optimize=True, disposal=1)
        if path.stat().st_size <= limit:
            return path
    return path


def write_mp4(frames, path, fps=20):
    from .frames import Mp4Writer
    w = Mp4Writer(path, fps=fps, scale=2)
    for im, secs in frames:
        a = np.asarray(im, np.uint8)
        for _ in range(max(1, int(round(secs * fps)))):
            w.add(a)
    return w.close()


def filmstrip(story, path, h=200):
    """Every step side by side (a moving step shows its middle picture), labels under, arrows between."""
    n = len(story.steps)
    tiles = []
    for i, s in enumerate(story.steps):
        ims = story.images(i)
        im = ims[len(ims) // 2]
        tiles.append(_place(im, (int(h * 1.4), h)))
    gap, lab = 34, 64
    W = sum(t.width for t in tiles) + gap * (n + 1)
    c = Image.new("RGB", (W, h + lab + 24), BG)
    d = ImageDraw.Draw(c)
    f, fs = _font(15), _font(12)
    x = gap
    for i, (t, s) in enumerate(zip(tiles, story.steps)):
        c.paste(t, (x, 12 + (h - t.height) // 2))
        d.text((x, h + 20), "%d" % (i + 1), font=fs, fill=DIM)
        words, lines = s["label"].split(), [""]
        for w in words:
            tt = (lines[-1] + " " + w).strip()
            if d.textlength(tt, font=f) > max(t.width, 120) - 16 and lines[-1]:
                lines.append(w)
            else:
                lines[-1] = tt
        for k, ln in enumerate(lines[:3]):
            d.text((x + 16, h + 18 + 17 * k), ln, font=f, fill=INK)
        if i < n - 1:
            ax = x + t.width + gap // 2
            d.text((ax - 7, 12 + h // 2 - 10), ">", font=_font(20), fill=INK)
        x += t.width + gap
    c.save(path)
    return Path(path)


def render(story, out_base, log=print):
    """Story -> <out_base>.gif + .mp4 + .strip.png, all stamped with the story's provenance. Returns the paths."""
    story = story if isinstance(story, Story) else Story(story)
    if not story.steps:
        raise ValueError("%s has no steps yet" % story.dir)
    base = Path(out_base)
    frames = timeline(story)
    gif = write_gif(frames, base.with_name(base.name + ".gif"))
    mp4 = write_mp4(frames, base.with_name(base.name + ".mp4"))
    strip = filmstrip(story, base.with_name(base.name + ".strip.png"))
    rec = story.record()
    thumbs = [s["thumbs"][len(s["thumbs"]) // 2] for s in story.steps]
    prov.stamp([gif, mp4, strip], rec, dag_thumbs=thumbs)
    prov.sidecar(base).write_text(json.dumps(prov.P.scrub(dict(rec)), indent=1) + "\n", encoding="utf-8")
    log("becoming: %s (%.1f MB), %s, %s" % (gif.name, gif.stat().st_size / 1e6, mp4.name, strip.name))
    return {"gif": str(gif), "mp4": str(mp4), "strip": str(strip), "story": str(story.file)}


# ---------------------------------------------------------------- building a story from art
def _nes_steps(paths):
    from . import nesart as N
    q, t = [], []
    for p in paths:
        rgb = N.fit_image(p)
        bg, pals, attr = N.choose_palettes(N.oklab(rgb), N.usable_colours())
        idx = N.pixel_indices(rgb, bg, pals, attr, "diffusion")
        tab = np.array([[bg] + list(pl) for pl in pals])
        pal_of = np.repeat(np.repeat(attr, 16, 0), 16, 1)
        q.append(N.PAL_RGB[tab[pal_of, idx]])
        t.append(N.render_screen(N.convert(p, "diffusion")))
    return q, t


def _gbc_steps(paths):
    from . import gbctiles as G
    from .gbvideo import candidates, convert_frame, rgb15_to_rgb8
    q, t = [], []
    for p in paths:
        rgb = G.fit(p)
        fr = convert_frame(rgb, candidates([rgb]), 8)
        q.append(_gbc_quant(fr, rgb15_to_rgb8))
        t.append(G.decode_screen(G.encode_screen(rgb)))
    return q, t


def _gbc_quant(fr, rgb15_to_rgb8):
    pals = rgb15_to_rgb8(np.asarray(fr["palettes"]))
    h = fr["idx"].shape[0]
    pt = np.repeat(np.repeat(np.asarray(fr["tile_pal"]).reshape(h // 8, -1), 8, 0), 8, 1)
    return pals[pt, fr["idx"]]


def _gba_steps(paths):
    from . import gbatiles as G
    q, t = [], []
    for p in paths:
        rgb = G.fit(p)
        im = Image.fromarray(G.from5(G.to5(rgb))).quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        q.append(np.asarray(im.convert("RGB")))
        t.append(G.from5(G.decode_screen(G.encode_screen(rgb))))
    return q, t


def _montage(ims):
    ims = [np.asarray(i, np.uint8) for i in ims]
    if len(ims) == 1:
        return ims[0]
    h, w = ims[0].shape[:2]
    cols = 2 if len(ims) <= 4 else 3
    rows = -(-len(ims) // cols)
    out = np.full((rows * h + (rows - 1) * 4, cols * w + (cols - 1) * 4, 3), 14, np.uint8)
    for k, im in enumerate(ims):
        r, c = divmod(k, cols)
        im = np.asarray(Image.fromarray(im).resize((w, h), Image.NEAREST))
        out[r * (h + 4):r * (h + 4) + h, c * (w + 4):c * (w + 4) + w] = im
    return out


AIMS = {"nes": [("tiles", 60), ("nametable", 40), ("pal", 4)],
        "gbc": [("tiles", 150), ("map", 80), ("palette", 16)],
        "gba": [("tiles", 150), ("map", 80), ("palette", 16)],
        "video": [("frames", 60), ("frames", 200), ("frames", 600)]}
NAMES = {"pal": "colours", "nametable": "tile layout", "map": "tile layout", "palette": "colours", "tiles": "tile data",
         "frames": "video data"}


def build_cart(console, pictures, rom, video=None, seconds=3.0):
    """Clean art cart -> (zones per picture [{name: (lo, hi)}], frame numbers to show, decoded video steps or None)."""
    if video:
        from . import gbvideo as V
        blobs, meta = V.make_video_rom(video, rom, seconds=seconds)
        lo = meta["frame_offsets"][0]
        hi = meta["frame_offsets"][-1] + meta["frame_size"]
        return [{"frames": (lo, hi)}], meta
    if console == "gbc":
        from . import gbctiles as G
        G.make_tiles_rom([str(p) for p in pictures], rom, seconds)
        zs = G.zones(Path(rom).read_bytes(), seconds=seconds * len(pictures))
        return [{z: tuple(zs[z][k]) for z in zs} for k in range(len(pictures))], None
    from .mashart import build_rom
    return build_rom(console, pictures, rom), None


def plan_layers(console, zones, seed, n=3, video=False):
    """Seeded blast layers, each aimed at one structure of one picture (picture k for layer k on multi-picture carts)."""
    from .mashart import _preset_look
    rng = random.Random(seed)
    slug, engine, mode, radius, step, length = _preset_look(rng, "gbc" if video else console)
    aims = AIMS["video" if video else console]
    layers = []
    for i in range(n):
        name, inten = aims[i % len(aims)]
        z = zones[i % len(zones)]
        lo, hi = z[name]
        layers.append(dict(engine=engine if i == 0 else rng.choice([engine, "nightmare", "smash", "shift", "lerp"]),
                           mode=mode, radius=radius, step=step if name != "pal" else 1, intensity=inten,
                           start=lo, end=hi, seed=rng.randrange(1, 1 << 31), length=max(2, min(length, 16)),
                           aim=name, picture=i % len(zones)))
    return slug, layers


def becoming_from_art(sources, console, out_base, seed=1, layers=3, video=False, seconds=3.0, log=print):
    """Make an art cart from `sources` (one still, several stills = a mash-up, or one video for GBC), blast it layer
    by layer, keep every step as a thumb, then render the becoming GIF/MP4/filmstrip. Returns render()'s paths."""
    from .mashart import PER, grab, judge
    sources = [Path(s) for s in sources]
    base = Path(out_base)
    base.parent.mkdir(parents=True, exist_ok=True)
    story = Story(base.with_name(base.name + ".becoming"), piece=base.name)
    story.data["steps"] = []
    names = [s.name for s in sources]
    kind = "video" if video else ("mash-up" if len(sources) > 1 else "still")
    story.set(seed=seed, sources=names, console=console, kind=kind)
    steps = []
    with tempfile.TemporaryDirectory(prefix="romrot-becoming-") as td:
        td = Path(td)
        rom = td / ("clean." + {"nes": "nes", "gbc": "gbc", "gba": "gba"}[console])
        zones, vmeta = build_cart(console, sources, rom, video=sources[0] if video else None, seconds=seconds)
        clean = rom.read_bytes()
        if video:
            from . import gbvideo as V
            # find which stored video frame the emulator is showing, so every step shows the same moments
            probe = list(range(240, 240 + 8 * vmeta["vblanks_per_frame"] * 4, 4))
            got0 = grab(rom, probe, td)
            idx = V.playback_indices([got0[f] for f in probe], V.stored_frames(clean, vmeta))
            k0, f0 = next(((i, f) for i, f in zip(idx, probe) if i is not None and i >= 0), (0, 300))
            vb = vmeta["vblanks_per_frame"]
            first = (k0 + 1) % vmeta["frames"]
            n = min(VIDEO_FRAMES, vmeta["frames"] - first)
            at = [f0 + (first - k0) * vb + vb // 2 + vb * j for j in range(n)]  # mid-frame, after the swap
            offs = vmeta["frame_offsets"]
            zones = [{"frames": (offs[first], offs[first + n - 1] + vmeta["frame_size"])}]  # blasts land on the moments shown
            src_frames = V.read_video(sources[0], vmeta["fps"], vmeta["rows"], seconds)[first:first + n]
            story.add("starter: %s" % names[0], src_frames, "source")
            cands = V.candidates(V.read_video(sources[0], vmeta["fps"], vmeta["rows"], seconds))
            npal = 8 if vmeta["rows"] == V.MAX_ROWS else 7
            quant = [V.convert_frame(f, cands, npal) for f in src_frames]
            story.add("palette: 8 GBC palettes x 4 colours", [_gbc_quant(fr, V.rgb15_to_rgb8) for fr in quant], "gbc-video-quantize")
            story.add("tile-packed: 8x8 tiles, one palette each", V.stored_frames(clean, vmeta)[first:first + n], "tile-pack")
            steps += ["gbc-video-quantize", "tile-pack"]
        else:
            q, t = {"nes": _nes_steps, "gbc": _gbc_steps, "gba": _gba_steps}[console](sources)
            starter = [np.asarray(ImageOps.fit(Image.open(s).convert("RGB"), q[0].shape[1::-1], Image.LANCZOS)) for s in sources]
            story.add("starter: " + (names[0] if len(names) == 1 else "%d pictures" % len(names)), _montage(starter), "source")
            pal_txt = {"nes": "NES palette: backdrop + 4x3 colours", "gbc": "GBC: 8 palettes x 4 colours",
                       "gba": "GBA: 256 colours, 15-bit"}[console]
            story.add("palette: " + pal_txt, _montage(q), "%s-quantize" % console)
            pack_txt = {"nes": "chr-packed: 256 tiles max", "gbc": "tile-packed: 192 tiles", "gba": "tile-packed: 256 tiles"}[console]
            story.add(pack_txt, _montage(t), "chr-pack" if console == "nes" else "tile-pack")
            steps += ["%s-quantize" % console, "chr-pack" if console == "nes" else "tile-pack"]
            at = [k * PER + int(PER * 0.7) for k in range(len(sources))] if console != "gbc" else \
                [int(k * seconds * 60 + seconds * 42) + 120 for k in range(len(sources))]
        clean_frames = grab(rom, at, td)
        story.add("clean %s cart in the emulator" % console.upper(), [clean_frames[f] for f in at], "%s-cart" % console)
        steps.append("%s-cart" % console)
        slug, plan = plan_layers(console, zones, seed, layers, video)
        buf, recs, prev = bytearray(clean), [], clean_frames
        for i, L in enumerate(plan):
            aim, pic = L.pop("aim"), L.pop("picture")
            for tryk in range(4):
                b2, rec = corrupt(bytes(buf), zone="all", **L)
                path = td / ("blast%d-%d%s" % (i, tryk, rom.suffix))
                path.write_bytes(b2)
                got = grab(path, at, td)
                key = at[pic] if not video else at[len(at) // 2]
                why = judge(got[key], prev[key])
                log("layer %d try %d: %s/%s x%d -> %s" % (i + 1, tryk + 1, L["engine"], aim, L["intensity"], why or "kept"))
                if why is None:
                    break
                L = dict(L, seed=random.Random(L["seed"]).randrange(1, 1 << 31),
                         intensity=L["intensity"] * (3 if why == "untouched" else 1) // (3 if why in ("wrecked", "crash-grey", "blank", "black") else 1) or 1)
            buf, prev = bytearray(b2), got
            rec["aim"] = aim
            recs.append(rec)
            step = "%s/%s x%d" % (rec["engine"], aim, rec["intensity"])
            steps.append(dict(tool=step, seed=rec["seed"], engine=rec["engine"], mode=rec["mode"], intensity=rec["intensity"]))
            story.add("blast %d: %s hit (%s x%d)" % (i + 1, NAMES.get(aim, aim), rec["engine"], rec["intensity"]),
                      [got[f] for f in at], step)
        story.add("final monstrosity", [prev[f] for f in at], "final")
        recipe = make_recipe(rom, clean, recs, bytes(buf))
        recipe["rom"]["path"] = ""
        (base.with_name(base.name + ".recipe.json")).write_text(json.dumps(recipe, indent=1) + "\n", encoding="utf-8")
    rec = prov.record("becoming-" + kind, steps, seed=seed, sources=names, piece=base.name,
                      params={"console": console, "preset_look": slug, "layers": len(recs)},
                      recipe={"rom_sha1": sha1(clean), "output_sha1": sha1(bytes(buf))})
    story.set(record=rec)
    prov.stamp(base.with_name(base.name + ".recipe.json"), rec)
    return render(story, base, log=log)


def becoming(target, out=None, console=None, seed=1, layers=3, log=print):
    """CLI entry: an existing `.becoming/` folder (re-render only), or source art (one still, several stills, a video)."""
    t = [Path(x) for x in (target if isinstance(target, (list, tuple)) else [target])]
    if len(t) == 1 and t[0].is_dir() and (t[0] / "story.json").exists():
        base = Path(out) if out else t[0].with_name(t[0].name.replace(".becoming", ""))
        return render(Story(t[0]), base, log=log)
    if len(t) == 1 and str(t[0]).endswith(".becoming") is False and t[0].with_name(t[0].name + ".becoming").is_dir():
        return render(Story(t[0].with_name(t[0].name + ".becoming")), Path(out) if out else t[0], log=log)
    video = len(t) == 1 and t[0].suffix.lower() in (".mp4", ".mov", ".m4v", ".gif", ".webm")
    cons = console or ("gbc" if video else "nes")
    if video and cons != "gbc":
        raise ValueError("video becomings are GBC for now (--console gbc)")
    if not out:
        raise ValueError("--out is needed when building from art")
    return becoming_from_art(t, cons, out, seed=seed, layers=layers, video=video, log=log)


def harvest_story(d, meta, frame, rom, log=print):
    """Workbench HARVEST / producers: stamp the piece folder and render its becoming (starter art if known -> the clean
    cart in the emulator -> the live phase -> the harvested frame). Never raises; returns render()'s paths or None."""
    try:
        from .mashart import grab
        d = Path(d)
        story = Story(d / "becoming", piece=d.name)
        story.data["steps"] = []
        conv, srcs = prov.rom_lineage(rom)
        art = meta.get("source_art")
        if art and Path(art).is_file() and Path(art).suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"):
            story.add("starter: %s" % Path(art).name, Image.open(art).convert("RGB"), "source")
            srcs = srcs or [Path(art).name]
        n = max(60, min(int(meta.get("frames") or 600), 900))
        with tempfile.TemporaryDirectory(prefix="romrot-harvest-") as td:
            story.add("clean cart in the emulator", grab(rom, [n], td)[n], "-".join(conv[-1:]) or "clean-cart")
        live = "live %s/%s x%s" % (meta.get("engine"), meta.get("domain"), meta.get("intensity"))
        story.add("%s%s" % (live, " (preset %s)" % meta["preset"] if meta.get("preset") else ""), frame, live)
        names = [e.get("name") for e in meta.get("log", []) if isinstance(e, dict) and e.get("name")]
        story.add("harvested" + (" after %s" % ", ".join(dict.fromkeys(names[-4:])) if names else ""), frame, "harvest")
        parents = (meta.get("mash") or {}).get("parents")
        rec = prov.record("harvest", [{"tool": c} for c in conv] +
                          [dict(tool=live, engine=meta.get("engine"), domain=meta.get("domain"), intensity=meta.get("intensity"))] +
                          [{"tool": "live " + x} for x in dict.fromkeys(names)][:12] + [{"tool": "harvest"}],
                          seed=meta.get("seed"), sources=srcs or [Path(rom).name], piece=d.name,
                          parent=", ".join(Path(str(p)).name for p in parents) if isinstance(parents, list) else None,
                          params={"console": meta.get("console"), "preset": meta.get("preset"), "frames": meta.get("frames")})
        story.set(record=rec, seed=meta.get("seed"), sources=srcs)
        prov.stamp([d / "still-4x.png", d / "thumb.png", d / "meta.json", d / "recipe.live.json"], rec)
        return render(story, d / "becoming", log=log)
    except Exception as e:
        log("becoming: could not make the step-by-step for %s: %s" % (d, e))
        return None
