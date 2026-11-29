"""Control bus: every live control is a named parameter or trigger, set through one `ControlBus`.

- A Param has a typed value, a range (choices for engine/domain) and a normalized 0..1 view, so a knob, a MIDI CC,
  an audio envelope or a GUI slider can all drive it the same way (`set_norm`).
- A Trigger is a one-shot action (start, restore, rewind, slot save/load, ...).
- Every change goes to `Live.event()` (the same strings `romrot live --events` and live recipes use) and is
  timestamped into `bus.log` as {"frame", "time", "source", "name", "value"}. `replay()` feeds a log back into a
  fresh headless session and gets identical frames.
- Inputs (keyboard, scripted, later MIDI / OSC / audio / BPM clock) push changes onto the bus once per frame with
  `poll(bus)`; Sinks (window, MP4, PNG frames, later Syphon / NDI / virtual camera) take each output frame.
See docs/CONTROL-BUS.md.
"""
import hashlib
import math
import time
from pathlib import Path

from .corrupt import ENGINES, MODES, RADII, STEPS
from .frames import Mp4Writer, save_png
from .live import WIGGLE_MODES


class Param:
    """A named, typed control. kind: 'choice' (options), 'int' (lo..hi, log scale if log=True), 'bool', 'text' (a
    free string such as a pin list: a knob only sees it as off (empty) / on, and can turn it off but not invent one)."""

    def __init__(self, name, kind, lo=None, hi=None, options=None, log=False, doc="", invert=False):
        self.name, self.kind, self.lo, self.hi, self.log, self.doc = name, kind, lo, hi, log, doc
        self.invert = invert  # knob/MIDI fully up = lo (e.g. "every": up = a blast every frame)
        self._options = options

    def options(self, live):
        o = self._options(live) if callable(self._options) else self._options
        return sorted(o) if o is not None else None

    def norm(self, value, live):
        """value -> 0..1"""
        if self.kind == "choice":
            o = self.options(live)
            return o.index(value) / max(1, len(o) - 1) if value in o else 0.0
        if self.kind in ("bool", "text"):
            return 1.0 if value else 0.0
        v = min(max(float(value), self.lo), self.hi)
        if self.log:
            x = math.log(v / self.lo) / math.log(self.hi / float(self.lo))
        else:
            x = (v - self.lo) / float(self.hi - self.lo)
        return 1.0 - x if self.invert else x

    def denorm(self, x, live):
        """0..1 -> value"""
        x = min(max(float(x), 0.0), 1.0)
        if self.invert and self.kind == "int":
            x = 1.0 - x
        if self.kind == "choice":
            o = self.options(live)
            return o[min(len(o) - 1, int(round(x * (len(o) - 1))))]
        if self.kind == "bool":
            return x >= 0.5
        if self.kind == "text":
            return live.s.get(self.name, "") if x >= 0.5 else ""
        if self.log:
            return int(round(self.lo * (self.hi / float(self.lo)) ** x))
        return int(round(self.lo + x * (self.hi - self.lo)))


PARAMS = {p.name: p for p in [
    Param("engine", "choice", options=ENGINES, doc="corruption engine"),
    Param("domain", "choice", options=lambda lv: lv.domains, doc="memory domain"),
    Param("region", "choice", options=lambda lv: ["all"] + list(lv.rom_parts()), doc="aim at one named part of the cart (see `romrot map`); all = the whole domain"),
    Param("mode", "choice", options=MODES),
    Param("radius", "choice", options=RADII, doc="blast radius"),
    Param("intensity", "int", 1, 4096, log=True, doc="units per blast"),
    Param("every", "int", 1, 600, log=True, doc="blast every N frames (knob up = faster)", invert=True),
    Param("step", "choice", options=STEPS),
    Param("length", "int", 1, 1024, log=True),
    Param("delay", "int", 1, 600, log=True),
    Param("max_infinite", "int", 1, 500, log=True),
    Param("active", "bool", doc="corruption on/off"),
    Param("stutter_len", "int", 1, 64, doc="beat repeat: frames in the loop (any 1-64; 2/4/8/16/32 are the usual)"),
    Param("stutter_reverse", "bool", doc="beat repeat: loop backwards"),
    Param("stutter_half", "bool", doc="beat repeat: half speed"),
    Param("wiggle_mode", "choice", options=WIGGLE_MODES, doc="wiggle the cart: dirty contact / slow sag / tap"),
    Param("wiggle_amount", "int", 1, 100, doc="wiggle: how often and how bad"),
    Param("wiggle_domain", "choice", options=lambda lv: ["auto"] + list(lv.domains), doc="what the flaky contact garbles"),
    Param("dirty_pins", "text", doc="dirty cartridge contacts: tarnished pins, e.g. A3+D5 (A0..An address, D0..D7 data)"),
    Param("dirty_amount", "int", 1, 100, doc="dirty contacts: how often the tarnished pins misread"),
    Param("dirty_code", "bool", doc="dirty contacts also hit the cart's program (authentic, usually crashes for good)"),
    Param("stride", "choice", options=(0,) + STEPS, doc="hit only every Nth byte of the domain (0 = off, byte-identical); nightmare/shift/lerp/swap only"),
    Param("offset", "int", 0, 255, doc="with stride, which byte of each N (0..stride-1)"),
    Param("bitmask", "choice", options=(0, 0x01, 0x03, 0x07, 0x0F, 0x1F, 0x3F, 0x7F, 0xFF), doc="change only these bits (0 = off, all bits)"),
    Param("mute", "bool", doc="speaker: silence the console's sound in the window (recordings keep it)"),
    Param("volume", "int", 0, 100, doc="speaker: loudness 0-100 (recordings keep the console's own level)"),
]}
# trigger name -> takes an argument?
TRIGGERS = {"start": False, "stop": False, "restore": False, "clear": False, "stash": True, "save": True,
            "rewind": True, "rewind_to": True, "reseed": True, "save_slot": True, "load_slot": True,
            "wiggle": True, "wiggle_tap": False, "stutter": True, "surgery": True}


SPEAKER = ("mute", "volume")  # what the window's speaker plays; recordings are not affected


def speaker_state(live):
    """{"mute": bool, "volume": 0-100} kept on the Live object (outside lv.s, so recipes stay byte-identical)."""
    sp = getattr(live, "speaker", None)
    if sp is None:
        sp = {"mute": False, "volume": 80}
        try:
            live.speaker = sp
        except AttributeError:
            pass
    return sp


def _speaker_value(name, v):
    if name == "mute":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "on", "yes")
    return max(0, min(100, int(round(float(v)))))


class ControlBus:
    """One door for every control change. `live` is a romrot.live.Live (or anything with .event() and .s)."""

    def __init__(self, live, clock=time.time):
        self.live, self.clock, self.t0 = live, clock, clock()
        self.log = []
        self.listeners = []  # callables(entry) told about every change (HUD, OSC feedback, ...)

    # -- reading
    def get(self, name):
        if name == "active":
            return bool(self.live.active)
        if name in SPEAKER:  # an output setting kept beside Live, never in its recipe settings
            return speaker_state(self.live)[name]
        v = self.live.s[name]
        if name in ("stride", "bitmask") and v is None:  # Live stores "off" as None, the knob as 0
            return 0
        return v

    def norm(self, name):
        return PARAMS[name].norm(self.get(name), self.live)

    def state(self):
        return {k: self.get(k) for k in PARAMS if k == "active" or k in self.live.s}

    # -- writing
    def _record(self, name, value, source):
        e = {"frame": getattr(self.live, "n", 0), "time": round(self.clock() - self.t0, 4), "source": source,
             "name": name, "value": value}
        self.log.append(e)
        for f in self.listeners:
            f(e)
        return e

    def set(self, name, value, source="api"):
        if name == "active":
            return self.fire("start" if value else "stop", source=source)
        if name not in PARAMS:
            raise ValueError("unknown control %r" % name)
        if name in ("stride", "bitmask") and value == 0:  # the knob's "off" -> Live's None
            value = "none"
        if name in SPEAKER:  # logged (so a session replays) but never reaches the core or the recipe
            speaker_state(self.live)[name] = _speaker_value(name, value)
            return self._record(name, speaker_state(self.live)[name], source)
        self.live.event("%s=%s" % (name, value))
        return self._record(name, value, source)

    def set_norm(self, name, x, source="api"):
        return self.set(name, PARAMS[name].denorm(x, self.live), source)

    def fire(self, name, arg=None, source="api"):
        if name not in TRIGGERS:
            raise ValueError("unknown trigger %r" % name)
        if name == "stash":
            d = Path(arg or ".")
            d.mkdir(parents=True, exist_ok=True)
            path = d / ("%s-%s.live.json" % (self.live.rom_path.stem, time.strftime("%H%M%S")))
            self.live.save(path, events=[list(e) for e in self.live.events_done])
            self._record(name, str(path), source)
            return path
        self.live.event(name if arg is None else "%s=%s" % (name, arg))
        return self._record(name, arg, source)

    def apply(self, entry, source=None):
        """Apply one log entry (as written by _record)."""
        name, v, src = entry["name"], entry["value"], source or entry.get("source", "replay")
        return self.fire(name, v, src) if name in TRIGGERS else self.set(name, v, src)


# -- inputs
class Input:
    """A control source. poll() is called once per frame, before the frame runs, and pushes changes onto the bus."""

    def poll(self, bus):
        pass


class ScriptedInput(Input):
    """Timed changes: [(frame, name, value)] or bus log entries. Triggers take their argument as value."""

    def __init__(self, items):
        rows = [(e["frame"], e["name"], e["value"]) if isinstance(e, dict) else tuple(e) for e in items]
        self.rows = sorted(rows, key=lambda r: r[0])  # stable: same-frame changes keep their order
        self.k = 0

    def poll(self, bus):
        while self.k < len(self.rows) and self.rows[self.k][0] <= bus.live.n:
            f, name, v = self.rows[self.k]
            if name != "stash":  # replay never writes files
                bus.apply({"name": name, "value": v}, "script")
            self.k += 1


STUTTER_LENS = (2, 4, 8, 16, 32)


def cycle(options, current, step):
    opts = list(options)
    i = opts.index(current) if current in opts else -1
    return opts[(i + step) % len(opts)]


class KeyboardInput(Input):
    """Key names (pygame's) -> bus changes. press() returns a short status, or 'quit' / 'pause' / 'help' / None."""

    def __init__(self, stash_dir=None):
        self.stash_dir, self.queue = stash_dir, []

    def press(self, bus, name, shift=False):
        lv, step, src = bus.live, (-1 if shift else 1), "keyboard"
        if name == "space":
            ev = "stop" if lv.active else "start"
            bus.fire(ev, source=src)
            return ev
        if name == "e":
            eng = cycle(sorted(ENGINES), lv.s["engine"], step)
            bus.set("engine", eng, src)
            return "engine " + eng
        if name == "d":
            dom = cycle(sorted(lv.domains), lv.s["domain"], step)
            bus.set("domain", dom, src)
            return "domain " + dom
        if name in ("up", "down"):
            n = lv.s["intensity"] * 2 if name == "up" else max(1, lv.s["intensity"] // 2)
            bus.set("intensity", n, src)
            return "intensity %d" % n
        if name in ("left", "right"):
            n = lv.s["every"] * 2 if name == "right" else max(1, lv.s["every"] // 2)
            bus.set("every", n, src)
            return "every %d frames" % n
        if name == "r":
            bus.fire("restore", source=src)
            return "restored"
        if name == "c":
            bus.fire("clear", source=src)
            return "cleared"
        if name == "b":
            bus.fire("rewind", 2, src)
            return "rewound 2 s"
        if name in "123456789" and len(name) == 1:
            if shift:
                bus.fire("save_slot", int(name), src)
                return "saved slot " + name
            ok = int(name) in getattr(lv, "slots", {})
            bus.fire("load_slot", int(name), src)
            return ("loaded slot " if ok else "slot empty: ") + name
        if name == "s":
            return "stashed " + bus.fire("stash", self.stash_dir, src).name
        if name == "w":
            if shift:
                m = cycle(WIGGLE_MODES, lv.s["wiggle_mode"], 1)
                bus.set("wiggle_mode", m, src)
                return "wiggle mode " + m
            if lv.s["wiggle_mode"] == "tap":
                bus.fire("wiggle_tap", source=src)
                return "tap!"
            if not lv.wig["held"]:
                bus.fire("wiggle", "on", src)
            return "wiggling (%s)" % lv.s["wiggle_mode"]
        if name == "t":
            if shift:  # Shift+T: next loop length
                n = cycle(STUTTER_LENS, lv.s["stutter_len"], 1)
                bus.set("stutter_len", n, src)
                return "stutter %d frames" % n
            if not lv.stut:
                bus.fire("stutter", "on", src)
            return "stutter %d frames" % lv.s["stutter_len"]
        if name in ("v", "g"):  # V reverse, G half speed (toggles)
            k = "stutter_reverse" if name == "v" else "stutter_half"
            bus.set(k, not lv.s[k], src)
            return "%s %s" % (k.replace("_", " "), "on" if lv.s[k] else "off")
        if name in ("[", "]"):
            n = max(1, min(100, lv.s["wiggle_amount"] + (10 if name == "]" else -10)))
            bus.set("wiggle_amount", n, src)
            return "wiggle amount %d" % n
        if name == "m":  # speaker
            bus.set("mute", not speaker_state(lv)["mute"], src)
            return "sound " + ("muted" if speaker_state(lv)["mute"] else "on")
        if name in ("-", "="):
            bus.set("volume", speaker_state(lv)["volume"] + (10 if name == "=" else -10), src)
            return "volume %d" % speaker_state(lv)["volume"]
        if name == "p":
            return "pause"
        if name == "h":
            return "help"
        if name in ("q", "escape"):
            return "quit"
        return None

    def release(self, bus, name):
        """Key up: letting go of W lets go of the cart (sag snaps clean)."""
        if name == "t" and bus.live.stut:
            bus.fire("stutter", "off", "keyboard")
            return "live again"
        if name == "w" and bus.live.wig["held"]:
            bus.fire("wiggle", "off", "keyboard")
            return "cart let go"
        return None


# -- outputs
class Sink:
    """Takes every output frame. info = {"frame": n, "metric": break-detector metric or None}."""

    def write(self, frame, info=None):
        pass

    def close(self):
        pass


class Mp4Sink(Sink):
    """audio=(sample rate, console fps): the clip also gets the console's sound, passed as info["audio"] per frame; None = silent, byte-identical to before."""

    def __init__(self, path, fps=60, scale=3, audio=None):
        self.audio = audio
        if audio:
            from .frames import AvWriter
            self.w = AvWriter(path, fps=fps, scale=scale, rate=audio[0], emu_fps=audio[1])
        else:
            self.w = Mp4Writer(path, fps=fps, scale=scale)

    def write(self, frame, info=None):
        if self.audio:
            self.w.add(frame, (info or {}).get("audio") or b"")
        else:
            self.w.add(frame)

    def close(self):
        return self.w.close()


class PngSink(Sink):
    def __init__(self, out_dir):
        self.dir, self.i = Path(out_dir), 0
        self.dir.mkdir(parents=True, exist_ok=True)

    def write(self, frame, info=None):
        save_png(frame, self.dir / ("frame_%05d.png" % self.i))
        self.i += 1


class HashSink(Sink):
    """sha1 over every frame: the cheap way to prove two sessions are identical."""

    def __init__(self):
        self.h, self.each = hashlib.sha1(), []

    def write(self, frame, info=None):
        b = frame.tobytes()
        self.h.update(b)
        self.each.append(hashlib.sha1(b).hexdigest())

    def hexdigest(self):
        return self.h.hexdigest()


AUTO_REWIND_MODES = ("reseed", "stop")


class AutoRewind:
    """What to do when the break detector fires. mode "stop": rewind to `margin_seconds` before the break and stop
    corrupting. mode "reseed" (default): rewind and keep corrupting with a new seed derived from the base seed
    and the rewind count, so a session with rewinds still replays frame-identically. `burst` breaks within
    `window_seconds` halve the intensity (it never goes below 1) before the next try. `events` = the live events of
    the latest break, in order (for recipes); each is also in the bus log with source "break-detector"."""

    def __init__(self, mode="reseed", margin_seconds=1.0, burst=3, window_seconds=10.0, base_seed=None):
        if mode not in AUTO_REWIND_MODES:
            raise ValueError("auto-rewind mode must be one of %s" % ", ".join(AUTO_REWIND_MODES))
        self.mode, self.margin, self.burst, self.window = mode, margin_seconds, burst, window_seconds
        self.base_seed, self.count, self.steps, self.recent, self.events = base_seed, 0, 0, [], []

    def new_seed(self):
        return int.from_bytes(hashlib.sha1(("%s:%d" % (self.base_seed, self.count)).encode()).digest()[:4], "big")

    def handle(self, bus, det):
        lv, src = bus.live, "break-detector"
        broke, kind = det.broke
        if self.base_seed is None:
            self.base_seed = lv.s.get("seed", 1)
        self.count += 1
        self.recent = [f for f in self.recent if broke - f <= self.window * lv.emu.fps] + [broke]
        before = len(bus.log)
        bus.fire("rewind_to", max(0, broke - int(round(self.margin * lv.emu.fps))), src)
        note = ""
        if self.mode == "stop":
            bus.fire("stop", source=src)
        else:
            seed = self.new_seed()
            bus.fire("reseed", seed, src)
            if not lv.active:  # the snapshot predates corruption: carry on corrupting anyway
                bus.fire("start", source=src)
            note = ", reseeded %d" % seed
            if len(self.recent) >= self.burst:
                self.steps, self.recent = self.steps + 1, []
            if self.steps and lv.s["intensity"] > 1:
                n = max(1, lv.s["intensity"] >> self.steps)
                bus.set("intensity", n, src)
                note += ", intensity stepped down to %d" % n
        self.events = [e["name"] if e["value"] is None else "%s=%s" % (e["name"], e["value"]) for e in bus.log[before:]]
        det.reset(lv.n)
        return "broke at frame %d (%s): rewound to the snapshot from frame %s%s" % (
            broke, kind, getattr(lv, "last_rewind", "?"), note)


def auto_rewind_now(bus, det, margin_seconds=1.0, ctl=None):
    """The detector flagged a break: rewind `margin_seconds` before it and re-arm (see AutoRewind). Returns a message."""
    return (ctl or AutoRewind("stop", margin_seconds)).handle(bus, det)


def run(live, frames, inputs=(), sinks=(), detector=None, on_break=None):
    """Headless loop: poll inputs, run a frame, feed the detector and sinks. on_break(bus, (frame, kind)) may rewind.
    Returns the bus (its log replays the session)."""
    bus = live if isinstance(live, ControlBus) else ControlBus(live)
    lv = bus.live
    for _ in range(frames):
        for i in inputs:
            i.poll(bus)
        v0 = getattr(lv.emu, "video_frames", 0)
        f = lv.frame()
        info = {"frame": lv.n - 1, "metric": None}
        if detector is not None:
            hit = detector.update(f, getattr(lv.emu, "video_frames", 0) != v0, lv.active)
            info["metric"] = detector.metric
            if hit and on_break:
                on_break(bus, hit)
        for s in sinks:
            s.write(f, info)
    return bus


def replay(rom, log, frames, sinks=(), **live_kw):
    """Play a bus log back headlessly into a fresh Live. Returns the Live (still open)."""
    from .live import Live
    lv = Live(rom, **live_kw)
    run(lv, frames, [ScriptedInput(log)], sinks)
    return lv
