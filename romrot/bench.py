"""`romrot bench`: the Workbench, a gaudy fake 2002 plugin window around a live corruption session.

Two halves:
- `Bench` (no pygame): owns the Live + ControlBus and turns every GUI action (knob, selector, BLAST, REWIND, pads,
  presets, DICE) into bus changes, so `bench.sessions[i]["log"]` replays headlessly with controls.replay(). REC and
  OPEN ROM are outputs/session switches, not bus events: a new ROM starts a new session (own log).
- `run_bench` (pygame): skin painting, widgets, mouse/keyboard, drag-and-drop, and `script` (timed synthetic mouse
  and key events, the same code path as a real mouse) for unattended demos/tests.

Skins live in romrot/skins/<name>/: skin.json (colours, names, painter) plus either faceplate.png, a painter.py with
`paint(w, h, skin, rng) -> HxWx3 uint8`, or a built-in painter named in skin.json ("brushed"). All art is procedural.
"""
from . import platform
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from .controls import PARAMS, ControlBus, KeyboardInput, Mp4Sink, cycle, speaker_state
from .corrupt import ENGINES, RADII, STEPS
from .live import WIGGLE_MODES
from .runtime import resource_root
from . import safety
from .tour import STEPS as TOUR_STEPS

LENGTHS = (2, 4, 16, 64, 256, 1024)  # RUN LENGTH selector stops (pipe/lerp/smash/shift/swap/freeze/cluster)
STRIDES = (0,) + STEPS # 0 = off (byte-identical)
BITMASKS = (0, 0x01, 0x03, 0x07, 0x0F, 0x1F, 0x3F, 0x7F, 0xFF) # 0 = off (all bits)

LOGO_MAX_W = 300
SKIN_DIR = resource_root() / "romrot" / "skins"
W, H = 1140, 850
SCREEN = (218, 128, 720, 480)  # the emulator well (game integer-scaled and centred in it)
PIN_ROW = 32  # address contacts drawn in the DIRTY PINS tray (a cart shows as many as its ROM needs)
KNOBS = {"intensity": ("INTENSITY", (107, 432)), "every": ("RATE", (107, 568))}
MINI_KNOBS = {"wiggle_amount": ("HOW BAD", (584, 694)), "offset": ("OFFSET", (650, 694))}  # r = 20, bottom strip
PACK_WORDS = {"legacy": "ORIGINAL", "rows": "ROWS", "columns": "COLUMNS", "hilbert": "CURVY"}
PACK_HELP = {"legacy": "the tile bank in its original order", "rows": "tiles numbered in the order they first appear reading across",
             "columns": "tiles numbered in the order they first appear reading down", "hilbert": "tiles numbered along a winding curve over the picture"}
SEL_COLS = (436, 568)  # header grid: two columns of < value > selectors left of the LCD
HARVEST_SECONDS = 10
DRAWER_SLOTS = 6
WIGGLE_NAMES = {"dirty": "DIRTY CONTACT", "sag": "SLOW SAG", "tap": "TAP"}
REWIND_STEP_FRAMES = 4  # while REWIND is held: one ring snapshot (15 frames) further back every 4 frames


# ----------------------------------------------------------------- controller (no pygame)
class Bench:
    """Every Workbench action -> ControlBus. act(name, arg, shift) returns a short status for the LCD."""

    def __init__(self, rom, seed=1, core=None, stash_dir="stockpile", rec_dir="recordings", live_factory=None,
                 harvest_dir="harvest", session=None, **settings):
        self.seed, self.core, self.settings0 = seed, core, settings
        self.as_ = settings.pop("as_", None) # the wrong-console preset (AS selector); None = the real machine
        self.audio = settings.pop("audio", None) # REC/HARVEST sound; None = only synesthesia carts
        self.listen = False # the window's speaker wants the sound every frame
        self.stash_dir, self.rec_dir = stash_dir, rec_dir
        self.harvest_root = Path(harvest_dir)
        self.session_dir = self.harvest_root / (session or time.strftime("session-%Y%m%d-%H%M%S"))
        self.make_console, self.pending, self.piece_n, self.art = "nes", [], 0, None
        self.packing = "legacy" # GBA tile-bank order for MAKE ROM; legacy = today's bytes
        self.live_factory = live_factory
        self.sessions, self.rec, self.rec_path, self.rec_error = [], None, None, None
        self.preset_name, self.dice_n = "(none)", 0
        self.meter = {"mem": 0.0, "blast": 0.0, "peak_mem": 0.0, "peak_blast": 0.0}
        self.mash_mode, self.mash_picks, self.mash_n, self.mashed = "breed", [], 0, None
        self._prev_mem = None
        self.load(rom)

    # -- session
    def load(self, rom):
        from . import hunt as Hn
        from . import presets as PR
        old = getattr(self, "lv", None)
        if old is not None:
            self.harvest_finish()
            self.rec_stop()
            old.close()
        if self.live_factory:
            lv = self.live_factory(rom)
        else:
            from .live import Live
            lv = Live(rom, seed=self.seed, core=self.core, as_=self.as_, **self.settings0)
        self.lv, self.rom = lv, Path(rom)
        self.bus = lv.bus = ControlBus(lv)
        self.console = Hn.kind_of(rom)
        items = PR.all_presets()
        favs, rejs = PR.lists(presets=items)
        live_ok = lambda x: bool((x["recipe"].get("live") or {}).get("layers"))  # static-only presets need the ROM rebuilt
        self.presets = [x for _, x in items if x["console"] == self.console and x["slug"] not in rejs and live_ok(x)]
        self.favs = [x for x in self.presets if x["slug"] in favs]
        self.preset_i, self._prev_mem, self._last = -1, None, None
        self._hear()
        self.sessions.append({"rom": str(rom), "seed": self.seed, "settings": dict(self.settings0), "log": self.bus.log})
        return "loaded " + self.rom.name

    def close(self):
        self.harvest_finish()
        self.rec_stop()
        self.lv.close()

    # -- sound
    def record_sound(self):
        """Do REC and HARVEST clips carry the console's sound? Synesthesia carts: yes unless --no-audio; others:
        only with --audio (so every older clip stays byte-identical)."""
        from .frames import wants_sound
        return bool(self.audio) if self.audio is not None else wants_sound(self.rom)

    def _hear(self):
        hear = getattr(self.lv, "hear", None)
        if hear is not None and (self.listen or self.record_sound()):
            hear(True)

    def _clip_audio(self):
        """Mp4Sink's audio argument for a new clip: (sample rate, console fps), or None for a silent clip."""
        lv = self.lv
        if not self.record_sound() or getattr(lv, "hear", None) is None or not getattr(lv.emu, "sample_rate", 0):
            return None
        lv.hear(True)
        return (lv.emu.sample_rate, lv.emu.fps)

    # -- frames
    def frame(self):
        lv = self.lv
        nblast = len(lv.log)
        f = self._last = lv.frame()
        units = sum(len(b["units"]) * max(1, b.get("step", 1)) for b in lv.log[nblast:]) + len(lv.infinite) + lv.wig_bytes
        self.meter["blast"] = units
        dom = lv.domains.get(lv.s["domain"])
        if dom is not None and not dom.static and dom.size <= (1 << 20):  # ROM only changes by blasts: count those
            cur = np.frombuffer(bytes(dom.read(0, dom.size)), dtype=np.uint8)
            prev = self._prev_mem
            self.meter["mem"] = int(np.count_nonzero(cur != prev)) if prev is not None and prev.shape == cur.shape else 0
            self._prev_mem = cur.copy()
        else:
            self.meter["mem"] = units
        for k in ("mem", "blast"):
            self.meter["peak_" + k] = max(self.meter[k], self.meter["peak_" + k] * 0.97)
        info = {"audio": getattr(lv, "last_audio", b"")}
        if self.rec:
            try:
                self.rec.write(f, info)
            except Exception as ex:  # a recording problem must never look like a core crash (that used to restore clean + reload the cart)
                self.rec_error = "REC stopped: %s" % str(ex)[:60]
                try:
                    self.rec_stop()
                except Exception:
                    self.rec = None
        for h in list(self.pending):
            h["sink"].write(f, info)
            h["left"] -= 1
            if h["left"] <= 0:
                self._harvest_close(h)
        return f

    # -- factory: art in
    def make(self, src):
        """Convert the art (path, folder or list of paths) into a ROM for self.make_console and load it as a new session."""
        from . import factory
        name = Path(src[0] if isinstance(src, (list, tuple)) else src).stem
        out = self.session_dir / "made" / ("%s-%s" % (name[:40], time.strftime("%H%M%S")))
        rom, note = factory.make_rom(src, self.make_console, out, packing=self.packing)
        self.art = str(src[0] if isinstance(src, (list, tuple)) else src)
        self.load(rom)
        return "made %s: %s" % (rom.name, note.strip() or "loaded")

    # -- factory: harvest out
    def harvest(self, seconds=HARVEST_SECONDS):
        """Save the current glitch as a piece folder: live recipe (stash), 4x still, thumbnail, meta, and a 10 s MP4 that
        keeps recording as frames run (it finishes by itself). It also gets provenance + a becoming GIF/MP4/filmstrip."""
        lv = self.lv
        self.piece_n += 1
        d = self.session_dir / ("piece-%02d-%s" % (self.piece_n, self.rom.stem))
        d.mkdir(parents=True, exist_ok=True)
        recipe = self.bus.fire("stash", str(d), "bench")
        recipe = Path(recipe).rename(d / "recipe.live.json")
        frame = self._last if self._last is not None else self.frame()
        meta = {"piece": self.piece_n, "rom": str(self.rom), "console": self.console, "seed": self.seed,
                "settings": dict(self.settings0), "frames": lv.n, "preset": self.preset_name, "source_art": self.art,
                "engine": lv.s["engine"], "domain": lv.s["domain"], "intensity": lv.s["intensity"],
                "recipe": recipe.name, "still": "still-4x.png", "clip": "clip.mp4", "clip_seconds": seconds,
                "log": [e for e in self.bus.log if e["name"] != "stash"], "harvested": time.strftime("%Y-%m-%d %H:%M:%S")}
        if self.mashed and Path(self.mashed["rom"]) == self.rom:  # keeping a MASH child: its recipe names the parents
            meta["mash"] = self.mashed
        from . import factory
        cart = self._write_cart(d)
        if cart:
            meta["cart"], meta["cart_notes"] = cart
        factory.write_piece(d, frame, meta)
        from .becoming import harvest_story # provenance + becoming.gif/mp4/strip.png in the piece folder
        harvest_story(d, meta, frame, self.rom, log=lambda m: None)
        sink = Mp4Sink(d / "clip.mp4", fps=round(lv.emu.fps), scale=3, audio=self._clip_audio())
        self.pending.append({"sink": sink, "left": int(seconds * round(lv.emu.fps)), "dir": d})
        return "harvested piece %d (clip records for %ds)" % (self.piece_n, seconds)

    def _write_cart(self, d):
        """Save the glitched cartridge bytes as a playable file (cart.nes/.gb/.gbc/.gba/.md) for flash carts and real hardware.
        Game Boy, GBA and Mega Drive header checksums are re-made so the cart is not refused for a stale checksum.
        Only ROM damage is in the file: RAM/state-only glitches live in the recipe, not the cart.
        Returns (file name, note list) or None."""
        from . import formats
        try:
            orig = bytes(self.lv.rom.orig)
            data = bytearray(self.lv.rom.current())
        except Exception:
            return None
        if not data:
            return None
        notes = []
        fmt = formats.detect(orig)
        if fmt._fixup:
            before = bytes(data)
            fmt.fix(data)
            if bytes(data) != before:
                notes.append("header checksums re-made")
        if fmt.name in ("gb", "gbc"):
            notes += formats.gb_header_problems(data)
        name = "cart" + (self.rom.suffix.lower() or ".bin")
        (Path(d) / name).write_bytes(bytes(data))
        return name, notes

    def _harvest_close(self, h):
        if h in self.pending:
            self.pending.remove(h)
            h["sink"].close()
            try:  # the clip finishes after HARVEST: give it the piece's record now
                from . import prov
                rec = json.loads((h["dir"] / "becoming" / "story.json").read_text()).get("record")
                if rec:
                    prov.stamp(h["dir"] / "clip.mp4", rec, log=lambda m: None)
            except Exception:
                pass

    def harvest_finish(self):
        for h in list(self.pending):
            self._harvest_close(h)

    def stockpile(self, limit=DRAWER_SLOTS):
        """Newest harvested pieces across every session folder: [(meta, dir)]."""
        rows = []
        for m in self.harvest_root.glob("session-*/piece-*/meta.json") if self.harvest_root.is_dir() else []:
            try:
                rows.append((json.loads(m.read_text()), m.parent))
            except ValueError:
                continue
        rows.sort(key=lambda r: (r[0].get("harvested", ""), str(r[1])), reverse=True)
        return rows[:limit]

    def recall(self, i):
        """Load a stockpile entry: its ROM, then its recorded bus log played forward to the frame it was harvested at."""
        from .controls import ScriptedInput
        rows = self.stockpile()
        if not 0 <= i < len(rows):
            return "slot %d is empty" % (i + 1)
        meta, d = rows[i]
        if not Path(meta["rom"]).exists():
            return "that piece's ROM is gone (%s)" % Path(meta["rom"]).name
        self.seed = meta["seed"]
        self.load(meta["rom"])
        src = ScriptedInput(meta["log"])
        while self.lv.n < meta["frames"]:
            src.poll(self.bus)
            self._last = self.lv.frame()
        self.preset_name = meta.get("preset", "(none)")
        return "recalled piece %d (frame %d)" % (meta["piece"], meta["frames"])

    # -- MASH: two stockpile pieces -> a child ROM, loaded as a new session to preview; HARVEST keeps it
    def mash_pick(self, i):
        rows = self.stockpile()
        if not 0 <= i < len(rows):
            return "slot %d is empty" % (i + 1)
        if i in self.mash_picks:
            self.mash_picks.remove(i)
            return "unpicked #%d" % (i + 1)
        self.mash_picks.append(i)
        if len(self.mash_picks) < 2:
            return "parent A = #%d; pick parent B" % (i + 1)
        a, b = self.mash_picks
        self.mash_picks = []
        return self.mash(a, b)

    def mash(self, i, j, mode=None):
        """Mash stockpile slots i (A) and j (B) with self.mash_mode; the child loads in the well."""
        from . import mash as M
        rows = self.stockpile()
        if not (0 <= i < len(rows) and 0 <= j < len(rows)):
            return "pick two filled slots"
        mode = mode or self.mash_mode
        A, B = M.load_source(rows[i][1]), M.load_source(rows[j][1])
        self.mash_n += 1
        seed = self.seed * 1000 + self.mash_n
        if mode == "breed":
            if not M.flat(A["layers"]) and not M.flat(B["layers"]):
                return "both pieces only glitched RAM: blast ROM/CHR/PRG before harvesting to breed (or try GRAFT)"
            res, rec = M.mash_breed(A, B, 0, seed)
        elif mode == "layers":
            res, rec = M.mash_layers(A, [B])
        else:
            fa = M.detect(A["glitched"])
            zone = next((z for z in ("chr", "frames", "banked") if z in fa.zones and fa.zones[z][1] > fa.zones[z][0]), "all")
            res, rec = M.mash_graft(A, B, zone, seed, 0 if zone in ("chr", "frames") else 24, 512)
        out = self.session_dir / "mash" / ("mash-%02d-%s%s" % (self.mash_n, mode, Path(rec["rom"]["name"]).suffix))
        rp = M.write(res, rec, out)
        self.load(out)
        self.mashed = {"mode": mode, "recipe": str(rp), "rom": str(out), "seed": seed,
                       "parents": [str(rows[i][1]), str(rows[j][1])]}
        return "%s #%d x #%d -> %s (HARVEST keeps it)" % (mode.upper(), i + 1, j + 1, M.summary(rec))

    # -- recording (an output toggle, not a bus event)
    def rec_toggle(self):
        if self.rec:
            p = self.rec_stop()
            return "saved " + Path(p).name
        from .frames import find_ffmpeg
        if not find_ffmpeg():
            return "REC needs ffmpeg (%s)" % platform.install_hint()
        Path(self.rec_dir).mkdir(parents=True, exist_ok=True)
        self.rec_path = Path(self.rec_dir) / ("%s-%s.mp4" % (self.rom.stem, time.strftime("%H%M%S")))
        self.rec = Mp4Sink(self.rec_path, fps=round(self.lv.emu.fps), scale=3, audio=self._clip_audio())
        return "REC " + self.rec_path.name

    def rec_stop(self):
        if not self.rec:
            return None
        r, self.rec = self.rec, None
        out = r.close()
        # First saved recording of a session: pop the folder open in Finder (interactive app only).
        if getattr(self, "reveal_rec", False) and not getattr(self, "_rec_revealed", False) and out:
            self._rec_revealed = True
            try:
                platform.reveal(out, self.rec_dir)
            except OSError:
                pass
        return out

    # -- actions
    def knob(self, name, x, source="bench"):
        """Set a knob from 0..1; only reaches the bus when the value actually changes."""
        v = PARAMS[name].denorm(x, self.lv)
        if v != self.lv.s[name]:
            self.bus.set(name, v, source)
        return "%s %s" % ("rate every" if name == "every" else name, v)

    def parts(self):
        """{name: {"what": ...}} the loaded cart's named parts (empty when nothing is known: the PART selector hides)."""
        try:
            return {k: v for k, v in self.lv.rom_parts().items()}
        except Exception:
            return {}

    def apply_preset(self, x, why):
        from . import presets as PR
        st, _, _, seed = PR.live_plan(x)
        for k in ("engine", "mode", "domain", "radius", "step", "length", "every", "intensity"):
            if k in st and (k != "domain" or st[k] in self.lv.domains):
                self.bus.set(k, st[k], "preset")
        self.bus.fire("reseed", seed, "preset")
        if not self.lv.active:
            self.bus.fire("start", source="preset")
        self.preset_name = x.get("name", x["slug"])
        return "%s: %s" % (why, self.preset_name)

    def act(self, name, arg=None, shift=False):
        bus, lv, src = self.bus, self.lv, "bench"
        if name == "blast":
            ev = "stop" if lv.active else "start"
            bus.fire(ev, source=src)
            return "BLAST!" if ev == "start" else "blast off"
        if name == "as": # run the cart as the WRONG machine; the cart restarts (a core option only takes at load)
            from . import asmode
            names = [None] + asmode.names(lv.emu.core_name)
            if len(names) == 1:
                return "AS: no wrong-machine presets for this core"
            old = self.as_
            self.as_ = cycle(names, self.as_, -1 if (shift or (arg or 1) < 0) else 1)
            try:
                self.load(self.rom)
            except Exception as ex:
                self.as_ = old
                self.load(self.rom)
                return "AS refused: %s" % str(ex)[:40]
            return "AS %s: %s" % ((self.as_ or "real").upper(), asmode.PRESETS[self.lv.emu.core_name][self.as_][0] if self.as_ else "the real machine")
        if name == "region": # the PART selector; ALL first, then the cart's parts by name
            parts = self.parts()
            if not parts:
                return "no parts known for this cart"
            names = ["all"] + list(parts)
            cur = lv.s["region"] or "all"
            v = cycle(names, cur, -1 if (shift or (arg or 1) < 0) else 1)
            if v != "all":  # a part that lives in work RAM is hit there, any other in the ROM file
                dom = "ram" if v in lv.ram_parts() and "ram" in lv.domains else next(
                    (d for d in ("rom", "prg", "chr", "bank0", "banked") if d in lv.domains and lv.domains[d].static), lv.s["domain"])
                if dom != lv.s["domain"]:
                    bus.set("domain", dom, src)
            bus.set("region", v, src)
            return "PART %s: %s" % (v.upper(), parts[v]["what"]) if v != "all" else "PART ALL: the whole domain"
        if name in ("engine", "domain", "radius", "step", "length", "stride", "bitmask"):
            opts = {"engine": sorted(ENGINES), "domain": sorted(lv.domains), "radius": list(RADII),
                    "step": list(STEPS), "length": list(LENGTHS), "stride": list(STRIDES), "bitmask": list(BITMASKS)}[name]
            cur = 0 if name in ("stride", "bitmask") and lv.s[name] is None else lv.s[name]
            v = cycle(opts, cur, -1 if (shift or (arg or 1) < 0) else 1)
            bus.set(name, v, src)
            return "%s %s" % (name, v)
        if name == "rewind_step":  # one held-REWIND step: the ring snapshot before the one we are on
            back = getattr(lv, "last_rewind", None) if arg is None else arg
            target = (lv.n if back is None else back) - 1
            bus.fire("rewind_to", max(0, target), src)
            return "<< rewinding (frame %s)" % getattr(lv, "last_rewind", "?")
        if name == "rewind":
            bus.fire("rewind", arg or 2, src)
            return "rewound %s s" % (arg or 2)
        if name == "restore":
            bus.fire("restore", source=src)
            return "restored clean"
        if name == "clear":
            bus.fire("clear", source=src)
            return "cleared held units"
        if name == "stash":
            return "stashed " + bus.fire("stash", self.stash_dir, src).name
        if name == "pad":
            i = int(arg)
            if shift:
                bus.fire("save_slot", i, src)
                return "saved pad %d" % i
            ok = i in lv.slots
            bus.fire("load_slot", i, src)
            return ("loaded pad %d" if ok else "pad %d is empty (shift-click saves)") % i
        if name in ("prev", "next"):
            if not self.presets:
                return "no %s presets" % self.console
            self.preset_i = (self.preset_i + (1 if name == "next" else -1)) % len(self.presets)
            return self.apply_preset(self.presets[self.preset_i], "preset %d/%d" % (self.preset_i + 1, len(self.presets)))
        if name == "dice":
            from . import presets as PR
            pool = self.favs or self.presets
            if not pool:
                return "no %s presets" % self.console
            self.dice_n += 1
            x = PR.pick(random.Random("%s:%d" % (self.seed, self.dice_n)), pool)[0]
            self.preset_i = self.presets.index(x)
            return self.apply_preset(x, "DICE" + (" (favourites)" if self.favs else ""))
        if name == "wiggle_mode":
            m = cycle(WIGGLE_MODES, lv.s["wiggle_mode"], -1 if (shift or (arg or 1) < 0) else 1)
            bus.set("wiggle_mode", m, src)
            return "wiggle: " + WIGGLE_NAMES[m]
        if name == "wiggle_down":  # WIGGLE pressed: hold the flaky contact (TAP: one knock per press)
            if lv.s["wiggle_mode"] == "tap":
                bus.fire("wiggle_tap", source=src)
                return "TAP! the cart jumps"
            bus.fire("wiggle", "on", src)
            return "wiggling: " + WIGGLE_NAMES[lv.s["wiggle_mode"]]
        if name == "wiggle_up":
            if lv.wig["held"]:
                bus.fire("wiggle", "off", src)
                return "let go: snapped clean"
            return None
        if name == "pin": # pin-picker: click a contact to tarnish / clean it
            pins = lv.toggle_pin(arg)
            bus.set("dirty_pins", pins or "none", src)
            return "dirty pins: " + (pins or "all clean")
        if name == "pins_clean":
            bus.set("dirty_pins", "none", src)
            return "blew on the cart: all pins clean"
        if name == "dirty_amount":
            n = max(1, min(100, lv.s["dirty_amount"] + int(arg or 10) * (-1 if shift else 1)))
            bus.set("dirty_amount", n, src)
            return "dirty contacts: %d" % n
        if name == "dirty_code":
            bus.set("dirty_code", not lv.s["dirty_code"], src)
            return "dirty pins " + ("hit the program too (crashes stick)" if lv.s["dirty_code"] else "spare the program")
        if name == "rec":
            return self.rec_toggle()
        if name == "open":
            p = arg or choose_rom()
            return self.load(p) if p else "open cancelled"
        if name == "make_console":
            from .factory import CONSOLES as _made_for
            self.make_console = cycle(_made_for, self.make_console, -1 if (shift or (arg or 1) < 0) else 1)
            return "make for " + self.make_console.upper()
        if name == "packing": #
            if self.make_console != "gba":
                return "PACKING only works for GBA picture carts: set MAKE FOR to GBA first"
            from .gbatiles import PACKINGS
            self.packing = cycle(PACKINGS, self.packing, -1 if (shift or (arg or 1) < 0) else 1)
            return "PACKING %s: %s (used when MAKE FOR is GBA and you drop pictures)" % (PACK_WORDS[self.packing], PACK_HELP[self.packing])
        if name == "make":
            p = arg or choose_art()
            return self.make(p) if p else "make cancelled"
        if name == "harvest":
            return self.harvest()
        if name == "recall":
            return self.recall(int(arg))
        if name == "mash_mode":
            self.mash_mode = cycle(("breed", "graft", "layers"), self.mash_mode, -1 if (shift or (arg or 1) < 0) else 1)
            return "mash mode " + self.mash_mode.upper()
        if name == "mash_pick":
            return self.mash_pick(int(arg))
        raise ValueError("unknown bench action %r" % name)


class Speaker:
    """the console's sound out of the Mac's speakers. Each frame's samples (s16le stereo at the core's rate)
    are resampled to the mixer's rate and queued on one pygame channel. The queue is kept short (~3 frames): if the
    window runs slower than the console the oldest samples are dropped, so sound never drifts behind the picture.
    A jump through time (REWIND, RESTORE, BEAT REPEAT, a slot) drops whatever is queued. Under SDL_AUDIODRIVER=dummy,
    or with no sound device, it does nothing. sound goes out in CHUNK-frame pieces so a slow face draw
    (~2 frames) cannot run the speaker dry."""
    CHUNK = 3

    def __init__(self, pygame):
        self.pg, self.ok, self.ch, self.rate = pygame, False, None, 0
        self.buf = np.zeros((0, 2), np.int16)
        self.jumps, self.dropped = None, 0
        if os.environ.get("SDL_AUDIODRIVER", "").lower() == "dummy":
            return
        try:
            ini = pygame.mixer.get_init()
            if ini and (ini[1] != -16 or ini[2] != 2):
                pygame.mixer.quit()
                ini = None
            if not ini:
                pygame.mixer.init(frequency=48000, size=-16, channels=2, buffer=512)
            self.rate = pygame.mixer.get_init()[0]
            self.ch = pygame.mixer.Channel(0)
            self.ok = True
        except Exception:
            self.ok = False

    def flush(self):
        self.buf = self.buf[:0]
        if self.ch is not None:
            self.ch.stop()

    def feed(self, audio, src_rate, fps, volume=80, mute=False, jumps=0):
        if not self.ok:
            return
        if jumps != self.jumps:
            if self.jumps is not None:
                self.flush()
            self.jumps = jumps
        if mute or not audio or not src_rate:
            if mute:
                self.flush()
            return
        a = np.frombuffer(audio, "<i2").reshape(-1, 2).astype(np.float32)
        n = len(a)
        m = max(1, int(round(n * self.rate / float(src_rate))))
        x = np.linspace(0, n - 1, m)
        out = np.stack([np.interp(x, np.arange(n), a[:, 0]), np.interp(x, np.arange(n), a[:, 1])], -1)
        out = np.clip(out * (max(0, min(100, volume)) / 100.0), -32768, 32767).astype(np.int16)
        self.buf = np.concatenate([self.buf, out])
        per = self.rate / max(1.0, float(fps))
        cap = int(per * (2 * self.CHUNK + 2))
        if len(self.buf) > cap:  # the window fell behind: drop the oldest so sound stays with the picture
            self.dropped += len(self.buf) - int(per * self.CHUNK)
            self.buf = self.buf[-int(per * self.CHUNK):]
        if self.ch.get_queue() is None and len(self.buf) >= int(per * (self.CHUNK if self.ch.get_busy() else self.CHUNK + 1)):
            snd = self.pg.mixer.Sound(buffer=np.ascontiguousarray(self.buf).tobytes())
            if self.ch.get_busy():
                self.ch.queue(snd)
            else:
                self.ch.play(snd)
            self.buf = self.buf[:0]


def choose_rom():
    """macOS file dialog (osascript). Returns a path or None."""
    return platform.pick_file("Feed the Mangletron a ROM")


def choose_art():
    """macOS file dialog for a still or a video (drop a folder on the window to use a whole folder)."""
    return platform.pick_file("Feed the factory a picture, a video, a sound or a 3D model (.obj)")


def save_sessions(bench, path):
    out = [dict(s, frames=None) for s in bench.sessions]
    out[-1]["frames"] = bench.lv.n
    Path(path).write_text(json.dumps({"bench": 1, "sessions": out}, indent=1))


# ----------------------------------------------------------------- skins
def skin_names():
    return sorted(p.parent.name for p in SKIN_DIR.glob("*/skin.json"))


def load_skin(name):
    d = SKIN_DIR / name
    if not (d / "skin.json").exists():
        raise ValueError("no skin %r (have: %s)" % (name, ", ".join(skin_names())))
    s = json.loads((d / "skin.json").read_text())
    s["dir"] = d
    return s


def rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) if isinstance(c, str) else tuple(c)


def paint_brushed(w, h, skin, rng):
    """Brushed metal: horizontal streak noise over a vertical gradient, darker at the edges."""
    c0, c1 = np.array(rgb(skin["face_top"]), float), np.array(rgb(skin["face_bottom"]), float)
    y = np.linspace(0, 1, h)[:, None, None]
    base = c0 * (1 - y) + c1 * y + np.zeros((h, w, 3))
    n = rng.normal(0, 1, (h, w + 80))
    k = 80
    cs = np.cumsum(n, axis=1)
    streak = (cs[:, k:] - cs[:, :-k])[:, :w] / np.sqrt(k)
    streak += rng.normal(0, 0.35, (h, w))
    base += streak[..., None] * float(skin.get("brush", 9))
    yy, xx = np.mgrid[0:h, 0:w]
    vig = 1 - 0.18 * (((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
    return np.clip(base * vig[..., None], 0, 255).astype(np.uint8)


def paint_face(skin, w=W, h=H):
    d, rng = skin["dir"], np.random.default_rng(int(skin.get("seed", 2002)))
    if (d / "faceplate.png").exists():
        from PIL import Image
        return np.asarray(Image.open(d / "faceplate.png").convert("RGB").resize((w, h)))
    if (d / "painter.py").exists():
        ns = {"np": np, "__file__": str(d / "painter.py")}
        exec(compile((d / "painter.py").read_text(), str(d / "painter.py"), "exec"), ns)
        return np.asarray(ns["paint"](w, h, skin, rng), dtype=np.uint8)
    return {"brushed": paint_brushed}[skin.get("painter", "brushed")](w, h, skin, rng)


# ----------------------------------------------------------------- widgets
class Widget:
    def __init__(self, wid, kind, rect, label, action=None, arg=None):
        self.id, self.kind, self.rect, self.label, self.action, self.arg = wid, kind, rect, label, action, arg

    def center(self):
        x, y, w, h = self.rect
        return x + w // 2, y + h // 2

    def hit(self, p):
        if self.kind == "knob":
            cx, cy = self.rect[0], self.rect[1]
            return (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= self.rect[2] ** 2
        x, y, w, h = self.rect
        return x <= p[0] < x + w and y <= p[1] < y + h


def layout():
    ws = []
    for i, (name, lab) in enumerate((("engine", "ENGINE"), ("domain", "DOMAIN"), ("radius", "BLAST RADIUS"))):
        y = 130 + i * 72
        ws.append(Widget(name + "-", "button", (20, y + 26, 34, 32), "<", name, -1))
        ws.append(Widget(name, "select", (56, y + 26, 104, 32), lab, name, 1))
        ws.append(Widget(name + "+", "button", (162, y + 26, 34, 32), ">", name, 1))
    # CHUNK BYTES / RUN LENGTH / STRIDE / BITMASK: a 2x2 grid of compact selectors in the header, between the logo
    # and the LCD (nothing here sits on the game well). OFFSET is a mini knob in the bottom strip.
    for name, lab, col, y in (("step", "CHUNK BYTES", 0, 30), ("length", "RUN LENGTH", 1, 30),
                              ("stride", "STRIDE", 0, 82), ("bitmask", "BITMASK", 1, 82)):
        x0 = SEL_COLS[col]
        ws.append(Widget(name + "-", "button", (x0, y, 24, 30), "<", name, -1))
        ws.append(Widget(name, "select", (x0 + 26, y, 74, 30), lab, name, 1))
        ws.append(Widget(name + "+", "button", (x0 + 102, y, 24, 30), ">", name, 1))
    # PART: bottom strip beside DIRTY PINS (the header is full); hidden when the cart has no map
    ws.append(Widget("region-", "button", (848, 730, 24, 30), "<", "region", -1))
    ws.append(Widget("region", "select", (874, 730, 74, 30), "PART", "region", 1))
    ws.append(Widget("region+", "button", (950, 730, 24, 30), ">", "region", 1))
    # AS: beside PART: run the cart as the wrong machine (GB as GBC/DMG, PAL timing, sprite limit off, overclock)
    ws.append(Widget("as-", "button", (980, 730, 24, 30), "<", "as", -1))
    ws.append(Widget("as", "select", (1006, 730, 74, 30), "AS", "as", 1))
    ws.append(Widget("as+", "button", (1082, 730, 24, 30), ">", "as", 1))
    for name, (lab, (cx, cy)) in KNOBS.items():
        ws.append(Widget(name, "knob", (cx, cy, 44), lab, name))
    for name, (lab, (cx, cy)) in MINI_KNOBS.items():
        ws.append(Widget(name, "knob", (cx, cy, 20), lab, name))
    x = 960
    ws += [Widget("blast", "toggle", (x, 128, 160, 72), "BLAST!", "blast"),
           Widget("rewind", "hold", (x, 210, 160, 50), "<< REWIND", "rewind_step"),
           Widget("restore", "button", (x, 268, 160, 46), "RESTORE CLEAN", "restore"),
           Widget("stash", "button", (x, 322, 76, 44), "STASH", "stash"),
           Widget("clear", "button", (x + 84, 322, 76, 44), "CLEAR", "clear"),
           Widget("rec", "toggle", (x, 374, 76, 44), "REC", "rec"),
           Widget("open", "button", (x + 84, 374, 76, 44), "OPEN ROM", "open"),
           Widget("prev", "button", (x, 470, 48, 42), "<<", "prev"),
           Widget("dice", "button", (x + 56, 470, 48, 42), "DICE", "dice"),
           Widget("next", "button", (x + 112, 470, 48, 42), ">>", "next")]
    ws += [Widget("packing-", "button", (14, 802, 24, 32), "<", "packing", -1),
           Widget("packing", "select", (40, 802, 70, 32), "PACKING", "packing", 1),
           Widget("packing+", "button", (112, 802, 24, 32), ">", "packing", 1),
           Widget("make_console-", "button", (150, 802, 30, 32), "<", "make_console", -1),
           Widget("make_console", "select", (182, 802, 100, 32), "MAKE FOR", "make_console", 1),
           Widget("make_console+", "button", (284, 802, 30, 32), ">", "make_console", 1),
           Widget("make", "button", (330, 802, 150, 32), "MAKE ROM", "make"),
           Widget("harvest", "button", (490, 802, 150, 32), "HARVEST", "harvest"),
           Widget("drawer", "toggle", (650, 802, 170, 32), "STOCKPILE", "drawer"),
           Widget("mash_mode", "select", (838, 802, 112, 32), "MASH MODE", "mash_mode", 1),
           Widget("mash", "toggle", (958, 802, 160, 32), "MASH!", "mash")]
    sx, sy, sw, sh = SCREEN
    for i in range(DRAWER_SLOTS):
        ws.append(Widget("slot%d" % (i + 1), "slot", (sx + 15 + (i % 3) * 235, sy + 15 + (i // 3) * 232, 225, 220), str(i + 1), "recall", i))
    for i in range(9):
        ws.append(Widget("pad%d" % (i + 1), "pad", (24 + i * 46, 658, 40, 50), str(i + 1), "pad", i + 1))
    # WIGGLE THE CART: hold = flaky contact, MODE = dirty / sag / tap, mini knob = how often and how bad
    ws += [Widget("wiggle", "wiggle", (446, 652, 94, 44), "WIGGLE", "wiggle"),
           Widget("wiggle_mode", "select", (446, 718, 94, 26), "MODE", "wiggle_mode", 1),
           Widget("help", "button", (1084, 24, 36, 36), "?", "help")]

    # DIRTY PINS: the button opens a cartridge-edge tray over the video well; each gold contact is a pin
    ws.append(Widget("pins", "toggle", (716, 728, 118, 32), "DIRTY PINS", "pins"))
    sx, sy, sw, sh = SCREEN
    for i in range(PIN_ROW):
        ws.append(Widget("pinA%d" % i, "pin", (sx + 24 + i * 21, sy + 164, 17, 84), "A%d" % i, "pin", "A%d" % i))
    for i in range(8):
        ws.append(Widget("pinD%d" % i, "pin", (sx + 24 + i * 42, sy + 314, 34, 84), "D%d" % i, "pin", "D%d" % i))
    ws += [Widget("pins_amount-", "pinctl", (sx + 420, sy + 360, 40, 40), "-", "dirty_amount", -10),
           Widget("pins_amount+", "pinctl", (sx + 560, sy + 360, 40, 40), "+", "dirty_amount", 10),
           Widget("pins_code", "pinctl", (sx + 420, sy + 412, 180, 30), "CODE", "dirty_code"),
           Widget("pins_clean", "pinctl", (sx + 420, sy + 304, 180, 30), "BLOW ON IT", "pins_clean")]
    return {w.id: w for w in ws}


# ----------------------------------------------------------------- script
def parse_script(text):
    """'frame:op:target[:arg]' items, comma separated. ops: click, shiftclick, drag (arg = pixels, + = up), wheel
    (arg = notches), hold (arg = frames), key (target = pygame key name, 'shift+x' ok), drop (target = file),
    shot (target = PNG path; screencapture of the window), quit. Frames count Workbench ticks (they never rewind)."""
    rows = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        bits = part.split(":")
        if len(bits) > 3 and bits[1] in ("drop", "shot"):
            bits[2:] = [":".join(bits[2:])]  # a Windows path carries its own colon (C:\\...)
        rows.append((int(bits[0]), bits[1], bits[2] if len(bits) > 2 else None, bits[3] if len(bits) > 3 else None))
    return sorted(rows, key=lambda r: r[0])


def script_events(pygame, rows, widgets):
    """-> {tick: [synthetic events]} using the real event types and widget positions (same path as a mouse)."""
    out = {}
    add = lambda t, e: out.setdefault(t, []).append(e)
    E = pygame.event.Event
    for t, op, tgt, arg in rows:
        if op in ("click", "shiftclick", "drag", "wheel", "hold"):
            w = widgets[tgt]
            pos = w.center() if w.kind != "knob" else (w.rect[0], w.rect[1])
            sh = op == "shiftclick"
            add(t, E(pygame.MOUSEMOTION, pos=pos, rel=(0, 0), buttons=(0, 0, 0)))
            if op == "wheel":
                add(t, E(pygame.MOUSEWHEEL, x=0, y=int(arg or 1), pos=pos))
                continue
            add(t, E(pygame.MOUSEBUTTONDOWN, pos=pos, button=1, shift=sh))
            if op == "drag":
                dy, steps = int(arg or 40), 10
                for k in range(1, steps + 1):
                    add(t + k, E(pygame.MOUSEMOTION, pos=(pos[0], pos[1] - dy * k // steps), rel=(0, 0), buttons=(1, 0, 0)))
                add(t + steps + 1, E(pygame.MOUSEBUTTONUP, pos=pos, button=1))
            else:
                add(t + (int(arg or 30) if op == "hold" else 2), E(pygame.MOUSEBUTTONUP, pos=pos, button=1))
        elif op == "key":
            sh = tgt.startswith("shift+")
            add(t, E(pygame.KEYDOWN, key=pygame.key.key_code(tgt.split("+")[-1]), mod=pygame.KMOD_SHIFT if sh else 0))
        elif op == "drop":
            add(t, E(pygame.DROPFILE, file=os.path.expanduser(tgt)))
        elif op in ("shot", "quit"):
            add(t, E(pygame.USEREVENT, op=op, path=tgt))
        else:
            raise ValueError("unknown script op %r" % op)
    return out


# ----------------------------------------------------------------- painting
class Painter:
    def __init__(self, pygame, skin):
        self.pg, self.s = pygame, skin
        f = skin.get("fonts", {})
        sys_font = lambda names, size, bold=False: pygame.font.SysFont(names, size, bold=bold)
        self.f_label = sys_font(f.get("label", "arialblack,helveticaneue,arial"), 12, True)
        self.f_btn = sys_font(f.get("button", "arialblack,impact,arial"), 14, True)
        self.f_big = sys_font(f.get("button", "arialblack,impact,arial"), 26, True)
        self.f_lcd = sys_font(f.get("lcd", "menlo,monaco,courier"), 20, True)
        self.f_lcd2 = sys_font(f.get("lcd", "menlo,monaco,courier"), 13, True)
        self.f_logo = sys_font(f.get("logo", "impact,arialblack,arial"), int(skin.get("logo_size", 58)), True)
        self.f_small = sys_font("menlo,monaco", 11)
        self.c = {k: rgb(v) for k, v in skin["colors"].items()}
        self.knob_img = self._knob_surface(44)
        self.knob_imgs = {44: self.knob_img}

    # helpers
    def bevel(self, surf, rect, up=True, r=6, width=2):
        pg, c = self.pg, self.c
        hi, lo = (c["bevel_hi"], c["bevel_lo"]) if up else (c["bevel_lo"], c["bevel_hi"])
        x, y, w, h = rect
        pg.draw.rect(surf, lo, (x, y, w, h), width, border_radius=r)
        pg.draw.rect(surf, hi, (x, y, w - 1, h - 1), 1, border_radius=r)

    def text(self, surf, font, s, pos, color, center=True, engrave=False):
        img = font.render(s, True, color)
        r = img.get_rect(center=pos) if center else img.get_rect(topleft=pos)
        if engrave:
            surf.blit(font.render(s, True, self.c["engrave"]), r.move(1, 1))
        surf.blit(img, r)
        return r

    def glow(self, surf, rect, color, spread=10, alpha=70):
        pg = self.pg
        x, y, w, h = rect
        g = pg.Surface((w + spread * 2, h + spread * 2), pg.SRCALPHA)
        for i in range(spread, 0, -2):
            pg.draw.rect(g, color + (int(alpha * (1 - i / spread) + 6),), (spread - i, spread - i, w + i * 2, h + i * 2),
                         border_radius=10 + i)
        surf.blit(g, (x - spread, y - spread))

    def screw(self, surf, cx, cy, ang):
        pg, c = self.pg, self.c
        pg.draw.circle(surf, c["bevel_lo"], (cx + 1, cy + 1), 8)
        pg.draw.circle(surf, c["screw"], (cx, cy), 8)
        pg.draw.circle(surf, c["bevel_hi"], (cx - 2, cy - 2), 3)
        dx, dy = int(6 * np.cos(ang)), int(6 * np.sin(ang))
        pg.draw.line(surf, c["bevel_lo"], (cx - dx, cy - dy), (cx + dx, cy + dy), 2)

    def _knob_surface(self, r):
        from PIL import Image
        s = 2 * r + 8
        yy, xx = np.mgrid[0:s, 0:s] - (s - 1) / 2.0
        d = np.hypot(xx, yy)
        ang = np.arctan2(yy, xx)
        base = np.array(self.c["knob"], float)
        light = 0.75 + 0.35 * (-(xx + yy) / (r * 1.6))
        sheen = 0.12 * np.cos(ang * 4 + 0.6)  # conic chrome highlights
        rings = 0.05 * np.sin(d * 1.7)
        col = base[None, None] * (light + sheen + rings)[..., None]
        rim = (d > r - 5) & (d <= r)
        col[rim] = col[rim] * 0.6 + np.array(self.c["bevel_hi"], float) * 0.4
        a = np.clip((r + 0.5 - d) * 255, 0, 255)
        shadow = (d <= r + 4) & (d > r)
        rgba = np.dstack([np.clip(col, 0, 255), a])
        rgba[shadow] = [0, 0, 0, 90]
        img = Image.fromarray(rgba.astype(np.uint8), "RGBA")
        return self.pg.image.fromstring(img.tobytes(), img.size, "RGBA")

    def logo(self, surf, x, y):
        """The over-the-top logo: chrome-gradient product name, hard outline, drop shadow, a starburst version sticker."""
        pg, s, c = self.pg, self.s, self.c
        name = s["product"]
        font = self.f_logo
        if font.size(name)[0] > LOGO_MAX_W:  # keep the wordmark + sticker clear of the header selectors
            font = self.pg.font.SysFont(s.get("fonts", {}).get("logo", "impact,arialblack,arial"),
                                        int(s.get("logo_size", 58) * LOGO_MAX_W / font.size(name)[0]), True)
        mask = font.render(name, True, (255, 255, 255))
        w, h = mask.get_size()
        stops = [rgb(v) for v in s["logo_gradient"]]
        grad = pg.Surface((w, h), pg.SRCALPHA)
        for yy in range(h):
            t = yy / max(1, h - 1) * (len(stops) - 1)
            i = min(int(t), len(stops) - 2)
            f = t - i
            col = tuple(int(stops[i][k] * (1 - f) + stops[i + 1][k] * f) for k in range(3))
            pg.draw.line(grad, col + (255,), (0, yy), (w, yy))
        grad.blit(mask, (0, 0), special_flags=pg.BLEND_RGBA_MULT)
        out = font.render(name, True, c["logo_outline"])
        surf.blit(font.render(name, True, (0, 0, 0)), (x + 5, y + 6))
        for dx in (-2, 0, 2):
            for dy in (-2, 0, 2):
                surf.blit(out, (x + dx, y + dy))
        surf.blit(grad, (x, y))
        tag = s["tagline"]  # two short lines, so neither runs under the starburst or the header selectors
        for k, line in enumerate([t.strip() for t in tag.split("  ~", 1)] if "  ~" in tag else [tag]):
            self.text(surf, self.f_small, ("~ " + line) if k else line, (x + 4, y + h - 2 + k * 14), c["label"], center=False, engrave=True)
        # starburst sticker
        cx, cy, R = x + w + 54, y + 34, 48
        pts = [(cx + (R if k % 2 == 0 else R * 0.72) * np.cos(k * np.pi / 12), cy + (R if k % 2 == 0 else R * 0.72) * np.sin(k * np.pi / 12))
               for k in range(24)]
        pg.draw.polygon(surf, (0, 0, 0), [(px + 3, py + 3) for px, py in pts])
        pg.draw.polygon(surf, c["sticker"], pts)
        pg.draw.polygon(surf, c["logo_outline"], pts, 2)
        for i, line in enumerate(s["sticker"].split("|")):
            img = pg.transform.rotate(self.f_label.render(line, True, c["sticker_text"]), 14)
            surf.blit(img, img.get_rect(center=(cx, cy - 10 + i * 15)))

    def seg_digits(self, surf, x, y, s, n, dw=16, dh=28, color=None):
        """Seven-segment LED readout: ghost segments plus lit ones with a soft glow."""
        pg = self.pg
        on, off = color or self.c["led"], self.c["led_off"]
        SEG = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc",
               "8": "abcdefg", "9": "abcdfg", "-": "g", " ": ""}
        s = str(s)[-n:].rjust(n)
        pg.draw.rect(surf, self.c["led_bg"], (x - 6, y - 5, n * (dw + 6) + 8, dh + 10), border_radius=3)
        self.bevel(surf, (x - 6, y - 5, n * (dw + 6) + 8, dh + 10), up=False, r=3)
        t = 3
        for i, ch in enumerate(s):
            ox = x + i * (dw + 6)
            h2 = dh // 2
            segs = {"a": (ox + t, y, dw - 2 * t, t), "d": (ox + t, y + dh - t, dw - 2 * t, t), "g": (ox + t, y + h2 - t // 2, dw - 2 * t, t),
                    "f": (ox, y + t, t, h2 - t), "b": (ox + dw - t, y + t, t, h2 - t),
                    "e": (ox, y + h2 + t // 2, t, h2 - t), "c": (ox + dw - t, y + h2 + t // 2, t, h2 - t)}
            lit = SEG.get(ch, "")
            for k, r in segs.items():
                if k in lit:
                    pg.draw.rect(surf, tuple(v // 3 for v in on), pg.Rect(r).inflate(3, 3), border_radius=2)
                    pg.draw.rect(surf, on, r, border_radius=1)
                else:
                    pg.draw.rect(surf, off, r, border_radius=1)

    def panel(self, surf, rect, r=8):
        pg = self.pg
        pg.draw.rect(surf, self.c["panel"], rect, border_radius=r)
        self.bevel(surf, rect, up=False, r=r)

    def background(self, face):
        """Everything that never changes: faceplate, wells, labels, logo, screws."""
        pg, c = self.pg, self.c
        bg = pg.surfarray.make_surface(face.swapaxes(0, 1))
        self.bevel(bg, (0, 0, W, H), up=True, r=14, width=4)
        for x, y in ((14, 14), (W - 14, 14), (14, H - 14), (W - 14, H - 14), (W // 2, H - 14)):
            self.screw(bg, x, y, (x * 7 + y) % 6)
        self.logo(bg, 26, 10)
        sx, sy, sw, sh = SCREEN
        pg.draw.rect(bg, c["bezel"], (sx - 12, sy - 12, sw + 24, sh + 24), border_radius=16)
        self.bevel(bg, (sx - 12, sy - 12, sw + 24, sh + 24), up=True, r=16, width=3)
        pg.draw.rect(bg, (0, 0, 0), (sx - 3, sy - 3, sw + 6, sh + 6), border_radius=4)
        self.text(bg, self.f_label, self.s.get("screen_label", "VIDEO OUT"), (sx + sw // 2, sy + sh + 26), c["label"], engrave=True)
        self.panel(bg, (12, 118, 192, 228))
        self.panel(bg, (12, 352, 192, 284))
        self.panel(bg, (950, 118, 180, 410))
        self.panel(bg, (950, 536, 180, 100))
        self.panel(bg, (12, 644, 682, 124))
        self.panel(bg, (704, 644, 426, 124))
        self.panel(bg, (12, 776, 1118, 62))
        self.text(bg, self.f_label, "ART FACTORY", (24, 810), c["label"], center=False, engrave=True)
        for name, (lab, (cx, cy)) in KNOBS.items():
            self.text(bg, self.f_label, lab, (cx, cy - 72), c["label"], engrave=True)
            self.text(bg, self.f_small, "MIN", (cx - 26, cy + 54), c["label"])
            self.text(bg, self.f_small, "MAX", (cx + 26, cy + 54), c["label"])
        for name, (lab, (cx, cy)) in MINI_KNOBS.items():
            self.text(bg, self.f_small, lab, (cx, cy + 50), c["label"])
        self.text(bg, self.f_label, "PRESET LIBRARY", (1040, 436), c["label"], engrave=True)
        self.text(bg, self.f_label, "SAVESTATE PADS  (click = load, shift-click = save)", (30, 728), c["label"], center=False, engrave=True)
        self.text(bg, self.f_small, "hold to wiggle", (448, 756), c["label"], center=False)
        self.text(bg, self.f_label, "MEM", (722, 664), c["label"], center=False, engrave=True)
        self.text(bg, self.f_label, "BLAST", (722, 700), c["label"], center=False, engrave=True)
        self.text(bg, self.f_small, "? tour | H keys", (990, 744), c["label"], center=False)
        return bg

    # dynamic widgets
    def button(self, surf, w, lit=False, pressed=False, text=None):
        pg, c = self.pg, self.c
        x, y, ww, hh = w.rect
        r = 14 if w.kind == "pad" else 8
        if lit:
            self.glow(surf, w.rect, c["lit"], spread=12, alpha=110)
        col = c["lit"] if lit else (c["button_down"] if pressed else c["button"])
        pg.draw.rect(surf, col, w.rect, border_radius=r)
        hl = pg.Surface((ww - 6, hh // 2 - 2), pg.SRCALPHA)
        hl.fill((255, 255, 255, 50 if not pressed else 15))
        surf.blit(hl, (x + 3, y + 3))
        self.bevel(surf, w.rect, up=not pressed, r=r, width=3)
        font = self.f_big if w.id == "blast" else self.f_btn
        if ww == 76:  # the STASH / CLEAR / REC / OPEN ROM pairs share one size so OPEN ROM is not the odd one out
            font = self.f_label
        if font.size(text or w.label)[0] > ww - 8:
            font = self.f_label
        self.text(surf, font, text or w.label, (x + ww // 2 + pressed, y + hh // 2 + pressed),
                  c["button_text_lit"] if lit else c["button_text"])

    def select(self, surf, w, value):
        pg, c = self.pg, self.c
        self.text(surf, self.f_label, w.label, (w.rect[0] + w.rect[2] // 2, w.rect[1] - 12), c["label"], engrave=True)
        pg.draw.rect(surf, c["lcd_bg"], w.rect, border_radius=4)
        self.bevel(surf, w.rect, up=False, r=4)
        self.text(surf, self.f_lcd2, str(value).upper()[:11], w.center(), c["lcd_text"])

    def knob(self, surf, w, x):
        pg, c = self.pg, self.c
        cx, cy, r = w.rect
        for k in range(11 if r > 30 else 9):
            n = 10 if r > 30 else 8
            a = np.radians(-135 + 270 * k / n)
            on = k / float(n) <= x + 1e-6
            p = (int(cx + (r + 13) * np.sin(a)), int(cy - (r + 13) * np.cos(a)))
            if on:
                pg.draw.circle(surf, tuple(v // 3 for v in c["led"]), p, 6 if r > 30 else 4)
            pg.draw.circle(surf, c["led"] if on else c["led_off"], p, 3 if r > 30 else 2)
        if r not in self.knob_imgs:
            self.knob_imgs[r] = self._knob_surface(r)
        img = self.knob_imgs[r]
        surf.blit(img, img.get_rect(center=(cx, cy)))
        a = np.radians(-135 + 270 * x)
        r0, r1 = (10, r - 8) if r > 30 else (3, r - 4)
        pg.draw.line(surf, c["knob_mark"], (cx + r0 * np.sin(a), cy - r0 * np.cos(a)), (cx + r1 * np.sin(a), cy - r1 * np.cos(a)), 5 if r > 30 else 3)

    def lcd(self, surf, rect, marquee, offset, status):
        pg, c = self.pg, self.c
        x, y, w, h = rect
        pg.draw.rect(surf, c["lcd_bg"], rect, border_radius=6)
        clip = surf.get_clip()
        surf.set_clip(pg.Rect(rect).inflate(-8, -4))
        img = self.f_lcd.render(marquee, True, c["lcd_text"])
        mw = img.get_width()
        ox = x + 6 - (offset % (mw + 60))
        for k in range(2):
            gimg = self.f_lcd.render(marquee, True, tuple(v // 2 for v in c["lcd_text"]))
            surf.blit(gimg, (ox + k * (mw + 60) + 1, y + 7))
            surf.blit(img, (ox + k * (mw + 60), y + 6))
        self.text(surf, self.f_lcd2, status[:44], (x + 8, y + 36), c["lcd_text"], center=False)
        for yy in range(y, y + h, 3):  # scanlines
            pg.draw.line(surf, c["lcd_bg"], (x, yy), (x + w, yy))
        surf.set_clip(clip)
        self.bevel(surf, rect, up=False, r=6, width=3)

    def drawer(self, surf, slots, rows, picks=()):
        """The stockpile drawer: a dark tray over the emulator well, one thumbnail card per harvested piece."""
        pg, c = self.pg, self.c
        sx, sy, sw, sh = SCREEN
        tray = pg.Surface((sw, sh), pg.SRCALPHA)
        tray.fill((10, 10, 14, 235))
        surf.blit(tray, (sx, sy))
        if not rows:
            self.text(surf, self.f_lcd, "STOCKPILE EMPTY - HIT HARVEST", (sx + sw // 2, sy + sh // 2), c["lcd_text"])
        cache = self.__dict__.setdefault("_thumbs", {})
        for w, (meta, d) in zip(slots, rows):
            x, y, ww, hh = w.rect
            pg.draw.rect(surf, c["panel"], w.rect, border_radius=8)
            self.bevel(surf, w.rect, up=True, r=8)
            key = str(d)
            if key not in cache:
                try:
                    cache[key] = pg.image.load(str(d / "thumb.png"))
                except Exception:
                    cache[key] = pg.Surface((8, 8))
            th = cache[key]
            k = min((ww - 16) / th.get_width(), (hh - 52) / th.get_height())
            th = pg.transform.scale(th, (max(1, int(th.get_width() * k)), max(1, int(th.get_height() * k))))
            surf.blit(th, th.get_rect(center=(x + ww // 2, y + 8 + (hh - 52) // 2)))
            self.text(surf, self.f_lcd2, "#%d %s" % (w.arg + 1, meta["console"].upper()), (x + ww // 2, y + hh - 34), c["lcd_text"])
            self.text(surf, self.f_small, "%s/%s  %s" % (meta["engine"], meta["domain"], meta["harvested"][5:16]), (x + ww // 2, y + hh - 14), c["label"])
            if w.arg in picks:  # MASH parent: a hot outline and its letter
                pg.draw.rect(surf, c["vu_hot"], w.rect, width=4, border_radius=8)
                self.text(surf, self.f_big, "AB"[list(picks).index(w.arg)], (x + 22, y + 24), c["vu_hot"])

    def pins(self, surf, widgets, lv):
        """ pin-picker: a cart's edge connector over the video well. Clean contacts are gold, tarnished ones are
        dark green; a tarnished contact misreading this second glows hot in proportion to how bad it is."""
        pg, c = self.pg, self.c
        sx, sy, sw, sh = SCREEN
        tray = pg.Surface((sw, sh), pg.SRCALPHA)
        tray.fill((10, 10, 14, 240))
        surf.blit(tray, (sx, sy))
        have = set(lv.pin_choices())
        dirty = set(p for p in lv.s["dirty_pins"].split("+") if p)
        self.text(surf, self.f_lcd, "DIRTY CARTRIDGE CONTACTS", (sx + sw // 2, sy + 104), c["lcd_text"])
        self.text(surf, self.f_small, "click a contact to tarnish it: every ROM read through it flickers" if have else
                  "this machine has no cartridge bus", (sx + sw // 2, sy + 128), c["label"])
        self.text(surf, self.f_label, "ADDRESS PINS  A0..A%d" % (len(have) - 9) if have else "ADDRESS PINS", (sx + 24, sy + 150), c["label"], center=False)
        self.text(surf, self.f_label, "DATA PINS  D0..D7", (sx + 24, sy + 300), c["label"], center=False)
        for w in widgets.values():
            if w.kind != "pin" or w.arg not in have:
                continue
            x, y, ww, hh = w.rect
            on = w.arg in dirty
            heat = lv.dirty_levels.get(w.arg, 0.0) if on else 0.0
            col = (58, 92, 52) if on else (214, 170, 64)
            if on and heat > 0.15:
                self.glow(surf, w.rect, c["vu_hot"], spread=int(4 + 10 * heat), alpha=int(60 + 140 * heat))
            pg.draw.rect(surf, col, w.rect, border_radius=3)
            pg.draw.rect(surf, (255, 236, 160) if not on else (96, 128, 80), (x + 2, y + 2, max(2, ww // 3), hh - 4), border_radius=2)
            self.text(surf, self.f_small, w.label[1:], (x + ww // 2, y + hh + 9), c["lcd_text"] if on else c["label"])
        for w in widgets.values():
            if w.kind == "pinctl":
                lit = w.id == "pins_code" and lv.s["dirty_code"]
                self.button(surf, w, lit=lit, text="CODE: HIT" if lit else ("CODE: SPARED" if w.id == "pins_code" else None))
        self.text(surf, self.f_label, "HOW DIRTY", (sx + 510, sy + 348), c["label"])
        self.seg_digits(surf, sx + 468, sy + 364, lv.s["dirty_amount"], 3, color=c["vu_hot"])
        self.text(surf, self.f_lcd2, "%s  |  %d bad reads this frame" % (lv.s["dirty_pins"] or "ALL CLEAN", lv.dirty_bytes),
                  (sx + sw // 2, sy + sh - 24), c["lcd_text"])

    def vu(self, surf, x, y, value, peak, scale=2048):
        pg, c = self.pg, self.c
        n = 26
        lit = int(n * min(1.0, np.log1p(value) / np.log1p(scale)))
        pk = int(n * min(1.0, np.log1p(peak) / np.log1p(scale)))
        for i in range(n):
            col = c["led"] if i < n * 0.6 else (c["vu_mid"] if i < n * 0.85 else c["vu_hot"])
            r = (x + i * 13, y, 10, 22)
            if i < lit or i == pk:
                pg.draw.rect(surf, tuple(v // 3 for v in col), pg.Rect(r).inflate(4, 4), border_radius=2)
                pg.draw.rect(surf, col, r, border_radius=2)
            else:
                pg.draw.rect(surf, c["led_off"], r, border_radius=2)


# ----------------------------------------------------------------- window
class Pacer:
    """holds the loop to the console's frame rate with a running deadline (not 'sleep a frame after the
    work', which made the Workbench run at ~29 fps when drawing the face took 33 ms). behind() says the next frame
    is already late, so the caller may skip drawing; never more than MAX_SKIP skips in a row, so the face keeps
    moving. Skipped draws are counted in .skipped."""
    MAX_SKIP = 3

    def __init__(self, clock=time.perf_counter, sleep=time.sleep):
        self.clock, self.sleep = clock, sleep
        self.due = None
        self.per = 1 / 60.0
        self.run = 0
        self.skipped = 0

    def behind(self):
        if self.due is None or self.run >= self.MAX_SKIP or self.clock() <= self.due + self.per:
            self.run = 0
            return False
        self.run += 1
        self.skipped += 1
        return True

    def wait(self, fps):
        per = self.per = 1.0 / max(1.0, float(fps))
        now = self.clock()
        if self.due is None:
            self.due = now
        self.due += per
        if self.due - now > 0:
            self.sleep(self.due - now)
        elif now - self.due > 0.25:  # stalled (window drag, laptop sleep): do not sprint to catch up
            self.due = now


def run_bench(rom, skin="chrome", script="", max_frames=None, record_gui=None, log_path=None, start=False, **kw):
    """Open the Workbench and run until quit (or max_frames / a script 'quit'). Returns the Bench (closed)."""
    os.environ.setdefault("SDL_VIDEO_WINDOW_POS", "60,60")
    import pygame
    from .window import KEYS
    sk = load_skin(skin)
    from .emu import _block_sigchld
    _block_sigchld() # before SDL/pygame start their threads, so every thread inherits the mask (PSX/MD cores trace the process)
    pygame.init()  # before the first core loads: the PlayStation core hangs the process if SDL starts up after it
    from . import spawn
    spawn.start() # while the process is clean: ffmpeg calls after a PSX/MD core ran are routed through it
    interactive = not script and max_frames is None
    safety.install_crash_exit()  # a native crash in a core must end the process, not freeze it (romrot/safety.py)
    journal = safety.Journal() if interactive else None
    if interactive:
        safety.start_watchdog()
    bench = Bench(rom, **kw)
    bench.reveal_rec = interactive and sys.platform == "darwin"
    speaker = Speaker(pygame)
    if speaker.ok:
        bench.listen = True
        bench._hear()
    if start:
        bench.bus.fire("start", source="cli")
    pygame.display.set_caption("%s %s - %s" % (sk["product"], sk["version"], bench.rom.name))
    # The face is drawn on a fixed W x H surface and scaled into a resizable window (F11 = full screen), so a short
    # display never hides the bottom of the GUI. Mouse positions are mapped back to face coordinates.
    try:
        dw, dh = pygame.display.get_desktop_sizes()[0]
    except Exception:
        dw, dh = W, H
    fit = min(1.0, (dw - 40) / W, (dh - 120) / H)
    real = pygame.display.set_mode((int(W * fit), int(H * fit)), pygame.RESIZABLE)
    if interactive and sys.platform == "darwin":  # after SDL has made its NSApplication and window
        from . import dockicon
        dockicon.set_dock_icon()  # Dock shows the cartridge, not the Python interpreter
    screen = pygame.Surface((W, H))
    view = {"k": 1.0, "ox": 0, "oy": 0}
    def present():
        rw, rh = pygame.display.get_surface().get_size()
        k = min(rw / W, rh / H)
        nw, nh = max(1, int(W * k)), max(1, int(H * k))
        view.update(k=k, ox=(rw - nw) // 2, oy=(rh - nh) // 2)
        surf_ = pygame.display.get_surface()
        surf_.fill((0, 0, 0))
        surf_.blit(pygame.transform.smoothscale(screen, (nw, nh)) if (nw, nh) != (W, H) else screen, (view["ox"], view["oy"]))
        pygame.display.flip()
    def to_face(e):
        if e.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP) and hasattr(e, "pos"):
            d = dict(e.dict)
            d["pos"] = (int((e.pos[0] - view["ox"]) / view["k"]), int((e.pos[1] - view["oy"]) / view["k"]))
            return pygame.event.Event(e.type, d)
        return e
    P = Painter(pygame, sk)
    bg = P.background(paint_face(sk))
    widgets = layout()
    sched = script_events(pygame, parse_script(script), widgets)
    kb = KeyboardInput(bench.stash_dir)
    pacer = Pacer()
    gui = Mp4Sink(record_gui, fps=max(1, round(bench.lv.emu.fps) // 2), scale=1) if record_gui else None
    status, status_until, tick, paused, help_on = "power on. feed me bytes.", 0, 0, False, False
    if os.environ.get("ROMROT_RESUME_ROM"):
        status, status_until = "reopened clean after a crash (details: Logs/crashes.log)", time.time() + 10
    drawer = mashing = pins_open = False
    tour = None  # index of the "?" walkthrough step being shown, or None
    def busy(msg):  # the factory blocks for a few seconds: show why
        draw(pygame, screen, bg, P, widgets, bench, last, tick, msg, pressed, hold, None, drawer)
        present()
        pygame.event.pump()
    def retitle():
        pygame.display.set_caption("%s %s - %s" % (sk["product"], sk["version"], bench.rom.name))
    drag, hold, mouse, pressed, wig_hold = None, None, (0, 0), {}, False
    last = None
    try:
        while max_frames is None or tick < max_frames:
            safety.beat()
            if journal:
                journal.note(bench)
            evs = [to_face(e) for e in pygame.event.get()] + sched.pop(tick, [])
            if any(e.type == pygame.KEYDOWN and e.key == pygame.K_F11 for e in evs):
                pygame.display.toggle_fullscreen()
                evs = [e for e in evs if not (e.type == pygame.KEYDOWN and e.key == pygame.K_F11)]
            quit_ = False
            drops = [e.file for e in evs if e.type == pygame.DROPFILE]
            evs = [e for e in evs if e.type != pygame.DROPFILE]  # a multi-file drop arrives as one event each: handle as a set
            if drops:
                from .factory import is_art
                art = [d for d in drops if is_art(d)]
                try:
                    with safety.suspended():
                        if art:
                            busy("cooking a %s cart from %d thing(s)..." % (bench.make_console.upper(), len(art)))
                            msg = bench.make(art if len(art) > 1 else art[0])
                        else:
                            msg = bench.act("open", drops[-1])
                    retitle()
                except Exception as ex:
                    msg = "nope: %s" % ex
                status, status_until = msg, time.time() + 4
            for e in evs:
                msg = None
                if e.type == pygame.QUIT:
                    quit_ = True
                elif tour is not None and e.type == pygame.KEYDOWN:
                    k = e.key
                    if k in (pygame.K_RIGHT, pygame.K_RETURN, pygame.K_SPACE, pygame.K_DOWN):
                        tour = tour + 1 if tour + 1 < len(TOUR_STEPS) else None
                    elif k in (pygame.K_LEFT, pygame.K_UP, pygame.K_BACKSPACE):
                        tour = max(0, tour - 1)
                    elif k in (pygame.K_ESCAPE, pygame.K_q, pygame.K_SLASH, pygame.K_QUESTION):
                        tour = None
                elif e.type == pygame.KEYDOWN and (e.key in (pygame.K_QUESTION, pygame.K_SLASH) and
                                                  (e.mod & pygame.KMOD_SHIFT or e.key == pygame.K_QUESTION)):
                    tour, drawer, mashing = 0, False, False
                elif e.type == pygame.KEYDOWN:
                    r = kb.press(bench.bus, pygame.key.name(e.key), bool(e.mod & pygame.KMOD_SHIFT))
                    if r == "quit":
                        quit_ = True
                    elif r == "pause":
                        paused = not paused
                        msg = "paused" if paused else "running"
                    elif r == "help":
                        help_on = not help_on
                    else:
                        msg = r
                elif e.type == pygame.MOUSEMOTION:
                    mouse = e.pos
                    if drag:
                        w, y0, x0 = drag
                        msg = bench.knob(w.action, x0 + (y0 - e.pos[1]) / 200.0)
                elif tour is not None and e.type in (pygame.MOUSEWHEEL, pygame.KEYUP):
                    pass  # the tour owns the window: nothing reaches the game
                elif e.type == pygame.MOUSEWHEEL:
                    p = getattr(e, "pos", mouse)
                    w = next((w for w in widgets.values() if w.kind == "knob" and w.hit(p)), None)
                    if w:
                        msg = bench.knob(w.action, bench.bus.norm(w.action) + 0.03 * e.y)
                elif tour is not None and e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                    from .tour import layout_for
                    tw = layout_for(P, tour, widgets)[3]
                    hit = next((w for w in tw.values() if w.hit(e.pos)), None)
                    if hit is not None and not (hit.id == "tour_back" and tour == 0):
                        pressed[hit.id] = tick + 6
                        if hit.id == "tour_next":
                            tour = tour + 1 if tour + 1 < len(TOUR_STEPS) else None
                        elif hit.id == "tour_back":
                            tour -= 1
                        elif hit.id == "tour_skip":
                            tour = None
                elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                    shift = getattr(e, "shift", False) or bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
                    have = bench.lv.pin_choices() if pins_open else ()
                    w = next((w for w in widgets.values() if (w.kind != "slot" or drawer) and (w.action != "region" or bench.parts()) and w.hit(e.pos) and
                              (w.kind not in ("pin", "pinctl") or (pins_open and not drawer)) and (w.kind != "pin" or w.arg in have)), None)
                    if w is None:
                        pass
                    elif w.id == "help":
                        tour, drawer, mashing = 0, False, False
                        msg = "tour: NEXT / arrow keys to move on, ESC to leave"
                    elif w.kind == "knob":
                        drag = (w, e.pos[1], bench.bus.norm(w.action))
                    elif w.kind == "hold":
                        hold, msg = (w, tick), bench.act("rewind_step", bench.lv.n)
                    elif w.kind == "wiggle":
                        wig_hold, msg = True, bench.act("wiggle_down")
                    elif w.id == "pins":
                        pins_open, drawer, mashing = not pins_open, False, False
                        msg = "pin-picker " + ("open: click contacts to tarnish them" if pins_open else "closed")
                    elif w.id == "drawer":
                        drawer, mashing, pins_open = not drawer, False, False
                        msg = "stockpile drawer " + ("open: click a thumbnail to recall it" if drawer else "closed")
                    elif w.id == "mash":
                        mashing = not mashing
                        drawer, bench.mash_picks = mashing, []
                        msg = ("MASH %s: click parent A, then parent B" % bench.mash_mode.upper()) if mashing else "mash cancelled"
                    elif w.kind == "slot" and mashing:
                        pressed[w.id] = tick + 6
                        if len(bench.mash_picks) == 1 and w.arg not in bench.mash_picks:
                            busy("mashing %s..." % bench.mash_mode)
                        try:
                            msg = bench.act("mash_pick", w.arg)
                        except Exception as ex:
                            msg = "nope: %s" % ex
                        if not bench.mash_picks:
                            drawer = mashing = False
                            retitle()
                    else:
                        pressed[w.id] = tick + 6
                        try:
                            if w.id == "make":
                                busy("pick a picture or video...")
                            elif w.kind == "slot":
                                busy("recalling...")
                                drawer = False
                            with safety.suspended():
                                msg = bench.act(w.action, w.arg, shift)
                        except Exception as ex:  # a bad ROM from OPEN/drop must not kill the session
                            msg = "nope: %s" % ex
                        if w.id in ("open", "make") or w.kind == "slot":
                            retitle()
                elif e.type == pygame.KEYUP:
                    msg = kb.release(bench.bus, pygame.key.name(e.key))
                elif e.type == pygame.MOUSEBUTTONUP:
                    drag, hold = None, None
                    if wig_hold:
                        wig_hold, msg = False, bench.act("wiggle_up")
                elif e.type == pygame.USEREVENT and getattr(e, "op", None) == "quit":
                    quit_ = True
                elif e.type == pygame.USEREVENT and getattr(e, "op", None) == "shot":
                    msg = "click! " + Path(e.path).name if screenshot(pygame, screen, e.path) else "screenshot failed"
                if msg:
                    status, status_until = msg, time.time() + 3
            if quit_:
                break
            if hold and (tick - hold[1]) % REWIND_STEP_FRAMES == 0 and tick > hold[1]:
                status, status_until = bench.act("rewind_step"), time.time() + 1
            if not paused or last is None:
                n0 = bench.lv.n
                try:
                    last = bench.frame()
                except Exception as ex:  # the core choked on what we did to it: go back to clean instead of dying
                    try:
                        bench.act("restore")
                        last = bench.frame()
                        status = "core choked (%s): restored clean" % str(ex)[:40]
                    except Exception:
                        status = bench.act("open", str(bench.rom))
                        last = bench.frame()
                        status = "core choked and had to restart the cart"
                    status_until = time.time() + 6
                if speaker.ok:
                    lv_ = bench.lv
                    if not lv_.hearing:  # a newly opened cart: start listening to it
                        bench._hear()
                    sp = speaker_state(lv_)
                    speaker.feed(lv_.last_audio if lv_.n != n0 else b"", lv_.emu.sample_rate, lv_.emu.fps,
                                 sp["volume"], sp["mute"], (id(lv_), lv_.audio_jumps))
            if bench.rec_error:
                status, status_until, bench.rec_error = bench.rec_error, time.time() + 6, None
            # every frame is emulated (and recorded, and heard); the face is only drawn when time allows
            if not (pacer.behind() and not sched and not gui):
                draw(pygame, screen, bg, P, widgets, bench, last, tick, status if time.time() < status_until else "",
                     pressed, hold, help_on and KEYS, drawer, tour, pins_open)
                present()
                if gui and tick % 2 == 0:
                    gui.write(pygame.surfarray.array3d(screen).swapaxes(0, 1))
            tick += 1
            pacer.wait(bench.lv.emu.fps)
    finally:
        if journal:
            journal.clear()  # a clean exit leaves no "what was I doing" note behind
        if gui:
            gui.close()
        if log_path:
            save_sessions(bench, log_path)
        pygame.quit()
        bench.close()
    return bench


def screenshot(pygame, screen, path):
    """screencapture of the window region (SDL_VIDEO_WINDOW_POS puts it at a known spot); falls back to the surface."""
    path = os.path.expanduser(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    pos = os.environ.get("SDL_VIDEO_WINDOW_POS", "60,60").split(",")
    if os.environ.get("SDL_VIDEODRIVER") != "dummy" and pygame.display.get_surface().get_size() == (W, H):
        r = subprocess.run(["screencapture", "-x", "-o", "-R%s,%s,%d,%d" % (pos[0], pos[1], W, H), path],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0 and Path(path).exists():
            return True
    pygame.image.save(screen, path)
    return Path(path).exists()


def draw(pygame, screen, bg, P, widgets, bench, frame, tick, status, pressed, hold, help_rows, drawer=False, tour=None, pins=False):
    lv, s = bench.lv, bench.lv.s
    screen.blit(bg, (0, 0))
    # emulator, integer-scaled in the well
    sx, sy, sw, sh = SCREEN
    fh, fw = frame.shape[:2]
    k = max(1, min(sw // fw, sh // fh))
    surf = pygame.transform.scale(pygame.surfarray.make_surface(frame.swapaxes(0, 1)), (fw * k, fh * k))
    pygame.draw.rect(screen, (0, 0, 0), SCREEN)
    screen.blit(surf, (sx + (sw - fw * k) // 2, sy + (sh - fh * k) // 2))
    if help_rows:
        ov = pygame.Surface((sw, sh), pygame.SRCALPHA)
        ov.fill((0, 0, 0, 190))
        screen.blit(ov, (sx, sy))
        for i, (kk, d) in enumerate(help_rows):
            P.text(screen, P.f_lcd2, "%-14s %s" % (kk, d), (sx + 20, sy + 20 + i * 20), P.c["lcd_text"], center=False)
    if drawer:
        P.drawer(screen, [w for w in widgets.values() if w.kind == "slot"], bench.stockpile(), bench.mash_picks)
    elif pins:
        P.pins(screen, widgets, lv)
    # LCD + LEDs
    hype = "BLAST! BLAST! BLAST!" if lv.active else "STANDING BY"
    marquee = "  ***  ".join(["%s %s" % (P.s["product"], P.s["version"]), "PRESET: %s" % bench.preset_name,
                              "ENGINE: %s/%s" % (s["engine"].upper(), s["domain"].upper()), hype, bench.rom.name]) + "  ***  "
    P.lcd(screen, (708, 14, 366, 58), marquee, tick * 2, status or ("held units %d  |  blasts %d" % (len(lv.infinite), len(lv.log))))
    P.text(screen, P.f_label, "INT", (718, 92), P.c["label"], engrave=True)
    P.seg_digits(screen, 738, 80, s["intensity"], 4, dw=13, dh=24)
    P.text(screen, P.f_label, "RATE", (846, 92), P.c["label"], engrave=True)
    P.seg_digits(screen, 872, 80, s["every"], 3, dw=13, dh=24)
    P.text(screen, P.f_label, "FRAME", (960, 92), P.c["label"], engrave=True)
    P.seg_digits(screen, 990, 80, lv.n, 5, dw=13, dh=24, color=P.c["led2"])
    # widgets
    has_parts = bool(bench.parts())
    for w in widgets.values():
        if w.action == "region" and not has_parts:
            continue
        grey = w.action == "packing" and bench.make_console != "gba" # PACKING only changes GBA picture carts
        if w.kind == "knob":
            P.knob(screen, w, bench.bus.norm(w.action))
        elif w.kind == "select":
            v = {"packing": PACK_WORDS[bench.packing], "make_console": bench.make_console, "mash_mode": bench.mash_mode, "as": (bench.as_ or "real")}.get(w.id)
            if v is None:
                v = s[w.action] or ("all" if w.action == "region" else None)
                if w.action in ("stride", "bitmask") and v is None:
                    v = "off"
            P.select(screen, w, "N/A" if grey else v)
        elif w.kind in ("slot", "pin", "pinctl"):
            continue
        elif w.kind == "pad":
            filled = w.arg in lv.slots
            P.button(screen, w, lit=filled and pressed.get(w.id, -1) < tick, pressed=pressed.get(w.id, -1) >= tick)
        else:
            lit = (w.id == "wiggle" and lv.wig_bytes > 0) or (w.id == "blast" and lv.active and (tick // 8) % 4 != 0) or (w.id == "rec" and bench.rec is not None) or \
                  (w.id == "rewind" and hold is not None) or (w.id == "drawer" and drawer and not bench.mash_picks) or (w.id == "mash" and bool(bench.mash_picks)) or (w.id == "harvest" and bool(bench.pending)) or \
                  (w.id == "pins" and (pins or bool(s["dirty_pins"])))
            label = "STOP" if (w.id == "blast" and lv.active and (tick // 8) % 4 == 0) else None
            if w.id == "rec" and bench.rec is not None and (tick // 20) % 2:
                label = "* REC"
            if w.id == "harvest" and bench.pending:
                label = "REC %ds" % -(-bench.pending[-1]["left"] // max(1, round(lv.emu.fps)))
            P.button(screen, w, lit=lit, pressed=pressed.get(w.id, -1) >= tick or (w.id == "wiggle" and lv.wig["held"]), text=label)
        if grey:  # dim the whole control so it reads as unavailable
            veil = pygame.Surface((w.rect[2], w.rect[3]), pygame.SRCALPHA)
            veil.fill((20, 12, 28, 170))
            screen.blit(veil, (w.rect[0], w.rect[1]))
    P.text(screen, P.f_lcd2, bench.preset_name[:20], (1040, 456), P.c["label"], engrave=True)
    P.text(screen, P.f_label, "MANGLE-O-METER", (1040, 552), P.c["label"], engrave=True)
    P.seg_digits(screen, 976, 570, int(max(bench.meter["mem"], bench.meter["blast"])), 5, color=P.c["vu_hot"])
    P.text(screen, P.f_small, "bytes hit / frame", (1040, 620), P.c["label"])
    P.vu(screen, 770, 658, bench.meter["mem"], bench.meter["peak_mem"])
    P.vu(screen, 770, 694, bench.meter["blast"], bench.meter["peak_blast"], scale=512)
    if tour is not None:
        from .tour import draw_tour
        draw_tour(pygame, screen, P, tour, widgets, tick, pressed)
