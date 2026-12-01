"""`romrot batch` / `romrot piece`: the unattended, deterministic art factory. No model in the loop.

One PIECE = source picture(s) -> a real art cart (NES / GBC / GBA) -> a curated preset plays on it (favourites first,
rotating by seed) -> one settled frame kept (PNG) + recipe JSON + provenance + the becoming GIF/MP4/filmstrip.
A BATCH = N pieces from a folder of sources, plus contact-sheet.png, index.html and batch.json (a manifest).

Everything is derived from the batch seed and the piece number, so the same command gives the same pieces. A finished
piece (its .recipe.json exists) is skipped on a re-run, so a nightly job can be killed and restarted safely."""
import hashlib
import html
import json
import random
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import becoming as B
from . import presets as PR
from . import prov
from .corrupt import sha1
from .mashart import PER, fit, grab, judge

IMG_EXT = (".png", ".jpg", ".jpeg")
CONSOLES = ("nes", "gbc", "gba")   # the default rotation: unchanged, so every old seed still makes the same piece
ROUND1_CONSOLES = ("md", "psx", "syn") # Mega Drive picture show, PlayStation relief, GBA pictures-you-can-hear
ALL_CONSOLES = CONSOLES + ROUND1_CONSOLES  # append only; `--consoles` accepts any of these
EXT = {"nes": "nes", "gbc": "gbc", "gba": "gba", "md": "gen", "psx": "exe", "syn": "gba"}
ROUND1 = {"md": ("md", "md-picture"), "psx": ("psx", "ps1-relief"), "syn": ("gba", "gba-heard-picture")}  # console -> (cart console, way)
ROUND1_NAMES = {"md": "Mega Drive: two planes, scrolls and colours re-sent from RAM",
                "psx": "PlayStation: the picture as a bumpy 3D sheet", "syn": "GBA: the picture's bytes are also its sound"}
FINAL_STILL = "f200.png"  # preset.render writes stills at frames 40 / 120 / 200; the last is the settled one
SECONDS = 3.0
TRIES = 3  # presets tried per piece before it counts as failed


def derive(seed, *parts):
    h = hashlib.sha1(("|".join(map(str, (seed,) + parts))).encode()).hexdigest()
    return int(h[:8], 16) or 1


def find_sources(*roots):
    """Image files (png/jpg) under the given files/folders, sorted; names containing 'preview' are skipped."""
    out = []
    for r in roots:
        r = Path(r).expanduser()
        found = [r] if r.is_file() else sorted(r.rglob("*"))
        out += [f for f in found if f.is_file() and f.suffix.lower() in IMG_EXT and "preview" not in f.name.lower()]
    if not out:
        raise ValueError("no .png/.jpg sources found in %s" % ", ".join(map(str, roots)))
    return sorted(dict.fromkeys(out), key=lambda p: str(p))


def pick_preset(console, seed, skip=()):
    """Favourites first (presets/FAVOURITES.txt), rotating by seed; every preset when there are no favourites."""
    pool = sorted([x for x in PR.resolve("favourites", console) if x["slug"] not in skip], key=lambda x: x["slug"])
    if not pool:
        raise ValueError("no usable %s presets (see presets/REJECTED.txt)" % console)
    return pool[seed % len(pool)]


def _bad_frame(frame, clean):
    if frame.shape != clean.shape:  # preset stills are written at 2x
        frame = frame[::frame.shape[0] // clean.shape[0], ::frame.shape[1] // clean.shape[1]]
    return judge(frame, clean) in ("blank", "black", "crash-grey")


def _blast_gba(rom, clean, clean_frames, at, zones, seed, story, td, log):
    """Three seeded blast layers on a GBA tile cart (retrying a layer that blanks or does nothing). Returns
    (pseudo-preset dict, final frame, provenance steps)."""
    from .corrupt import corrupt
    from .mashart import grab
    slug, plan_ = B.plan_layers("gba", zones, seed, 3)
    buf, prev, steps = bytearray(clean), clean_frames, []
    for i, L in enumerate(plan_):
        aim, pic = L.pop("aim"), L.pop("picture")
        for tryk in range(4):
            b2, rec = corrupt(bytes(buf), zone="all", **L)
            path = Path(td) / ("blast%d-%d.gba" % (i, tryk))
            path.write_bytes(b2)
            got = grab(path, at, td)
            why = judge(got[at[pic]], prev[at[pic]])
            log("layer %d try %d: %s/%s x%d -> %s" % (i + 1, tryk + 1, L["engine"], aim, L["intensity"], why or "kept"))
            if why is None:
                break
            L = dict(L, seed=random.Random(L["seed"]).randrange(1, 1 << 31),
                     intensity=L["intensity"] * (3 if why == "untouched" else 1) // (3 if why in ("wrecked", "crash-grey", "blank", "black") else 1) or 1)
        buf, prev = bytearray(b2), got
        step = "%s/%s x%d" % (rec["engine"], aim, rec["intensity"])
        steps.append(dict(tool=step, seed=rec["seed"], engine=rec["engine"], mode=rec["mode"], intensity=rec["intensity"]))
        story.add("blast %d: %s hit (%s x%d)" % (i + 1, B.NAMES.get(aim, aim), rec["engine"], rec["intensity"]), [got[f] for f in at], step)
    pre = {"slug": "look-" + slug, "name": "Look borrowed from " + slug, "look": "blast"}
    return pre, np.asarray(prev[at[0]]), steps


def make_piece(sources, console, seed, out_base, preset=None, size=(960, 1200), log=lambda m: None, rom_override=None, region=None):
    """Build one piece. Writes <out_base>.png/.recipe.json/.gif/.mp4/.strip.png (+ .becoming/, provenance).
    `preset` = a slug/name to force; default = pick_preset(console, seed). Returns the piece's manifest dict."""
    sources = [Path(s) for s in sources]
    base = Path(out_base)
    base.parent.mkdir(parents=True, exist_ok=True)
    if region and console not in ROUND1:
        raise ValueError("--region only works on the md, psx and syn carts (they have a map of named parts)")
    if console in ROUND1:
        return make_piece_round1(sources, console, seed, base, preset, size, log, rom_override, region)
    names = [s.name for s in sources]
    story = B.Story(base.with_name(base.name + ".becoming"), piece=base.name)
    story.data["steps"] = []
    story.set(seed=seed, sources=names, console=console, kind="batch")
    with tempfile.TemporaryDirectory(prefix="romrot-piece-") as td:
        td = Path(td)
        rom = td / ("clean." + EXT[console])
        zones, _ = B.build_cart(console, sources, rom, seconds=SECONDS)
        if rom_override: # replay a saved piece from its own clean cart (the source pool may have changed since)
            rom.write_bytes(Path(rom_override).read_bytes())
        clean = rom.read_bytes()
        q, t = {"nes": B._nes_steps, "gbc": B._gbc_steps, "gba": B._gba_steps}[console](sources)
        starter = [np.asarray(B.ImageOps.fit(Image.open(s).convert("RGB"), q[0].shape[1::-1], Image.LANCZOS)) for s in sources]
        story.add("starter: " + (names[0] if len(names) == 1 else "%d pictures" % len(names)), B._montage(starter), "source")
        story.add("palette: " + {"nes": "NES palette: backdrop + 4x3 colours", "gbc": "GBC: 8 palettes x 4 colours",
                                 "gba": "GBA: 256 colours, 15-bit"}[console], B._montage(q), "%s-quantize" % console)
        story.add({"nes": "chr-packed: 256 tiles max", "gbc": "tile-packed: 192 tiles", "gba": "tile-packed: 256 tiles"}[console],
                  B._montage(t), "chr-pack" if console == "nes" else "tile-pack")
        steps = ["%s-quantize" % console, "chr-pack" if console == "nes" else "tile-pack"]
        at = [k * PER + int(PER * 0.7) for k in range(len(sources))] if console != "gbc" else \
            [int(k * SECONDS * 60 + SECONDS * 42) + 120 for k in range(len(sources))]
        clean_frames = grab(rom, at, td)
        story.add("clean %s cart in the emulator" % console.upper(), [clean_frames[f] for f in at], "%s-cart" % console)
        steps.append("%s-cart" % console)
        tried, final, info, pre = [], None, None, None
        if console == "gba":
            # the GBA presets were hunted on the video cart and draw nothing on a tile cart: use seeded blast layers
            # aimed at the tile data / layout / colours instead (the same look-borrowing as `romrot becoming`)
            pre, final, extra = _blast_gba(rom, clean, clean_frames, at, zones, seed, story, td, log)
            info = {"frames_sha1": sha1(final.tobytes())}
            tried = [pre["slug"]]
        else:
            for attempt in range(TRIES):
                pre = PR.load(preset) if (preset and attempt == 0) else pick_preset(console, seed + attempt, skip=tried)
                tried.append(pre["slug"])
                stills = td / ("stills%d" % attempt)
                try:
                    info = PR.render(pre, rom=rom, stills=stills, work=td)
                except (RuntimeError, ValueError) as e:
                    log("preset %s did not play (%s); trying another" % (pre["slug"], str(e)[:80]))
                    continue
                final = np.asarray(Image.open(stills / FINAL_STILL).convert("RGB"))
                if not _bad_frame(final, np.asarray(clean_frames[at[0]])):
                    break
                log("preset %s left a blank/crash frame; trying another" % pre["slug"])
                final = None
            if final is None:
                raise RuntimeError("no preset gave a usable frame after %d tries (%s)" % (TRIES, ", ".join(tried)))
            step = "preset: %s" % pre["name"]
            story.add("%s (%s)" % (step, pre["look"]), final, "preset/%s" % pre["slug"],
                      {"preset": pre["slug"], "look": pre["look"]})
            extra = [dict(tool="preset/%s" % pre["slug"], preset=pre["slug"], look=pre["look"], seed=seed)]
        story.add("final monstrosity", final, "final")
        steps += extra
        out_png = base.with_name(base.name + ".png")
        fit(final, *size).save(out_png)
        recipe = {"romrot_batch_piece": 1, "console": console, "seed": seed, "sources": names, "preset": pre["slug"],
                  "preset_name": pre["name"], "look": pre["look"], "presets_tried": tried,
                  "clean_rom_sha1": sha1(clean), "frames_sha1": info["frames_sha1"], "size": list(size),
                  "replay": "python3 -m romrot piece %s --console %s --seed %d --preset %s --out OUT.png" % (
                      " ".join(names), console, seed, pre["slug"])}
        rpath = base.with_name(base.name + ".recipe.json")
        rec = prov.record("batch-piece", steps, seed=seed, sources=names, piece=base.name,
                          params={"console": console, "preset": pre["slug"], "look": pre["look"]},
                          recipe={"rom_sha1": sha1(clean), "output_sha1": info["frames_sha1"]})
        story.set(record=rec)
        recipe["output_sha1"] = hashlib.sha1(out_png.read_bytes()).hexdigest()
        rpath.write_text(json.dumps(recipe, indent=1) + "\n", encoding="utf-8")
        # the piece keeps its clean cart (the preset replays on it; `romrot label` titles it)
        base.with_name("%s.%s" % (base.name, EXT[console])).write_bytes(clean)
    prov.stamp([rpath], rec)
    prov.stamp([out_png], rec, dag_thumbs=[s["thumbs"][len(s["thumbs"]) // 2] for s in story.steps])
    files = B.render(story, base, log=log)
    return dict(recipe, name=base.name, png=out_png.name, recipe_file=rpath.name, gif=Path(files["gif"]).name,
                mp4=Path(files["mp4"]).name, strip=Path(files["strip"]).name,
                gif_mb=round(Path(files["gif"]).stat().st_size / 1e6, 2))


def hear(rom, preset, seconds=4.0):
    """The cart's own sound with the preset's byte damage applied (static layers only): (s16le stereo bytes, rate)."""
    from .live import Live
    with tempfile.TemporaryDirectory(prefix="romrot-hear-") as td:
        dst = Path(td) / ("heard" + Path(rom).suffix)
        PR.materialize(preset, rom, dst)
        lv = Live(str(dst), seed=1)
        lv.hear(True)
        chunks = []
        try:
            for _ in range(int(seconds * 60)):
                lv.frame()
                chunks.append(lv.last_audio)
            rate = int(lv.emu.sample_rate)
        finally:
            lv.close()
    return b"".join(chunks), rate


def write_wav(path, pcm, rate):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def aim_preset(pre, rom, region, seed):
    """A copy of the preset whose byte damage lands on one named part of the cart (`region`, e.g. tiles / palette / verts /
    samples): every static layer is re-aimed there; a preset with only live layers gets one seeded static layer on it."""
    import copy
    from . import hunt as H
    from .gallery import REGION_AIMS
    kind = H.kind_of(rom)
    zones = H.region_zones(rom, kind)
    if region not in zones:
        raise ValueError("this cart has no region %r (have: %s)" % (region, ", ".join(zones)))
    pre = copy.deepcopy(pre)
    pre["recipe"]["static"] = [dict(L, zone_name=region, start=zones[region][0], end=zones[region][1]) for L in pre["recipe"].get("static", [])]
    if not pre["recipe"]["static"]:
        rng = random.Random(derive(seed, "region", region))
        inten = REGION_AIMS[kind][region][1][1] if region in REGION_AIMS[kind] else 20
        pre["recipe"]["static"] = [H.static_layer(zones[region], "nightmare", inten, rng.randrange(1, 1 << 31), "spread", 1, region)]
    pre["made_on"] = dict(pre["made_on"], sha1="0" * 40)  # not the cart it was hunted on: re-aim, no recorded replay
    pre["frames_sha1"] = None
    return pre


def make_piece_round1(sources, console, seed, base, preset, size, log, rom_override=None, region=None):
    """a piece on the Mega Drive picture cart (`md`), the PlayStation relief (`psx`) or a GBA synesthesia cart (`syn`:
    the picture is also heard; the clip's sound lands beside the piece as <name>.wav). Same record as make_piece."""
    from . import ways
    names = [s.name for s in sources]
    cart_console, way = ROUND1[console]
    story = B.Story(base.with_name(base.name + ".becoming"), piece=base.name)
    story.data["steps"] = []
    story.set(seed=seed, sources=names, console=console, kind="batch")
    with tempfile.TemporaryDirectory(prefix="romrot-piece-") as td:
        td = Path(td)
        rom = td / ("clean." + EXT[console])
        ways.make(sources, rom, console=cart_console, way=way)
        if rom_override:
            rom.write_bytes(Path(rom_override).read_bytes())
        clean = rom.read_bytes()
        at = [60, 150, 230]
        clean_frames = grab(rom, at, td)
        starter = [np.asarray(B.ImageOps.fit(Image.open(s).convert("RGB"), (320, 224), Image.LANCZOS)) for s in sources]
        story.add("starter: " + (names[0] if len(names) == 1 else "%d pictures" % len(names)), starter, "source")
        story.add("clean %s cart in the emulator: %s" % (console.upper(), ROUND1_NAMES[console]), [clean_frames[f] for f in at], "%s-cart" % console)
        steps = [way, "%s-cart" % console]
        tried, final, info, pre = [], None, None, None
        for attempt in range(TRIES):
            pre = PR.load(preset) if (preset and attempt == 0) else pick_preset(console, seed + attempt, skip=tried)
            tried.append(pre["slug"])
            stills = td / ("stills%d" % attempt)
            try:
                if region:
                    pre = aim_preset(pre, rom, region, seed + attempt)
                info = PR.render(pre, rom=rom, stills=stills, work=td)
            except (RuntimeError, ValueError) as e:
                log("preset %s did not play (%s); trying another" % (pre["slug"], str(e)[:80]))
                continue
            final = np.asarray(Image.open(stills / FINAL_STILL).convert("RGB"))
            if not _bad_frame(final, np.asarray(clean_frames[at[0]])):
                break
            log("preset %s left a blank/crash frame; trying another" % pre["slug"])
            final = None
        if final is None:
            raise RuntimeError("no preset gave a usable frame after %d tries (%s)" % (TRIES, ", ".join(tried)))
        story.add("preset: %s (%s)%s" % (pre["name"], pre["look"], " aimed at the %s" % region if region else ""), final, "preset/%s" % pre["slug"], {"preset": pre["slug"], "look": pre["look"]})
        story.add("final monstrosity", final, "final")
        steps.append(dict(tool="preset/%s" % pre["slug"], preset=pre["slug"], look=pre["look"], seed=seed))
        sound = None
        if console == "syn":
            try:
                pcm, rate = hear(rom, pre)
                if pcm:
                    write_wav(base.with_name(base.name + ".wav"), pcm, rate)
                    sound = base.name + ".wav"
            except Exception as e:  # the picture still counts without its sound
                log("no sound kept (%s)" % str(e)[:120])
        out_png = base.with_name(base.name + ".png")
        fit(final, *size).save(out_png)
        recipe = {"romrot_batch_piece": 1, "console": console, "seed": seed, "sources": names, "preset": pre["slug"],
                  "preset_name": pre["name"], "look": pre["look"], "presets_tried": tried,
                  "clean_rom_sha1": sha1(clean), "frames_sha1": info["frames_sha1"], "size": list(size), "sound": sound, "region": region,
                  "replay": "python3 -m romrot piece %s --console %s --seed %d --preset %s%s --out OUT.png" % (
                      " ".join(names), console, seed, pre["slug"], " --region " + region if region else "")}
        rpath = base.with_name(base.name + ".recipe.json")
        rec = prov.record("batch-piece", steps, seed=seed, sources=names, piece=base.name,
                          params=dict({"console": console, "preset": pre["slug"], "look": pre["look"]}, **({"region": region} if region else {})),
                          recipe={"rom_sha1": sha1(clean), "output_sha1": info["frames_sha1"]})
        story.set(record=rec)
        recipe["output_sha1"] = hashlib.sha1(out_png.read_bytes()).hexdigest()
        rpath.write_text(json.dumps(recipe, indent=1) + "\n", encoding="utf-8")
        cart = base.with_name("%s.%s" % (base.name, EXT[console]))
        cart.write_bytes(clean)
        mp = Path(str(rom) + ".map.json")
        if mp.exists():  # the map names the cart's parts (and tells a synesthesia cart from any other GBA ROM)
            Path(str(cart) + ".map.json").write_text(mp.read_text(encoding="utf-8"))
    prov.stamp([rpath], rec)
    prov.stamp([out_png], rec, dag_thumbs=[s["thumbs"][len(s["thumbs"]) // 2] for s in story.steps])
    files = B.render(story, base, log=log)
    return dict(recipe, name=base.name, png=out_png.name, recipe_file=rpath.name, gif=Path(files["gif"]).name,
                mp4=Path(files["mp4"]).name, strip=Path(files["strip"]).name,
                gif_mb=round(Path(files["gif"]).stat().st_size / 1e6, 2))


def plan(sources, n, seed, consoles=CONSOLES, singles_only=False):
    """The batch plan: [{i, console, sources[], seed, name}]. Deterministic in (sources, n, seed, consoles)."""
    rows = []
    for i in range(n):
        ps = derive(seed, "piece", i)
        rng = random.Random(ps)
        console = consoles[(seed + i) % len(consoles)]
        k = 1 if (singles_only or i % 4 != 3) else min(3, len(sources))  # every 4th piece is a mash-up of three
        pics = rng.sample(sources, k) if len(sources) >= k else [rng.choice(sources)]
        rows.append(dict(i=i + 1, console=console, seed=ps, sources=[str(p) for p in pics],
                         name="%02d-%s" % (i + 1, console)))
    return rows


def contact_sheet(items, out, cols=4, cell=(300, 375)):
    rows = -(-len(items) // cols)
    W, H = cols * (cell[0] + 8) + 8, rows * (cell[1] + 28) + 8
    sheet = Image.new("RGB", (W, H), (14, 10, 18))
    d = ImageDraw.Draw(sheet)
    for k, it in enumerate(items):
        r, c = divmod(k, cols)
        x, y = 8 + c * (cell[0] + 8), 8 + r * (cell[1] + 28)
        im = Image.open(it["_png"]).convert("RGB")
        im.thumbnail(cell, Image.LANCZOS)
        sheet.paste(im, (x, y))
        d.text((x, y + cell[1] + 6), "%s  %s" % (it["name"], it["preset"]), fill=(255, 236, 120))
    sheet.save(out)
    return out


def index_html(items, meta, out):
    cards = "".join(
        '<figure><a href="%(gif)s"><img src="%(png)s" width="300"></a><figcaption><b>%(name)s</b> %(console)s<br>'
        'preset: %(preset_name)s (%(look)s)<br>from %(src)s<br><a href="%(gif)s">becoming gif</a> · '
        '<a href="%(strip)s">filmstrip</a> · <a href="%(recipe_file)s">recipe</a></figcaption></figure>'
        % dict({k: html.escape(str(v)) for k, v in it.items() if not k.startswith("_")}, src=html.escape(", ".join(it["sources"])))
        for it in items)
    out.write_text('<!doctype html><meta charset="utf-8"><title>romrot batch</title>'
                   '<style>body{background:#0e0a12;color:#ffec78;font:13px Menlo,monospace;margin:20px}'
                   'figure{display:inline-block;vertical-align:top;margin:8px;max-width:310px}a{color:#9cf}</style>'
                   '<h1>romrot batch: %d pieces (seed %s)</h1><p>%s</p><p><img src="contact-sheet.png" width="900"></p>%s'
                   % (len(items), meta["seed"], html.escape(meta["command"]), cards), encoding="utf-8")
    return out


def batch(sources, n, out, seed=1, consoles=CONSOLES, singles_only=False, log=print):
    """Make N pieces into `out` (resumable). Returns the manifest dict (also written as batch.json)."""
    out = Path(out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    srcs = [p for p in find_sources(*sources) if out.resolve() not in p.resolve().parents]  # never eat our own output
    items, failed = [], []
    for row in plan(srcs, n, seed, consoles, singles_only):
        base = out / row["name"]
        done = base.with_name(base.name + ".recipe.json")
        try:
            if done.exists() and base.with_name(base.name + ".gif").exists():
                item = json.loads(done.read_text(encoding="utf-8"))
                item.update(name=row["name"], png=row["name"] + ".png", recipe_file=done.name, gif=row["name"] + ".gif",
                            mp4=row["name"] + ".mp4", strip=row["name"] + ".strip.png", preset_name=item.get("preset_name"))
                log("[%d/%d] %s already made; kept" % (row["i"], n, row["name"]))
            else:
                log("[%d/%d] %s: %s from %s" % (row["i"], n, row["name"], row["console"], ", ".join(Path(s).name for s in row["sources"])))
                item = make_piece(row["sources"], row["console"], row["seed"], base, log=log)
        except Exception as e:  # one bad piece never stops the night
            log("[%d/%d] %s FAILED: %s" % (row["i"], n, row["name"], str(e)[:300]))
            failed.append(dict(name=row["name"], error=str(e)[:300]))
            continue
        try: # every piece gets a title in its cart header + a label, box front and sticker
            from .label import label
            lab = label(base, seed=row["seed"])
            item.update(title=lab["title"], label=lab["files"]["label"], box=lab["files"]["box"], cart=(lab.get("cart") or {}).get("file"))
        except Exception as e:
            log("[%d/%d] %s: no label (%s)" % (row["i"], n, row["name"], str(e)[:200]))
        item["_png"] = out / item["png"]
        items.append(item)
    meta = dict(romrot_batch=1, seed=seed, n=n, made=len(items), failed=failed,
                sources_dir=[str(s) for s in sources],
                command="python3 -m romrot batch %s --n %d --seed %d --out %s" % (" ".join(map(str, sources)), n, seed, out))
    if items:
        contact_sheet(items, out / "contact-sheet.png")
        labelled = [dict(it, _png=out / it["label"], preset=it.get("title", "")) for it in items if it.get("label")]
        if labelled:
            contact_sheet(labelled, out / "labels-sheet.png", cell=(300, 240))
        index_html(items, meta, out / "index.html")
    (out / "batch.json").write_text(json.dumps(dict(meta, pieces=[{k: v for k, v in it.items() if not k.startswith("_")} for it in items]),
                                               indent=1) + "\n", encoding="utf-8")
    log("batch: %d/%d pieces -> %s" % (len(items), n, out))
    return meta
