"""`romrot hunt`: the candidate machine ( part 1). No ML, no LLM, fully seeded.

For each ROM it plays the clean game once (the reference), then for many engine x domain pairs (static ROM zones and
live RAM/VRAM/ROM/... domains) it bisects intensity on a log2 scale toward the edge where the picture is clearly
glitched but still alive, judged with the gallery scoring plus the break detector:
  none   = no visible change (or the damage hardly ever shows),
  alive  = visibly different, still related to the clean frames, not black / flat / frozen / crashed,
  broke  = the break detector fired, or the picture went blank / flat / unrelated.
Every alive probe is kept (a wide pool for a curator), plus one neighbour sampled just under each edge. Live probes
use the rewind ring: when the detector fires, the session rewinds to before the break and backs off (intensity
halved); those two events go into the candidate's JSON so a replay needs no detector. Then COMBOS: 2-4 layer stacks
of alive singles across domains (static + live mixes, live+live alternating every `swap` frames), backed off once
if they break. Each candidate is a self-contained JSON (`romrot_hunt`), re-rendered in a fresh process for its MP4
and stills, and its frame hash must match the one measured during the hunt.

Each probe runs in its own subprocess (the libretro host supports one core per process); probes are independent,
seeded from (ROM sha1, pair, step), so results do not depend on scheduling."""
import hashlib
import itertools
import math
import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from .corrupt import ENGINES, corrupt, sha1
from .formats import detect
from .gallery import COVERAGE_MIN, contact_sheet, score, sig_dist, signature

HUNT_VERSION = 1
FRAMES = 240                  # 4 s at 60 fps (what the MP4 shows)
SAMPLE = [24 * k + 23 for k in range(10)]  # 10 judged moments; gallery.signature uses indices 2, 5, 8
STILLS = [40, 120, 200]
LIVE_START = 20               # live corruption starts this many frames into the clip
GBC_OPTIONS = {"sameboy_color_correction_mode": "off"}
STATIC_ENGINES = ["nightmare", "hellgenie", "distortion", "freeze", "pipe", "vector", "cluster", "lerp", "smash", "shift",
                  "tileflip", "swap", "pointer_swizzle"]
LIVE_ENGINES = ["hellgenie", "nightmare", "freeze", "pipe", "distortion", "smash", "cluster", "shift", "pointer_swizzle"]
LIVE_DOMAINS = ["ram", "vram", "nametable", "palette", "oam", "ewram", "hram", "rom", "chr", "ppu_regs"]
STATIC_MAX, LIVE_MAX = 12, 9  # log2 of the largest intensity tried on small zones (4096 static units, 512 per live blast)


def top_level(pair, zones, live_sizes=None):
    """log2 intensity ceiling, growing with the zone: a 2-9 MB video ROM needs ~100k units before damage shows."""
    if pair[0] == "static":
        lo, hi = zones[pair[1]]
        return int(min(17, max(STATIC_MAX, math.log2(max(1, (hi - lo) // 16)))))
    size = (live_sizes or {}).get(pair[1], 0)
    return int(min(12, max(LIVE_MAX, math.log2(max(1, size // 512)))))
MIN_DIFF, MAX_DIFF = 2.0, 75.0  # mean pixel change: below = no visible change, above = unrelated to the clean frames


def kind_of(path):
    """nes | gbc | gba | md | psx | syn (a GBA synesthesia cart: its map file says so) | raw.."""
    s = Path(path).suffix.lower()
    k = {".nes": "nes", ".gb": "gbc", ".gbc": "gbc", ".gba": "gba", ".gen": "md", ".md": "md", ".exe": "psx"}.get(s, "raw")
    if k == "gba":
        try:
            if json.loads(Path(str(path) + ".map.json").read_text(encoding="utf-8")).get("kind") == "synesthesia":
                return "syn"
        except (OSError, ValueError, AttributeError):
            pass
    return k


# carts whose parts have names (romrot/hood.py regions). The hunt aims one static zone at each named part.
REGION_KINDS = {"md": ("palette", "tiles", "map", "hscroll", "vscroll", "regs"),
                "psx": ("frames", "verts", "faces", "order", "xy", "texture", "lens"),
                "syn": ("samples", "palette", "header")}
LIVE_EXTRA = {"md": ["state:vram", "state:palette", "state:vscroll"], "psx": ["state:vram", "state:gpu"]}


def region_zones(rom, kind):
    """name -> (lo, hi): the biggest byte range of each named region of the cart (per-region hunt zones)."""
    from . import hood
    out = {}
    try:
        regs = hood.regions(rom)
    except (OSError, ValueError):
        return out
    for name in REGION_KINDS.get(kind, ()):
        if name in regs and regs[name]["ranges"]:
            lo, hi = max(regs[name]["ranges"], key=lambda r: r[1] - r[0])
            if hi > lo:
                out[name] = (lo, hi)
    return out


def warm_frames(kind):
    return 200 if kind == "gbc" else 0  # the GB core's boot logo is not part of the art


def static_zones(data, kind, rom=None):
    """name -> (lo, hi): ROM zones worth aiming at, clamped to what the 4 s clip can show for video ROMs.
    md / psx / syn carts: one zone per named region (from the cart's map file, `rom` is its path)."""
    if kind in REGION_KINDS:
        z = region_zones(rom, kind) if rom else {}
        if z:
            return z
    fmt = detect(data)
    z, n = fmt.zones, len(data)
    if kind == "nes":
        out = {}
        if "chr" in z and z["chr"][1] > z["chr"][0]:
            out["chr"] = z["chr"]
            out["prg"] = z["prg"]
        else:  # CHR-RAM art ROM: the first 16 KB bank holds the first images' tiles
            lo, hi = z.get("prg", z["all"])
            out["bank0"] = (lo, min(hi, lo + 16384))
            out["prg"] = (lo, hi)
        return out
    if kind == "gbc":
        return {"bank0": (0x150, min(n, 0x4000)), "banked": (0x4000, min(n, 0x4000 + 60 * 0x4000))}
    if kind == "gba":
        if "frames" in z:
            return {"frames": (0x2100, min(n, 0x2100 + 2_600_000)), "player": z["player"]}
        return {"all": z["all"]}
    return {"all": z["all"]}


def seed_for(*parts):
    return int(hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:8], 16) or 1


# ----------------------------------------------------------------- rendering (runs inside a worker process)
def build_static(data, layers):
    buf = bytearray(data)
    for L in layers:
        buf, _ = corrupt(bytes(buf), zone="all", **{k: v for k, v in L.items() if k != "zone_name"})
    return buf


def render(cand, rom_dir, events=None, backoff=False, keep_all=False):
    """Play a candidate. Returns (frames: list (all if keep_all else SAMPLE moments), info dict).
    backoff: on a detected break in a live session, rewind before it and halve live intensities (max 2 times);
    the events are returned in info so the replay is plain."""
    from .breaks import BreakDetector
    from .live import Live
    src = Path(cand["rom"]["path"])
    data = src.read_bytes()
    if sha1(data) != cand["rom"]["sha1"]:
        raise ValueError("source ROM changed: %s" % src)
    buf = build_static(data, cand.get("static", []))
    rom = Path(rom_dir) / ("cand" + src.suffix)
    rom.write_bytes(buf)
    kind = cand["rom"]["kind"]
    lv = Live(str(rom), seed=cand.get("seed", 1), options=GBC_OPTIONS if kind == "gbc" else None)
    live = cand.get("live") or {}
    layers = [dict(L) for L in live.get("layers", [])]
    swap = int(live.get("swap", 30))
    start = int(live.get("start_at", LIVE_START))
    warm = warm_frames(kind)
    evs = {}
    for i, ev in (events if events is not None else cand.get("events", [])):
        evs.setdefault(int(i), []).append(ev)
    det = BreakDetector(hold=45)
    out, done, backs = [], [], 0
    h = hashlib.sha1()
    try:
        for _ in range(warm):
            lv.frame()
        for i in range(FRAMES):
            for ev in evs.get(i, []):
                k, _, v = ev.partition("=")
                if k == "rewind_to":
                    lv.rewind_to(int(v))
                elif k == "backoff":
                    for L in layers:
                        L["intensity"] = max(1, L["intensity"] // 2)
                    lv.set(**layers[_cur(i, start, swap, len(layers))])
                det.reset(i)
                done.append([i, ev])
            if layers and i >= start:
                j = i - start
                if j == 0:
                    lv.set(**layers[0])
                    lv.start()
                elif len(layers) > 1 and j % swap == 0:
                    lv.set(**layers[(j // swap) % len(layers)])
            v0 = getattr(lv.emu, "video_frames", 0)
            f = lv.frame()
            h.update(f.tobytes())
            if keep_all or i in SAMPLE:
                out.append(f)
            hit = det.update(f, getattr(lv.emu, "video_frames", 0) != v0, True)
            if hit and backoff and layers and backs < 2 and i + 1 < FRAMES:
                backs += 1
                tgt = max(warm, lv.n - 1 - (i - hit[0]) - 30)  # Live's frame numbers, which keep counting
                evs.setdefault(i + 1, []).extend(["rewind_to=%d" % tgt, "backoff"])
    finally:
        lv.close()
    info = {"frames_sha1": h.hexdigest(), "static_sha1": sha1(buf), "broke": list(det.broke) if det.broke else None,
            "events": done, "backoffs": backs, "fps": round(lv.emu.fps) or 60}
    return out, info


def _cur(i, start, swap, n):
    if n <= 1 or i < start:
        return 0
    return ((i - start) // swap) % n


def _worker(args):
    """args: cand.json out.npz [json opts]; opts: backoff, mp4=<path>, stills=<dir>. Prints the info json."""
    cand = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    opts = json.loads(args[2]) if len(args) > 2 else {}
    full = bool(opts.get("mp4") or opts.get("stills"))
    with tempfile.TemporaryDirectory(prefix="romrot-hunt-") as td:
        frames, info = render(cand, td, events=None if not opts.get("backoff") else [], backoff=opts.get("backoff", False),
                              keep_all=full)
    if full:
        from .frames import write_mp4
        if opts.get("mp4"):
            write_mp4(frames, opts["mp4"], fps=info["fps"], scale=3)
        if opts.get("stills"):
            for t in STILLS:
                im = Image.fromarray(frames[t])
                im.resize((im.width * 2, im.height * 2), Image.NEAREST).save(Path(opts["stills"]) / ("f%03d.png" % t))
        frames = [frames[t] for t in SAMPLE]
    np.savez_compressed(args[1], frames=np.stack(frames))
    print(json.dumps(info))


def run_worker(cand, work, tag, opts=None, timeout=300):
    """Run one candidate in a fresh process. Returns (sampled frames, info) or (None, None) if the core died."""
    cj, npz = Path(work) / ("%s.json" % tag), Path(work) / ("%s.npz" % tag)
    cj.write_text(json.dumps(cand), encoding="utf-8")
    cmd = [sys.executable, "-m", "romrot", "_hunt", str(cj), str(npz)] + ([json.dumps(opts)] if opts else [])
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent))
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, None
    try:
        if p.returncode != 0:
            return None, None
        info = json.loads(p.stdout.strip().splitlines()[-1])
        fr = np.load(npz)["frames"]
        return fr, info
    except (ValueError, IndexError, OSError):
        return None, None
    finally:
        for f in (cj, npz):
            try:
                f.unlink()
            except OSError:
                pass


# ----------------------------------------------------------------- judging
def judge(frames, ref, info, kind):
    """-> (verdict none|alive|broke, metrics). frames/ref: (10,H,W,3) at SAMPLE moments."""
    if frames is None:
        return "broke", {"crashed": True}
    if frames.shape != ref.shape:
        return "broke", {"shape": list(frames.shape)}
    s, d = score(frames, ref)
    d = dict(d, score=round(s, 4))
    ref_motion = float(np.mean([np.abs(ref[i + 1].astype(np.float32) - ref[i]).mean() for i in range(len(ref) - 1)]))
    if info and info.get("broke"):
        d["broke"] = info["broke"]
        return "broke", d
    if d["diff"] < MIN_DIFF or d["coverage"] < (COVERAGE_MIN if kind in ("gbc", "gba", "syn") else 0.3):
        return "none", d
    if s <= 0 or d["blank"] >= 0.2 or d["diff"] > MAX_DIFF:
        return "broke", d
    if ref_motion > 1.0 and d["motion"] < 0.25 * ref_motion:  # the clean game moves, this one stopped
        return "broke", d
    d["related"] = round(1 - min(1.0, sig_dist(signature(frames), signature(ref))), 3)
    return "alive", d


# ----------------------------------------------------------------- the hunt
def base_cand(rom, data, kind, seed):
    return {"romrot_hunt": HUNT_VERSION, "rom": {"path": str(Path(rom).resolve()), "name": Path(rom).name,
                                                 "sha1": sha1(data), "size": len(data), "kind": kind},
            "frames": FRAMES, "warm": warm_frames(kind), "seed": seed, "static": [], "events": []}


def static_layer(zone_lohi, engine, intensity, seed, radius, step, zone_name="rom"):
    lo, hi = zone_lohi
    return {"zone_name": zone_name, "engine": engine, "mode": "random", "start": lo, "end": hi, "step": step, "intensity": int(intensity),
            "radius": radius, "seed": seed, "length": 16}


def live_layer(domain, engine, intensity, every, radius, step, stride=None, offset=0, bitmask=None):
    L = {"engine": engine, "domain": domain, "intensity": int(intensity), "every": int(every), "radius": radius,
         "step": step, "mode": "random", "length": 4}
    if stride or bitmask is not None: # only present when actually used, so old candidates stay byte-identical
        L.update(stride=stride, offset=offset, bitmask=bitmask)
    return L


def plan_pairs(kind, zones, live_domains, rom_sha1):
    """All engine x domain pairs, interleaved static/live in a seeded order (so a small budget still mixes both)."""
    st = [("static", z, e) for z in zones for e in STATIC_ENGINES]
    lv = [("live", d, e) for d in live_domains for e in LIVE_ENGINES]
    random.Random(seed_for(rom_sha1, "pairs")).shuffle(st)
    random.Random(seed_for(rom_sha1, "lpairs")).shuffle(lv)
    out = []
    for i in range(max(len(st), len(lv))):
        out += st[i:i + 1] + lv[i:i + 1]
    return out


def make_probe(base, zones, pair, level, rng_parts, radius=None, every=None):
    kind_, dom, eng = pair
    rng = random.Random(seed_for(*rng_parts))
    c = json.loads(json.dumps(base))
    c["seed"] = rng.randrange(1, 1 << 31)
    inten = max(1, int(round(2 ** level)))
    rad = radius or rng.choice(["spread", "spread", "chunk", "burst"])
    step = 1
    if kind_ == "static":
        c["static"] = [static_layer(zones[dom], eng, inten, rng.randrange(1, 1 << 31), rad, step, dom)]
    else:
        c["live"] = {"start_at": LIVE_START, "swap": 30,
                     "layers": [live_layer(dom, eng, inten, every or rng.choice([1, 4, 15, 30]), rad, step)]}
    return c


def describe(c):
    parts = ["%s/%s x%d" % (L["engine"], "%s:%X-%X" % (L.get("zone_name", "rom"), L["start"], L["end"]), L["intensity"])
             for L in c.get("static", [])]
    parts += ["live %s/%s x%d e%d" % (L["engine"], L["domain"], L["intensity"], L["every"]) for L in (c.get("live") or {}).get("layers", [])]
    return " + ".join(parts)


def short_label(c):
    parts = ["%s/%s" % (L["engine"][:5], L.get("zone_name", "rom")) for L in c.get("static", [])]
    parts += ["%s~%s" % (L["engine"][:5], L["domain"]) for L in (c.get("live") or {}).get("layers", [])]
    return "+".join(parts)


class Hunter:
    def __init__(self, work, jobs=6, log=print):
        self.work, self.jobs, self.log = Path(work), jobs, log
        self.n = itertools.count(1)

    def tag(self):
        return "p%06d-%d" % (next(self.n), os.getpid())

    def probe(self, cand, ref, kind, backoff=True):
        live = bool((cand.get("live") or {}).get("layers"))
        fr, info = run_worker(cand, self.work, self.tag(), {"backoff": backoff and live})
        v, m = judge(fr, ref, info, kind)
        if info:
            cand = dict(cand, events=info["events"], frames_sha1=info["frames_sha1"], static_sha1=info["static_sha1"],
                        backoffs=info["backoffs"])
        return v, m, cand, (signature(fr) if fr is not None and v == "alive" else None)

    def search_pair(self, base, zones, pair, ref, kind, rsha):
        """Bisect log2 intensity for the highest alive level; keep every alive probe + one neighbour under the edge."""
        top = top_level(pair, zones, getattr(self, "live_sizes", {}))
        lo, hi = -1, top + 1  # lo: none/alive side, hi: broke side
        found, none_at, broke_at, rad_every = [], None, None, {}
        while hi - lo > 1:
            mid = (lo + hi) // 2
            c = make_probe(base, zones, pair, mid, (rsha, pair, "bisect", mid), **rad_every)
            if not rad_every:
                if pair[0] == "static":
                    rad_every = {"radius": c["static"][0]["radius"]}
                else:
                    L = c["live"]["layers"][0]
                    rad_every = {"radius": L["radius"], "every": L["every"]}
            v, m, c, sig = self.probe(c, ref, kind)
            if v == "broke":
                hi, broke_at = mid, 2 ** mid
            else:
                lo = mid
                if v == "none":
                    none_at = 2 ** mid
                else:
                    found.append((mid, m, c, sig))
        if found:  # sample around the edge: just under it, other radius / rate
            e = max(f[0] for f in found)
            alt = {"radius": random.Random(seed_for(rsha, pair, "nb")).choice(["spread", "chunk", "burst"])}
            if pair[0] == "live":
                alt["every"] = random.Random(seed_for(rsha, pair, "nbe")).choice([2, 8, 20])
            c = make_probe(base, zones, pair, e - 0.5, (rsha, pair, "nb", e), **alt)
            v, m, c, sig = self.probe(c, ref, kind)
            if v == "alive":
                found.append((e - 0.5, m, c, sig))
        out = []
        for lvl, m, c, sig in found:
            c["edge"] = {"pair": list(pair), "intensity": max(1, int(round(2 ** lvl))), "none_below": none_at,
                         "broke_at": broke_at, "searched_max": 2 ** top}
            c["metrics"] = m
            c["type"] = pair[0]
            out.append((c, sig))
        return out

    def combos(self, base, singles, ref, kind, rsha, n):
        """2-4 layer stacks of alive singles from different domains; back off once (intensities halved) if broken."""
        rng = random.Random(seed_for(rsha, "combos"))
        st = [c for c, _ in singles if c["type"] == "static"]
        lv = [c for c, _ in singles if c["type"] == "live"]
        plans = []
        for i in range(n):
            k = rng.choice([2, 2, 3, 3, 4])
            pick = []
            if st and lv and i % 3 != 2:  # mostly static base + live drift
                pick = [rng.choice(st), rng.choice(lv)]
            pool = st + lv
            while len(pick) < k and pool:
                x = rng.choice(pool)
                doms = {(p["edge"]["pair"][0], p["edge"]["pair"][1]) for p in pick}
                if (x["edge"]["pair"][0], x["edge"]["pair"][1]) not in doms or len(pool) < 4:
                    pick.append(x)
                pool = [p for p in pool if p is not x]
            if len(pick) >= 2:
                plans.append((i, pick))

        def one(arg):
            i, pick = arg
            for scale in (0.5, 0.25):
                c = json.loads(json.dumps(base))
                c["seed"] = seed_for(rsha, "combo", i)
                for p in pick:
                    for L in p.get("static", []):
                        c["static"].append(dict(L, intensity=max(1, int(L["intensity"] * scale))))
                    for L in (p.get("live") or {}).get("layers", []):
                        c.setdefault("live", {"start_at": LIVE_START, "swap": 30, "layers": []})
                        c["live"]["layers"].append(dict(L, intensity=max(1, int(L["intensity"] * scale))))
                v, m, c, sig = self.probe(c, ref, kind)
                if v == "alive":
                    c["metrics"], c["type"] = m, "combo"
                    c["edge"] = {"combo_of": [describe(p) for p in pick], "scale": scale}
                    return c, sig
                if v == "none":
                    break
            return None
        with ThreadPoolExecutor(self.jobs) as ex:
            return [r for r in ex.map(one, plans) if r]

    def hunt_rom(self, rom, label, budget, engines=None, domains=None, combos=12):
        rom = Path(rom).resolve()
        data = rom.read_bytes()
        kind = kind_of(rom)
        rsha = sha1(data)
        base = base_cand(rom, data, kind, 1)
        ref, rinfo = run_worker(base, self.work, self.tag())
        if ref is None:
            raise RuntimeError("could not play %s" % rom)
        zones = static_zones(data, kind, rom)
        live_doms = self.live_domains(rom, kind)
        pairs = plan_pairs(kind, zones, live_doms, rsha)
        if engines:
            pairs = [p for p in pairs if p[2] in engines]
        if domains:
            pairs = [p for p in pairs if p[1] in domains or ("static" in domains and p[0] == "static")
                     or ("live" in domains and p[0] == "live")]
        per = 5  # probes per pair: 4 bisection steps + 1 neighbour
        pairs = pairs[:max(1, budget // per)]
        self.log("%s: %d pairs (%s zones, live %s)" % (label, len(pairs), ",".join(zones), ",".join(live_doms)))
        with ThreadPoolExecutor(self.jobs) as ex:
            res = list(ex.map(lambda p: self.search_pair(base, zones, p, ref, kind, rsha), pairs))
        singles = [x for r in res for x in r]
        self.log("%s: %d alive singles" % (label, len(singles)))
        cmb = self.combos(base, singles, ref, kind, rsha, combos) if combos else []
        self.log("%s: %d alive combos" % (label, len(cmb)))
        return {"label": label, "rom": str(rom), "kind": kind, "base": base, "ref": ref, "ref_info": rinfo,
                "singles": singles, "combos": cmb, "zones": {k: list(v) for k, v in zones.items()}}

    def live_domains(self, rom, kind):
        p = subprocess.run([sys.executable, "-m", "romrot", "_hunt", "domains", str(rom)], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=120,
                           env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent)))
        have = json.loads(p.stdout.strip().splitlines()[-1])
        self.live_sizes = have
        return [d for d in LIVE_DOMAINS + LIVE_EXTRA.get(kind, []) if d in have]


def list_domains(rom):
    from .live import Live
    kind = kind_of(rom)
    lv = Live(str(rom), options=GBC_OPTIONS if kind == "gbc" else None)
    for _ in range(3):
        lv.frame()
    print(json.dumps({k: d.size for k, d in sorted(lv.domains.items())}))
    lv.close()


def dedupe(cands, ref_sig, min_dist=0.03):
    """Drop near-identical twins (same look within min_dist) keeping the earlier one; the pool stays wide."""
    kept, sigs = [], [ref_sig]
    for c, sig in cands:
        if sig is not None and min(sig_dist(sig, s) for s in sigs) < min_dist:
            continue
        kept.append(c)
        sigs.append(sig)
    return kept


def write_pool(results, out, work, jobs=6, log=print, name="pool"):
    """Re-render every candidate from its JSON in a fresh process (MP4 + 3 stills), check the frame hash matches the
    hunt, write cNNN/recipe.json, labelled sheets of 24 tiles (original first) and index.json."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    index = {"romrot_hunt_index": HUNT_VERSION, "name": name, "frames": FRAMES, "sample": SAMPLE, "stills": STILLS,
             "roms": [], "candidates": []}
    jobs_list = []
    n = 0
    for r in results:
        ref_sig = signature(r["ref"])
        pool = dedupe(r["singles"], ref_sig) + dedupe(r["combos"], ref_sig)
        od = out / ("%s-original" % r["label"])
        od.mkdir(exist_ok=True)
        jobs_list.append((None, r, od))
        rentry = {"label": r["label"], "rom": r["rom"], "kind": r["kind"], "zones": r["zones"], "original": od.name,
                  "candidates": []}
        for c in pool:
            n += 1
            c = dict(c, id="c%03d" % n, tile=n, label=r["label"], look=short_label(c), recipe_text=describe(c))
            d = out / c["id"]
            d.mkdir(exist_ok=True)
            jobs_list.append((c, r, d))
            rentry["candidates"].append(n)
        index["roms"].append(rentry)

    with ThreadPoolExecutor(jobs) as ex:
        done = list(ex.map(lambda j: render_one(j, work), jobs_list))
    return finish_pool(out, index, done, log)


def render_one(job, work):
    """Render a candidate (or a ROM's original when c is None) from its JSON in a fresh process; retry once (a
    heavily loaded Mac can time a core out). Sets rerender_identical and writes recipe.json."""
    c, r, d = job
    cand = r["base"] if c is None else c
    for attempt in range(2):
        fr, info = run_worker(cand, work, "r%s-%d" % (d.name, attempt), {"mp4": str(d / "clip.mp4"), "stills": str(d)},
                              timeout=600)
        if info is not None:
            break
    if c is None:
        return None
    c["rerender_identical"] = bool(info is not None and info["frames_sha1"] == c.get("frames_sha1"))
    (d / "recipe.json").write_text(json.dumps(c, indent=1) + "\n", encoding="utf-8")
    return c


def reindex(out, work, jobs=6, log=print):
    """Rebuild index.json + sheets from the cNNN/recipe.json files of a pool; candidates not marked identical (or
    missing stills) are re-rendered once more first."""
    out = Path(out)
    cands = sorted((json.loads(p.read_text(encoding="utf-8")) for p in out.glob("c[0-9]*/recipe.json")), key=lambda c: c["tile"])
    redo = [c for c in cands if not c.get("rerender_identical") or not (out / c["id"] / ("f%03d.png" % STILLS[1])).exists()]
    log("reindex: %d candidates, re-rendering %d" % (len(cands), len(redo)))
    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(lambda c: render_one((c, None, out / c["id"]), work), redo))
    roms = []
    for c in cands:
        if not any(r["label"] == c["label"] for r in roms):
            roms.append({"label": c["label"], "rom": c["rom"]["path"], "kind": c["rom"]["kind"], "zones": {},
                         "original": "%s-original" % c["label"], "candidates": []})
        next(r for r in roms if r["label"] == c["label"])["candidates"].append(c["tile"])
    index = {"romrot_hunt_index": HUNT_VERSION, "name": out.name, "frames": FRAMES, "sample": SAMPLE, "stills": STILLS,
             "roms": roms, "candidates": []}
    return finish_pool(out, index, cands, log)


def finish_pool(out, index, done, log):
    """index.json + labelled sheets (original first, 23 tiles each). Candidates that did not re-render identically
    are listed under 'rejected' and left off the sheets."""
    index["rejected"] = [c["id"] for c in done if c is not None and not c.get("rerender_identical")]
    for r in index["roms"]:
        r["candidates"] = [t for t in r["candidates"] if "c%03d" % t not in index["rejected"]]
    for c in done:
        if c is None or not c.get("rerender_identical"):
            continue
        index["candidates"].append(dict({k: c[k] for k in ("id", "tile", "label", "type", "look", "recipe_text", "metrics",
                                                      "edge", "rerender_identical", "frames_sha1", "static_sha1")},
                                   dir=c["id"], recipe="%s/recipe.json" % c["id"], video="%s/clip.mp4" % c["id"],
                                   stills=["%s/f%03d.png" % (c["id"], t) for t in STILLS]))
    by_id = {c["tile"]: c for c in index["candidates"]}
    sheets = []
    for r in index["roms"]:
        tiles = r["candidates"]
        for s in range(0, max(1, len(tiles)), 23):
            chunk = tiles[s:s + 23]
            items = [("00 ORIGINAL %s" % r["label"], out / r["original"] / ("f%03d.png" % STILLS[1]))]
            for t in chunk:
                c = by_id[t]
                items.append(("#%03d %s %s" % (t, c["type"][:5], c["look"][:34]), out / c["dir"] / ("f%03d.png" % STILLS[1])))
            p = out / ("sheet-%s-%02d.png" % (r["label"], s // 23 + 1))
            contact_sheet(items, p, cols=6, tile_w=240)
            sheets.append(p.name)
    index["sheets"] = sheets
    index["totals"] = {"candidates": len(index["candidates"]),
                       "combos": sum(1 for c in index["candidates"] if c["type"] == "combo"),
                       "identical": sum(1 for c in index["candidates"] if c["rerender_identical"]),
                       "by_kind": {k: sum(1 for c in index["candidates"] for r in index["roms"]
                                          if r["label"] == c["label"] and r["kind"] == k) for k in ("nes", "gbc", "gba", "md", "psx", "syn")}}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    log("pool: %s" % index["totals"])
    return index


def mutate(recipe, k, seed=1):
    """K seeded neighbours of a candidate: each layer's intensity x 2^[-1, 1], fresh seeds, sometimes another radius
    or rate."""
    base = json.loads(Path(recipe).read_text(encoding="utf-8")) if not isinstance(recipe, dict) else recipe
    out = []
    for i in range(k):
        rng = random.Random(seed_for(base.get("frames_sha1", ""), "mutate", seed, i))
        c = {key: base[key] for key in ("romrot_hunt", "rom", "frames", "warm") if key in base}
        c.update(seed=rng.randrange(1, 1 << 31), static=[], events=[])
        for L in base.get("static", []):
            c["static"].append(dict(L, intensity=max(1, int(round(L["intensity"] * 2 ** rng.uniform(-1, 1)))),
                                    seed=rng.randrange(1, 1 << 31),
                                    radius=rng.choice([L["radius"]] * 2 + ["spread", "chunk", "burst"])))
        if (base.get("live") or {}).get("layers"):
            c["live"] = dict(base["live"], layers=[dict(L, intensity=max(1, int(round(L["intensity"] * 2 ** rng.uniform(-1, 1)))),
                                                        every=max(1, int(round(L["every"] * 2 ** rng.uniform(-1, 1)))),
                                                        radius=rng.choice([L["radius"]] * 2 + ["spread", "chunk", "burst"]))
                                                   for L in base["live"]["layers"]])
        c["type"] = base.get("type", "static")
        c["edge"] = {"mutated_from": base.get("id") or str(recipe), "k": i}
        out.append(c)
    return out


def hunt(roms, out, budget=160, engines=None, domains=None, combos=12, jobs=6, work=None, log=print, name=None):
    """roms: list of paths (labels from file names) or (label, path)."""
    items = [(r if isinstance(r, tuple) else (Path(r).stem, r)) for r in roms]
    with tempfile.TemporaryDirectory(prefix="romrot-hunt-", dir=work) as td:
        h = Hunter(td, jobs, log)
        results = [h.hunt_rom(p, label, budget, engines, domains, combos) for label, p in items]
        return write_pool(results, out, td, jobs, log, name or Path(out).name)


def hunt_mutants(recipe, k, out, seed=1, jobs=6, work=None, log=print):
    base = json.loads(Path(recipe).read_text(encoding="utf-8"))
    kind = base["rom"]["kind"]
    with tempfile.TemporaryDirectory(prefix="romrot-hunt-", dir=work) as td:
        h = Hunter(td, jobs, log)
        clean = {key: base[key] for key in ("romrot_hunt", "rom", "frames", "warm")}
        clean.update(seed=1, static=[], events=[])
        ref, rinfo = run_worker(clean, td, h.tag())
        with ThreadPoolExecutor(jobs) as ex:
            res = list(ex.map(lambda c: h.probe(c, ref, kind), mutate(base, k, seed)))
        kept = []
        for v, m, c, sig in res:
            c["metrics"], c["verdict"] = m, v
            kept.append((c, sig))
        label = Path(base["rom"]["name"]).stem
        result = {"label": label, "rom": base["rom"]["path"], "kind": kind, "base": clean, "ref": ref, "ref_info": rinfo,
                  "singles": [x for x in kept if x[0]["verdict"] == "alive"], "combos": [], "zones": {}}
        log("mutants: %d/%d alive" % (len(result["singles"]), k))
        return write_pool([result], out, td, jobs, log, "mutants")
