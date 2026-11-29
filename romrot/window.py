"""`romrot window`: watch and steer a live corruption session in an SDL window (pygame).

The window is fed by the same `Live` object as `romrot live`; every key goes through the control bus
(romrot/controls.py) into `Live.event()` and is logged: stashing writes a live recipe that `romrot live --recipe` replays headlessly.
The MP4 (--record) holds the clean game frames; the HUD is drawn only in the window.
"""
import time

from .breaks import BreakDetector
from .controls import ControlBus, AutoRewind, KeyboardInput, Mp4Sink, auto_rewind_now, cycle  # noqa: F401 (cycle: kept importable from here)
from .live import Live

KEYS = [
    ("SPACE", "start / stop corruption"),
    ("E / Shift+E", "next / previous engine"),
    ("D / Shift+D", "next / previous domain"),
    ("UP / DOWN", "intensity x2 / /2"),
    ("RIGHT / LEFT", "blast every N frames: x2 / /2"),
    ("R", "restore clean state (savestate rewind)"),
    ("C", "clear held units"),
    ("B", "rewind 2 seconds"),
    ("1-9 / Shift+1-9", "load / save savestate slot"),
    ("W (hold)", "wiggle the cart (tap mode: one knock)"),
    ("Shift+W / [ ]", "wiggle mode / wiggle amount -/+10"),
    ("T (hold)", "beat repeat: loop the last frames"),
    ("Shift+T / V / G", "loop length 2-32 / reverse / half speed"),
    ("S", "stash: save the live recipe"),
    ("P", "pause"),
    ("H", "show / hide this help"),
    ("Q / Esc", "quit"),
]


def handle_key(lv, name, shift=False, stash_dir=None):
    """Apply one named key to a ControlBus (or a bare Live). Returns a short status message, 'quit', 'pause', 'help'
    or None."""
    bus = lv if isinstance(lv, ControlBus) else ControlBus(lv)
    return KeyboardInput(stash_dir).press(bus, name, shift)


def run_window(rom, seed=1, record=None, stash_dir="stockpile", scale=3, max_frames=None, start=False, keys=(),
               core=None, pad="script", hud=True, auto_rewind=False, auto_rewind_mode="reseed", wiggle=False, audio=None, **settings):
    """Open the window and run until quit (or max_frames). `keys` = [(frame, 'key'|'shift+key'|'up+key')] injected for
    unattended tests/demos. auto_rewind: when the game breaks (black / one colour / frozen / stalled), go back to just
    before it and keep corrupting with a new seed (auto_rewind_mode "reseed") or stop corruption ("stop"). Returns the Live (closed); its control-bus log is `lv.bus.log`.
    audio: the --record MP4 gets the console's sound (None = only synesthesia carts). The window always plays
    the sound (M mutes, -/= volume) unless SDL_AUDIODRIVER=dummy."""
    import pygame
    lv = Live(rom, seed=seed, pad=pad, core=core, **settings)
    lv.initial = lv.settings()
    lv.bus = bus = ControlBus(lv)
    kb = KeyboardInput(stash_dir)
    det = BreakDetector() if auto_rewind else None
    ar = AutoRewind(mode=auto_rewind_mode)
    if start:
        bus.fire("start", source="cli")
    if wiggle and lv.s["wiggle_mode"] != "tap":
        bus.fire("wiggle", "on", "cli")  # --wiggle: the cart is flaky from the start (W still steers)
    pygame.init()
    pygame.display.set_caption("romrot live - " + lv.rom_path.name)
    font = pygame.font.SysFont("menlo", 13) or pygame.font.Font(None, 16)
    clock = pygame.time.Clock()
    pending = sorted(keys, key=lambda k: k[0])
    from .bench import Speaker
    from .controls import speaker_state
    from .frames import wants_sound
    speaker = Speaker(pygame)
    rec_sound = bool(record) and (wants_sound(rom) if audio is None else bool(audio))
    if speaker.ok or rec_sound:
        lv.hear(True)
    w = Mp4Sink(record, fps=round(lv.emu.fps), scale=scale,
                audio=(lv.emu.sample_rate, lv.emu.fps) if rec_sound else None) if record else None
    screen, paused, help_on, msg, msg_until = None, False, False, "", 0
    try:
        while max_frames is None or lv.n < max_frames:
            presses = []
            for e in pygame.event.get():
                if e.type == pygame.QUIT:
                    presses.append(("quit", False))
                elif e.type == pygame.KEYDOWN:
                    presses.append((pygame.key.name(e.key), bool(e.mod & pygame.KMOD_SHIFT)))
                elif e.type == pygame.KEYUP:
                    presses.append((pygame.key.name(e.key), "up"))
            while pending and pending[0][0] <= lv.n:
                k = pending.pop(0)[1]
                presses.append((k.split("+")[-1], "up" if k.startswith("up+") else k.startswith("shift+")))
            quit_ = False
            for name, shift in presses:
                r = kb.release(bus, name) if shift == "up" else kb.press(bus, name, shift)
                if r == "quit":
                    quit_ = True
                elif r == "pause":
                    paused = not paused
                    r = "paused" if paused else "running"
                elif r == "help":
                    help_on = not help_on
                if r:
                    msg, msg_until = r, time.time() + 2.5
            if quit_:
                break
            if not paused:
                v0 = getattr(lv.emu, "video_frames", 0)
                f = lv.frame()
                if w:
                    w.write(f, {"audio": lv.last_audio})
                sp = speaker_state(lv)
                speaker.feed(lv.last_audio, lv.emu.sample_rate, lv.emu.fps, sp["volume"], sp["mute"], lv.audio_jumps)
                if det is not None and det.update(f, getattr(lv.emu, "video_frames", 0) != v0, lv.active):
                    msg, msg_until = ar.handle(bus, det), time.time() + 4
                if screen is None:
                    h, wd = f.shape[:2]
                    screen = pygame.display.set_mode((wd * scale, h * scale))
                surf = pygame.transform.scale(pygame.surfarray.make_surface(f.swapaxes(0, 1)), screen.get_size())
                screen.blit(surf, (0, 0))
                if hud:
                    _draw_hud(pygame, screen, font, lv, msg if time.time() < msg_until else "", help_on)
                pygame.display.flip()
            clock.tick(lv.emu.fps if not paused else 30)
    finally:
        if w:
            w.close()
        pygame.quit()
        lv.close()
    return lv


def _draw_hud(pygame, screen, font, lv, msg, help_on):
    s = lv.s
    lines = ["%s | %s | %s | int %d | every %d | held %d%s%s" % (
        "CORRUPTING" if lv.active else "clean", s["engine"], s["domain"], s["intensity"], s["every"], len(lv.infinite),
        " | WIGGLE %s %d" % (s["wiggle_mode"], s["wiggle_amount"]) if lv.wig["held"] or lv.wig["left"] else "",
        "  >> " + msg if msg else "")]
    if help_on:
        lines += ["%-13s %s" % kv for kv in KEYS]
    else:
        lines.append("H = keys")
    y = 2
    for t in lines:
        img = font.render(t, True, (255, 255, 255), (0, 0, 0))
        screen.blit(img, (2, y))
        y += img.get_height() + 1
