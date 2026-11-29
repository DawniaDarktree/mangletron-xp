# Control bus, rewind ring, break detector

The foundation the GUI, MIDI, audio and VJ items plug into. Code: `romrot/controls.py`, `romrot/breaks.py`,
rewind/slots in `romrot/live.py`. Tests: `tests/test_controls.py`.

## The bus

```
 inputs (poll once per frame)            ControlBus                         Live                  sinks
 keyboard ─┐                       set(name, value, source)      ──>  Live.event("k=v")  ──> frame ──> window
 scripted ─┼──> bus.set / fire ──> fire(trigger, arg, source)          (same strings as          ├─> MP4
 GUI      ─┤                       set_norm(name, 0..1)                 --events / recipes)      ├─> PNG frames
 MIDI*    ─┤                       log: {frame, time, source,                                    └─> Syphon/NDI*
 audio*   ─┤                             name, value}
 BPM*     ─┘                       listeners (HUD, OSC feedback*)                    (* = later items)
```

- **Parameters** (`PARAMS`): `engine`, `domain`, `mode`, `radius`, `step` (choices); `intensity`, `every`, `length`,
  `delay`, `max_infinite` (ints, log-scaled where it helps); `active` (bool). Each has a typed value, a range and a
  0..1 view: `bus.norm("intensity")`, `bus.set_norm("intensity", 0.7)`. A knob, MIDI CC, GUI slider or envelope
  never needs to know the units.
- **Triggers** (`TRIGGERS`): `start`, `stop`, `restore`, `clear`, `stash` (dir), `save` (path), `rewind` (seconds),
  `rewind_to` (frame), `save_slot` / `load_slot` (1-9), `wiggle` (on/off), `wiggle_tap`, `stutter` (on/off).
- **Event log**: every change is logged with the output frame it lands before, wall-clock seconds and its source.
  `controls.replay(rom, bus.log, frames, seed=..)` replays it headlessly to identical frames (tested). Replay skips
  `stash` (no files written).
- **Inputs** subclass `Input` and implement `poll(bus)` (called once per frame, before it runs). Shipped:
  `KeyboardInput` (the window's keys), `ScriptedInput` (timed rows or a bus log).
- **Sinks** subclass `Sink`: `write(frame, info)` / `close()`; `info` = `{"frame", "metric"}`. Shipped: `Mp4Sink`,
  `PngSink`, `HashSink` (proof two sessions match). The window draws to SDL itself and writes through `Mp4Sink`.
- `controls.run(live_or_bus, frames, inputs, sinks, detector, on_break)` is the headless loop.

## The Workbench (`romrot bench`)

`romrot/bench.py`. `Bench` (no pygame) turns every GUI action into bus changes with source `bench` (presets and DICE:
source `preset`, as `engine/mode/domain/radius/step/length/every/intensity` sets + `reseed` + `start`; a preset's
static ROM layers are not applied, so only presets with live layers are offered). Held REWIND fires `rewind_to` one
ring snapshot further back every 4 frames. Knobs reach the bus only when the denormalised value changes.
REC (an MP4 of the clean game frames) and OPEN ROM / drag-and-drop are not bus events: a new ROM starts a new
session, and `--log file.json` writes `{"sessions": [{rom, seed, settings, log, frames}]}`; each log replays with
`controls.replay(rom, log, frames, seed=seed, **settings)` (tested). `--script 'tick:op:target[:arg],...'` posts
synthetic mouse/key events at widget positions (ops: click, shiftclick, drag, wheel, hold, key, drop, shot, quit);
`shot` uses `screencapture` on the window (it opens at `SDL_VIDEO_WINDOW_POS`, default 60,60). `--record-gui` writes
the whole window as MP4 at half frame rate.

Skins: `romrot/skins/<name>/skin.json` (product/version/tagline/sticker text, colours, logo gradient, fonts from the
system) plus one of `faceplate.png`, `painter.py` (`paint(w, h, skin, rng) -> HxWx3 uint8`) or a built-in painter
named in the JSON (`brushed`). Shipped: `chrome` (brushed metal) and `hypercandy` (marbled rainbow plastic, flames).

## Wiggle the cart

A flaky-cartridge mode, separate from blasts (its own seeded RNG, so a session's blasts are unchanged by it).
While wiggling, `wiggle_domain` (`auto` = `vram`, else the NES `nametable`, else `chr`/`rom`) gets XOR garbage just
before the core runs a frame, and the bytes are put back right after it (a byte the game rewrote during the frame keeps
the game's value). Nothing persists, so when the wiggle stops the next frame is pixel-identical to a clean run
(evidence: 9 runs, 0 changed pixels after release). Caveat: during a GBC boot logo the boot ROM reads VRAM back,
so damage there can last until the boot ends.

- Params: `wiggle_mode` (`dirty` = random 1-6 frame bursts while held, `sag` = damage piles up while held and snaps
  clean on release, `tap` = one 1-6 frame knock per `wiggle_tap`), `wiggle_amount` 1-100 (how often and how bad:
  bursts start with chance 0.03-0.40 a frame; hits per burst `wiggle_hits()` = 1..128), `wiggle_domain`.
  CHUNK BYTES (`step`) aligns each hit, RUN LENGTH (`length`) is its size in bytes.
- Triggers: `wiggle` `on`/`off` (hold; in tap mode `on` is a tap), `wiggle_tap`. Live events: `wiggle=on`, `wiggle=off`,
  `wiggle_tap`, `wiggle_mode=sag`, `wiggle_amount=60`. Live recipes carry them plus `"wiggles"` (one entry per burst).
- `romrot live ROM --wiggle dirty|sag|tap [--wiggle-amount N --wiggle-domain D]`: wiggles from `--start-at` to the end
  (tap: a knock every 60 frames); blasts stay off unless `--start-at` or a `start` event is given.

## Dirty cartridge contacts

Tarnished pins on the cart's ROM bus: address lines `A0..An` (bit k of the ROM offset; a cart has as many as its ROM
needs) and data lines `D0..D7`. Each frame a dirty pin misreads a share of ROM bytes: a data pin reads bit k the wrong
way round, an address pin reads the byte whose offset has bit k flipped. The bad reads are written into the ROM just
before the core runs the frame and put back right after, so nothing persists in the cart (the game's own RAM/VRAM may
keep what it copied). Contact quality is re-rolled per pin every second (mostly almost-working, now and then garbage)
and flickers frame to frame. Every roll is a pure function of (seed, pin, output frame), so the pin events alone replay.

- The cart's program is spared unless `dirty_code` is on: a bad instruction fetch crashes the game for good (a dead
  screen, not a flicker). Carts we built name their code in their map (NES art carts: the whole 16 KB fixed bank);
  NES games with no map keep their PRG; other ROMs have no known code and every read can go bad.
- Params: `dirty_pins` (text, `A3+D5`, `none` = clean; `+` because live events are comma separated), `dirty_amount`
  1-100, `dirty_code` (bool). Live events: `dirty_pins=A2+A9+D6`, `dirty_amount=90`, `dirty_pins=none`. Live recipes
  carry them plus `"dirty_pins"` (one entry per change); `romrot live` prints the bad-read total.
- `romrot live ROM --dirty-pins A3+D5 [--dirty-amount N --dirty-code]`: blasts stay off unless `--start-at` is given.
- Workbench: DIRTY PINS (meter panel) opens a cartridge-edge tray over the video well: click gold contacts to tarnish
  them (green; they glow while misreading), BLOW ON IT cleans all, - / + HOW DIRTY, CODE: SPARED/HIT. Every click is a
  bus event, so stashes and `--log` replays carry it. Works on NES, GB/GBC and GBA carts; PSX has no cart bus.
- `romrot window ROM --wiggle [MODE]`; keys: hold **W** to wiggle (tap mode: each press is a knock), **Shift+W** next
  mode, **[ / ]** amount -/+10. Scripted keys: `up+w` is the release.
- Workbench: **WIGGLE** (hold = flaky contact, lit while bytes are garbled), **MODE** selector, **HOW BAD** mini knob.
  The pads are a little smaller to make room.
- Snapshots (rewind ring, slots) carry the wiggle state and RNG, so rewinds during a wiggle replay identically.

## Beat repeat

Hold to loop the last moment, release to go live. Control names (stable, for the MIDI input ): trigger `stutter`
`on`/`off` (hold), params `stutter_len` (1-64 frames, free; the usual 2/4/8/16/32), `stutter_reverse`, `stutter_half`.
Events: `stutter=on`, `stutter=off`, `stutter_len=8`, `stutter_reverse=1`. Keys in `romrot window`: hold **T**,
**Shift+T** next length (2/4/8/16/32), **V** reverse, **G** half speed. Headless: `romrot live ... --events
'90:stutter_len=8,90:stutter=on,150:stutter=off'`.

## Sound

The Workbench and `romrot window` play the console's own sound (each frame's samples, resampled to the Mac's output
rate; a queue of about three frames, the oldest dropped if the window falls behind so sound never drifts from the
picture). Params `mute` (bool) and `volume` (0-100, default 80) are on the bus and in the bench log, but they are
output settings: they never reach the core, `lv.s`, `bus.state()` or a recipe. Keys: **M** mute, **-** / **=**
volume. REWIND, RESTORE, slots and BEAT REPEAT drop queued sound (`Live.audio_jumps`); a beat repeat loops the sound
that went with its frames (backwards with reverse). Recordings: `live --record`, `window --record`, Workbench REC and
HARVEST clips carry the sound by themselves for carts whose `<rom>.map.json` says `kind: synesthesia` (`--no-audio`
turns that off) and only with `--audio` elsewhere, so older outputs stay byte-identical. Under
`SDL_AUDIODRIVER=dummy` the speaker does nothing.

Decision: the loop replays the last N *output frames* kept in a small history (64 frames), not a savestate
reload. The game keeps running underneath (like a DAW beat repeat), so release lands where play would have been, and
the ring's 15-frame snapshots are too coarse to loop 2 frames. Rewinds/slot loads end a stutter. Evidence: 
6 s MP4 (live, 8-frame loop, reverse loop, live); two runs give the same frame hash. Tests: `tests/test_stutter.py`.

## Rewind ring and slots

`Live` takes a full snapshot (core savestate + corruptor state: settings, on/off, RNG, held units, pending distortion,
changed ROM bytes, last frame) every `ring_every` output frames (15) into a ring of ~`ring_seconds` (20 s; 81
snapshots for 60 fps). `rewind(seconds)` / `rewind_to(frame)` load the newest snapshot at or before the target and
drop the newer ones; the next frame is byte-identical to the one first shown after that moment. Slots 1-9
(`save_slot` / `load_slot`) hold the same snapshots by hand. Output frame numbers keep counting through a rewind, so
an MP4 and the event log stay one timeline.

Window keys: `B` rewind 2 s, `Shift+1..9` save slot, `1..9` load slot.

## Break detector

`BreakDetector.update(frame, advanced, armed)` keeps a per-frame metric (`luma`, `max`, `flat`, `same`, `runs` per
kind, `score` 0..1) and flags *broke at frame N* after `hold` (90) frames of **black**, **flat** (one colour),
**frozen** (identical frames, only if the picture was moving before the freeze and the freeze began while armed) or
**stalled** (core sent no video). Callers arm it with `live.active`, so boot logos and still title screens don't
count. `romrot live --auto-rewind` / `romrot window --auto-rewind` rewind to 1 s before the break. What happens next is
`--auto-rewind-mode`: **`reseed`** (default) keeps corrupting with a new seed, `AutoRewind.new_seed()` = first 4 bytes of
sha1(`"<base seed>:<rewind count>"`), logged as bus events `rewind_to` then `reseed` (source `break-detector`); 3 breaks
within 10 s halve the intensity (logged as an `intensity` event) before the next try, so a crash loop calms down.
**`stop`** is the behaviour: rewind and stop corrupting. Either way the events go into the recipe, so `--recipe`
replays the same frames without the detector. `reseed` is a bus trigger (and live event `reseed=N`) that sets the seed
and restarts the corruption RNG. `romrot hunt` does its own back-off and doesn't use this.
`romrot live --metrics m.jsonl` writes the per-frame metric.

Real crash found: `nrom-template.nes` (CC0), `--domain prg --engine nightmare --intensity 20 --every 10 --seed 2
--start-at 120` locks up at frame 156 (one picture for the rest of the run; the clean game shows 58 different
pictures over the same stretch).

## Sketch: how the later inputs map onto the bus (not built yet)

**MIDI** (`MidiInput(Input)`, e.g. via `mido`, polled each frame, non-blocking):

| Omnichord / controller | Bus |
|---|---|
| Chord buttons (note-on; one note per chord root) | `bus.set("engine", ENGINE_FOR_CHORD[note])`; major/minor/7th row picks `domain` |
| Strum plate (fast note-on run) | `bus.fire("start")` on first note + `bus.set_norm("intensity", velocity / 127)`; strum speed -> `every` |
| Strum release (no notes for ~200 ms) | `bus.fire("stop")` (held units stay until `clear`) |
| Any CC (knob / fader) | `bus.set_norm(PARAM_FOR_CC[cc], value / 127)` |
| Program change 1-9 | `bus.fire("load_slot", n)`; with a held modifier, `save_slot` |
| Sustain pedal | `bus.fire("rewind", 2)` |

**Audio envelope** (`EnvelopeInput(Input)`): an audio thread fills a ring of RMS values; `poll` reads the latest,
smooths it (attack/release), and calls `bus.set_norm("intensity", env)`; a transient (onset) fires a one-frame
blast by `bus.set("every", 1)` then back. Only send when the value changes by more than a step, so the log stays small.

**BPM clock** (`ClockInput(Input)`, from MIDI clock 24 ppqn or a tap tempo): converts beats to frames
(`every = round(fps * 60 / bpm / division)`) and sets it on tempo change; on each bar it can fire a trigger from a
pattern (e.g. bar 4 -> `load_slot 1`, a reset to the clean loop).

All of them only call `set` / `set_norm` / `fire` with a `source` name, so logs say who did what and replay
headlessly without the hardware. Sinks for Syphon / NDI / a virtual camera implement `Sink.write`.
