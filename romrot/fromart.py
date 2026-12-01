"""`romrot from-art`: the art (folder of stills and/or a video) -> NES / GBC / GBA ROMs -> v2 gallery -> index.html."""
import html
import json
from pathlib import Path

IMG = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VID = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
MAX_STILLS = 8


def collect(src):
    """-> (stills, videos) sorted; src is a folder or one file."""
    src = Path(src)
    if not src.exists():
        raise ValueError("%s does not exist" % src)
    files = sorted(p for p in ([src] if src.is_file() else src.iterdir()) if p.is_file() and not p.name.startswith("."))
    stills = [p for p in files if p.suffix.lower() in IMG]
    vids = [p for p in files if p.suffix.lower() in VID]
    if not stills and not vids:
        raise ValueError("no images or videos found in %s" % src)
    return stills, vids


def from_art(src, out, candidates=40, picks=12, seed=7, seconds=10.0, log=print, presets=None):
    """Build every ROM the input allows, gallery each, write out/index.html. Returns the index.html path."""
    from .gallery import make_gallery
    from .nesart import make_art_rom
    from .gbvideo import make_video_rom as gb
    from .gbavideo import make_video_rom as gba
    out = Path(out)
    (out / "roms").mkdir(parents=True, exist_ok=True)
    stills, vids = collect(src)
    roms, notes = [], []
    if stills:
        use = stills[:MAX_STILLS]
        if len(stills) > MAX_STILLS:
            notes.append("%d stills found; the NES cart holds the first %d." % (len(stills), MAX_STILLS))
        p = out / "roms" / "art.nes"
        log("NES art ROM from %d stills" % len(use))
        make_art_rom([str(x) for x in use], str(p), "diffusion", 4.0, str(out / "roms" / "nes-previews"), 1.0)
        roms.append(("nes", p, "nes", [x.name for x in use]))
        from .gbatiles import make_tiles_rom
        pt = out / "roms" / "art.gba"
        log("GBA tile art ROM from %d stills" % len(use))
        make_tiles_rom([str(x) for x in use], str(pt), 4.0)
        roms.append(("gbatiles", pt, "gba", [x.name for x in use]))
        from .gbctiles import make_tiles_rom as make_gbc_tiles
        pc = out / "roms" / "art.gbc"
        log("GBC tile art ROM from %d stills" % len(use))
        make_gbc_tiles([str(x) for x in use], str(pc), 4.0)
        roms.append(("gbctiles", pc, "gbc", [x.name for x in use]))
    if vids:
        v = vids[0]
        if len(vids) > 1:
            notes.append("%d videos found; GBC/GBA carts use the first one (%s)." % (len(vids), v.name))
        log("GBC + GBA video ROMs from %s" % v.name)
        pg, pa = out / "roms" / "video.gbc", out / "roms" / "video.gba"
        gb(str(v), str(pg), 15.0, None, seconds, 0.0, "none", None, log=log)
        gba(str(v), str(pa), 15.0, 4, seconds, 0.0, "none", "frame", None, log=log)
        roms += [("gbc", pg, "gbc", [v.name]), ("gba", pa, "gba", [v.name])]
    gdir = out / "gallery"
    make_gallery([(l, p, k) for l, p, k, _ in roms], gdir, candidates, picks, seed, log=log, presets=presets)
    summary = json.loads((gdir / "summary.json").read_text(encoding="utf-8"))
    page = out / "index.html"
    page.write_text(render_html(summary, roms, notes, Path(src), seed, out), encoding="utf-8")
    return page


def render_html(summary, roms, notes, src, seed, out):
    e = html.escape
    h = ["<!doctype html><meta charset=utf-8><title>romrot from-art</title><style>",
         "body{background:#18181c;color:#eee;font:14px -apple-system,sans-serif;margin:24px}h1,h2{font-weight:600}",
         ".g{display:flex;flex-wrap:wrap;gap:12px}.c{width:300px;background:#222228;padding:8px;border-radius:6px}",
         ".c img{width:100%;image-rendering:pixelated;display:block}code{font-size:11px;word-break:break-all;color:#9cf}",
         ".s{color:#aaa;font-size:12px}a{color:#8cf}</style>",
         "<h1>%s, corrupted</h1>" % e(src.name),
         "<p class=s>Source: %s. Seed %d. Click a thumbnail for the 10 s video. Each corrupted card lists its recipe "
         "and the command that rebuilds that exact corrupted ROM.</p>" % (e(str(src)), seed)]
    for n in notes:
        h.append("<p class=s>Note: %s</p>" % e(n))
    for label, rom, kind, srcs in roms:
        names = {"nes": "NES art cart", "gbc": "Game Boy Color video cart", "gba": "Game Boy Advance video cart",
                 "gbatiles": "Game Boy Advance tile art cart", "gbctiles": "Game Boy Color tile art cart"}[label]
        h.append("<h2>%s <span class=s>(%s; from %s)</span></h2><div class=g>" % (names, e(Path(rom).name), e(", ".join(srcs))))
        for ent in summary[label]["entries"]:
            d = Path("gallery") / ent["dir"]
            still = ent["stills"][len(ent["stills"]) // 2] if ent["stills"] else None
            card = ["<div class=c><a href='%s'>" % (d / "clip.mp4"), ("<img src='%s'></a>" % (d / still)) if still else "</a>",
                    "<b>%s</b>" % e(ent["title"])]
            if ent.get("preset"):
                card.append("<div class=s>preset <b>%s</b>: %s</div><code>python3 -m romrot presets render %s --rom '%s' --mp4 out.mp4</code>" % (
                    e(ent["preset"]), e(ent["stack"]), e(ent["preset"]), e(str(rom))))
            elif ent["recipe"]:
                rec = "gallery/" + ent["recipe"]
                cmd = "python3 -m romrot replay '%s' --out '%s'" % (out / rec, out / ("rerender-%s-%s%s" % (label, ent["name"], Path(rom).suffix)))
                card.append("<div class=s>changed %.0f, %d%% of moments damaged<br>%s</div>" % (
                    ent["changed"], round(100 * ent["damaged"]), e(ent["stack"])))
                card.append("<div class=s>recipe: <a href='%s'>%s</a></div><code>%s</code>" % (rec, e(rec), e(cmd)))
                card.append("<div class=s><a href='gallery/%s'>corrupted ROM</a></div>" % ent["rom"])
            else:
                card.append("<div class=s>the clean ROM</div>")
            h.append("".join(card) + "</div>")
        h.append("</div>")
    return "\n".join(h) + "\n"
