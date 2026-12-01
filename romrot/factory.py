"""Workbench factory: the art -> a playable NES / GBC / GBA ROM (the `from-art` converters, minus the gallery),
and HARVEST file writing. No pygame here; `bench.Bench` calls these and the tests drive them headlessly."""
from . import platform
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .fromart import IMG, VID, collect

CONSOLES = ("nes", "gbc", "gba", "md", "psx")   # new consoles go at the end: saved sessions and tests count from the front
EXT = {"nes": ".nes", "gbc": ".gbc", "gba": ".gba", "md": ".gen", "psx": ".exe"}


def is_art(path):
    """A folder, an image or a video (what a drop should feed to the factory instead of loading as a ROM)."""
    p = Path(path)
    from .ways import MODEL, SOUND
    return p.is_dir() or p.suffix.lower() in IMG | VID | SOUND | MODEL


def _still_to_video(still, out, seconds):
    ff = platform.which_ffmpeg()
    if not ff:
        raise RuntimeError(platform.ffmpeg_missing_message())
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-loop", "1", "-i", str(still), "-t", str(seconds), "-r", "15",
                        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", str(out)],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    if r.returncode != 0:
        raise ValueError("could not read %s: %s" % (Path(still).name, r.stdout.strip()[-200:]))


def make_rom(src, console, out_dir, seconds=6.0, log=lambda m: None, packing="legacy"):
    """src: a path (image / folder / video) or a list of image paths. Returns (rom_path, note).
    Stills -> NES gets up to 8 of them as a slideshow cart; a video on NES falls back to GBC (NES cannot play video)."""
    if console not in CONSOLES:
        raise ValueError("pick one of %s" % ", ".join(CONSOLES))
    out = Path(out_dir)
    (out / "roms").mkdir(parents=True, exist_ok=True)
    # Sounds and 3D models have one home each for now, whatever MAKE FOR says; the Mega Drive and PlayStation take
    # stills. All of these go through the front-door table (romrot/ways.py).
    from . import ways
    drop = [Path(p) for p in (src if isinstance(src, (list, tuple)) else [src])]
    exts = {p.suffix.lower() for p in drop}
    special = "sound" if exts & ways.SOUND else "model" if exts & ways.MODEL else None
    if special or console in ("md", "psx"):
        files = ways.expand(drop)
        if special == "sound":
            files = [f for f in files if f.suffix.lower() in ways.SOUND][:1]
        elif special is None:
            files = [f for f in files if f.suffix.lower() in ways.PICTURE]
        if special is None and not files:
            note0 = "%s carts take stills for now, so this video went to a GBA cart. " % ways.CONSOLE_WORDS[console]
            return _with_note(make_rom(src, "gba", out_dir, seconds, log), note0)
        kind = ways.sniff(files)
        w = ways.choose(kind, None if special else console)
        p = out / "roms" / ("art" + ways.EXT[w[1]])
        log("%s from %d file(s)" % (w[3], len(files)))
        made, used, _ = ways.make(files, p, way=w[0], log=log)
        said = "" if w[1] == console else "%ss go to a %s cart. " % (special.capitalize(), ways.CONSOLE_WORDS[w[1]])
        return made, said + w[3].lower()
    if isinstance(src, (list, tuple)):
        stills = [Path(p) for p in src if Path(p).suffix.lower() in IMG]
        vids = [Path(p) for p in src if Path(p).suffix.lower() in VID]
        if not stills and not vids:
            raise ValueError("no images or videos in that drop")
    else:
        stills, vids = collect(src)
    note = ""
    if console == "nes" and not stills:
        console, note = "gbc", "NES carts hold stills, so this video went to a GBC cart. "
    if console == "nes":
        from .nesart import make_art_rom
        use = stills[:8]
        p = out / "roms" / "art.nes"
        log("NES art ROM from %d stills" % len(use))
        make_art_rom([str(x) for x in use], str(p), "diffusion", 4.0, None, 1.0)
        return p, note + ("%d stills on the cart" % len(use))
    if console == "gba" and stills and not vids and packing != "legacy":
        # a non-default PACKING asks for the GBA tile-picture cart (the one whose tile bank order it changes)
        from .gbatiles import TILES, make_tiles_rom
        p = out / "roms" / "art.gba"
        log("GBA tile ROM from %d stills, packing %s" % (len(stills[:45]), packing))
        make_tiles_rom([str(x) for x in stills[:45]], str(p), 4.0, None, TILES, packing)
        return p, note + "GBA tile pictures, tiles packed by %s" % packing
    tmp = Path(tempfile.mkdtemp(prefix="romrot-factory-"))
    try:
        if vids:
            video, label = vids[0], vids[0].name
        else:
            video, label = tmp / "still.mp4", stills[0].name
            _still_to_video(stills[0], video, 3)
        p = out / "roms" / ("video" + EXT[console])
        log("%s video ROM from %s" % (console.upper(), label))
        if console == "gbc":
            from .gbvideo import make_video_rom as gb
            gb(str(video), str(p), 15.0, None, seconds, 0.0, "none", None, log=log)
        else:
            from .gbavideo import make_video_rom as gba
            gba(str(video), str(p), 15.0, 4, seconds, 0.0, "none", "frame", None, log=log)
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
    return p, note + "from " + label


def _with_note(result, note):
    return result[0], note + result[1]


def write_piece(d, frame, meta):
    """Still (4x nearest) + thumbnail + meta.json for one harvested piece in folder d. Returns the still's path."""
    from PIL import Image
    d = Path(d)
    im = Image.fromarray(frame)
    still = d / "still-4x.png"
    im.resize((im.width * 4, im.height * 4), Image.NEAREST).save(str(still))
    th = im.copy()
    th.thumbnail((240, 200), Image.NEAREST)
    th.save(str(d / "thumb.png"))
    (d / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return still
