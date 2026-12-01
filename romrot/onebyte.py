"""`romrot onebyte`: ONE BYTE WONDERS. Hunt for the smallest edit with the biggest change.

For one ROM, try single-byte and single-bit edits at seeded addresses in the zones that draw the picture (tiles, map,
palette, attributes, the screen's register block, and the player/game code), play each edited ROM headlessly for a
few seconds, score how much of the screen changed (crashes, blank/flat screens and no-change edits are thrown out),
and keep the top N *distinct* looks: two finds count as the same look when they change the same part of the screen
the same way. No exhaustive scan: the budget is split across zones and padding runs are skipped.

Output folder: sheet.png (clean first, every find labelled address / old -> new / zone), finds/NN.png + NN.gif (the
clip), finds/NN.recipe.json (a normal romrot recipe: `romrot replay` rebuilds the edited ROM byte for byte),
onebyte.json (everything, incl. every rejected try), and gallery.html with --gallery.
Each edited ROM plays in its own process (one libretro core per process), several at once."""
import hashlib
import html
import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .breaks import flat_reason
from .corrupt import make_recipe, run_layers, save_recipe, sha1
from . import platform
from .formats import detect

VERSION = 1
MOMENTS = [20, 60, 100, 140, 180]  # frames after warm-up that the clip samples (3 s)
PIXEL_TOL = 24                     # summed RGB difference below this is not a changed pixel
MIN_CHANGE = 0.001                 # changed-pixel share below which the edit "did nothing" (~ one 8x8 tile on GB/GBA)
GRID = (16, 15)                    # change-mask grid for the "same look?" test
SAME_MASK = 0.6                    # Jaccard overlap of change masks above which two finds may be the same look...
SAME_COLOUR = 20.0                 # ...if the changed area's colours also differ by less than this (0-255)
ZONE_WEIGHT = {"tiles": 3, "map": 3, "nametable": 3, "palette": 2, "attributes": 1, "attr": 1, "regs": 1, "code": 2,
               "rom": 4}
BYTE_OPS = ("invert", "inc", "dec", "random", "zero", "ff")


def derive(seed, *parts):
    return int(hashlib.sha1(("|".join(map(str, (seed,) + parts))).encode()).hexdigest()[:8], 16)


def kind_of(path):
    return {".nes": "nes", ".gb": "gbc", ".gbc": "gbc", ".gba": "gba"}.get(Path(path).suffix.lower(), "raw")


def warm_frames(kind):
    return 200 if kind == "gbc" else 0  # SameBoy's boot logo is not part of the picture


def _code(lo, hi, data):
    return ("code", lo, hi) if hi > lo else None


def zones_for(rom, data):
    """[(name, lo, hi)] byte ranges worth one-byte edits, from the cart's own map when we built it."""
    rom, fmt, n = Path(rom), detect(data), len(data)
    side = rom.with_name(rom.name + ".map.json")
    meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
    out = []
    if fmt.name in ("ines", "nes2"):
        imgs = meta.get("images") or []
        if imgs:  # nes-art cart: the first picture's structures, then the slideshow code in the last 8 KB of PRG
            im = imgs[0]
            for z in ("tiles", "nametable", "attributes", "palette"):
                out.append((z, im[z][0], im[z][1]))
            lo, hi = fmt.zones["prg"]
            out.append(("code", max(lo, hi - 0x2000), hi - 6))  # vectors excluded
        else:
            lo, hi = fmt.zones.get("chr", (0, 0))
            if hi > lo:
                out.append(("tiles", lo, hi))
            plo, phi = fmt.zones.get("prg", fmt.zones["all"])
            out.append(("code", plo, phi))
        return out
    if fmt.name == "gba" and "screens" in fmt.zones:
        from .gbatiles import zones
        zs = zones(data, seconds=1)
        out = [(z, zs[z][0][0], zs[z][0][1]) for z in ("regs", "palette", "map", "tiles")]
        out.append(("code",) + tuple(fmt.zones["player"]))
        return out
    if fmt.name in ("gb", "gbc"):
        from . import gbctiles
        if gbctiles.is_tiles_rom(data):
            zs = gbctiles.zones(data, seconds=1)
            out = [(z, zs[z][0][0], zs[z][0][1]) for z in gbctiles.ZONES]
            out.append(("code", 0x150, 0x4000))
            return out
        return [("rom", 0x150, n)]
    lo, hi = fmt.zones["all"]
    return [("rom", lo, hi)]


def live_bytes(data, lo, hi, run=16):
    """Addresses in lo..hi that are not inside a run of `run`+ identical bytes (padding / empty banks)."""
    a = np.frombuffer(bytes(data[lo:hi]), np.uint8)
    if len(a) == 0:
        return np.zeros(0, np.int64)
    edge = np.flatnonzero(np.diff(a) != 0) + 1
    starts = np.concatenate([[0], edge])
    lens = np.diff(np.concatenate([starts, [len(a)]]))
    keep = np.ones(len(a), bool)
    for s, l in zip(starts, lens):
        if l >= run:
            keep[s:s + l] = False
    return np.flatnonzero(keep) + lo


def tile_weights(data, zones):
    """{zone lo: per-byte weights} for tile zones whose map we can read: a tile's bytes weigh as much as the number of
    times the map shows that tile, so a one-byte edit lands on shapes that are actually on screen (repeated ones first)."""
    z = {name: (lo, hi) for name, lo, hi in zones}
    out = {}
    if "tiles" in z and "nametable" in z:  # nes-art: 16-byte 2bpp tiles, 960-byte nametable of tile numbers
        lo, hi = z["tiles"]
        nlo, nhi = z["nametable"]
        use = np.bincount(np.frombuffer(bytes(data[nlo:nhi]), np.uint8), minlength=256)[:(hi - lo) // 16]
        out[lo] = np.repeat(use, 16).astype(float)
    elif "tiles" in z and "map" in z and detect(data).name == "gba":  # gba-tiles: 64-byte 8bpp tiles, 16-bit map
        lo, hi = z["tiles"]
        mlo, mhi = z["map"]
        ent = np.frombuffer(bytes(data[mlo:mhi]), "<u2") & 0x3FF
        use = np.bincount(ent, minlength=1024)[:(hi - lo) // 64]
        out[lo] = np.repeat(use, 64).astype(float)
    return out


def plan(data, zones, budget, seed):
    """Seeded list of edits: dict(zone, addr, old, new, how). No address+value repeats."""
    fmt = detect(data)
    weights = tile_weights(data, zones)
    wsum = float(sum(ZONE_WEIGHT.get(z, 1) for z, _, _ in zones))
    edits, seen = [], set()
    for zi, (z, lo, hi) in enumerate(zones):
        pool = live_bytes(data, lo, hi) if z in ("code", "rom") else np.arange(lo, hi)
        pool = [int(a) for a in pool if not fmt.is_protected(int(a), int(a) + 1)]
        if not pool:
            continue
        share = max(4, int(round(budget * ZONE_WEIGHT.get(z, 1) / wsum)))
        rng = random.Random(derive(seed, "plan", z, zi))
        w = weights.get(lo)
        cum = None
        if w is not None and w.sum() > 0:
            cum = np.cumsum([w[a - lo] for a in pool])
        tries = 0
        got = 0
        while got < share and tries < share * 20:
            tries += 1
            if cum is not None:
                a = pool[int(np.searchsorted(cum, rng.random() * cum[-1], side="right"))]
            else:
                a = rng.choice(pool)
            old = data[a]
            if rng.random() < 0.5:
                b = rng.randrange(8)
                new, how = old ^ (1 << b), "bit %d" % b
            else:
                op = rng.choice(BYTE_OPS)
                new = {"invert": old ^ 0xFF, "inc": (old + 1) & 255, "dec": (old - 1) & 255, "random": rng.randrange(256),
                       "zero": 0, "ff": 0xFF}[op]
                how = "byte " + op
            if new == old or (a, new) in seen:
                continue
            seen.add((a, new))
            edits.append({"zone": z, "addr": a, "old": old, "new": new, "how": how})
            got += 1
    return edits


def apply_edit(data, e):
    """One edit -> (edited bytes, layer). Checksums the format keeps (GB header / global, GBA complement) are fixed."""
    layer = {"engine": "onebyte", "mode": e["how"], "radius": "spread", "zone": e["zone"], "start": e["addr"],
             "end": e["addr"] + 1, "step": 1, "intensity": 1, "seed": 0,
             "params": {"old": "%02x" % e["old"], "new": "%02x" % e["new"]},
             "units": [{"addr": e["addr"], "data": "%02x" % e["new"]}]}
    return bytes(run_layers(bytes(data), [layer])), layer


# ------------------------------------------------------------------ playing
def grab(rom_bytes, ext, frames, td, tag):
    """Play the ROM in its own process -> (k, H, W, 3) uint8 or None if it would not run."""
    rom = Path(td) / ("%s%s" % (tag, ext))
    out = Path(td) / ("%s.npz" % tag)
    rom.write_bytes(bytes(rom_bytes))
    try:
        p = subprocess.run([sys.executable, "-m", "romrot", "_mashgrab", str(rom), str(out), ",".join(map(str, frames))],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=240,
                           cwd=str(Path(__file__).resolve().parent.parent))
    except subprocess.TimeoutExpired:
        return None
    if p.returncode != 0 or not out.exists():
        return None
    z = np.load(str(out))
    got = np.stack([z["f%d" % f] for f in frames])
    rom.unlink()
    out.unlink()
    return got


def changed(a, b):
    """(k, H, W) bool: pixels that changed between two frame stacks."""
    return np.abs(a.astype(np.int16) - b.astype(np.int16)).sum(axis=3) > PIXEL_TOL


def judge(frames, clean):
    """-> (score, reason). score = mean share of changed pixels over the clip; reason is why it is thrown out."""
    if frames is None:
        return 0.0, "crash"
    if frames.shape != clean.shape:
        return 0.0, "crash"
    for f, c in zip(frames, clean):
        why = flat_reason(f, c)
        if why:
            return 0.0, why
    m = changed(frames, clean)
    score = float(m.reshape(len(m), -1).mean(axis=1).mean())
    if score < MIN_CHANGE:
        return score, "untouched"
    return score, None


def look(frames, clean):
    """What a find did to the screen: (change mask on GRID, mean colour of the changed area on the clip's last frame)."""
    m = changed(frames, clean).any(axis=0)
    h, w = m.shape
    gw, gh = GRID
    cells = m[:h - h % gh, :w - w % gw].reshape(gh, h // gh, gw, w // gw).any(axis=(1, 3))
    col = frames[-1][m].mean(axis=0) if m.any() else np.zeros(3)
    return cells, col


def same_look(a, b):
    ma, ca = a
    mb, cb = b
    union = (ma | mb).sum()
    jac = (ma & mb).sum() / float(union) if union else 1.0
    return jac >= SAME_MASK and float(np.abs(ca - cb).mean()) < SAME_COLOUR


PER_ADDR = 2       # at most this many finds at one address
ZONE_SHARE = 0.5   # first pass: no zone takes more than this share of the top N (filled up later if others run dry)


def pick_distinct(scored, top):
    """scored = [(score, edit, look)] best first -> up to `top` whose looks differ from every kept one, best first.
    A first pass caps each zone at ZONE_SHARE of the sheet so the palette (big, cheap changes) does not take it all."""
    kept = []

    def fits(e, lk, zone_cap):
        if sum(1 for k in kept if k[1]["addr"] == e["addr"]) >= PER_ADDR:
            return False
        if zone_cap and sum(1 for k in kept if k[1]["zone"] == e["zone"]) >= zone_cap:
            return False
        return not any(same_look(lk, k[2]) for k in kept)

    for cap in (max(1, int(top * ZONE_SHARE)), None):
        for s, e, lk in scored:
            if len(kept) >= top:
                break
            if any(k[1] is e for k in kept):
                continue
            if fits(e, lk, cap):
                kept.append((s, e, lk))
    kept.sort(key=lambda t: (-t[0], t[1]["addr"], t[1]["new"]))
    return kept


# ------------------------------------------------------------------ output
def _font(size):
    for f in platform.mono_fonts():
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def label(e):
    return "0x%05X %02X->%02X" % (e["addr"], e["old"], e["new"]), "%s, %s" % (e["zone"], e["how"])


def contact_sheet(clean_still, finds, out_png, title, cols=6):
    """Labelled grid: the clean frame first, then each find (2x, crisp)."""
    h, w = clean_still.shape[:2]
    tw, th = w * 2 // (2 if w > 200 else 1), h * 2 // (2 if w > 200 else 1)
    lab = 34
    tiles = [(clean_still, ("clean ROM", "the original"))] + [(f["still"], (*label(f["edit"]),)) for f in finds]
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, 30 + rows * (th + lab)), (20, 20, 24))
    d = ImageDraw.Draw(sheet)
    d.text((6, 7), title, fill=(255, 255, 255), font=_font(14))
    f = _font(11)
    for i, (img, (l1, l2)) in enumerate(tiles):
        x, y = (i % cols) * tw, 30 + (i // cols) * (th + lab)
        sheet.paste(Image.fromarray(img).resize((tw, th), Image.NEAREST), (x, y))
        sc = "" if i == 0 else "  %.1f%%" % (100 * finds[i - 1]["score"])
        d.text((x + 3, y + th + 3), l1 + sc, fill=(240, 240, 240), font=f)
        d.text((x + 3, y + th + 17), l2, fill=(170, 200, 255), font=f)
    sheet.save(str(out_png), optimize=True)


def write_gallery(out, rom_name, finds, meta):
    rows = []
    for f in finds:
        l1, l2 = label(f["edit"])
        rows.append('<figure><img src="finds/%s.gif" alt="%s"><figcaption><b>#%d %s</b><br>%s, %.1f%% of the screen'
                    '<br><code>romrot replay finds/%s.recipe.json --rom ROM --out OUT</code></figcaption></figure>' % (
                        f["name"], html.escape(l1), f["rank"], html.escape(l1), html.escape(l2), 100 * f["score"],
                        f["name"]))
    page = """<!doctype html><meta charset="utf-8"><title>One byte wonders: %s</title>
<style>body{background:#141418;color:#eee;font:14px/1.4 Menlo,monospace;margin:16px}
figure{display:inline-block;margin:8px;vertical-align:top;width:260px}img{width:256px;image-rendering:pixelated}
code{font-size:11px;color:#9cf}</style>
<h1>One byte wonders: %s</h1><p>%d single-byte / single-bit edits tried, %d kept (seed %d). Clean ROM first.</p>
<figure><img src="clean.png" alt="clean"><figcaption><b>clean ROM</b></figcaption></figure>
%s""" % (html.escape(rom_name), html.escape(rom_name), meta["tried"], len(finds), meta["seed"], "\n".join(rows))
    (Path(out) / "gallery.html").write_text(page, encoding="utf-8")


def onebyte(rom, out, top=24, seed=1, budget=160, jobs=None, gallery=False, log=lambda m: None):
    """The whole hunt. Returns the onebyte.json dict."""
    rom, out = Path(rom), Path(out)
    data = rom.read_bytes()
    kind = kind_of(rom)
    zones = zones_for(rom, data)
    edits = plan(data, zones, budget, seed)
    warm = warm_frames(kind)
    frames = [warm + m for m in MOMENTS]
    jobs = jobs or max(1, min(8, (os.cpu_count() or 2)))
    out.mkdir(parents=True, exist_ok=True)
    (out / "finds").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="romrot-onebyte-") as td:
        clean = grab(data, rom.suffix, frames, td, "clean")
        if clean is None:
            raise RuntimeError("%s does not play headlessly" % rom.name)
        log("%s: %d edits over %s" % (rom.name, len(edits), ", ".join("%s 0x%X-0x%X" % z for z in zones)))

        def one(i):
            buf, _ = apply_edit(data, edits[i])
            return i, grab(buf, rom.suffix, frames, td, "e%04d" % i)

        results = [None] * len(edits)
        with ThreadPoolExecutor(jobs) as ex:
            for k, (i, fr) in enumerate(ex.map(one, range(len(edits)))):
                results[i] = fr
                if (k + 1) % 40 == 0:
                    log("  played %d/%d" % (k + 1, len(edits)))
    tried, scored = [], []
    for e, fr in zip(edits, results):
        s, why = judge(fr, clean)
        tried.append(dict(e, score=round(s, 5), rejected=why))
        if why is None:
            scored.append((s, e, look(fr, clean), fr))
    scored.sort(key=lambda t: (-t[0], t[1]["addr"], t[1]["new"]))
    kept = pick_distinct([(s, e, lk) for s, e, lk, _ in scored], top)
    frames_of = {(e["addr"], e["new"]): fr for _, e, _, fr in scored}
    finds = []
    for r, (s, e, _) in enumerate(kept, 1):
        fr = frames_of[(e["addr"], e["new"])]
        name = "%02d-%05x-%02x" % (r, e["addr"], e["new"])
        buf, layer = apply_edit(data, e)
        rec = make_recipe(rom, data, [layer], buf)
        rec["onebyte"] = {"version": VERSION, "seed": seed, "rank": r, "score": round(s, 5), "frames": frames,
                          "edit": {k: e[k] for k in ("zone", "addr", "old", "new", "how")}}
        save_recipe(out / "finds" / (name + ".recipe.json"), rec)
        best = int(np.argmax(changed(fr, clean).reshape(len(fr), -1).mean(axis=1)))
        Image.fromarray(fr[best]).resize((fr.shape[2] * 2, fr.shape[1] * 2), Image.NEAREST).save(out / "finds" / (name + ".png"))
        ims = [Image.fromarray(x).resize((x.shape[1] * 2, x.shape[0] * 2), Image.NEAREST) for x in fr]
        ims[0].save(out / "finds" / (name + ".gif"), save_all=True, append_images=ims[1:], duration=400, loop=0)
        finds.append({"rank": r, "name": name, "score": round(s, 5), "edit": e, "still": fr[best],
                      "output_sha1": rec["output_sha1"]})
    Image.fromarray(clean[-1]).resize((clean.shape[2] * 2, clean.shape[1] * 2), Image.NEAREST).save(out / "clean.png")
    rejected = {}
    for t in tried:
        if t["rejected"]:
            rejected[t["rejected"]] = rejected.get(t["rejected"], 0) + 1
    title = "ONE BYTE WONDERS  %s  seed %d: %d tried, %d kept (%s)" % (
        rom.name, seed, len(edits), len(finds), ", ".join("%s %d" % kv for kv in sorted(rejected.items())) or "none rejected")
    contact_sheet(clean[-1], finds, out / "sheet.png", title)
    meta = {"romrot_onebyte": VERSION, "rom": {"name": rom.name, "sha1": sha1(data), "path": str(rom.resolve())},
            "seed": seed, "budget": budget, "top": top, "frames": frames, "zones": [list(z) for z in zones],
            "tried": len(edits), "usable": len(scored), "kept": len(finds), "rejected": rejected,
            "finds": [{k: f[k] for k in ("rank", "name", "score", "edit", "output_sha1")} for f in finds],
            "tries": tried}
    (out / "onebyte.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if gallery:
        write_gallery(out, rom.name, finds, meta)
    return meta
