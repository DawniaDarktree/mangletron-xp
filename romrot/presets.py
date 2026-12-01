"""Preset library: named starting points in presets/<console>/<slug>.json.

A preset is a `romrot hunt` candidate with a name and a plain description: the static layers (ROM byte damage), the
live layers (RAM/VRAM/... corruption while it plays) and the ROM it was made on (sha1 + path, relative to the repo
when it lives in it). On that ROM it replays bit-identically (`frames_sha1`, rewind/backoff events included). On another
ROM of the same console the live layers carry over as-is and the static layers are re-aimed at the same zone (chr/prg,
bank0/banked, frames/player) of the new ROM; events are dropped there (they were rewinds measured on the first ROM).
Every value stays dialable: a preset is plain JSON, edit any intensity / rate / engine and render again."""
import json
import random
import tempfile
from pathlib import Path

from .corrupt import sha1
from . import hunt as H
from .runtime import resource_root

PRESET_VERSION = 1
ROOT = resource_root()
PRESET_DIR = ROOT / "presets"
CONSOLES = ("nes", "gbc", "gba", "md", "psx", "syn") # append only: added md, psx and syn (GBA synesthesia carts)
LOOKS = ("subtle", "melty", "shattered", "rhythmic", "chaos")
ZONE_ALIASES = {"chr": "bank0", "bank0": "chr", "frames": "all", "player": "all"}  # CHR-ROM vs CHR-RAM art ROMs, GBA


def rel_path(p):
    p = Path(p).resolve()
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def rom_path(preset):
    p = Path(preset["made_on"]["path"])
    return p if p.is_absolute() else ROOT / p


def from_candidate(cand, slug, name, description, look, suits, why=""):
    """Wrap a hunt candidate (already rendered, with frames_sha1 + events) as a curated preset."""
    rom = cand["rom"]
    if look not in LOOKS:
        raise ValueError("look must be one of %s" % ", ".join(LOOKS))
    return {"romrot_preset": PRESET_VERSION, "origin": "curated", "slug": slug, "name": name, "description": description,
            "look": look, "console": rom["kind"], "suits": list(suits),
            "made_on": {"name": rom["name"], "sha1": rom["sha1"], "size": rom["size"], "path": rel_path(rom["path"])},
            "recipe": {k: cand.get(k) for k in ("seed", "warm", "frames", "static", "live", "events") if cand.get(k) is not None},
            "frames_sha1": cand["frames_sha1"], "static_sha1": cand.get("static_sha1"), "metrics": cand.get("metrics", {}),
            "source": cand.get("source") or cand.get("recipe_text") or H.describe(cand), "why": why}


def load(p):
    """A preset by path or slug (searched under presets/*/)."""
    p = Path(p)
    if not p.exists():
        hits = sorted(PRESET_DIR.glob("*/%s.json" % p.stem))
        if not hits:
            named = find(str(p))  # a display name ("Velvet Room") works too
            if named:
                return named
            raise FileNotFoundError("no preset called %r (try `romrot presets list`)" % str(p))
        p = hits[0]
    return json.loads(p.read_text(encoding="utf-8"))


def all_presets(d=PRESET_DIR):
    return [(p, json.loads(p.read_text(encoding="utf-8"))) for p in sorted(Path(d).glob("*/*.json"))]


def static_layers(preset, data, kind, rom=None):
    """The preset's static layers for this ROM: as recorded on the ROM it was made on, else re-aimed at the same zone."""
    same = sha1(data) == preset["made_on"]["sha1"]
    zones = None if same else H.static_zones(data, kind, rom)
    out = []
    for L in preset["recipe"].get("static", []):
        L = dict(L)
        if zones is not None:
            z = L.get("zone_name", "all")
            lo, hi = zones.get(z) or zones.get(ZONE_ALIASES.get(z, "all")) or next(iter(zones.values()))
            L.update(start=lo, end=hi)
        out.append(L)
    return out


def to_candidate(preset, rom=None):
    """The hunt candidate that plays this preset on `rom` (default: the ROM it was made on)."""
    rom = Path(rom) if rom else rom_path(preset)
    data = rom.read_bytes()
    kind = H.kind_of(rom)
    if kind != preset["console"]:
        raise ValueError("%s is a %s preset; %s is %s" % (preset["slug"], preset["console"], rom.name, kind))
    r = preset["recipe"]
    c = H.base_cand(rom, data, kind, r.get("seed", 1))
    same = sha1(data) == preset["made_on"]["sha1"]
    c["static"] = static_layers(preset, data, kind, rom)
    if r.get("live"):
        c["live"] = json.loads(json.dumps(r["live"]))
    c["events"] = [list(e) for e in r.get("events", [])] if same else []
    c["frames_sha1"] = preset["frames_sha1"] if same else None
    return c


def render(preset, rom=None, mp4=None, stills=None, work=None):
    """Play a preset in a fresh process. Returns the info dict (frames_sha1, ...); writes an MP4 / stills if asked."""
    cand = to_candidate(preset, rom)
    opts = {}
    if mp4:
        opts["mp4"] = str(mp4)
    if stills:
        Path(stills).mkdir(parents=True, exist_ok=True)
        opts["stills"] = str(stills)
    with tempfile.TemporaryDirectory(prefix="romrot-preset-", dir=work) as td:
        _, info = H.run_worker(cand, td, "preset-" + preset["slug"], opts or None, timeout=600)
    if info is None:
        raise RuntimeError("preset %s did not play on %s" % (preset["slug"], cand["rom"]["name"]))
    info["identical"] = cand["frames_sha1"] is not None and info["frames_sha1"] == cand["frames_sha1"]
    return info


# -- everywhere ----------------------------------------------------------------------------------------
FAV_WEIGHT = 5  # a favourite is this many times likelier than an ordinary preset in a random pick


def read_names(path):
    """One name per line (slug or display name); blank lines and # comments ignored."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln.split("#")[0].strip() for ln in lines if ln.split("#")[0].strip()]


def find(name, presets=None):
    """A preset dict by slug or display name (case-insensitive); None if unknown."""
    key = name.strip().lower()
    for _, x in (presets if presets is not None else all_presets()):
        if key in (x["slug"].lower(), x["name"].lower()):
            return x
    return None


def lists(d=PRESET_DIR, presets=None):
    """(favourite slugs, rejected slugs) from presets/FAVOURITES.txt and REJECTED.txt. Unknown names are ignored;
    a name in both lists counts as rejected."""
    presets = presets if presets is not None else all_presets(d)
    slugs = lambda f: {x["slug"] for x in (find(n, presets) for n in read_names(Path(d) / f)) if x}
    rej = slugs("REJECTED.txt") | {n.lower() for n in read_names(Path(d) / "REJECTED.txt")}  # raw names too: keeps a not-yet-merged hunt find out
    return slugs("FAVOURITES.txt") - rej, rej


def weight(slug, favs, rejs):
    return 0 if slug in rejs else (FAV_WEIGHT if slug in favs else 1)


def pick(rng, pool, favs=(), rejs=(), k=1):
    """k distinct presets from pool (dicts), favourites likelier, rejects never. Raises ValueError when nothing is left."""
    pool = [x for x in pool if weight(x["slug"], favs, rejs) > 0]
    if not pool:
        raise ValueError("no presets left to pick from (all rejected or none for this console)")
    out = []
    for _ in range(min(k, len(pool))):
        x = rng.choices(pool, [weight(y["slug"], favs, rejs) for y in pool])[0]
        out.append(x)
        pool = [y for y in pool if y is not x]
    return out


def resolve(spec, console=None, d=PRESET_DIR, log=None):
    """Presets for a spec: 'all' | 'favourites' | 'name,name' (slugs or names). all/favourites skip rejects; naming a
    preset yourself always works. console limits the result. An empty favourites list falls back to all."""
    items = all_presets(d)
    favs, rejs = lists(d, items)
    pool = [x for _, x in items if console is None or x["console"] == console]
    s = (spec or "all").strip().lower()
    if s == "all":
        return [x for x in pool if x["slug"] not in rejs]
    if s in ("favourites", "favorites"):
        got = [x for x in pool if x["slug"] in favs]
        if not got and log:
            log("presets/FAVOURITES.txt has no %s favourites; using all presets" % (console or "matching"))
        return got or [x for x in pool if x["slug"] not in rejs]
    out = []
    for n in spec.split(","):
        x = find(n, items)
        if not x:
            raise ValueError("no preset called %r (try `romrot presets list`)" % n.strip())
        if console is None or x["console"] == console:
            out.append(x)
    return out


def materialize(preset, rom, dest):
    """Write `rom` with the preset's static layers applied to `dest` (a copy when it has none). Returns the layers."""
    rom = Path(rom)
    data = rom.read_bytes()
    kind = H.kind_of(rom)
    if kind != preset["console"]:
        raise ValueError("%s is a %s preset; %s is %s" % (preset["slug"], preset["console"], rom.name, kind))
    layers = static_layers(preset, data, kind, rom)
    Path(dest).write_bytes(bytes(H.build_static(data, layers)) if layers else data)
    return layers


LIVE_KEYS = ("engine", "mode", "domain", "every", "intensity", "radius", "step", "length", "stride", "offset", "bitmask")


def live_plan(preset, frames=None):
    """(settings, events, start_at, seed) that play the preset's live layers through `romrot live`: layer 0 as the
    starting settings, later layers (and the loop back to layer 0) as timed `key=value` events every `swap` frames.
    Frame numbers count from the start of the session, after the preset's warm-up frames."""
    r = preset["recipe"]
    live = r.get("live") or {}
    layers = live.get("layers") or []
    off = int(r.get("warm", 0))  # clean frames the preset plays first (slideshows need to get past their boot)
    start = int(live.get("start_at", H.LIVE_START)) + off
    seed = int(r.get("seed", 1))
    if not layers:
        return {}, [], None, seed
    settings = {k: layers[0][k] for k in LIVE_KEYS if k in layers[0]}
    events = []
    if len(layers) > 1:
        swap = int(live.get("swap", 30))
        end = frames if frames is not None else start + swap * len(layers) * 4
        j = 1
        while start + j * swap < end:
            L = layers[j % len(layers)]
            events += [(start + j * swap, "%s=%s" % (k, L[k])) for k in LIVE_KEYS if k in L]
            j += 1
    return settings, events, start, seed


# -- hunt --refresh: merge new finds, never touching what is there -----------------------------------------------
def refresh(pool, d=PRESET_DIR, log=print):
    """Merge the alive, bit-identical candidates of a hunt pool (its index.json + cNNN/recipe.json) into the library as
    `hunted` presets. Existing preset files are never rewritten or renamed; a find already in the library (same frame
    hash) or on REJECTED.txt is skipped. New slugs are `hunt-<console>-<hash6>`, stable across runs, and are meant to be
    renamed by a person later. Returns the slugs added."""
    pool = Path(pool)
    idx = json.loads((pool / "index.json").read_text(encoding="utf-8"))
    have = {x["frames_sha1"] for _, x in all_presets(d)}
    _, rejs = lists(d)
    added = []
    for c in idx["candidates"]:
        if not c.get("rerender_identical"):
            continue
        cand = json.loads((pool / c["recipe"]).read_text(encoding="utf-8"))
        fs = cand.get("frames_sha1")
        kind = cand["rom"]["kind"]
        slug = "hunt-%s-%s" % (kind, (fs or "")[:6])
        if not fs or fs in have or slug in rejs:
            continue
        x = from_candidate(cand, slug, "Hunt %s %s" % (kind.upper(), fs[:6]),
                           "Found by the hunter: %s." % H.describe(cand), "chaos", ["%s-game" % kind], "")
        x["origin"] = "hunted"
        out = Path(d) / kind / (slug + ".json")
        if out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(x, indent=1) + "\n", encoding="utf-8")
        have.add(fs)
        added.append(slug)
        log("added %s (%s)" % (slug, H.describe(cand)))
    return added
