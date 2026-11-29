"""UNDER THE HOOD: named regions of a cartridge, and drop-in engines.

Two things for people who want to tinker past the knobs:

1. Regions. Every art cart written here has a `<rom>.map.json` beside it. `regions(rom)` reads it and returns
   plain-named byte ranges ("tiles", "palette", "verts", "samples", ...), whichever converter made the cart, so
   `romrot corrupt cart.gba --region palette ...` damages exactly one structure and never the player code.
   `romrot map cart.gba` prints the table.

2. Engines you write yourself. Put a Python file in the engines folder (`romrot hood` prints where) with

       NAME = "zipper"
       ABOUT = "neighbouring bytes trade places"
       def blast(buf, lo, hi, rng, p):
           a = rng.randrange(lo, hi - p["length"])
           run = bytearray(buf[a:a + p["length"]])
           for k in range(0, len(run) - 1, 2):
               run[k], run[k + 1] = run[k + 1], run[k]
           return [(a, bytes(run))]

   `buf` is the ROM (read it, don't write it), `lo`/`hi` the allowed range, `rng` a seeded random.Random, `p` the
   knob values (length, step, delay, chunks, op, values, limiter). Return a list of (address, bytes) writes. The
   writes are stored in the recipe, so a piece made with your engine replays on a machine that doesn't have it.
   Full guide: docs/HOOD.md.
"""
import importlib.util
import json
import os
from pathlib import Path

ENGINE_DIRS_ENV = "ROMROT_ENGINES"


def engine_dirs():
    """Folders searched for drop-in engines, in order. Missing folders are skipped."""
    out = [Path(p) for p in os.environ.get(ENGINE_DIRS_ENV, "").split(os.pathsep) if p]
    out.append(Path.home() / "Library" / "Application Support" / "Mangletron XP" / "Engines")
    return out


def load_engines(dirs=None):
    """-> {name: (about, blast function, source path)}. A broken file is skipped and reported, never fatal."""
    found, problems = {}, []
    for d in (dirs if dirs is not None else engine_dirs()):
        d = Path(d)
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.py")):
            if f.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location("romrot_user_engine_" + f.stem, str(f))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                name = str(getattr(mod, "NAME", f.stem)).strip().lower().replace(" ", "_")
                if not callable(getattr(mod, "blast", None)):
                    raise ValueError("no blast(buf, lo, hi, rng, p) function")
                found[name] = (str(getattr(mod, "ABOUT", "your engine (%s)" % f.name)), mod.blast, str(f))
            except Exception as e:  # a tinkerer's typo must not stop the app from starting
                problems.append("%s: %s" % (f.name, e))
    return found, problems


def run_user_engine(fn, buf, lo, hi, rng, p):
    """Call a drop-in engine and keep only well-formed, in-range writes."""
    out = []
    res = fn(bytes(buf), lo, hi, rng, dict(p))
    for item in (res or []):
        try:
            a, b = int(item[0]), bytes(item[1])
        except Exception:
            continue
        if b and lo <= a and a + len(b) <= hi:
            out.append((a, b))
    return out or None


# ------------------------------------------------------------------ regions
def _old_gba_tiles(m):
    out = {}
    lay, n, ssz, at = m["layout"], m["screens"], m["screen_size"], m["data_at"]
    sizes = {"regs": 16, "palette": 512, "map": 2048, "tiles": m.get("tiles", 256) * 64}
    what = {"regs": "screen registers (scroll, mode)", "palette": "256 colours, 2 bytes each",
            "map": "which tile sits where (2 bytes per cell, 32x32)", "tiles": "the 8x8 tile pictures, 64 bytes each"}
    unit = {"regs": 2, "palette": 2, "map": 2, "tiles": 64}
    for k in lay:
        if k in sizes:
            out[k] = {"ranges": [[at + i * ssz + lay[k], at + i * ssz + lay[k] + sizes[k]] for i in range(n)],
                      "unit": unit[k], "what": what[k]}
    return out


def _old_gbc_tiles(m):
    out = {}
    lay, offs = m["layout"], m["screen_offsets"]
    order = sorted(lay, key=lambda k: lay[k])
    what = {"regs": "screen registers (scroll)", "palette": "8 palettes of 4 colours", "map": "which tile sits where",
            "attr": "per-cell palette number, flip and bank bits", "tiles": "the 8x8 tile pictures, 16 bytes each"}
    unit = {"regs": 1, "palette": 2, "map": 1, "attr": 1, "tiles": 16}
    for i, k in enumerate(order):
        end = lay[order[i + 1]] if i + 1 < len(order) else m["screen_size"]
        out[k] = {"ranges": [[o + lay[k], o + end] for o in offs], "unit": unit.get(k, 1), "what": what.get(k, k)}
    return out


def _old_nes(m):
    out = {}
    what = {"tiles": "the 8x8 tile pictures (16 bytes each, two bitplanes)", "nametable": "which tile sits where",
            "attributes": "which palette each 16x16 block uses", "palette": "the colours"}
    unit = {"tiles": 16, "nametable": 1, "attributes": 1, "palette": 1}
    for k in what:
        r = [list(im[k]) for im in m["images"] if k in im]
        if r:
            out[k] = {"ranges": r, "unit": unit[k], "what": what[k]}
    return out


def _old_video(m):
    offs, fsz = m.get("frame_offsets"), m.get("frame_size")
    if not offs or not fsz:
        return {}
    out = {"frames": {"ranges": [[offs[0], offs[-1] + fsz]], "unit": fsz, "what": "the video frames, one after another"}}
    if "palette_bytes" in m and "mode" in m:  # gba-video: per frame, an optional 512-byte palette then the pixels
        pb = m["palette_bytes"]
        if pb:
            out["palette"] = {"ranges": [[o, o + pb] for o in offs], "unit": 2, "what": "each frame's 256 colours, 2 bytes each"}
        out["pixels"] = {"ranges": [[o + pb, o + fsz] for o in offs], "unit": 1 if pb else 2,
                         "what": "each frame's picture (%s)" % ("one palette index per pixel" if pb else "15-bit colour per pixel")}
    elif "rows" in m and "frames_per_bank" in m:  # gb-video: palettes, attribute rows, then tiles
        rows = m["rows"]
        a, t = 64, 64 + 32 * rows
        out["palette"] = {"ranges": [[o, o + a] for o in offs], "unit": 2, "what": "each frame's 8 palettes of 4 colours"}
        out["attr"] = {"ranges": [[o + a, o + t] for o in offs], "unit": 1, "what": "per-tile palette number and tile bank"}
        out["tiles"] = {"ranges": [[o + t, o + fsz] for o in offs], "unit": 16, "what": "each frame's 8x8 tile pictures"}
    return out


def _derive(rom):
    """Honest parts of a ROM from elsewhere, read from its format alone (never empty for a readable ROM)."""
    p = Path(rom)
    if not p.is_file():
        return {}
    d = p.read_bytes()
    n, ext = len(d), p.suffix.lower()
    out = {}

    def part(name, a, b, what, unit=1):
        if 0 <= a < b <= n:
            out[name] = {"ranges": [[a, b]], "unit": unit, "what": what}
    if d[:4] == b"NES\x1a":
        prg, chr_ = d[4] * 16384, d[5] * 8192
        off = 16 + (512 if d[6] & 4 else 0)
        part("header", 0, 16, "the iNES header: sizes, mapper, mirroring")
        part("prg", off, off + prg, "program code and data (16 KB banks)", 16384)
        part("chr", off + prg, off + prg + chr_, "the tile pictures (8 KB banks, 16 bytes per tile)", 16)
    elif ext in (".gb", ".gbc") or d[0x104:0x108] == b"\xce\xed\x66\x66":
        part("bank0", 0, 0x100, "start-up code and interrupt vectors")
        part("header", 0x100, 0x150, "cartridge header: logo, title, bank count, checksums")
        part("code0", 0x150, min(n, 0x4000), "rest of fixed bank 0")
        part("banked", 0x4000, n, "switchable banks (16 KB each): the bulk of code, tiles and maps", 16384)
    elif ext in (".gen", ".md", ".smd") or d[0x100:0x104] == b"SEGA":
        part("vectors", 0, 0x100, "68000 vector table: start-up and interrupt addresses")
        part("header", 0x100, 0x200, "Mega Drive header: names, checksum, region")
        part("body", 0x200, n, "program code and data")
    elif ext == ".gba":
        part("header", 0, 0xC0, "GBA header: logo, title, checksum")
        part("body", 0xC0, n, "program code and data")
    elif d[:8] == b"PS-X EXE":
        part("header", 0, 0x800, "PlayStation EXE header: entry point, load address")
        part("body", 0x800, n, "program code and data (loaded into RAM)")
    else:
        part("body", 0, n, "the whole file")
    return out


def _from_old(m):
    try:
        if "images" in m and m["images"] and "nametable" in m["images"][0]:
            return _old_nes(m)
        if "layout" in m and "screen_offsets" in m:
            return _old_gbc_tiles(m)
        if "layout" in m and "data_at" in m:
            return _old_gba_tiles(m)
        return _old_video(m)
    except (KeyError, TypeError, IndexError):
        return {}


def with_regions(meta):
    """meta plus a `regions` key written from its old-style keys (all old keys kept). Converters call this."""
    if "regions" in meta:
        return meta
    r = _from_old(meta)
    return dict(meta, regions=r) if r else meta


def map_path(rom):
    return Path(str(rom) + ".map.json")


def regions(rom):
    """{name: {"ranges": [[start, end], ...], "unit": bytes per item, "what": plain words}}.
    A cart made here reads its map file; a ROM from elsewhere gets the parts its format honestly shows
    (NES PRG/CHR, GB bank0/banked, Mega Drive header/body, ...)."""
    p = map_path(rom)
    if not p.exists():
        return _derive(rom)
    m = json.loads(p.read_text())
    if isinstance(m.get("regions"), dict):
        out = {}
        for k, r in m["regions"].items():
            rng = r.get("ranges") or [[r["offset"], r["offset"] + r["length"]]]
            out[k] = {"ranges": [list(x) for x in rng], "unit": r.get("unit", 1), "what": r.get("what", "")}
        return out
    return _from_old(m) or _derive(rom)


def ram_regions(rom):
    """{name: [lo, hi]} work-RAM offsets of parts that live in RAM while the cart runs (may be empty)."""
    try:
        return {k: list(v) for k, v in json.loads(map_path(rom).read_text()).get("ram_regions", {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def region_ranges(rom, name):
    regs = regions(rom)
    if not regs:
        raise ValueError("%s has no map file beside it, so it has no named regions; use --zone or --start/--end"
                         % Path(rom).name)
    if name not in regs:
        raise ValueError("no region %r in this cart (have: %s)" % (name, ", ".join(regs)))
    return [tuple(r) for r in regs[name]["ranges"]]


def describe(rom):
    """Lines of text for `romrot map`."""
    regs = regions(rom)
    if not regs:
        return ["%s: nothing to map (empty or unreadable file)" % Path(rom).name]
    lines = ["%s: %d regions" % (Path(rom).name, len(regs)), ""]
    w = max(len(k) for k in regs)
    for k, r in regs.items():
        total = sum(e - s for s, e in r["ranges"])
        first = r["ranges"][0]
        where = "0x%X-0x%X" % (first[0], first[1]) + (" (+%d more)" % (len(r["ranges"]) - 1) if len(r["ranges"]) > 1 else "")
        lines.append("  %-*s  %9d bytes  %-26s %s" % (w, k, total, where, r["what"]))
    lines += ["", "corrupt one:  romrot corrupt %s --region <name> --engine nightmare --intensity 200" % Path(rom).name]
    return lines
