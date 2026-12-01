"""Provenance for every romrot piece: process records, recipe family trees, stamping files.

Records use the Glitch Collective's format (romrot/provenance.py is a vendored copy of press/provenance.py): they
name the process and its parameters only, e.g. `nes-quantize -> chr-pack -> nightmare/tiles x12`, plus seeds,
source file basenames and parent pieces. PNG/GIF/MP4 get the record embedded (pixels untouched); any other file
(ROMs, saves, recipes) gets `<file>.provenance.json` beside it. PNGs also get the recipe family tree (DAG) in the
same iTXt chunk press/colophon.py uses (keyword Letsglitchit:RecipeDAG), so its `dag`/`card` tools can read it.
Nothing here ever raises into the caller: a failed stamp is reported and skipped."""
import json
import struct
import sys
import zlib
from pathlib import Path

from . import provenance as P

TOOL = "rom-workshop"
DAG_KEYWORD = b"Letsglitchit:RecipeDAG"
DAG_MAX_BYTES = 16000
EMBEDDABLE = (".png", ".gif", ".mp4", ".mov", ".m4v", ".jpg", ".jpeg")

# conversion steps an art ROM went through, by the kind of cart its .map.json describes
LINEAGE = {"nes-art": ["nes-quantize", "chr-pack", "nes-cart"], "gbc-tiles": ["gbc-quantize", "tile-pack", "gbc-cart"],
           "gba-tiles": ["gba-quantize", "tile-pack", "gba-cart"], "gb-video": ["gbc-video-quantize", "tile-pack", "gbc-video-cart"],
           "gba-video": ["gba-video-quantize", "bitmap-pack", "gba-video-cart"], "save-cart": ["nes-quantize", "chr-pack", "save-cart"]}


def cart_kind(meta):
    """Which converter wrote this .map.json (None if unknown)."""
    if not isinstance(meta, dict):
        return None
    if "images" in meta and meta.get("images") and "nametable" in meta["images"][0]:
        return "nes-art"
    lay = meta.get("layout") or {}
    if "attr" in lay:
        return "gbc-tiles"
    if "map" in lay and "tiles" in lay:
        return "gba-tiles"
    if "rows" in meta and "frame_offsets" in meta:
        return "gb-video"
    if "frame_offsets" in meta or "frames" in meta and "source" in meta:
        return "gba-video"
    return None


def rom_lineage(rom_path):
    """(conversion steps, source basenames) of an art ROM from its .map.json; ([], []) for other ROMs."""
    try:
        p = Path(rom_path)
        mp = p.with_name(p.name + ".map.json")
        if not mp.exists():
            return [], []
        meta = json.loads(mp.read_text(encoding="utf-8"))
        kind = cart_kind(meta)
        srcs = meta.get("sources") or ([meta["source"]] if meta.get("source") else []) or \
            [i.get("source") for i in meta.get("images", []) if i.get("source")]
        return list(LINEAGE.get(kind, ["art-convert"])), [Path(s).name for s in srcs if s]
    except Exception:
        return [], []


def layer_step(L):
    """`engine/zone xN` for one corruption layer (zone named by its structure when the layer says so)."""
    zone = L.get("aim") or L.get("structure") or L.get("zone") or "all"
    if zone == "all":
        zone = "rom"
    return "%s/%s x%s" % (L.get("engine", "?"), zone, L.get("intensity", 1))


def _layer_params(L):
    return {k: L[k] for k in ("engine", "mode", "radius", "step", "intensity", "seed", "start", "end") if k in L}


def record(kind, steps, seed=None, sources=(), parent=None, piece=None, size=None, params=None, recipe=None, rendered=None):
    """A clean provenance record. `steps` = list of process names or dicts with a `tool` key."""
    st = [s if isinstance(s, dict) else {"tool": str(s)} for s in steps if s]
    module = " -> ".join(str(s.get("tool")) for s in st)
    return P.make(TOOL, kind=kind, module=module, seed=seed, sources=list(sources or []), parent=parent, piece=piece,
                  size=size, params=params or {}, steps=st, recipe=recipe or {}, rendered=rendered)


def recipe_kind(rec):
    if rec.get("mash_art"):
        return "mash-art"
    if rec.get("mash"):
        return "mash"
    if rec.get("romrot_live"):
        return "live"
    return "corrupt"


def for_recipe(rec, kind=None, rom_path=None, parent=None, piece=None, extra_steps=(), sources=(), seed=None):
    """Record for a static romrot recipe dict (corrupt/replay/stack/gallery/mash/mash-art)."""
    kind = kind or recipe_kind(rec)
    ma = rec.get("mash_art") or {}
    if ma:
        sources = list(sources) + [s.get("name") for s in ma.get("sources", []) if isinstance(s, dict)]
        extra = ["%s-quantize" % ma.get("console", "nes"), "chr-pack" if ma.get("console") == "nes" else "tile-pack",
                 "%s-cart" % ma.get("console", "nes")]
        extra_steps = list(extra_steps) + ["frame-keep"]
        seed = ma.get("seed") if seed is None else seed
    else:
        extra = []
    rp = rom_path or (rec.get("rom") or {}).get("path")
    conv, srcs = rom_lineage(rp) if rp else ([], [])
    layers = rec.get("layers") or []
    steps = [{"tool": c} for c in conv or extra] + [dict(tool=layer_step(L), **_layer_params(L)) for L in layers] + \
        [s if isinstance(s, dict) else {"tool": s} for s in extra_steps]
    if not srcs and not sources:
        srcs = [(rec.get("rom") or {}).get("name")]
    seeds = [L.get("seed") for L in layers if L.get("seed") is not None]
    return record(kind, steps, seed=seed if seed is not None else (seeds[0] if seeds else None),
                  sources=list(sources) + [s for s in srcs if s], parent=parent, piece=piece,
                  recipe={"rom": (rec.get("rom") or {}).get("name"), "rom_sha1": (rec.get("rom") or {}).get("sha1"),
                          "layers": len(layers), "output_sha1": rec.get("output_sha1")})


# ---------------------------------------------------------------- recipe family tree (colophon RecipeDAG shape)
def dag(rec, thumbs=None):
    """{version, nodes, edges}: sources -> each process step -> the piece. Node kinds follow colophon.KINDS."""
    nodes, edges = [], []

    def add(nid, kind, label, seed=None, params=None, thumb=None):
        nodes.append({"id": nid, "kind": kind, "label": label, "seed": seed, "params": params or {},
                      "timestamp": rec.get("rendered"), "thumb": thumb})
        return nid
    thumbs = list(thumbs or [])
    prev = []
    for i, s in enumerate(rec.get("sources") or []):
        prev.append(add("source:%d" % i, "source", str(s)))
    if rec.get("parent"):
        prev.append(add("parent", "source", "parent " + str(rec["parent"])))
    for i, s in enumerate(rec.get("steps") or []):
        if not isinstance(s, dict):
            continue
        name = str(s.get("tool"))
        kind = "chain-step" if "/" in name else "module"
        nid = add("step:%d" % i, kind, name, seed=s.get("seed"),
                  params={k: v for k, v in s.items() if k not in ("tool", "seed")}, thumb=thumbs[i] if i < len(thumbs) else None)
        for p in prev:
            edges.append([p, nid])
        prev = [nid]
    end = add("final:" + str(rec.get("piece") or rec.get("kind") or "piece"), "producer", str(rec.get("kind") or "piece"),
              seed=rec.get("seed"), params={"size": rec["size"]} if rec.get("size") else {})
    for p in prev:
        edges.append([p, end])
    d = {"version": 1, "nodes": nodes, "edges": edges}
    for n in d["nodes"]:  # same last pass as colophon._clean_dag
        if P.banned_hits(n["label"]):
            n["label"] = n["kind"]
        n["params"] = {k: v for k, v in n["params"].items() if not P.banned_hits(k + json.dumps(v))}
        if n.get("thumb"):
            n["thumb"] = Path(n["thumb"]).name if not P.banned_hits(Path(n["thumb"]).name) else None
    for keep in (8, 4, 0):
        if len(json.dumps(d, separators=(",", ":"))) <= DAG_MAX_BYTES:
            break
        for n in d["nodes"]:
            n["params"] = dict(list(n["params"].items())[:keep])
    return d


def _chunk(t, d):
    return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)


def _chunks(b):
    i = 8
    while i + 8 <= len(b):
        ln = struct.unpack(">I", b[i:i + 4])[0]
        yield b[i + 4:i + 8], i, i + 12 + ln
        i += 12 + ln


def embed_dag(png, d):
    """Add/replace the compressed iTXt DAG chunk before IEND (byte-compatible with colophon.embed_dag)."""
    text = json.dumps(d, separators=(",", ":"), ensure_ascii=True)
    if P.banned_hits(text):
        raise ValueError("banned wording in DAG: %s" % P.banned_hits(text))
    b = Path(png).read_bytes()
    if b[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    new = _chunk(b"iTXt", DAG_KEYWORD + b"\0" + b"\x01\x00" + b"\0" + b"\0" + zlib.compress(text.encode("utf-8"), 9))
    out, done = b[:8], False
    for t, s, e in _chunks(b):
        if t == b"iTXt" and b[s + 8:e - 4].startswith(DAG_KEYWORD + b"\0"):
            continue
        if t == b"IEND":
            out += new
            done = True
        out += b[s:e]
    if not done:
        raise ValueError("PNG has no IEND")
    tmp = str(png) + ".dag-tmp"
    Path(tmp).write_bytes(out)
    Path(tmp).replace(png)
    return True


def read_dag(png):
    b = Path(png).read_bytes()
    for t, s, e in _chunks(b):
        if t == b"iTXt" and b[s + 8:e - 4].startswith(DAG_KEYWORD + b"\0"):
            rest = b[s + 8:e - 4][len(DAG_KEYWORD) + 1:]
            flag, rest = rest[0], rest[2:]
            rest = rest.split(b"\0", 1)[1].split(b"\0", 1)[1]
            return json.loads((zlib.decompress(rest) if flag else rest).decode("utf-8"))
    return None


# ---------------------------------------------------------------- stamping
def sidecar(path):
    return Path(str(path) + ".provenance.json")


def stamp(paths, rec, dag_thumbs=None, log=None):
    """Embed `rec` into every PNG/GIF/MP4 in `paths` (+ the DAG into PNGs); other files get a JSON sidecar.
    Returns the number of files stamped. Never raises."""
    say = log or (lambda m: print(m, file=sys.stderr))
    n = 0
    clean = P.scrub(dict(rec))
    for p in [paths] if isinstance(paths, (str, Path)) else list(paths):
        try:
            p = Path(p)
            if not p.exists():
                continue
            if p.suffix.lower() in EMBEDDABLE:
                if not P.embed(str(p), clean, log=say):
                    continue
                if p.suffix.lower() == ".png":
                    embed_dag(p, dag(clean, dag_thumbs))
            else:
                sidecar(p).write_text(json.dumps(clean, indent=1) + "\n", encoding="utf-8")
            n += 1
        except Exception as e:
            say("provenance: could not stamp %s: %s" % (p, e))
    return n


def live_record(rec, kind="live"):
    """Record for a live recipe (*.live.json): the ROM's art lineage, the starting settings, then each live change."""
    conv, srcs = rom_lineage((rec.get("rom") or {}).get("path") or "")
    ini = rec.get("initial") or {}
    steps = [{"tool": c} for c in conv]
    steps.append(dict(tool="live %s/%s x%s" % (ini.get("engine", "?"), ini.get("domain", "?"), ini.get("intensity", "?")),
                      **{k: ini[k] for k in ("engine", "domain", "intensity", "seed", "every") if k in ini}))
    for e in (rec.get("events") or [])[:40]:
        if isinstance(e, dict) and e.get("name"):
            steps.append({"tool": "live %s" % e["name"], "frame": e.get("frame")})
    return record(kind, steps, seed=ini.get("seed"), sources=srcs or [(rec.get("rom") or {}).get("name")],
                  params={"frames": rec.get("frames")}, recipe={"rom": (rec.get("rom") or {}).get("name"),
                                                                 "rom_sha1": (rec.get("rom") or {}).get("sha1")})


def stamp_recipe(recipe_path, rec, kind=None, outputs=(), **kw):
    """Record for a recipe -> sidecar beside the recipe file + embedded in/sidecar beside each output."""
    try:
        r = live_record(rec) if rec.get("romrot_live") else for_recipe(rec, kind=kind, **kw)
    except Exception as e:
        print("provenance: no record for %s: %s" % (recipe_path, e), file=sys.stderr)
        return None
    stamp([recipe_path] + list(outputs), r)
    return r
