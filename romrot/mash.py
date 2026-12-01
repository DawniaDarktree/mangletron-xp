"""`romrot mash`: mash-ups across glitched ROMs (RTC Glitch Harvester style).

Three modes, all seeded and written as an ordinary static recipe (so `romrot replay` rebuilds the output
byte-identically) plus a `mash` block that records the inputs, parents and settings so `romrot mash replay`
can re-derive the whole mash from scratch and check it lands on the same bytes.

- layers: stack the blast layers of several stashes / recipes / harvested pieces onto one ROM. Order is the
  command-line order; every layer carries `"on": true|false`, and `romrot mash toggle` flips one and rebuilds.
- graft:  transplant byte ranges from (glitched) ROM A into ROM B, zone to zone (NES chr -> chr, GBA frames ->
  frames, cross-console by role: graphics / code). Headers are never written and checksums are fixed after.
- breed:  crossover (one-point by address, or uniform) of two parents' blast units plus seeded mutation, applied
  to one parent's ROM. The parents' own layers are copied into the recipe.

An input ("source") is a ROM file, a static recipe (*.recipe.json), a live recipe (*.live.json: its ROM layer),
a `romrot stockpile` stash folder (recipe.json) or a Workbench harvest piece folder (recipe.live.json).
Blast units from a different ROM are mapped by zone: same offset inside the matching zone, wrapped to its size.
"""
import json
import random
from pathlib import Path

from .corrupt import RECIPE_VERSION, find_rom, make_recipe, recipe_path_for, run_layers, save_recipe, sha1
from .formats import detect

MASH_VERSION = 1
MODES = ("layers", "graft", "breed")
CROSSES = ("onepoint", "uniform")
ROLE = {"chr": "gfx", "frames": "gfx", "banked": "gfx", "prg": "code", "bank0": "code", "player": "code"}


# ----------------------------------------------------------------- sources
def load_source(ref):
    """-> dict(ref, name, rom (Path), data (clean bytes), layers, glitched (bytes))."""
    p = Path(ref)
    name = p.name
    if p.is_dir():
        meta = p / "meta.json"
        if meta.exists():
            name = "%s/%s" % (p.parent.name, p.name) if p.name.startswith("piece-") else p.name
        cand = [p / "recipe.json", p / "recipe.live.json"] + sorted(p.glob("*.recipe.json")) + sorted(p.glob("*.live.json"))
        p = next((c for c in cand if c.exists()), None)
        if p is None:
            raise FileNotFoundError("%s has no recipe.json / recipe.live.json" % ref)
    if p.suffix == ".json":
        rec = json.loads(p.read_text(encoding="utf-8"))
        if rec.get("romrot_live"):
            lay = rec.get("rom_layer")
            if lay:
                rom = find_rom(lay, p)
                layers = lay["layers"]
            else:  # a live piece that only glitched RAM: its ROM is clean (still good as a graft donor / target)
                rom = find_rom({"rom": rec["rom"]}, p)
                layers = []
        elif rec.get("romrot_recipe") == RECIPE_VERSION:
            rom, layers = find_rom(rec, p), rec["layers"]
        else:
            raise ValueError("%s is not a romrot recipe" % p)
    else:
        rom, layers = p, []
    data = Path(rom).read_bytes()
    return {"ref": str(Path(ref).resolve()), "name": name, "rom": Path(rom).resolve(), "data": data,
            "layers": layers, "glitched": bytes(run_layers(data, layers))}


def _src_record(s):
    return {"ref": s["ref"], "name": s["name"], "rom": str(s["rom"]), "rom_sha1": sha1(s["data"]),
            "layers": s["layers"], "glitched_sha1": sha1(s["glitched"])}


def _source_from_record(r):
    """Rebuild a source from a mash recipe's own record (ROM found by path + sha1; layers from the recipe)."""
    rom = find_rom({"rom": {"path": r["rom"], "name": Path(r["rom"]).name, "sha1": r["rom_sha1"]}}, r["rom"])
    data = rom.read_bytes()
    return {"ref": r["ref"], "name": r["name"], "rom": rom, "data": data, "layers": r["layers"],
            "glitched": bytes(run_layers(data, r["layers"]))}


# ----------------------------------------------------------------- zone mapping
def zone_of(fmt, addr):
    """Smallest named zone containing addr ('all' only when nothing finer fits)."""
    hits = [(e - s, n) for n, (s, e) in fmt.zones.items() if n != "all" and s <= addr < e]
    return min(hits)[1] if hits else "all"


def match_zone(src_fmt, zone, dst_fmt):
    """The destination zone for a source zone: same name, else same role, else 'all'."""
    z = dst_fmt.zones
    if zone in z and z[zone][1] > z[zone][0]:
        return zone
    for n in sorted(z):
        if ROLE.get(n) and ROLE.get(n) == ROLE.get(zone) and z[n][1] > z[n][0]:
            return n
    return "all"


def _safe(fmt, a, n):
    """Clip a write [a, a+n) to the file and out of protected ranges; -> (a, n) or None."""
    if a < 0 or a >= fmt.size:
        return None
    n = min(n, fmt.size - a)
    for ps, pe in fmt.protected:
        if a < pe and a + n > ps:
            if a >= ps:  # starts inside: move past the header
                n -= pe - a
                a = pe
            else:
                n = ps - a
    return (a, n) if n > 0 else None


def map_units(units, src_data, dst_data):
    """Move units from one ROM's address space to another's by zone. Same ROM -> unchanged."""
    if sha1(src_data) == sha1(dst_data):
        return [dict(u) for u in units]
    sf, df = detect(src_data), detect(dst_data)
    out = []
    for u in units:
        d = bytes.fromhex(u["data"])
        z = zone_of(sf, u["addr"])
        zs, _ = sf.zones[z]
        ds, de = df.zones[match_zone(sf, z, df)]
        if de <= ds:
            continue
        a = ds + (u["addr"] - zs) % (de - ds)
        n = min(len(d), de - a)
        cl = _safe(df, a, n)
        if cl:
            out.append({"addr": cl[0], "data": d[cl[0] - a:cl[0] - a + cl[1]].hex()})
    return out


def flat(layers):
    return [dict(u) for L in layers for u in L["units"]]


# ----------------------------------------------------------------- the three modes
def _finish(target, layers, spec, sources):
    res = run_layers(target["data"], layers)
    rec = make_recipe(target["rom"], target["data"], layers, res)
    rec["mash"] = dict(spec, version=MASH_VERSION, sources=[_src_record(s) for s in sources])
    return res, rec


def mash_layers(onto, sources, off=()):
    """Stack: onto's own layers first, then every source's layers (mapped onto onto's ROM), in order.
    off = 1-based layer numbers (in the output's layer list) to switch off."""
    layers = []
    for i, s in enumerate([onto] + list(sources)):
        units = map_units(flat(s["layers"]), s["data"], onto["data"])
        if not units and i == 0:
            continue
        layers.append({"engine": "mash:layer", "from": s["name"], "zone": "all", "units": units, "on": True})
    for k in off:
        if not 1 <= k <= len(layers):
            raise ValueError("no layer %d (have %d)" % (k, len(layers)))
        layers[k - 1]["on"] = False
    spec = {"mode": "layers", "onto": 0, "off": sorted(off)}
    return _finish(onto, layers, spec, [onto] + list(sources))


def mash_graft(donor, into, zone="chr", seed=1, pieces=0, chunk=256, src_start=None, length=None, dst_start=None):
    """Graft bytes of donor's glitched image into `into`. Whole zone (default), one explicit range, or `pieces`
    seeded random chunks of `chunk` bytes. into's own layers stay underneath."""
    sf, df = detect(donor["glitched"]), detect(into["data"])
    szone = zone if zone in sf.zones else "all"
    ss, se = sf.zone(szone)
    dzone = match_zone(sf, szone, df)
    ds, de = df.zone(dzone)
    rng = random.Random(seed)
    grabs = []  # (src_addr, dst_addr, n)
    if pieces:
        n = max(1, min(chunk, se - ss, de - ds))
        for _ in range(pieces):
            grabs.append((rng.randrange(ss, se - n + 1), rng.randrange(ds, de - n + 1), n))
    else:
        a = ss + (src_start or 0)
        b = ds + (dst_start if dst_start is not None else (src_start or 0))
        n = length if length else min(se - ss, de - ds)
        n = min(n, se - a, de - b)
        if n <= 0:
            raise ValueError("graft range is empty")
        grabs.append((a, b, n))
    units = []
    for a, b, n in grabs:
        cl = _safe(df, b, n)
        if cl:
            off = cl[0] - b
            units.append({"addr": cl[0], "data": donor["glitched"][a + off:a + off + cl[1]].hex()})
    layers = [dict(L, on=L.get("on", True)) for L in into["layers"]]
    layers.append({"engine": "mash:graft", "from": donor["name"], "zone": dzone, "src_zone": szone, "units": units, "on": True})
    spec = {"mode": "graft", "donor": 0, "into": 1, "zone": zone, "seed": seed, "pieces": pieces, "chunk": chunk,
            "src_start": src_start, "length": length, "dst_start": dst_start}
    return _finish(into, layers, spec, [donor, into])


def _mutate(rng, u, fmt):
    d = bytearray.fromhex(u["data"])
    a = u["addr"]
    roll = rng.random()
    if roll < 0.5:  # flip bits in one byte
        i = rng.randrange(len(d))
        d[i] ^= rng.randrange(1, 256)
    elif roll < 0.8:  # nudge the address by whole tiles inside its zone
        zs, ze = fmt.zones[zone_of(fmt, a)]
        a = zs + (a - zs + rng.choice((-1, 1)) * 16 * rng.randint(1, 8)) % max(1, ze - zs)
    else:  # rotate the run
        k = rng.randrange(len(d)) if len(d) > 1 else 0
        d = d[k:] + d[:k]
    cl = _safe(fmt, a, len(d))
    return None if not cl else {"addr": cl[0], "data": bytes(d[cl[0] - a:cl[0] - a + cl[1]]).hex(), "mutated": True}


def mash_breed(a, b, onto=0, seed=1, cross="onepoint", mutate=0.1):
    """Child of parents a and b on parent `onto`'s ROM (0 = a, 1 = b)."""
    if cross not in CROSSES:
        raise ValueError("cross must be one of %s" % ", ".join(CROSSES))
    tgt = (a, b)[onto]
    fmt = detect(tgt["data"])
    ua = map_units(flat(a["layers"]), a["data"], tgt["data"])
    ub = map_units(flat(b["layers"]), b["data"], tgt["data"])
    if not ua and not ub:
        raise ValueError("neither parent changed any ROM bytes (nothing to breed)")
    rng = random.Random(seed)
    for u in ua:
        u["parent"] = "a"
    for u in ub:
        u["parent"] = "b"
    if cross == "onepoint":
        addrs = sorted({u["addr"] for u in ua + ub})  # cut inside the blasts, so the child really mixes both
        cut = addrs[rng.randrange(1, len(addrs))] if len(addrs) > 1 else addrs[0]
        first, second = (ua, ub) if rng.random() < 0.5 else (ub, ua)
        child = [u for u in first if u["addr"] < cut] + [u for u in second if u["addr"] >= cut]
    else:
        child = [u for u in ua + ub if rng.random() < 0.5]
        cut = None
    out = []
    for u in sorted(child, key=lambda u: (u["addr"], u["parent"])):
        if rng.random() < mutate:
            m = _mutate(rng, u, fmt)
            if m:
                out.append(dict(m, parent=u["parent"]))
            continue
        out.append(u)
    layers = [{"engine": "mash:breed", "from": "%s x %s" % (a["name"], b["name"]), "zone": "all", "units": out, "on": True}]
    spec = {"mode": "breed", "parents": [0, 1], "onto": onto, "seed": seed, "cross": cross, "mutate": mutate, "cut": cut,
            "from_a": sum(1 for u in out if u["parent"] == "a"), "from_b": sum(1 for u in out if u["parent"] == "b"),
            "mutated": sum(1 for u in out if u.get("mutated"))}
    return _finish(tgt, layers, spec, [a, b])


# ----------------------------------------------------------------- replay / toggle / write
def rebuild(rec):
    """Re-derive a mash from its own `mash` block (inputs re-read from disk). -> (bytes, recipe)."""
    m = rec["mash"]
    src = [_source_from_record(r) for r in m["sources"]]
    if m["mode"] == "layers":
        return mash_layers(src[0], src[1:], m.get("off", ()))
    if m["mode"] == "graft":
        return mash_graft(src[m["donor"]], src[m["into"]], m["zone"], m["seed"], m["pieces"], m["chunk"],
                          m["src_start"], m["length"], m["dst_start"])
    if m["mode"] == "breed":
        return mash_breed(src[0], src[1], m["onto"], m["seed"], m["cross"], m["mutate"])
    raise ValueError("unknown mash mode %r" % m["mode"])


def toggle(rec, n):
    """Flip layer n (1-based) on/off and rebuild from the recorded ROM. -> (bytes, recipe)."""
    if not 1 <= n <= len(rec["layers"]):
        raise ValueError("no layer %d (have %d)" % (n, len(rec["layers"])))
    L = rec["layers"][n - 1]
    L["on"] = not L.get("on", True)
    if "mash" in rec and rec["mash"].get("mode") == "layers":
        rec["mash"]["off"] = [i + 1 for i, x in enumerate(rec["layers"]) if x.get("on", True) is False]
    rom = find_rom(rec, rec["rom"]["path"])
    data = rom.read_bytes()
    res = run_layers(data, rec["layers"])
    rec["output_sha1"] = sha1(res)
    return res, rec


def write(res, rec, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(bytes(res))
    rp = recipe_path_for(out)
    save_recipe(rp, rec)
    return rp


def summary(rec):
    m = rec["mash"]
    on = sum(1 for L in rec["layers"] if L.get("on", True))
    units = sum(len(L["units"]) for L in rec["layers"] if L.get("on", True))
    s = "%s: %d/%d layers on, %d units, onto %s" % (m["mode"], on, len(rec["layers"]), units, rec["rom"]["name"])
    if m["mode"] == "breed":
        s += " (from A %d, from B %d, mutated %d)" % (m["from_a"], m["from_b"], m["mutated"])
    return s
