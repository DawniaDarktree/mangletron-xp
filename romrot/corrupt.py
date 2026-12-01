"""RTC-style static ROM corruption engines, recipes, replay and stacking.

Engines are modelled on RTCV (MIT, Redscientistlabs). Every engine produces a
list of resolved byte writes (a "blast layer": [{"addr": int, "data": hex}]),
which is stored in the recipe, so replay never depends on the RNG.
Per-frame RTC engines (hellgenie/freeze/pipe/distortion) are given static,
apply-once meanings here; see ENGINES for each one's description.
"""
import ast
import hashlib
import json
import math
import random
import time
from pathlib import Path

from .formats import detect
from .hood import load_engines, run_user_engine

RECIPE_VERSION = 1
MODES = ("random", "random-tilt", "tilt")
RADII = ("spread", "chunk", "burst")
STEPS = (1, 2, 4, 8, 16, 32, 64, 128, 256)  # unit width in bytes; wide steps = chunky glitches
ENGINES = {
    "nightmare": "RTC Nightmare: write a random value (mode random), +-1 or random (random-tilt), or +-1 (tilt)",
    "hellgenie": "RTC Hellgenie: cheat-code style random value (static: applied once)",
    "distortion": "RTC Distortion: bytes captured at an address reappear --delay bytes later (static: one copy)",
    "freeze": "RTC Freeze: a byte stops changing (static: its value is smeared over --length bytes)",
    "pipe": "RTC Pipe: bytes copied from a random source address to a random target",
    "vector": "RTC Vector: bytes found in the limiter list get replaced by a value-list entry",
    "cluster": "RTC Cluster: chunks of --length bytes shuffled, reversed or rotated (--op)",
    "lerp": "ours: a --length run is blended linearly toward a random target value",
    "smash": "ours: --length run smashed with an XOR / OR / AND random mask",
    "shift": "ours: a --length region is rotated by a random byte count",
    "tileflip": "ours: whole 8x8 2bpp tiles (16 B, aligned) are mirrored, flipped, bitplane-swapped or colour-inverted in their real layout (NES planar / Game Boy interleaved); --op hflip|vflip|planeswap|invert|any",
    "swap": "ours: two --length chunks trade places (transplant)",
    "pointer_swizzle": "ours ( part 3): a 2-byte little-endian value that already looks like a valid code/data "
                        "pointer for this ROM's own address space is replaced by another value in that same range, "
                        "so pointer tables jump somewhere else real instead of nowhere "
                        "(NES PRG $8000-$FFFF; GB/GBC ROM $0000-$7FFF -- $8000+ is VRAM, not ROM; GBA ROM $08000000-$09FFFFFF)",
    "expr": "ours (UNDER THE HOOD): a --length run is rewritten by a formula you type (--expr), bytebeat style. Names: "
            "b = the byte now, t = its position in the range, i = its position in the run, n = run length, "
            "r = one random byte per run. Example: --expr \"b ^ (t >> 3)\" or \"(t * (t >> 5 | t >> 8)) & 255\"",
    "units": "ours: whole items of --unit bytes (a tile, a colour, a frame, a triangle; with --region the "
             "region's own item size) are moved, never cut: --op shuffle | reverse | rotate | hold (one item repeated "
             "over the next --chunks) | sort (by byte sum) | swap (two items anywhere trade places) | any; "
             "--chunks items per move",
}
# Drop-in engines (romrot/hood.py): files in the user's Engines folder join the list at start-up. With no such
# files the list is exactly the built-in one.
USER_ENGINES, USER_ENGINE_PROBLEMS = load_engines()
for _n, (_about, _fn, _src) in USER_ENGINES.items():
    if _n not in ENGINES:
        ENGINES[_n] = "yours: " + _about
TILE_OPS = ("hflip", "vflip", "planeswap", "invert")
UNIT_OPS = ("shuffle", "reverse", "rotate", "hold", "sort", "swap") #
_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))

# part 3: valid pointer-value ranges per ROM format, verified against Pan Docs (gbdev.io: ROM $0000-$7FFF,
# VRAM $8000-$9FFF -- the Argon note's "$8000-$FFFF" claim was wrong for GB/GBC), GBATEK (ROM wait-state 0
# $08000000-$09FFFFFF) and nesdev (PRG mapped at $8000-$FFFF on the CPU bus). Formats with no table here (raw, or a
# live RAM/VRAM domain snapshot, which detect() can't identify as any ROM format) have no engine effect.
POINTER_RANGES = {"ines": (0x8000, 0x10000), "nes2": (0x8000, 0x10000), "gb": (0x0000, 0x8000),
                   "gbc": (0x0000, 0x8000), "gba": (0x08000000, 0x0A000000)}
POINTER_WIDTH = {"ines": 2, "nes2": 2, "gb": 2, "gbc": 2, "gba": 4}  # NES/GB pointers are 16-bit; GBA (ARM) are 32-bit


def tile_op(t, op, interleaved):
    """Apply a 2bpp tile operation to 16 bytes. NES: plane0 = t[0:8], plane1 = t[8:16];
    Game Boy: row r = (t[2r], t[2r+1]) = (plane0, plane1)."""
    rows = [(t[2 * r], t[2 * r + 1]) for r in range(8)] if interleaved else [(t[r], t[r + 8]) for r in range(8)]
    if op == "hflip":
        rows = [(_REV[a], _REV[b]) for a, b in rows]
    elif op == "vflip":
        rows.reverse()
    elif op == "planeswap":
        rows = [(b, a) for a, b in rows]
    elif op == "invert":  # colour index c becomes 3-c
        rows = [(a ^ 0xFF, b ^ 0xFF) for a, b in rows]
    else:
        raise ValueError("unknown tile op %r" % op)
    if interleaved:
        return bytes(x for r in rows for x in r)
    return bytes(a for a, _ in rows) + bytes(b for _, b in rows)


DEFAULT_LIST = [0x00, 0x01, 0x7F, 0x80, 0xFF]
DEFAULT_EXPR = "b ^ (t >> 3)"
_EXPR_NAMES = ("b", "t", "i", "n", "r")
_EXPR_FUNCS = {"abs": abs, "min": min, "max": max, "int": int, "sin": math.sin, "cos": math.cos}
_EXPR_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Name, ast.Load,
               ast.Constant, ast.Call, ast.operator, ast.unaryop, ast.boolop, ast.cmpop)


def compile_expr(text):
    """A typed formula -> code object. Only arithmetic, comparisons, the five names and a few maths functions get in:
    no attribute access, no subscripts, no strings, so a recipe or preset can carry a formula safely."""
    try:
        tree = ast.parse(str(text).strip(), mode="eval")
    except SyntaxError as e:
        raise ValueError("--expr: %s" % e.msg)
    for node in ast.walk(tree):
        if not isinstance(node, _EXPR_NODES):
            raise ValueError("--expr: %s is not allowed in a formula" % type(node).__name__)
        if isinstance(node, ast.Name) and node.id not in _EXPR_NAMES and node.id not in _EXPR_FUNCS:
            raise ValueError("--expr: unknown name %r (have: %s; %s)" % (node.id, ", ".join(_EXPR_NAMES), ", ".join(_EXPR_FUNCS)))
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _EXPR_FUNCS and not node.keywords):
            raise ValueError("--expr: only %s can be called" % ", ".join(_EXPR_FUNCS))
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError("--expr: only numbers are allowed")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            raise ValueError("--expr: ** is not allowed (it can freeze the app); multiply instead")
    return compile(tree, "<expr>", "eval")


def run_expr(code, run, t0, r):
    """Apply a compiled formula to a run of bytes. Anything that goes wrong for one byte (divide by zero, a huge
    shift) leaves that byte as it was."""
    out, env, n = bytearray(run), dict(_EXPR_FUNCS, __builtins__={}), len(run)
    for i, b in enumerate(run):
        env.update(b=b, t=t0 + i, i=i, n=n, r=r)
        try:
            out[i] = int(eval(code, env)) & 0xFF
        except (ArithmeticError, ValueError, OverflowError, TypeError):
            pass
    return bytes(out)


def sha1(b):
    return hashlib.sha1(bytes(b)).hexdigest()


def _hexlist(s):
    if s is None:
        return None
    if isinstance(s, (list, tuple)):
        return [int(x) for x in s]
    return [int(x, 16) for x in str(s).replace(",", " ").split()]


class _Ctx:
    """Picks addresses by blast radius, aligned to step, avoiding protected bytes."""

    def __init__(self, rng, fmt, lo, hi, step, radius):
        self.rng, self.fmt, self.lo, self.hi, self.step, self.radius = rng, fmt, lo, hi, step, radius
        self.n = 0
        self.win = None

    def _window(self, size):
        size = max(1, min(size, self.hi - self.lo))
        base = self.rng.randrange(self.lo, self.hi - size + 1)
        return base, base + size

    def pick(self, width):
        width = max(width, 1)
        for _ in range(40):
            if self.radius == "spread":
                wlo, whi = self.lo, self.hi
            elif self.radius == "chunk":
                if self.win is None:
                    self.win = self._window(max((self.hi - self.lo) // 16, 256))
                wlo, whi = self.win
            else:  # burst: 8 units in a 256-byte window, then move on
                if self.n % 8 == 0 or self.win is None:
                    self.win = self._window(256)
                wlo, whi = self.win
            if whi - wlo < width:
                wlo, whi = self.lo, self.hi
            if whi - wlo < width:
                return None
            a = self.rng.randrange(wlo, whi - width + 1)
            a -= a % self.step
            if a < self.lo:
                a += self.step
            if a + width > self.hi or self.fmt.is_protected(a, a + width):
                continue
            self.n += 1
            return a
        return None


def _gen(engine, mode, rng, buf, ctx, p):
    """Return one write (addr, bytes) or a list of writes, or None."""
    st, ln = ctx.step, p["length"]
    if engine in ("nightmare", "hellgenie"):
        a = ctx.pick(st)
        if a is None:
            return None
        cur = int.from_bytes(buf[a:a + st], "little")
        top = 1 << (8 * st)
        if engine == "hellgenie" or mode == "random":
            v = rng.randrange(top)
        else:
            c = rng.randint(1, 3) if mode == "random-tilt" else rng.randint(1, 2)
            v = (cur + 1) % top if c == 1 else (cur - 1) % top if c == 2 else rng.randrange(top)
        return a, v.to_bytes(st, "little")
    if engine == "freeze":
        a = ctx.pick(ln)
        return None if a is None else (a, bytes([buf[a]]) * ln)
    if engine == "distortion":
        d = p["delay"]
        a = ctx.pick(st + d)
        return None if a is None else (a + d, bytes(buf[a:a + st]))
    if engine == "pipe":
        s, t = ctx.pick(ln), ctx.pick(ln)
        return None if s is None or t is None else (t, bytes(buf[s:s + ln]))
    if engine == "vector":
        lim, vals = p["limiter"], p["values"]
        for _ in range(64):
            a = ctx.pick(1)
            if a is not None and (lim is None or buf[a] in lim):
                return a, bytes([rng.choice(vals)])
        return None
    if engine == "lerp":
        a = ctx.pick(ln)
        if a is None:
            return None
        tgt = rng.randrange(256)
        return a, bytes(round(buf[a + i] + (tgt - buf[a + i]) * (i + 1) / ln) for i in range(ln))
    if engine == "smash":
        a = ctx.pick(ln)
        if a is None:
            return None
        op, mask = rng.choice("xoa"), rng.randrange(1, 256)
        f = {"x": lambda b: b ^ mask, "o": lambda b: b | mask, "a": lambda b: b & mask}[op]
        return a, bytes(f(b) for b in buf[a:a + ln])
    if engine == "shift":
        a = ctx.pick(ln)
        if a is None:
            return None
        k = rng.randrange(1, ln) if ln > 1 else 0
        r = bytes(buf[a:a + ln])
        return a, r[k:] + r[:k]
    if engine == "tileflip":
        for _ in range(40):
            a = ctx.pick(16)
            if a is None:
                return None
            a -= a % 16
            if a < ctx.lo or a + 16 > ctx.hi or ctx.fmt.is_protected(a, a + 16):
                continue
            ops = TILE_OPS if p["op"] in ("any",) + UNIT_OPS else (p["op"],)
            op = rng.choice(ops)
            return a, tile_op(bytes(buf[a:a + 16]), op, ctx.fmt.name in ("gb", "gbc"))
        return None
    if engine == "pointer_swizzle":
        rng_lohi = POINTER_RANGES.get(ctx.fmt.name)
        if rng_lohi is None:
            return None
        plo, phi = rng_lohi
        pw = POINTER_WIDTH[ctx.fmt.name]
        for _ in range(40):
            a = ctx.pick(pw)
            if a is None:
                return None
            cur = int.from_bytes(buf[a:a + pw], "little")
            if not plo <= cur < phi:
                continue
            new = rng.randrange(plo, phi)
            if new == cur:
                continue
            return a, new.to_bytes(pw, "little")
        return None
    if engine == "swap":
        x, y = ctx.pick(ln), ctx.pick(ln)
        if x is None or y is None or abs(x - y) < ln:
            return None
        bx, by = bytes(buf[x:x + ln]), bytes(buf[y:y + ln])
        return [(x, by), (y, bx)]
    if engine == "cluster":
        seg = max(st, 1)
        a = ctx.pick(seg * p["chunks"])
        if a is None:
            return None
        parts = [bytes(buf[a + i * seg:a + (i + 1) * seg]) for i in range(p["chunks"])]
        op = p["op"] if p["op"] in ("shuffle", "reverse", "rotate") else rng.choice(["shuffle", "reverse", "rotate"])
        if op == "shuffle":
            rng.shuffle(parts)
        elif op == "reverse":
            parts.reverse()
        else:
            k = rng.randrange(1, len(parts)) if len(parts) > 1 else 0
            parts = parts[k:] + parts[:k]
        return a, b"".join(parts)
    if engine == "units":
        return _units(rng, buf, ctx, p)
    if engine == "expr":
        a = ctx.pick(ln)
        if a is None:
            return None
        new = run_expr(p["expr"], buf[a:a + ln], a - ctx.lo, rng.randrange(256))
        return None if new == bytes(buf[a:a + ln]) else (a, new)
    if engine in USER_ENGINES:
        w = run_user_engine(USER_ENGINES[engine][1], buf, ctx.lo, ctx.hi, rng, dict(p, step=st, expr=None))
        w = [(x, b) for x, b in (w or []) if not ctx.fmt.is_protected(x, x + len(b))]
        return w or None
    raise ValueError("unknown engine %r" % engine)


def _units(rng, buf, ctx, p):
    """move whole items of p["unit"] bytes on the item grid lo + k*unit. Returns one write per item that
    changed (so a recipe only carries what moved), or None."""
    u, lo, hi = p["unit"], ctx.lo, ctx.hi
    total = (hi - lo) // u  # whole items in the range; a tail shorter than one item is never touched
    op = p["op"] if p["op"] in UNIT_OPS else rng.choice(UNIT_OPS)
    if op == "swap":
        if total < 2:
            return None
        for _ in range(40):
            i, j = rng.randrange(total), rng.randrange(total)
            x, y = lo + i * u, lo + j * u
            if i == j or ctx.fmt.is_protected(x, x + u) or ctx.fmt.is_protected(y, y + u):
                continue
            bx, by = bytes(buf[x:x + u]), bytes(buf[y:y + u])
            if bx == by:
                continue
            return [(x, by), (y, bx)]
        return None
    n = p["chunks"] + 1 if op == "hold" else p["chunks"]  # hold: the held item + the K it is repeated over
    n = min(n, total)
    if n < 2:
        return None
    for _ in range(40):
        k = rng.randrange(total - n + 1)
        a = lo + k * u
        if ctx.fmt.is_protected(a, a + n * u):
            continue
        items = [bytes(buf[a + i * u:a + (i + 1) * u]) for i in range(n)]
        if op == "shuffle":
            new = list(items)
            rng.shuffle(new)
        elif op == "reverse":
            new = items[::-1]
        elif op == "rotate":
            r = rng.randrange(1, n)
            new = items[r:] + items[:r]
        elif op == "hold":
            new = [items[0]] * n
        else:  # sort: quietest (smallest byte sum) first; ties keep their order
            new = sorted(items, key=sum)
        w = [(a + i * u, new[i]) for i in range(n) if new[i] != items[i]]
        if w:
            ctx.n += 1
            return w
    return None


def apply_writes(buf, units, fmt, header_ok=False):
    for u in units:
        d = bytes.fromhex(u["data"])
        if not header_ok and fmt.is_protected(u["addr"], u["addr"] + len(d)):
            raise ValueError("recipe writes into protected header bytes at 0x%X" % u["addr"])
        buf[u["addr"]:u["addr"] + len(d)] = d


MASKABLE = ("nightmare", "shift", "lerp", "swap") # engines that take --stride/--offset/--bitmask


def _mask_write(buf, a, b, lo, stride, offset, bitmask):
    """Keep only the bytes on the stride grid (lo + offset + k*stride) and only the bits in bitmask; others keep the
    current byte. Returns the filtered bytes (same span, so recipes stay plain units)."""
    out = bytearray(b)
    for i in range(len(out)):
        x = a + i
        old = buf[x]
        if stride and (x - lo - offset) % stride:
            out[i] = old
        elif bitmask is not None:
            out[i] = (old & ~bitmask & 0xFF) | (out[i] & bitmask)
    return bytes(out)


def corrupt(data, engine, mode="random", zone="all", start=None, end=None, step=1, intensity=1,
            seed=None, radius="spread", length=16, delay=50, op="any", chunks=4, limiter=None, values=None,
            stride=None, offset=0, bitmask=None, expr=None, unit=None):
    """Return (corrupted bytearray, layer dict).
    stride/offset/bitmask (, nightmare/shift/lerp/swap only): hit only bytes at lo + offset + k*stride and only
    the bits set in bitmask (e.g. stride 16 offset 0 = row 0 of every NES tile's low plane; bitmask 0x0F = low nibble).
    Left at their defaults the output is byte-identical to before.
    unit (, engine units only): bytes per whole item; items sit on the grid start + k*unit."""
    masked = bool(stride) or bitmask is not None
    if masked and engine not in MASKABLE:
        raise ValueError("--stride/--bitmask work with %s, not %s" % (", ".join(MASKABLE), engine))
    if stride is not None and stride < 1:
        raise ValueError("--stride must be 1 or more")
    if bitmask is not None and not 0 < bitmask <= 0xFF:
        raise ValueError("--bitmask must be 0x01-0xFF")
    if stride and not 0 <= offset < stride:
        raise ValueError("--offset must be 0..stride-1")
    if engine not in ENGINES:
        raise ValueError("unknown engine %r" % engine)
    if mode not in MODES or radius not in RADII:
        raise ValueError("bad mode/radius")
    if step not in STEPS:
        raise ValueError("--step must be one of %s" % ", ".join(map(str, STEPS)))
    if seed is None:
        seed = int(time.time() * 1000) & 0xFFFFFFFF
    fmt = detect(data)
    zlo, zhi = fmt.zone(zone)
    lo = zlo if start is None else max(zlo, start)
    hi = zhi if end is None else min(zhi, end)
    # keep clear of the header even when the zone is the whole file
    for ps, pe in fmt.protected:
        if lo < pe and lo >= ps:
            lo = pe
    if hi <= lo:
        raise ValueError("empty corruption range 0x%X-0x%X" % (lo, hi))
    rng = random.Random(seed)
    buf = bytearray(data)
    ctx = _Ctx(rng, fmt, lo, hi, step, radius)
    p = {"length": max(2, length), "delay": delay, "op": op, "chunks": max(2, chunks),
         "limiter": _hexlist(limiter), "values": _hexlist(values) or DEFAULT_LIST}
    if engine == "expr":
        p["expr"] = compile_expr(expr or DEFAULT_EXPR)
        p["length"] = max(1, length)
    if engine == "units":
        unit = 16 if unit is None else int(unit)
        if unit < 1:
            raise ValueError("--unit must be 1 or more")
        if op not in ("any",) + UNIT_OPS:
            raise ValueError("--op for units: any, %s" % ", ".join(UNIT_OPS))
        p["unit"] = unit
        p["chunks"] = max(1, chunks) if op == "hold" else max(2, chunks)
    elif unit is not None:
        raise ValueError("--unit works with the units engine only")
    units = []
    for _ in range(max(0, int(intensity))):
        w = _gen(engine, mode, rng, buf, ctx, p)
        if w is None:
            continue
        for a, b in ([w] if isinstance(w, tuple) else w):
            if masked:
                if engine == "nightmare" and stride:  # a one-unit engine: move the hit onto the stride grid
                    a -= (a - lo - offset) % stride
                    if a < lo + offset or a + len(b) > hi or fmt.is_protected(a, a + len(b)):
                        continue
                b = _mask_write(buf, a, b, lo, stride, offset, bitmask)
                if b == bytes(buf[a:a + len(b)]):
                    continue
            buf[a:a + len(b)] = b
            units.append({"addr": a, "data": b.hex()})
    if units:
        fmt.fix(buf)
    layer = {"engine": engine, "mode": mode, "radius": radius, "zone": zone, "start": lo, "end": hi, "step": step,
             "intensity": intensity, "seed": seed,
             "params": {"length": p["length"], "delay": delay, "op": op, "chunks": p["chunks"],
                        "limiter": p["limiter"], "values": p["values"]},
             "units": units}
    if masked:
        layer["params"].update(stride=stride, offset=offset, bitmask=bitmask)
    if engine == "expr":
        layer["params"]["expr"] = expr or DEFAULT_EXPR
    if engine == "units":
        layer["params"]["unit"] = p["unit"]
    return buf, layer


def corrupt_ranges(data, ranges, engine, intensity=1, seed=None, **kw):
    """Corrupt several separate byte ranges (a named region that repeats per screen, say) in one go.
    The units are shared out by size; each range becomes its own layer with seed, seed+1, ... so the recipe
    replays. Returns (corrupted bytearray, [layers])."""
    ranges = [(int(s), int(e)) for s, e in ranges if e > s]
    if not ranges:
        raise ValueError("empty region")
    if seed is None:
        seed = int(time.time() * 1000) & 0xFFFFFFFF
    total = sum(e - s for s, e in ranges)
    buf, layers, left = bytearray(data), [], int(intensity)
    for i, (s, e) in enumerate(ranges):
        n = left if i == len(ranges) - 1 else min(left, int(round(intensity * (e - s) / total)))
        left -= n
        if n <= 0:
            continue
        buf, layer = corrupt(buf, engine, start=s, end=e, intensity=n, seed=(seed + i) & 0xFFFFFFFF, **kw)
        layers.append(layer)
    return buf, layers


def make_recipe(rom_path, data, layers, out_data):
    fmt = detect(data)
    return {"romrot_recipe": RECIPE_VERSION,
            "rom": {"path": str(Path(rom_path).resolve()), "name": Path(rom_path).name, "sha1": sha1(data),
                    "size": len(data), "format": fmt.name},
            "layers": layers, "output_sha1": sha1(out_data)}


def run_layers(data, layers):
    fmt = detect(data)
    buf = bytearray(data)
    for L in layers:
        if L.get("on", True) is False:  # a switched-off blast layer (romrot mash toggle)
            continue
        apply_writes(buf, L["units"], fmt, header_ok=bool(L.get("lie"))) # a header lie may write the header
        if L["units"]:
            fmt.fix(buf)
    return buf


def recipe_path_for(out):
    out = Path(out)
    return out.with_name(out.stem + ".recipe.json")


def save_recipe(path, rec):
    Path(path).write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    from .prov import stamp_recipe # every recipe gets <recipe>.provenance.json beside it
    stamp_recipe(path, rec)


def load_recipe(path):
    rec = json.loads(Path(path).read_text(encoding="utf-8"))
    if rec.get("romrot_recipe") != RECIPE_VERSION:
        raise ValueError("%s is not a romrot recipe" % path)
    return rec


def find_rom(rec, recipe_file, override=None):
    cands = [override] if override else [rec["rom"]["path"], Path(recipe_file).parent / rec["rom"]["name"]]
    for c in cands:
        if c and Path(c).exists() and sha1(Path(c).read_bytes()) == rec["rom"]["sha1"]:
            return Path(c)
    raise FileNotFoundError("source ROM %s (sha1 %s) not found; pass --rom" % (rec["rom"]["name"], rec["rom"]["sha1"][:10]))


def replay(recipe_file, out=None, rom=None):
    rec = load_recipe(recipe_file)
    rp = find_rom(rec, recipe_file, rom)
    data = rp.read_bytes()
    res = run_layers(data, rec["layers"])
    ok = sha1(res) == rec["output_sha1"]
    if out:
        Path(out).write_bytes(res)
    return res, ok


def stack(recipe_files, out, rom=None):
    recs = [load_recipe(f) for f in recipe_files]
    rp = find_rom(recs[0], recipe_files[0], rom)
    data = rp.read_bytes()
    layers = [L for r in recs for L in r["layers"]]
    res = run_layers(data, layers)
    Path(out).write_bytes(res)
    rec = make_recipe(rp, data, layers, res)
    save_recipe(recipe_path_for(out), rec)
    return res, rec
