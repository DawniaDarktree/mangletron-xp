"""`romrot live`: RTC-style real-time corruption of a running game, headless and reproducible.

Every `every` frames (RTC's Error Delay) a blast of `intensity` units hits one memory domain, with RTC's
blast radius (spread / chunk / burst). Engines:
- one-shot (nightmare, vector, cluster, lerp, smash, shift, swap): written once, same maths as `romrot corrupt`.
- hellgenie / freeze / pipe: RTC "infinite" units, re-applied before every frame (hellgenie holds a random
  value, freeze holds the value found at blast time, pipe copies source -> target). At most `max_infinite`
  (RTC default 50) stay alive; the oldest drop off.
- distortion: the bytes at an address are backed up at blast time and written back `delay` frames later.

Domains: RAM / VRAM / nametable / palette / OAM come from the core's memory API and memory map (live pointers).
ROM domains (rom, prg, chr, bank0, banked) are written through the core's own ROM buffer when it holds the whole
image (sameboy; mgba when its map covers the file), else the image is patched and reloaded with the savestate kept
(fceumm). ROM never changes by itself, so infinite units there are applied once.

`restore` rewinds to the savestate taken when corruption first started (and puts clean ROM bytes back), which is
RTC's "restore savestate". `save` writes a live recipe (settings + events + every blast) that `romrot live --recipe`
replays frame for frame; if the ROM image was changed it also carries a static recipe for `romrot replay`.

Rewind ring: every `ring_every` output frames (default 15) a full snapshot (core savestate + corruptor state +
changed ROM bytes + the last frame) goes into a ring covering ~`ring_seconds` (20 s). `rewind(seconds)` /
`rewind_to(frame)` jump back to one; 9 slots (`save_slot` / `load_slot`) hold the same snapshots by hand. Output
frame numbers (`n`) keep counting forward through a rewind, so recordings and event logs stay one timeline.

Wiggle the cart: transient damage, like a dirty cartridge contact. While wiggling, bytes in `wiggle_domain`
(auto = VRAM, else the NES nametable, else CHR/ROM) are XOR-garbled just before the core runs a frame and put back
right after it (a byte the game itself rewrote during the frame is left alone), so nothing persists: when the wiggle
stops, the next frame is clean. Modes: dirty (random 1-6 frame bursts while held), sag (damage grows while held, snaps
clean on release), tap (one burst per `wiggle_tap`). `wiggle_amount` (1-100) = how often and how bad; STEP aligns
each hit, RUN LENGTH is its size in bytes. Its own seeded RNG, so ordinary blasts are untouched and replays match.

Dirty cartridge contacts: `dirty_pins` names tarnished pins on the cart's ROM bus, address lines A0..An (bit k
of the ROM offset) and data lines D0..D7, e.g. "A3+D5" ("+" because events are comma separated). Every frame each
dirty pin makes bad contact on a share of reads: a bad data pin reads bit k the wrong way round, a bad address pin
reads the byte at the offset with bit k flipped (the neighbouring bank half). The bad reads are written into the ROM
just before the core runs the frame and put back right after, so the cart is clean the moment the pins are. Contact
quality is re-rolled each second per pin (mostly almost-working, sometimes garbage) and flickers frame to frame by
`dirty_amount` (1-100). The cart's program is spared unless `dirty_code` is on (bad instruction fetches crash the
game for good, which is a dead screen, not a flicker): on carts we built its map names the code, a NES game with no
map keeps its whole PRG and only CHR flickers, other ROMs have no known code and take every read. Every roll is a pure function of (seed, pin, output frame), so the pins/amount events in a
recipe replay identically and a rewind or reseed needs no extra state.

Freeze-frame surgery: the domains `state:all`, `state:vram`, `state:cpu`, `state:sound`, ... are stretches of
the core's own savestate (romrot/statemap.py, docs/STATE-MAPS.md). A blast there edits a fresh savestate and loads it
back before the frame runs, which reaches chip state no memory domain shows. A stretch that is not on the known-safe
list is first loaded in a throwaway worker process; a refused or crashing state is dropped and the game carries on
from where it was. `surgery` (optionally `surgery=state:vram`) is one blast right now; every surgery lands in
`surgery_log` and in the recipe, and replays from the same events and seed.
"""
import ctypes as C
import hashlib
import json
import math
import random
import re
from collections import deque
from pathlib import Path

import numpy as np

from .breaks import BreakDetector
from .corrupt import ENGINES, MASKABLE, MODES, RADII, RECIPE_VERSION, STEPS, _Ctx, corrupt, sha1
from .emu import BUTTONS, Emu
from .formats import detect
from .frames import Mp4Writer
from .sheet import boot_quiet, button_timeline
from . import statemap

LIVE_VERSION = 1
INFINITE = ("hellgenie", "freeze", "pipe")
ROM_DOMAINS = ("rom", "prg", "chr", "bank0", "banked")
CONTIGUOUS_ROM = ("sameboy",)  # verified: the map's bank-0 pointer is the start of the whole ROM image
DESC_NAMES = {"NTARAM": "nametable", "PALRAM": "palette", "OAM": "oam"}
DESC_BY_START = {("mgba", 0x2000000): "ewram", ("mgba", 0x5000000): "palette", ("mgba", 0x7000000): "oam",
                 ("sameboy", 0xFE00): "oam", ("sameboy", 0xFF80): "hram"}
# part 2: PPU register window per console, verified against Pan Docs (gbdev.io: LCDC $FF40 .. WX $FF4B) and
# GBATEK (DISPCNT $04000000 .. BLDY $04000054). GB/GBC: LY ($FF44, offset 4) is read-only (gbdev.io Hardware_Reg_List)
# and DMA ($FF46, offset 6) starts an OAM DMA transfer (gbdev.io OAM_DMA_Transfer) rather than just holding a value,
# so both are excluded from the corruptable range. NES has no equivalent curated window (its PPU registers
# $2000-$2007 are already reachable as plain `ram`-adjacent bus addresses and weren't part of this item's claims).
PPU_REGS = {"gb": (0xFF40, 0xFF4C, [(4, 5), (6, 7)]), "gbc": (0xFF40, 0xFF4C, [(4, 5), (6, 7)]),
            "gba": (0x4000000, 0x4000055, [])}
DEFAULTS = dict(engine="nightmare", mode="random", domain="ram", every=30, intensity=8, radius="spread", step=1,
                length=4, delay=50, max_infinite=50, lo=None, hi=None, region=None, seed=1,
                wiggle_mode="dirty", wiggle_amount=40, wiggle_domain="auto",
                stutter_len=8, stutter_reverse=False, stutter_half=False,
                stride=None, offset=0, bitmask=None, dirty_pins="", dirty_amount=40, dirty_code=False,
                unit=16, op="any", chunks=4)  # unit/op/chunks: units engine (whole items moved)
STUTTER_MAX = 64  # frames of output history kept for the beat repeat
_TRUE = ("1", "true", "on", "yes")
WIGGLE_MODES = ("dirty", "sag", "tap")
WIGGLE_AUTO = ("vram", "nametable", "chr", "rom")  # what a dirty contact garbles on screen first


DATA_PINS = tuple("D%d" % i for i in range(8))
DIRTY_MAX_HITS = 1 << 15  # bad reads per pin per frame, so a 32 MB GBA cart costs what a 256 KB one does


def parse_pins(text):
    """'a3, D5+a3' -> 'A3+D5' (address pins first, each list sorted, no repeats); '', 'none', 'off' -> ''."""
    t = str(text or "").strip().upper()
    if t in ("", "NONE", "OFF", "0", "CLEAN"):
        return ""
    pins = set()
    for part in re.split(r"[\s,+;/]+", t):
        if not part:
            continue
        m = re.fullmatch(r"([AD])(\d{1,2})", part)
        if not m or (m.group(1) == "D" and int(m.group(2)) > 7) or int(m.group(2)) > 31:
            raise ValueError("bad pin %r (address pins A0..A31, data pins D0..D7)" % part)
        pins.add((m.group(1), int(m.group(2))))
    return "+".join("%s%d" % p for p in sorted(pins))


def _u01(*key):
    """A stable 0..1 number for this key (same on every machine and Python run)."""
    return int.from_bytes(hashlib.sha1(":".join(map(str, key)).encode()).digest()[:8], "big") / 2.0 ** 64


def dirty_plan(seed, pin, n, fps, amount, lo, hi):
    """This frame's bad reads for one pin: (positions, level) or (None, level). Pure function of its arguments."""
    level = _u01("dirty-level", seed, pin, n // max(1, int(round(fps)))) ** 1.5  # this second's contact quality
    if _u01("dirty-flick", seed, pin, n) >= 0.3 + 0.65 * level:  # this frame the contact held
        return None, level
    amt = min(100, max(1, int(amount))) / 100.0
    hits = min(DIRTY_MAX_HITS, max(1, int((hi - lo) * amt * amt * (0.0005 + 0.06 * level))))
    g = np.random.Generator(np.random.PCG64(int(_u01("dirty-pos", seed, pin, n) * 2 ** 63)))
    return g.integers(lo, hi, hits), level


def wiggle_hits(amount):
    """Hits per burst for wiggle_amount 1..100 (4 at 10, 32 at 40, 128 at 100)."""
    return max(1, int(round(128 * (min(100, max(1, amount)) / 100.0) ** 1.5)))


class _Prot:
    def __init__(self, protected):
        self.protected = protected

    def is_protected(self, a, b):
        return any(a < pe and b > ps for ps, pe in self.protected)


class Domain:
    """A byte range we can read and write between frames. static = only we change it (ROM)."""

    def __init__(self, name, size, read, write, lo=0, hi=None, protected=(), static=False, method="pointer"):
        self.name, self.size, self.read, self.write = name, size, read, write
        self.lo, self.hi = lo, size if hi is None else hi
        self.prot = _Prot(list(protected))
        self.static, self.method = static, method


class RomImage:
    """The ROM bytes as the core sees them: through its pointer, or a patched copy + reload."""

    def __init__(self, emu):
        self.emu, self.orig = emu, bytes(emu.rom)
        self.base = None
        if emu.core_name in CONTIGUOUS_ROM:
            cands = [d for d in emu.memmap if d["ptr"] and d["start"] == 0 and d["len"]]
        else:
            cands = [d for d in emu.memmap if d["ptr"] and d["start"] == 0x8000000 and d["len"] >= len(self.orig)]
        for d in cands:
            p = d["ptr"] + d["offset"]
            if C.string_at(p, len(self.orig)) == self.orig:
                self.base = p
                break
        self.method = "pointer" if self.base else "reload"
        self.img = bytearray(self.orig)
        self.dirty = False

    def read(self, off, n):
        return C.string_at(self.base + off, n) if self.base else bytes(self.img[off:off + n])

    def write(self, off, data):
        if self.base:
            C.memmove(self.base + off, bytes(data), len(data))
        else:
            self.img[off:off + len(data)] = data
            self.dirty = True

    def current(self):
        return self.read(0, len(self.orig))

    def flush(self):
        """Reload a patched image into the core, keeping the running state."""
        if self.dirty:
            st = self.emu.save_state()
            self.emu.load(self.img)
            self.emu.load_state(st)
            self.dirty = False

    def reset(self):
        if self.base:
            C.memmove(self.base, self.orig, len(self.orig))
        else:
            self.img = bytearray(self.orig)
            self.dirty = True


def _ppu_regs_domain(emu, fmt_name):
    """part 2: find a SET_MEMORY_MAPS descriptor that fully covers this console's PPU register window and
    return a Domain windowed onto it. Verified live (evidence): a real mgba core DOES expose this window
    (descriptor at 0x04000000, len 0x400) but writes through it are NOT honoured by its renderer (DISPCNT forced
    blank, BG0HOFS scroll and a mode 3->4 switch all read back as written and had zero visible effect over 120
    frames) -- so this is implemented byte-accurately and is replayable, but is not shown to glitch the picture on
    any core available in this environment. Gambatte (as of 2026-11-15) now exposes a descriptor over $FF40-$FF4C
    (PPU registers), making ppu_regs available for GB/GBC. Whether writes there affect the display is not verified
    here; SameBoy was not available to test."""
    spec = PPU_REGS.get(fmt_name)
    if spec is None:
        return None
    lo, hi, prot = spec
    for i, d in enumerate(emu.memmap):
        if d["ptr"] and d["start"] <= lo and d["start"] + d["len"] >= hi:
            off = lo - d["start"]
            return Domain("ppu_regs", hi - lo, lambda o, n, i=i, off=off: emu.read_desc(i, off + o, n),
                          lambda o, b, i=i, off=off: emu.write_desc(i, off + o, b), protected=prot)
    return None


def domains(emu, rom):
    """name -> Domain for everything this core exposes."""
    out = {}
    for name, (ptr, size) in emu.region_sizes().items():
        if ptr and size and name in ("ram", "vram", "save_ram"):
            out[name] = Domain(name, size, lambda o, n, r=name: emu.read(r, o, n), lambda o, d, r=name: emu.write(r, o, d))
    for i, d in enumerate(emu.memmap):
        name = DESC_NAMES.get(d["addrspace"]) or DESC_BY_START.get((emu.core_name, d["start"]))
        if name and d["ptr"] and d["len"] and name not in out:
            out[name] = Domain(name, d["len"], lambda o, n, i=i: emu.read_desc(i, o, n), lambda o, b, i=i: emu.write_desc(i, o, b))
    fmt = detect(rom.orig)
    zones = dict(fmt.zones, rom=fmt.zones["all"])
    for name in ROM_DOMAINS:
        if name in zones and zones[name][1] > zones[name][0]:
            lo, hi = zones[name]
            out[name] = Domain(name, len(rom.orig), rom.read, rom.write, lo, hi, fmt.protected, True, rom.method)
    pr = _ppu_regs_domain(emu, fmt.name)
    if pr:
        out["ppu_regs"] = pr
    return out


class StateSurgeon:
    """The core's savestate as a place to write. Reads and writes go to one working copy taken this frame;
    flush() loads it back (after a worker check when the stretch is not known-safe) and reports what happened."""

    def __init__(self, live):
        self.lv = live
        self.map = None     # {name: [(lo, hi), ...]} once the core can serialize
        self.blob = None    # this frame's working copy
        self.orig = None
        self.touched = set()
        self.fresh = False  # new damage this frame (re-applied infinite units were already checked)
        self.check = statemap.check_in_worker

    def ready(self):
        if self.map is None:
            try:
                b = self.lv.emu.save_state()
            except RuntimeError:
                return False
            sizes = {k: v[1] for k, v in self.lv.emu.region_sizes().items()}
            self.map = statemap.locate(self.lv.emu.core_name, b, sizes)
            self.size = len(b)
        return True

    def domains(self):
        out = {}
        for name, spans in self.map.items():
            lo, hi = spans[0][0], spans[-1][1]
            gaps = [(a[1], b[0]) for a, b in zip(spans, spans[1:]) if b[0] > a[1]]
            dn = "state:" + name
            out[dn] = Domain(dn, self.size, lambda o, n: self.read(o, n), lambda o, d, dn=dn: self.write(o, d, dn),
                             lo, hi, gaps, method="savestate")
        out["state"] = out["state:all"]
        return out

    def _work(self):
        if self.blob is None:
            self.orig = self.lv.emu.save_state()
            self.blob = bytearray(self.orig)
        return self.blob

    def read(self, off, n):
        return bytes(self._work()[off:off + n])

    def write(self, off, data, name="state:all"):
        b = self._work()
        if off < 0 or off + len(data) > len(b):
            raise IndexError("the state is %d bytes" % len(b))
        b[off:off + len(data)] = data
        self.touched.add(name.partition(":")[2] or "all")

    def flush(self):
        """Load the edited state (or drop it). Returns the surgery record, or None when nothing was written."""
        blob, orig, names, fresh = self.blob, self.orig, sorted(self.touched), self.fresh
        self.blob = self.orig = None
        self.touched, self.fresh = set(), False
        if blob is None or not names:
            return None
        lv, new = self.lv, bytes(blob)
        changed = int(np.count_nonzero(np.frombuffer(new, np.uint8) != np.frombuffer(orig, np.uint8)))
        if not changed:
            return None
        core = lv.emu.core_name
        checked = "known-safe" if all(statemap.is_safe(core, n) for n in names) else ("worker" if fresh else "held")
        verdict = "loaded"
        if checked == "worker" and not self.check(lv.rom_path.name, lv.rom.current(), core, new, max(2, min(lv.t, 30))):
            verdict = "rejected: a test load in a worker process crashed, hung or was refused"
        else:
            try:
                lv.emu.load_state(new)
            except RuntimeError:
                verdict = "rejected: the core refused the state"
                lv.emu.load_state(orig)
        rec = {"frame": lv.n, "stretch": names, "bytes": changed, "checked": checked, "verdict": verdict}
        if fresh or verdict != "loaded":
            lv.surgery_log.append(rec)
        if verdict != "loaded":  # held units from a rejected surgery must not be tried again every frame
            lv.infinite = [u for u in lv.infinite if not u["domain"].startswith("state")]
            lv.pending = [u for u in lv.pending if not u["domain"].startswith("state")]
        return rec


class Live:
    """A running game plus the corruptor. Call frame() once per frame."""

    def __init__(self, rom, seed=1, pad="script", core=None, options=None, ring_every=15, ring_seconds=20, as_=None, **settings):
        self.emu = Emu(rom, core=core, options=options, as_=as_)
        self.rom_path = Path(rom)
        self.rom = RomImage(self.emu)
        self.domains = domains(self.emu, self.rom)
        self.surgeon = StateSurgeon(self)
        self.surgery_log = []   # every state surgery: frame, stretch, bytes changed, how it was checked, verdict
        self.n = 0
        self._maplen = len(self.emu.memmap)
        self._guard_player_code()
        self.s = dict(DEFAULTS)
        self.s.update({k: v for k, v in settings.items() if v is not None})
        self.s["seed"] = seed
        self.rng = random.Random(seed)
        self.pad = pad
        self.active = False
        self.clean = None      # (savestate, game frame) taken when corruption first starts
        self.t = 0             # game frames (rewinds on restore; drives the pad script)
        self.n = 0             # output frames
        self.since = 0         # frames since start(), for the Error Delay
        self.infinite = []     # live units re-applied each frame
        self.pending = []      # distortion units waiting for their frame
        self.log = []          # every blast: frame, settings, units
        self.events_done = []
        self.last_frame = None  # the frame frame() returned last (what a rewind shows again)
        self.ring_every = int(ring_every)
        self.ring = deque(maxlen=max(1, math.ceil(ring_seconds * self.emu.fps / max(1, self.ring_every))))
        self.slots = {}         # 1..9 -> snapshot
        self._rom_touched = False
        self.wrng = random.Random("wiggle:%d" % seed)
        self.wig = self._wig_clean()
        self.wiggle_log = []    # every wiggle burst: frame, mode, domain, hits
        self._wig_live = []     # (domain, addr, written, original) put back after this frame
        self.wig_bytes = 0      # bytes garbled in the last frame (meters / HUD)
        self.recent = deque(maxlen=STUTTER_MAX)  # last output frames the beat repeat can loop
        self.stut = None        # {"buf": frames, "tick": n} while a stutter is held
        self.stutter_log = []   # every stutter: start frame, length, stop frame
        self.last_audio = b""   # the console's sound for the frame frame() returned last (s16le stereo), b"" = not hearing
        self.recent_audio = deque(maxlen=STUTTER_MAX)  # sound beside each frame in `recent` (the beat repeat loops both)
        self.audio_jumps = 0    # bumps on every jump through time (rewind, restore, slot, stutter): a speaker drops its queue
        self.s["dirty_pins"] = parse_pins(self.s["dirty_pins"])
        if str(self.s["region"]).lower() in ("", "none", "all", "0"):
            self.s["region"] = None
        if self.s["region"] and "domain" not in settings and self.s["region"] not in self.ram_parts():
            self.s["domain"] = next((d for d in ROM_DOMAINS if d in self.domains and self.domains[d].static), self.s["domain"])
        self.dirty_log = []     # every pin-set / amount change: frame, pins, amount
        self._dirty_live = None  # (positions, original bytes) put back after this frame
        self.dirty_bytes = 0    # bad reads in the last frame (meters / HUD)
        self.dirty_total = 0    # bad reads so far
        self.dirty_levels = {}  # pin -> this second's contact quality (0 = almost clean, 1 = garbage)
        self.check(self.s)

    # -- freeze-frame surgery
    def _state_domains(self):
        """Add the state:* domains once the core can serialize (sameboy: after its first frame)."""
        # never before the first frame: sameboy cannot serialize yet and pcsx_rearmed hangs if asked to
        if "state" not in self.domains and self.n >= 1 and self.surgeon.ready():
            self.domains.update(self.surgeon.domains())
        return "state" in self.domains

    def surgery(self, stretch=None):
        """One blast on a savestate stretch, right now ('vram' or 'state:vram'; default: the current domain)."""
        if stretch:
            self.set(domain=stretch if stretch.startswith("state") else "state:" + stretch)
        if not self._state_domains() or not self.s["domain"].startswith("state"):
            raise ValueError("surgery needs a state domain (have: %s)" % ", ".join(sorted(d for d in self.domains if d.startswith("state:"))))
        if self.s["domain"] not in self.domains:
            raise ValueError("no stretch %r in this core's state (have: %s)" % (self.s["domain"], ", ".join(sorted(d for d in self.domains if d.startswith("state:")))))
        self._snapshot()
        return self.blast()

    # -- parts (named regions from the cart's map)
    def ram_parts(self):
        from .hood import ram_regions
        return ram_regions(self.rom_path)

    def rom_parts(self):
        from .hood import regions
        return regions(self.rom_path)

    def region_spans(self, dom=None):
        """[(lo, hi), ...] of the chosen part in this domain's own offsets, or None (no part chosen / not in this domain).
        In work RAM it is the cart's ram_regions entry; in a ROM domain it is the part's file ranges."""
        name = self.s.get("region")
        dom = dom or self.domains.get(self.s["domain"])
        if not name or dom is None:
            return None
        if dom.static:
            r = self.rom_parts().get(name)
            return [(a, b) for a, b in r["ranges"]] if r else None
        if dom.name == "ram" and name in self.ram_parts():
            lo, hi = self.ram_parts()[name]
            return [(lo, hi)]
        return None

    # -- controls
    def check(self, s):
        if s["engine"] not in ENGINES:
            raise ValueError("unknown engine %r" % s["engine"])
        if str(s["domain"]).startswith("state") and (s["domain"] in self.domains or "state" not in self.domains):
            pass  # a savestate stretch (sameboy has no state before its first frame; blast() checks again)
        elif s["domain"] not in self.domains and self._maplen:  # mgba registers its map on the first frame
            raise ValueError("domain %r not available on %s (have: %s)" % (s["domain"], self.emu.core_name, ", ".join(sorted(self.domains))))
        if s.get("region") and s["region"] not in self.rom_parts() and s["region"] not in self.ram_parts():
            raise ValueError("no part %r in this cart (have: %s)" % (s["region"], ", ".join(self.rom_parts()) or "none"))
        if s["mode"] not in MODES or s["radius"] not in RADII or s["step"] not in STEPS:
            raise ValueError("bad mode / radius / step")
        if int(s["every"]) < 1:
            raise ValueError("--every must be >= 1")
        if not 1 <= int(s["stutter_len"]) <= STUTTER_MAX:
            raise ValueError("stutter length must be 1-%d frames" % STUTTER_MAX)
        if s["wiggle_mode"] not in WIGGLE_MODES:
            raise ValueError("wiggle mode must be one of %s" % ", ".join(WIGGLE_MODES))
        if not 1 <= int(s["wiggle_amount"]) <= 100:
            raise ValueError("wiggle amount must be 1-100")
        if str(s["wiggle_domain"]).startswith("state"):
            raise ValueError("wiggle works on memory, not on the savestate")
        if s["wiggle_domain"] != "auto" and s["wiggle_domain"] not in self.domains and self._maplen:
            raise ValueError("wiggle domain %r not available on %s" % (s["wiggle_domain"], self.emu.core_name))
        if not 1 <= int(s["dirty_amount"]) <= 100:
            raise ValueError("dirty contact amount must be 1-100")
        pins = self.pin_choices()
        bad = [p for p in parse_pins(s["dirty_pins"]).split("+") if p and p not in pins]
        if bad and self._maplen:
            if not pins:
                raise ValueError("%s has no cartridge ROM bus for dirty pins" % self.emu.core_name)
            raise ValueError("pin(s) %s not on this cart (it has A0..%s and D0..D7)" % (", ".join(bad), pins[-9]))
        # part 1 (live wiring): same rules as `romrot corrupt --stride/--bitmask`
        if (s["stride"] or s["bitmask"] is not None) and s["engine"] not in MASKABLE:
            raise ValueError("--stride/--bitmask work with %s, not %s" % (", ".join(MASKABLE), s["engine"]))
        if s["stride"] is not None and s["stride"] < 1:
            raise ValueError("--stride must be 1 or more")
        if s["bitmask"] is not None and not 0 < s["bitmask"] <= 0xFF:
            raise ValueError("--bitmask must be 0x01-0xFF")
        if s["stride"] and not 0 <= s["offset"] < s["stride"]:
            raise ValueError("--offset must be 0..stride-1")

    def set(self, **kw):
        s = dict(self.s, **kw)
        s["dirty_pins"] = parse_pins(s["dirty_pins"])
        for k in ("every", "intensity", "step", "length", "delay", "max_infinite", "wiggle_amount", "stutter_len", "offset",
                  "dirty_amount", "unit", "chunks"):
            s[k] = int(s[k])
        for k in ("stutter_reverse", "stutter_half", "dirty_code"):
            s[k] = s[k] in (True, 1) or str(s[k]).lower() in _TRUE
        for k in ("stride", "bitmask"):
            if s[k] is not None:
                s[k] = int(s[k])
        if str(s["region"]).lower() in ("", "none", "all", "0"):
            s["region"] = None
        if s["region"] != self.s.get("region") and s["region"] and "domain" not in kw:
            # a part that lives in work RAM is hit there; any other part is hit in the ROM file
            if s["region"] not in self.ram_parts() and s["domain"] == "ram":
                s["domain"] = next((d for d in ROM_DOMAINS if d in self.domains and self.domains[d].static), s["domain"])
        self.check(s)
        self.s = s
        del self.infinite[:max(0, len(self.infinite) - s["max_infinite"])]

    def start(self):
        self.active, self.since = True, 0
        self._snapshot()

    def _snapshot(self):
        """Clean savestate for restore; sameboy can't serialize before its first frame, so blasts wait for it."""
        if self.clean is None:
            try:
                self.clean = (self.emu.save_state(), self.t)
            except RuntimeError:
                pass
        return self.clean is not None

    def stop(self):
        self.active = False

    def clear(self):
        """Drop infinite and pending units (corruption already written stays)."""
        self.infinite, self.pending = [], []

    def restore(self):
        """Rewind to the clean savestate and clean ROM bytes; the corruptor keeps its on/off state."""
        self.clear()
        self.wig = dict(self._wig_clean(), held=self.wig["held"])
        self.rom.reset()
        self.rom.flush()
        self._rom_touched = False
        if self.clean is not None:
            self.emu.load_state(self.clean[0])
            self.t = self.clean[1]
        self.since = 0
        self._jumped()

    # -- rewind ring and slots
    def snapshot(self):
        """Everything needed to continue exactly from here: core state + corruptor state (+ ROM bytes if changed)."""
        st = self.emu.save_state()
        return {"n": self.n, "state": st, "t": self.t, "since": self.since, "active": self.active, "s": dict(self.s),
                "rng": self.rng.getstate(), "infinite": list(self.infinite),
                "pending": [dict(u, due=u["due"] - self.n) for u in self.pending],
                "rom": self.rom.current() if self._rom_touched else None, "frame": self.last_frame,
                "wrng": self.wrng.getstate(), "wig": dict(self.wig, hits=list(self.wig["hits"]))}

    def load_snapshot(self, snap):
        """Jump to a snapshot. Output frame numbers keep counting; pending distortion keeps its delay."""
        if snap["rom"] is None:
            self.rom.reset()
        else:
            self.rom.write(0, snap["rom"])
        self.rom.flush()
        self.emu.load_state(snap["state"])
        self.t, self.since, self.active, self.s = snap["t"], snap["since"], snap["active"], dict(snap["s"])
        self.rng.setstate(snap["rng"])
        self.infinite = list(snap["infinite"])
        self.pending = [dict(u, due=u["due"] + self.n) for u in snap["pending"]]
        self._rom_touched = snap["rom"] is not None
        self.wrng.setstate(snap["wrng"])
        self.wig = dict(snap["wig"], hits=list(snap["wig"]["hits"]))
        self.last_frame = snap["frame"]
        self.stut = None  # a jump through time ends any stutter; its history is from the wrong timeline
        self.recent.clear()
        self._jumped()
        return snap["frame"]

    def rewind_to(self, frame):
        """Load the newest ring snapshot taken at or before output frame `frame` (the oldest if none is that old);
        newer snapshots are dropped. Returns the frame number it went back to, or None if the ring is empty."""
        if not self.ring:
            return None
        older = [x for x in self.ring if x["n"] <= frame]
        snap = older[-1] if older else self.ring[0]
        while self.ring and self.ring[-1]["n"] > snap["n"]:
            self.ring.pop()
        self.load_snapshot(snap)
        self.last_rewind = snap["n"]
        return snap["n"]

    def rewind(self, seconds):
        """Scrub back about `seconds` of output (60 fps NES = 60 frames a second)."""
        return self.rewind_to(self.n - int(round(float(seconds) * self.emu.fps)))

    def save_slot(self, i):
        if not 1 <= int(i) <= 9:
            raise ValueError("slots are 1-9")
        self.slots[int(i)] = self.snapshot()

    def load_slot(self, i):
        """Returns False if the slot is empty."""
        snap = self.slots.get(int(i))
        if snap is None:
            return False
        self.load_snapshot(snap)
        return True

    def event(self, ev):
        """'start' 'stop' 'restore' 'clear' 'save=path' 'rewind=seconds' 'save_slot=N' 'load_slot=N'
        'wiggle=on|off' 'wiggle_tap' or 'key=value' (engine, domain, intensity, every, wiggle_mode, ...)."""
        k, _, v = ev.partition("=")
        if k in ("start", "stop", "restore", "clear"):
            getattr(self, k)()
        elif k == "save":
            self.save(v)
        elif k == "rewind":
            self.rewind(float(v or 2))
        elif k == "rewind_to":
            self.rewind_to(int(v))
        elif k == "reseed":
            self.s["seed"] = int(v)
            self.rng = random.Random(int(v))
            self.wrng = random.Random("wiggle:%d" % int(v))
        elif k == "wiggle":
            self.wiggle(v not in ("off", "0", "false", ""))
        elif k == "wiggle_tap":
            self.wiggle_tap()
        elif k == "stutter":
            self.stutter(v.lower() not in ("off", "0", "false", ""))
        elif k == "surgery":
            self.surgery(v or None)
        elif k in ("save_slot", "load_slot"):
            getattr(self, k)(int(v))
        elif k in ("lo", "hi", "stride", "bitmask"):
            self.set(**{k: None if v in ("", "none") else int(v, 0)})
        elif k in DEFAULTS and k != "seed":
            self.set(**{k: v})
            if k in ("dirty_pins", "dirty_amount"):
                self.dirty_log.append({"frame": self.n, "pins": self.s["dirty_pins"], "amount": self.s["dirty_amount"]})
        else:
            raise ValueError("unknown live event %r" % ev)
        self.events_done.append([self.n, ev])

    # -- sound
    def hear(self, on=True):
        """Keep the console's sound from now on: after each frame(), last_audio holds that frame's samples (16-bit
        stereo at emu.sample_rate). Hearing never changes the picture, the blasts or the recipe."""
        if on and self.emu.audio is None:
            self.emu.capture_audio(True)
        elif not on:
            self.emu.capture_audio(False)
            self.last_audio = b""
            self.recent_audio.clear()

    @property
    def hearing(self):
        return self.emu.audio is not None

    def _jumped(self):
        """A jump through time: whatever sound the core still holds belongs to the old timeline."""
        if self.emu.audio is not None:
            self.emu.take_audio()
        self.recent_audio.clear()
        self.audio_jumps += 1

    # -- beat repeat
    def stutter(self, on=True):
        """Hold (on) to loop the last `stutter_len` output frames (backwards with stutter_reverse, at half speed with
        stutter_half); off returns to live play. The game keeps running underneath, so release lands where it would
        have been. Only what has been output so far can loop (a hold in the first frames loops fewer)."""
        if not on:
            if self.stut:
                self.stutter_log[-1]["stop"] = self.n
                self.audio_jumps += 1
            self.stut = None
            return
        buf = list(self.recent)[-int(self.s["stutter_len"]):]
        if not buf:
            return
        if self.stut:
            self.stutter_log[-1]["stop"] = self.n
        abuf = list(self.recent_audio)[-len(buf):] if self.hearing else []
        self.stut = {"buf": buf, "tick": 0, "abuf": abuf if len(abuf) == len(buf) else []}
        self.audio_jumps += 1
        self.stutter_log.append({"start": self.n, "frames": len(buf), "reverse": self.s["stutter_reverse"],
                                 "half": self.s["stutter_half"], "stop": None})

    def _stutter_out(self):
        st, s = self.stut, self.s
        k = (st["tick"] // (2 if s["stutter_half"] else 1)) % len(st["buf"])
        st["tick"] += 1
        i = len(st["buf"]) - 1 - k if s["stutter_reverse"] else k
        if self.hearing:  # the loop's own sound with its picture (backwards too), never the game running underneath
            a = st.get("abuf") or []
            a = a[i] if i < len(a) else b""
            if a and s["stutter_reverse"]:
                a = np.frombuffer(a, "<u4")[::-1].tobytes()
            self.last_audio = a
        return st["buf"][i]

    # -- wiggle the cart
    @staticmethod
    def _wig_clean():
        return {"held": False, "left": 0, "age": 0, "hits": []}

    def wiggle_dom(self):
        d = self.s["wiggle_domain"]
        if d == "auto" and getattr(self, "_psx_wiggle", None) is not None:
            return self._psx_wiggle
        if d == "auto":
            d = next((x for x in WIGGLE_AUTO if x in self.domains), None)
        return self.domains.get(d)

    def wiggle(self, on=True):
        """Hold (on) or let go of the cart. In tap mode a hold is one tap; sag snaps clean on release."""
        if on and self.s["wiggle_mode"] == "tap":
            return self.wiggle_tap()
        self.wig["held"] = bool(on)
        if not on:
            self.wig.update(left=0, age=0, hits=[])

    def wiggle_tap(self):
        """One knock: a burst of 1-6 frames (longer with a higher amount)."""
        self._wig_burst(1 + int(round(self.s["wiggle_amount"] / 20.0)))

    def _wig_new_hits(self, n, dom):
        lo, hi = dom.lo, dom.hi
        step, run = max(1, self.s["step"]), max(1, self.s["length"])
        out = []
        for _ in range(n):
            if hi - lo < 1:
                break
            a = lo + self.wrng.randrange(max(1, (hi - lo) // step)) * step
            m = min(run, hi - a)
            if dom.prot.is_protected(a, a + m):
                continue
            out.append([a, bytes(self.wrng.randrange(1, 256) for _ in range(m)).hex()])
        return out

    def _wig_burst(self, frames):
        dom = self.wiggle_dom()
        if dom is None:
            return
        self.wig.update(left=frames, hits=self._wig_new_hits(wiggle_hits(self.s["wiggle_amount"]), dom))
        self.wiggle_log.append({"frame": self.n, "mode": self.s["wiggle_mode"], "domain": dom.name, "frames": frames,
                                "hits": len(self.wig["hits"])})

    def _wig_step(self):
        """Decide this frame's damage: bursts for dirty/tap, a growing pile for sag."""
        w, s = self.wig, self.s
        if w["left"] > 0:
            w["left"] -= 1
            return w["hits"]
        if w["held"] and s["wiggle_mode"] == "sag":
            dom = self.wiggle_dom()
            if dom is None:
                return []
            w["age"] += 1
            n = wiggle_hits(s["wiggle_amount"])
            want = min(8 * n, int(n * w["age"] / (2.0 * self.emu.fps)))  # one burst's worth every 2 s, up to 8
            if want > len(w["hits"]):
                w["hits"] += self._wig_new_hits(want - len(w["hits"]), dom)
            return w["hits"]
        w["hits"] = []
        if w["held"] and s["wiggle_mode"] == "dirty":
            if self.wrng.random() < 0.03 + 0.37 * s["wiggle_amount"] / 100.0:
                self._wig_burst(self.wrng.randint(1, 6))
                w["left"] -= 1
                return w["hits"]
        return []

    def _wig_apply(self):
        hits = self._wig_step() if (self.wig["held"] or self.wig["left"] > 0) else []
        dom = self.wiggle_dom() if hits else None
        for a, mask in hits:
            if dom is None:
                break
            old = dom.read(a, len(mask) // 2)
            new = bytes(x ^ y for x, y in zip(old, bytes.fromhex(mask)))
            dom.write(a, new)
            self._wig_live.append((dom, a, new, old))
        self.wig_bytes = sum(len(x[2]) for x in self._wig_live)

    def _wig_restore(self):
        """Put garbled bytes back; a byte the game rewrote this frame keeps the game's value."""
        for dom, a, new, old in reversed(self._wig_live):
            cur = dom.read(a, len(new))
            dom.write(a, bytes(o if c == x else c for c, x, o in zip(cur, new, old)))
        self._wig_live = []

    # -- dirty cartridge contacts
    def dirty_dom(self):
        """The cart's ROM bus: the whole image (header left out), else PRG, else nothing (PSX has no cart)."""
        return next((self.domains[d] for d in ("rom", "prg", "banked") if d in self.domains), None)

    def pin_choices(self):
        """Every pin this cart has: A0..An (enough address lines for the ROM) then D0..D7."""
        dom = self.dirty_dom()
        if dom is None:
            return []
        bits = max(1, min(32, (dom.hi - dom.lo - 1).bit_length()))
        return ["A%d" % i for i in range(bits)] + list(DATA_PINS)

    def toggle_pin(self, pin):
        """The pins with `pin` flipped (for a pin-picker): returns the new 'A3+D5' string, does not set it."""
        cur = set(p for p in self.s["dirty_pins"].split("+") if p)
        cur ^= {parse_pins(pin)}
        return parse_pins("+".join(cur))

    def _code_ranges(self):
        """ROM byte ranges holding the program (spared unless dirty_code), from the cart's own map (onebyte zones)."""
        if not hasattr(self, "_code"):
            from .onebyte import zones_for
            fmt = detect(self.rom.orig)
            plo, phi = fmt.zones.get("prg", (0, 0))
            # NES art carts: onebyte names the last 8 KB, but the whole UNROM fixed bank (last 16 KB, vectors too) is
            # the player and its tables; a bad read there stalls the slideshow (verified )
            self._code = [(max(plo, phi - 0x4000), phi) if hi == phi - 6 else (lo, hi)
                          for z, lo, hi in zones_for(self.rom_path, self.rom.orig) if z == "code"]
        return self._code

    def _rom_view(self):
        if self.rom.base:
            return np.ctypeslib.as_array((C.c_uint8 * len(self.rom.orig)).from_address(self.rom.base))
        return np.frombuffer(self.rom.img, dtype=np.uint8)

    def _dirty_apply(self):
        self.dirty_bytes, self.dirty_levels = 0, {}
        pins = [p for p in self.s["dirty_pins"].split("+") if p]
        dom = self.dirty_dom() if pins and self.n and self._maplen else None  # mgba maps its ROM on frame 1
        if dom is None:
            return
        lo, hi = dom.lo, dom.hi
        plans = []
        for pin in pins:
            pos, level = dirty_plan(self.s["seed"], pin, self.n, self.emu.fps, self.s["dirty_amount"], lo, hi)
            self.dirty_levels[pin] = level
            k = int(pin[1:])
            if pos is None:
                continue
            if pin[0] == "A":
                if k >= (hi - lo).bit_length():
                    continue
                src = lo + ((pos - lo) ^ (1 << k))
                keep = src < hi
                pos, src = pos[keep], src[keep]
            else:
                src = None
            spare = list(dom.prot.protected) + ([] if self.s["dirty_code"] else self._code_ranges())
            if spare:
                keep = np.ones(len(pos), bool)
                for ps, pe in spare:
                    keep &= (pos < ps) | (pos >= pe)
                pos, src = pos[keep], (src[keep] if src is not None else None)
            if len(pos):
                plans.append((k, pos, src))
        if not plans:
            return
        arr = self._rom_view()
        allpos = np.unique(np.concatenate([p for _, p, _ in plans]))
        orig = arr[allpos].copy()
        for k, pos, src in plans:  # pins in order: a byte through two bad pins takes both faults
            arr[pos] = arr[src] if src is not None else arr[pos] ^ np.uint8(1 << k)
        if not self.rom.base:
            self.rom.dirty = True
        self._dirty_live = (allpos, orig)
        self.dirty_bytes = int(np.count_nonzero(arr[allpos] != orig))
        self.dirty_total += self.dirty_bytes

    def _dirty_restore(self):
        allpos, orig = self._dirty_live
        self._rom_view()[allpos] = orig
        if not self.rom.base:
            self.rom.dirty = True  # the core still holds the bad reads; the next frame's flush reloads
        self._dirty_live = None

    # -- corruption
    def _range(self, dom):
        """Blast range: the domain (a ROM zone) narrowed by lo/hi, which are offsets in the domain (file offsets for ROM)."""
        lo, hi = dom.lo, dom.hi
        spans = self.region_spans(dom)
        if spans:  # one named part; a part in several pieces gets one piece per blast, by size
            w = [max(0, min(b, hi) - max(a, lo)) for a, b in spans]
            if sum(w):
                a, b = self.rng.choices(spans, weights=w)[0]
                lo, hi = max(lo, a), min(hi, b)
        if self.s["lo"] is not None:
            lo = max(lo, self.s["lo"])
        if self.s["hi"] is not None:
            hi = min(hi, self.s["hi"])
        for ps, pe in dom.prot.protected:
            if ps <= lo < pe:
                lo = pe
        return lo, hi

    def blast(self):
        if self.s["domain"].startswith("state"):
            self._state_domains()
            if self.s["domain"] not in self.domains:
                raise ValueError("no stretch %r in this core's state (have: %s)" % (
                    self.s["domain"], ", ".join(sorted(d for d in self.domains if d.startswith("state:")))))
            self.surgeon.fresh = True
        s, dom = self.s, self.domains[self.s["domain"]]
        lo, hi = self._range(dom)
        if hi - lo < max(s["step"], 2):
            return []
        eng, units = s["engine"], []
        if eng in INFINITE or eng == "distortion":
            ctx = _Ctx(self.rng, dom.prot, lo, hi, s["step"], s["radius"])
            w = s["length"] if eng == "pipe" else s["step"]
            for _ in range(s["intensity"]):
                a = ctx.pick(w)
                if a is None:
                    continue
                if eng == "hellgenie":
                    u = {"kind": "set", "addr": a, "data": bytes(self.rng.randrange(256) for _ in range(w)).hex()}
                elif eng == "freeze":
                    u = {"kind": "set", "addr": a, "data": dom.read(a, w).hex()}
                elif eng == "pipe":
                    b = ctx.pick(w)
                    if b is None:
                        continue
                    u = {"kind": "pipe", "src": a, "addr": b, "len": w}
                else:
                    u = {"kind": "set", "addr": a, "data": dom.read(a, w).hex(), "due": self.n + s["delay"]}
                u["domain"] = dom.name
                units.append(u)
            if eng == "distortion":
                self.pending += units
            elif dom.static:
                self._rom_touched = True
                for u in units:
                    self._apply(u)
            else:
                self.infinite += units
                del self.infinite[:max(0, len(self.infinite) - s["max_infinite"])]
        else:
            snap = dom.read(0, dom.size)
            _, layer = corrupt(snap, eng, s["mode"], "all", lo, hi, s["step"], s["intensity"],
                               self.rng.randrange(1, 1 << 31), s["radius"], s["length"], s["delay"],
                               stride=s["stride"], offset=s["offset"], bitmask=s["bitmask"],
                               **({"unit": s["unit"], "op": s["op"], "chunks": s["chunks"]} if eng == "units" else {}))
            self._rom_touched |= dom.static
            for u in layer["units"]:
                u = dict(u, kind="set", domain=dom.name)
                self._apply(u)
                units.append(u)
        self.log.append({"frame": self.n, "engine": eng, "mode": s["mode"], "domain": dom.name, "region": s.get("region"), "intensity": s["intensity"],
                         "radius": s["radius"], "step": s["step"], "units": units})
        return units

    def _guard_player_code(self):
        """PlayStation carts made by romrot (a `<exe>.map.json` sits beside them): the few hundred bytes of hand-written
        MIPS player at the start of RAM are fenced off from RAM blasts. One flipped byte in there sends the PlayStation
        core (pcsx_rearmed) off the rails and SEGFAULTS the whole app (found with a Meshy model, VECTOR on RAM, byte
        0x100C0 -> 0). Everything the art is made of (verts, faces, order, texture, camera, lens...) stays breakable."""
        self._psx_wiggle = None
        ram = self.domains.get("ram")
        if ram is None or self.emu.core_name != "pcsx_rearmed":
            return
        mp = Path(str(self.rom_path) + ".map.json")
        lo, hi = 0x11000, ram.size  # no map: wiggle only well above the start of the program
        if mp.exists():
            try:
                regs = json.loads(mp.read_text()).get("ram_regions", {})
                start, end = min(v[0] for v in regs.values()), max(v[1] for v in regs.values())
                if 0x10000 < start <= 0x20000 and end <= ram.size:
                    ram.prot.protected.append((0x10000, start))
                    lo, hi = start, end
            except (ValueError, TypeError, OSError):
                pass
        # WIGGLE on a PlayStation cart: the cart image is not live memory (the whole core would reload every frame and
        # may refuse a damaged image), so the flaky contact garbles the art in RAM instead, never the player code.
        self._psx_wiggle = Domain("ram", ram.size, ram.read, ram.write, lo=lo, hi=hi)

    def _apply(self, u):
        dom = self.domains[u["domain"]]
        if not dom.static and dom.prot.protected:
            n = u["len"] if u["kind"] == "pipe" else len(u["data"]) // 2
            if dom.prot.is_protected(u["addr"], u["addr"] + n):
                return  # fenced off (see _guard_player_code)
        if u["kind"] == "pipe":
            dom.write(u["addr"], dom.read(u["src"], u["len"]))
        else:
            dom.write(u["addr"], bytes.fromhex(u["data"]))

    def frame(self):
        """Advance one frame: maybe blast, re-apply live units, run the core. Returns the RGB frame."""
        if self.ring_every and self.n % self.ring_every == 0:
            try:
                self.ring.append(self.snapshot())
            except RuntimeError:  # sameboy can't serialize before its first frame
                pass
        if self.active and self._snapshot():
            if self.since % self.s["every"] == 0:
                self.blast()
            self.since += 1
        for u in self.infinite:
            self._apply(u)
        due = [u for u in self.pending if u["due"] <= self.n]
        if due:
            self.pending = [u for u in self.pending if u["due"] > self.n]
            for u in due:
                self._apply(u)
        self.surgeon.flush()
        self._wig_apply()
        self._dirty_apply()
        self.rom.flush()
        self.emu.buttons = self._buttons()
        f = self.emu.step()
        if self._dirty_live:
            self._dirty_restore()
        if self._wig_live:
            self._wig_restore()
        if len(self.emu.memmap) != self._maplen:
            self._refresh()
        self.t += 1
        self.n += 1
        if "state" not in self.domains:
            self._state_domains()
        self.last_frame = f
        self.recent.append(f.copy())
        if self.emu.audio is not None:
            self.last_audio = self.emu.take_audio()
            self.recent_audio.append(self.last_audio)
        return self._stutter_out() if self.stut else f

    def _refresh(self):
        """The core (re)registered its memory map: rebuild domains (ROM pointer only if nothing was changed yet)."""
        self._maplen = len(self.emu.memmap)
        if self.rom.current() == self.rom.orig and not self.rom.dirty:
            self.rom = RomImage(self.emu)
        self.domains = domains(self.emu, self.rom)
        self._state_domains()
        self.check(self.s)

    def _buttons(self):
        if self.pad != "script":
            return 0
        if not hasattr(self, "_timeline") or len(self._timeline) <= self.t:
            self._timeline = button_timeline(self.t + 3600, boot_quiet(self.emu.rom))
        b = self._timeline[self.t]
        return 0 if b is None else 1 << BUTTONS[b]

    # -- stockpile
    def settings(self):
        return dict(self.s, pad=self.pad)

    def save(self, path, frames=None, events=None):
        """Write a live recipe (replayable with `romrot live --recipe`), plus the ROM layer if the image changed."""
        cur = self.rom.current()
        units, i = [], 0
        while i < len(cur):  # contiguous runs of changed bytes
            if cur[i] != self.rom.orig[i]:
                j = i
                while j < len(cur) and cur[j] != self.rom.orig[j]:
                    j += 1
                units.append({"addr": i, "data": cur[i:j].hex()})
                i = j
            else:
                i += 1
        rec = {"romrot_live": LIVE_VERSION,
               "rom": {"path": str(self.rom_path.resolve()), "name": self.rom_path.name, "sha1": sha1(self.rom.orig),
                       "size": len(self.rom.orig), "core": self.emu.core_name,
                       **({"as": self.emu.as_} if self.emu.as_ else {})},  # the wrong-console preset is part of the recipe
               "initial": getattr(self, "initial", self.settings()),
               "events": events if events is not None else getattr(self, "script", []),
               "frames": self.n if frames is None else frames,
               "saved_at_frame": self.n, "settings_now": self.settings(),
               "infinite_units": self.infinite, "blasts": self.log, "wiggles": self.wiggle_log, "stutters": self.stutter_log,
               "dirty_pins": self.dirty_log, "surgeries": self.surgery_log}
        if units:
            fmt = detect(self.rom.orig)
            rec["rom_layer"] = {"romrot_recipe": RECIPE_VERSION,
                                "rom": {"path": rec["rom"]["path"], "name": self.rom_path.name, "sha1": sha1(self.rom.orig),
                                        "size": len(self.rom.orig), "format": fmt.name},
                                "layers": [{"engine": "live", "zone": "all", "units": units}], "output_sha1": sha1(cur)}
        Path(path).write_text(json.dumps(rec, indent=1) + "\n")
        if units:
            Path(path).with_name(Path(path).stem.replace(".live", "") + ".rom.recipe.json").write_text(json.dumps(rec["rom_layer"], indent=1) + "\n")
        from .prov import stamp_recipe  # <live.json>.provenance.json beside it
        stamp_recipe(path, rec)
        return rec

    def close(self):
        self.emu.close()


def parse_events(text):
    """'60:start,300:engine=freeze,600:restore' -> [(60, 'start'), ...] in order."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if part:
            f, _, ev = part.partition(":")
            out.append((int(f), ev.strip()))
    return out


def run_live(rom, frames, seed=1, events=(), record=None, save=None, pad="script", start_at=0, core=None, scale=3, log=None, as_=None,
             auto_rewind=False, metrics=None, auto_rewind_mode="reseed", audio=None, **settings):
    """Headless live session. Returns (Live, sha1 of every output frame).
    auto_rewind: when the break detector fires, rewind to 1 s before the break and either carry on with a new seed
    (mode "reseed", halving intensity after repeated breaks) or stop corrupting (mode "stop"); the events go into
    the recipe, so a replay needs no detector. metrics: a list that gets the detector's per-frame metric.
    audio: put the console's sound in the --record MP4. None = only for carts whose map says synesthesia."""
    from .controls import ControlBus, AutoRewind
    lv = Live(rom, seed=seed, pad=pad, core=core, as_=as_, **settings)
    lv.initial = lv.settings()
    evs = list(events)
    if start_at is not None and not any(e == "start" for _, e in evs):
        evs.insert(0, (start_at, "start"))
    evs.sort(key=lambda fe: fe[0])  # stable: same-frame events keep their order
    lv.script = [[f, e] for f, e in evs]
    if audio is None:
        from .frames import wants_sound
        audio = wants_sound(rom)
    if record and audio:
        from .frames import AvWriter
        lv.hear(True)
        w = AvWriter(record, fps=round(lv.emu.fps), scale=scale, rate=lv.emu.sample_rate, emu_fps=lv.emu.fps)
    else:
        w = Mp4Writer(record, fps=round(lv.emu.fps), scale=scale) if record else None
    h = hashlib.sha1()
    k = 0
    det = BreakDetector() if auto_rewind or metrics is not None else None
    bus = ControlBus(lv)
    ar = AutoRewind(mode=auto_rewind_mode)
    try:
        for i in range(frames):
            while k < len(evs) and evs[k][0] <= i:
                lv.event(evs[k][1])
                if log:
                    log("frame %d: %s" % (i, evs[k][1]))
                k += 1
            v0 = getattr(lv.emu, "video_frames", 0)
            f = lv.frame()
            h.update(f.tobytes())
            if w and lv.hearing:
                w.add(f, lv.last_audio)
            elif w:
                w.add(f)
            if det is not None:
                hit = det.update(f, getattr(lv.emu, "video_frames", 0) != v0, lv.active)
                if metrics is not None:
                    metrics.append(det.metric)
                if hit and auto_rewind:
                    msg = ar.handle(bus, det)
                    lv.script += [[lv.n, e] for e in ar.events]
                    if log:
                        log("frame %d: %s" % (i, msg))
    finally:
        if w:
            w.close()
    if save:
        lv.save(save, frames)
    return lv, h.hexdigest()


def load_live_recipe(path):
    rec = json.loads(Path(path).read_text())
    if rec.get("romrot_live") != LIVE_VERSION:
        raise ValueError("%s is not a romrot live recipe" % path)
    return rec
