"""THE FRONT DOOR: every way of turning source material into a cartridge, as one table.

    python3 -m romrot make art.png                      # picks a sensible default and says what else fits
    python3 -m romrot make song.wav
    python3 -m romrot make model.obj --texture art.png
    python3 -m romrot make art.png --for md             # choose the console
    python3 -m romrot make art.png --way ps1-relief     # choose the exact way in
    python3 -m romrot make --list                       # the whole table

The table (WAYS) is plain data: the CLI reads it, the Workbench's drag-and-drop reads it, and a new converter
becomes available everywhere by adding one entry. Each way says in plain words what it takes, which console it
makes a cartridge for, and what you get to break afterwards.
"""
from pathlib import Path

PICTURE = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".gif"}
SOUND = {".wav", ".mp3", ".flac", ".aif", ".aiff", ".ogg", ".m4a", ".aac", ".opus"}
MODEL = {".obj"}
KIND_WORDS = {"any": "any file at all (read wrongly on purpose)", "picture": "a picture (or several)", "video": "a video", "sound": "a sound", "model": "a 3D model (.obj)"}
CONSOLE_WORDS = {"nes": "NES", "gbc": "Game Boy Color", "gba": "Game Boy Advance", "md": "Mega Drive / Genesis",
                 "psx": "PlayStation"}
EXT = {"nes": ".nes", "gbc": ".gbc", "gba": ".gba", "md": ".gen", "psx": ".exe"}
# first console tried for each kind of source when none is asked for
PREFER = {"picture": ("nes", "gba", "gbc", "md", "psx"), "video": ("gba", "gbc"), "sound": ("gba",), "model": ("psx",), "any": ("gba", "psx")}


def _nes(src, out, o):
    from .nesart import make_art_rom
    make_art_rom([str(s) for s in src[:45]], str(out), "diffusion", o.get("seconds", 4.0), None, 1.0)


def _gbc_tiles(src, out, o):
    from .gbctiles import DEFAULT_TILES, make_tiles_rom
    make_tiles_rom([str(s) for s in src], str(out), o.get("seconds", 4.0), None, DEFAULT_TILES)


def _gba_tiles(src, out, o):
    from .gbatiles import TILES, make_tiles_rom
    make_tiles_rom([str(s) for s in src], str(out), o.get("seconds", 4.0), None, TILES)


def _gbc_video(src, out, o):
    from .gbvideo import make_video_rom
    make_video_rom(str(src[0]), str(out), 15.0, None, o.get("seconds", 6.0), 0.0, "none", None, log=o["log"])


def _gba_video(src, out, o):
    from .gbavideo import make_video_rom
    make_video_rom(str(src[0]), str(out), 15.0, 4, o.get("seconds", 6.0), 0.0, "none", "frame", None, log=o["log"])


def _md(src, out, o):
    from .mdart import make_art_rom
    make_art_rom(src, out, o.get("seconds", 4.0), log=o["log"])


def _ps1_show(src, out, o):
    from .ps1show import build_exe, to_fb, write_map
    secs = o.get("seconds", 3.0)
    exe, offs = build_exe([to_fb(s) for s in src[:14]], max(1, round(secs * 60)))
    Path(out).write_bytes(exe)
    write_map(out, exe, offs, len(offs), secs)


def _ps1_relief(src, out, o):
    from .ps1mesh import make_mesh
    make_mesh(src[0], out, path=o.get("path", "wobble"), log=o["log"])


def _ps1_mesh(src, out, o):
    from .ps1mesh import make_mesh
    make_mesh(src[0], out, texture=o.get("texture"), path=o.get("path", "spin"), log=o["log"])


def _any(name):
    def build(src, out, o):
        from . import anyfile
        getattr(anyfile, name)(src, out, o)
    return build


def _syn(src, out, o):
    from .synesthesia import make
    make(src, out, seconds=o.get("seconds"), log=o["log"])


WAYS = (
    # id, console, takes, plain-words name, what it is and what you get to break, builder, uses the named regions?
    ("nes-picture", "nes", "picture", "NES PICTURE SHOW",
     "Up to 45 stills as real NES backgrounds. Break: tile pictures, the tile map, palette blocks, colours.", _nes),
    ("gba-tiles", "gba", "picture", "GBA TILE PICTURES",
     "Stills as 256-colour tile screens. Break: tiles, map, palette and scroll registers, each on its own.", _gba_tiles),
    ("gbc-tiles", "gbc", "picture", "GAME BOY COLOR TILE PICTURES",
     "Stills as Game Boy Color backgrounds. Break: tiles, map, per-cell attributes, palettes, scroll.", _gbc_tiles),
    ("md-picture", "md", "picture", "MEGA DRIVE PICTURE SHOW",
     "Stills on two Sega planes, with registers, colours and per-line / per-column scroll re-sent from RAM "
     "every refresh. Break any of them while it runs.", _md),
    ("ps1-relief", "psx", "picture", "PLAYSTATION RELIEF (picture -> 3D)",
     "The picture's brightness becomes a bumpy 3D sheet wearing the picture, spun by the real geometry engine. "
     "Break: corners, camera path, triangle packets, draw order, texture.", _ps1_relief),
    ("ps1-slideshow", "psx", "picture", "PLAYSTATION SLIDESHOW",
     "Up to 14 stills as raw 15-bit framebuffers. Break: the pixels themselves.", _ps1_show),
    ("gba-heard-picture", "gba", "picture", "PICTURES YOU CAN HEAR",
     "Each picture is shown while the console plays its bytes as sound. Break one block and both change.", _syn),
    ("gba-video", "gba", "video", "GBA VIDEO",
     "Uncompressed bitmap video, a palette per frame. Break: pixels and colours of any frame.", _gba_video),
    ("gbc-video", "gbc", "video", "GAME BOY COLOR VIDEO",
     "Tile-streamed video in four-colour palettes. Break: tiles, attributes, palettes.", _gbc_video),
    ("gba-singing-video", "gba", "video", "VIDEO THAT SINGS",
     "Video whose own frame bytes are the sound track, a playhead scanning down each frame.", _syn),
    ("gba-seen-sound", "gba", "sound", "A SOUND YOU CAN SEE",
     "Any audio file becomes samples that are drawn as a scrolling picture while they play. "
     "Break the samples: you hear it and see it.", _syn),
    ("ps1-mesh", "psx", "model", "PLAYSTATION MODEL (3D)",
     "An .obj model wearing a picture (--texture), spun by the real geometry engine. Break: corners, camera path, "
     "triangle packets, draw order, texture, lens.", _ps1_mesh),
    ("any-tiles", "gba", "any", "ANY FILE AS TILE PICTURES",
     "The raw bytes of any file (a PDF, a ZIP, an app...) become tile pictures: one byte, one pixel, straight map, "
     "coloured by --look. Break: tiles, map, palette. (--for md puts them on a Mega Drive.)", _any("build_tiles")),
    ("any-sound", "gba", "any", "ANY FILE AS SOUND",
     "The raw bytes of any file are the samples of a sound cart you hear and see. Break the samples.", _any("build_sound")),
    ("any-texture", "psx", "any", "ANY FILE AS A PLAYSTATION TEXTURE",
     "The raw bytes of any file are the 15-bit texture on a spinning PlayStation shape. Break: texture, corners.",
     _any("build_texture")),
    ("any-corners", "psx", "any", "ANY FILE AS 3D CORNERS",
     "Every 6 bytes of any file are a corner (x, y, z as 16-bit); triangles join neighbours in a strip. "
     "Break: corners, faces, camera.", _any("build_corners")),
)


def table():
    return [dict(id=w[0], console=w[1], takes=w[2], name=w[3], about=w[4]) for w in WAYS]


def expand(sources):
    """Paths -> flat list of files (a folder contributes its pictures, sorted)."""
    out = []
    for s in sources:
        p = Path(s)
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in PICTURE and not f.name.startswith("."))
        else:
            out.append(p)
    return out


def sniff(files):
    """What kind of source is this? One kind per cartridge; a model may bring a picture along as its texture."""
    if not files:
        raise ValueError("nothing to convert")
    missing = [str(f) for f in files if not Path(f).exists()]
    if missing:
        raise ValueError("no such file: %s" % missing[0])
    exts = {Path(f).suffix.lower() for f in files}
    if exts & MODEL:
        return "model"
    if exts <= PICTURE:
        return "picture"
    if exts <= SOUND and len(files) == 1:
        return "sound"
    if exts <= VIDEO and len(files) == 1:
        return "video"
    raise ValueError("can't tell what to make from %s. Give pictures, OR one video, OR one sound, OR one .obj model."
                     % ", ".join(sorted(exts)))


def fitting(kind, console=None):
    """Ways that take this kind of source (optionally for one console), in table order."""
    return [w for w in WAYS if w[2] == kind and (console is None or w[1] == console)]


def choose(kind, console=None, way=None):
    if way:
        for w in WAYS:
            if w[0] == way:
                if w[2] != kind:
                    raise ValueError("%s takes %s, but you gave %s" % (w[3], KIND_WORDS[w[2]], KIND_WORDS[kind]))
                return w
        raise ValueError("no way called %r (see `romrot make --list`)" % way)
    if console:
        fit = fitting(kind, console)
        if not fit:
            have = sorted({CONSOLE_WORDS[w[1]] for w in fitting(kind)})
            raise ValueError("%s can't take %s yet. Consoles that can: %s" % (CONSOLE_WORDS.get(console, console),
                                                                             KIND_WORDS[kind], ", ".join(have)))
        return fit[0]
    for c in PREFER[kind]:
        fit = fitting(kind, c)
        if fit:
            return fit[0]
    raise ValueError("nothing takes %s yet" % KIND_WORDS[kind])


def make(sources, out=None, console=None, way=None, log=lambda m: None, **opts):
    """Build a cartridge. Returns (path, way id, [other way ids that fit the same source])."""
    files = expand(sources)
    if way and way.startswith("any-"):
        kind = "any"
        if len(files) != 1 or not files[0].exists():
            raise ValueError("%s takes exactly one file that exists" % way)
        opts["console"] = console
    else:
        try:
            kind = sniff(files)
        except ValueError as e:
            if files and all(Path(f).exists() for f in files) and len(files) == 1:
                raise ValueError("%s\nOr read the file's raw bytes on purpose (it gets misread as %s): --way any-tiles | "
                                 "any-sound | any-texture | any-corners" % (e, "pictures, sound, a texture or 3D corners"))
            raise
    w = choose(kind, console, way)
    if kind == "model":
        tex = [f for f in files if f.suffix.lower() in PICTURE]
        files = [f for f in files if f.suffix.lower() in MODEL][:1]
        if tex and not opts.get("texture"):
            opts["texture"] = tex[0]
    out = Path(out) if out else Path(files[0].stem + "." + w[0] + EXT[w[1]])
    out.parent.mkdir(parents=True, exist_ok=True)
    opts = {k: v for k, v in opts.items() if v is not None}
    opts["log"] = log
    w[5](files, out, opts)
    return out, w[0], [x[0] for x in fitting(kind) if x[0] != w[0]]


def listing():
    lines = []
    for kind in ("picture", "video", "sound", "model", "any"):
        lines += ["", "You have %s:" % KIND_WORDS[kind]]
        for w in fitting(kind):
            lines.append("  %-18s %-22s %s" % (w[0], "[" + CONSOLE_WORDS[w[1]] + "]", w[3]))
            lines.append("  %-18s %s" % ("", w[4]))
    lines += ["", "romrot make <files> [--for nes|gbc|gba|md|psx] [--way <id>] [--out <rom>]",
              "Afterwards: `romrot map <rom>` lists the parts you can break; `romrot bench <rom>` opens the Workbench."]
    return lines[1:]
