"""The "?" tour: a click-through walkthrough of every control in the Workbench.

No pygame import at module level. `STEPS` is data; `draw_tour` paints a dimmed overlay with a spotlight hole around
the control being explained plus a callout card; `tour_widgets` gives the card's BACK / NEXT / SKIP buttons so the
run loop can hit-test them like any other widget. Every rect is in face coordinates (the fixed 1140 x 850 surface).
"""
import math

# (title, body, target). target = None (centred card, no spotlight), ("ids", [widget ids]), ("rect", (x, y, w, h)).
STEPS = [
    ("WELCOME TO MANGLETRON XP",
     "This machine breaks a running game's memory while you watch. Every knob, button and selector on the face is "
     "explained here, one at a time. NEXT or the RIGHT arrow goes on, BACK or LEFT goes back, ESC leaves. "
     "Nothing you click during the tour touches the game.", None),
    ("MEGA VISION (THE SCREEN)",
     "The game runs live in here. Drag a ROM onto the window to play it. Drop a picture, a folder or a video "
     "instead and the ART FACTORY cooks a brand-new cartridge from it.", ("rect", ["screen"])),
    ("ENGINE",
     "HOW bytes get damaged. NIGHTMARE writes random values. Others copy bytes around, smear, shuffle, flip tiles "
     "or run a formula you type. Click < > to cycle. Keys: E / Shift+E.", ("ids", ["engine-", "engine", "engine+"])),
    ("DOMAIN",
     "WHERE in the machine the damage lands. RAM is what the game is thinking, VRAM is what is on screen, ROM is "
     "the cartridge itself. The list depends on the console. Keys: D / Shift+D.",
     ("ids", ["domain-", "domain", "domain+"])),
    ("BLAST RADIUS",
     "The shape of each blast. SPREAD hits anywhere in the domain. CHUNK keeps hits inside one block (a sixteenth "
     "of it). BURST packs 8 hits at a time into a tight 256-byte patch.",
     ("ids", ["radius-", "radius", "radius+"])),
    ("CHUNK BYTES",
     "How wide one hit is, 1 to 256 bytes. 1 gives fine speckle. 256 gives big chunky blocks.",
     ("ids", ["step-", "step", "step+"])),
    ("RUN LENGTH",
     "For engines that work on runs (PIPE, LERP, SMASH, SHIFT, SWAP, FREEZE, CLUSTER): how many bytes each run "
     "covers, 2 to 1024.", ("ids", ["length-", "length", "length+"])),
    ("STRIDE",
     "Optional. OFF means anywhere. Pick a number and only every Nth byte can be hit, which makes stripes and "
     "columns. Works with NIGHTMARE, SHIFT, LERP and SWAP.", ("ids", ["stride-", "stride", "stride+"])),
    ("BITMASK",
     "Optional. OFF changes whole bytes. Pick a mask and only those bits flip. Low masks give subtle colour "
     "nudges, FF wrecks the whole value. Works with the same engines as STRIDE.",
     ("ids", ["bitmask-", "bitmask", "bitmask+"])),
    ("OFFSET",
     "With STRIDE on, which byte of every group of N gets hit (0 up to N-1). Does nothing while STRIDE is OFF. "
     "Drag the little knob up and down, or scroll over it.", ("ids", ["offset"])),
    ("INTENSITY",
     "How many units each blast hits, 1 to 4096. Drag the knob up and down or scroll over it. Keys: UP doubles, "
     "DOWN halves.", ("ids", ["intensity"])),
    ("RATE",
     "How often a blast fires. Knob up = faster (every frame), knob down = slower (every 600 frames). "
     "Keys: RIGHT slows it, LEFT speeds it up.", ("ids", ["every"])),
    ("LCD AND READOUTS",
     "The LCD scrolls the engine, domain and preset, and flashes messages about what you just did. INT and RATE "
     "show the knob values. FRAME counts frames since this ROM loaded.", ("rect", ["lcd"])),
    ("BLAST!",
     "Starts and stops the automatic corruption using the settings you have chosen. It flashes while running. "
     "Key: SPACE.", ("ids", ["blast"])),
    ("<< REWIND",
     "Hold it to scrub backwards through the last 20 seconds of play, undoing damage as you go. Key B jumps back "
     "2 seconds.", ("ids", ["rewind"])),
    ("RESTORE CLEAN",
     "One click returns the game to its clean state and keeps playing. Key: R.", ("ids", ["restore"])),
    ("STASH AND CLEAR",
     "STASH saves this session's recipe (settings, seed and every move) so it can be replayed exactly. CLEAR "
     "drops held units, the bytes that engines like FREEZE keep re-applying. Keys: S and C.",
     ("ids", ["stash", "clear"])),
    ("REC AND OPEN ROM",
     "REC records the clean game video to an MP4. Click again to stop. OPEN ROM picks a new game and starts a "
     "fresh session.", ("ids", ["rec", "open"])),
    ("PRESET LIBRARY",
     "<< and >> step through ready-made settings for this console. DICE rolls a random one (from your favourites "
     "if you have any). Choosing one applies it and starts blasting.", ("ids", ["prev", "dice", "next"], "preset")),
    ("MANGLE-O-METER",
     "The red digits show how many bytes were hit this frame. The MEM bar is how much of the domain differs from "
     "clean, and the BLAST bar is bytes written by blasts. The tick shows each peak.", ("rect", ["meter", "vu"])),
    ("SAVESTATE PADS",
     "Nine slots. Shift-click a pad to save this moment. Click a lit pad to load it back. Dark pads are empty. "
     "Keys: 1-9, and Shift+1-9 to save.", ("rect", ["pads"])),
    ("WIGGLE",
     "Hold it to jiggle the cartridge like a dirty contact. Let go and the game snaps back clean. "
     "Key: W (hold).", ("ids", ["wiggle"])),
    ("WIGGLE MODE",
     "DIRTY CONTACT gives random bursts while held. SLOW SAG builds damage the longer you hold. TAP gives one "
     "knock per click. Key: Shift+W.", ("ids", ["wiggle_mode"])),
    ("HOW BAD",
     "How often and how hard the wiggle hits, 1 to 100. Keys: [ and ].", ("ids", ["wiggle_amount"])),
    ("PART",
     "When a cart has named parts (sprites, music, the map, the code), PART picks which one the blasts land in. "
     "ALL means the whole domain. Click < > to cycle. The selector only appears for carts that have parts.",
     ("ids", ["region-", "region", "region+"])),
    ("AS",
     "Runs the cart as the WRONG machine: a colour Game Boy cart as a plain DMG, PAL timing on an NTSC game, the sprite "
     "limit off, an overclocked CPU. Click < > to cycle; the cart restarts, because a core option only takes at load. "
     "REAL is the honest machine.", ("ids", ["as-", "as", "as+"])),
    ("DIRTY PINS",
     "Opens a cartridge edge connector over the game. Click a gold contact (A = address pins, D = data pins) to "
     "tarnish it, so reads through that wire come back wrong, like a dirty real cart. - and + set how bad, CODE "
     "lets the damage hit the program too, BLOW ON IT cleans every pin. Click DIRTY PINS again to close.",
     ("ids", ["pins"] + ["pinA%d" % i for i in range(32)] + ["pinD%d" % i for i in range(8)]
      + ["pins_amount-", "pins_amount+", "pins_code", "pins_clean"])),
    ("MAKE FOR AND MAKE ROM",
     "MAKE FOR picks the console to build for (NES, GBC, GBA and so on). MAKE ROM then asks for a picture, folder "
     "or video and turns it into a cartridge for that console.", ("ids", ["make_console-", "make_console", "make_console+", "make"])),
    ("PACKING",
     "PACKING changes the order of the tiles inside a GBA picture cartridge, so a break hits tiles in a "
     "different pattern: ORIGINAL leaves them as they were, ROWS and COLUMNS number tiles in the order they first appear "
     "across or down the picture, CURVY follows a winding curve. "
     "It only works when MAKE FOR is GBA (greyed out and N/A otherwise): anything but ORIGINAL builds a tile-picture cart.",
     ("ids", ["packing-", "packing", "packing+"])),
    ("3D MODELS",
     "Drop a 3D model onto the window and it becomes a PlayStation cart: the console's own geometry engine spins it "
     "live. Format: Wavefront .obj only (export from Blender or any 3D app, with faces). Drop a picture with it "
     "and that wraps the model as its texture. Big models get thinned to about 2400 triangles. Then break the "
     "corners, camera, triangles, draw order, texture or lens with the usual controls.",
     ("ids", ["make"])),
    ("HARVEST",
     "Keeps this moment as a piece: the recipe, a 4x still, a 10-second MP4 and the glitched cartridge itself "
     "(cart.nes / .gb / .gbc / .gba) with its header checksums re-made, to copy to a flash cart or a hardware player. The button counts down while the "
     "clip records.", ("ids", ["harvest"])),
    ("STOCKPILE",
     "Opens the drawer of pieces you have harvested. Click a thumbnail to bring that piece back.",
     ("ids", ["drawer"])),
    ("MASH MODE AND MASH!",
     "Mix two pieces. BREED crosses their recipes, GRAFT moves zones from A's glitched ROM into B, LAYERS stacks "
     "both blasts. Press MASH!, click parent A then parent B, then HARVEST to keep the child.",
     ("ids", ["mash_mode", "mash"])),
    ("THAT IS EVERYTHING",
     "H shows the full key list on the screen. P pauses and Q quits. Click ? any time to take this tour again. "
     "Go break something.", None),
]

RECTS = {"screen": (206, 116, 744, 504), "lcd": (706, 10, 420, 104), "meter": (950, 536, 180, 100),
         "pads": (12, 644, 440, 124), "vu": (704, 644, 426, 124)}


def target_rect(step, widgets):
    t = step[2]
    if t is None:
        return None
    if t[0] == "rect":
        return [RECTS[k] for k in t[1]]
    rs = [widgets[i].rect for i in t[1]]
    rs = [(r[0] - r[2], r[1] - r[2], 2 * r[2], 2 * r[2]) if widgets[i].kind == "knob" else r for i, r in zip(t[1], rs)]
    x0, y0 = min(r[0] for r in rs), min(r[1] for r in rs)
    x1, y1 = max(r[0] + r[2] for r in rs), max(r[1] + r[3] for r in rs)
    top = 26 if any(widgets[i].kind == "select" for i in t[1]) else 8
    if any(widgets[i].kind == "knob" for i in t[1]):
        mini = widgets[t[1][0]].rect[2] < 30
        top, x0, x1, y1 = 30, x0 - 16, x1 + 16, y1 + (38 if mini else 18)
    if len(t) > 2 and t[2] == "preset":
        top = 40
    return [(x0 - 8, y0 - top, x1 - x0 + 16, y1 - y0 + top + 8)]


def wrap(font, text, width):
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if font.size(trial)[0] <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    return lines + [cur] if cur else lines


CARD_W = 380
_CANDIDATES = ((236, 140), (556 - 0, 140), (236, 360), (556, 360), (236, 520), (556, 520))


def card_geometry(P, step, rect, n_lines):
    h = 56 + n_lines * 19 + 62
    if rect is None:
        return (570 - CARD_W // 2, 365 - h // 2, CARD_W, h)
    for cx, cy in _CANDIDATES:
        if cx + CARD_W > 940 or cy + h > 640:
            continue
        if any(cx < rx + rw + 14 and cx + CARD_W > rx - 14 and cy < ry + rh + 14 and cy + h > ry - 14
               for rx, ry, rw, rh in rect):
            continue
        return (cx, cy, CARD_W, h)
    return (236, 140, CARD_W, h)


def tour_widgets(card):
    from .bench import Widget
    x, y, w, h = card
    by = y + h - 48
    return {"tour_back": Widget("tour_back", "button", (x + 14, by, 80, 34), "BACK", "tour"),
            "tour_next": Widget("tour_next", "button", (x + w - 114, by, 100, 34), "NEXT", "tour"),
            "tour_skip": Widget("tour_skip", "button", (x + 106, by, 90, 34), "SKIP", "tour")}


def layout_for(P, i, widgets):
    """-> (card rect, spotlight rect, wrapped body lines, tour buttons) for step i."""
    step = STEPS[i]
    rect = target_rect(step, widgets)
    lines = wrap(P.f_lcd2, step[1], CARD_W - 28)
    card = card_geometry(P, step, rect, len(lines))
    return card, rect, lines, tour_widgets(card)


def draw_tour(pygame, screen, P, i, widgets, tick, pressed):
    W, H = screen.get_size()
    card, rect, lines, tw = layout_for(P, i, widgets)
    dim = pygame.Surface((W, H), pygame.SRCALPHA)
    dim.fill((6, 0, 14, 175))
    for r in rect or ():
        dim.fill((0, 0, 0, 0), pygame.Rect(r))
    screen.blit(dim, (0, 0))
    c = P.c
    pulse = 3 + int(2 * math.sin(tick / 6.0))
    for r in rect or ():
        pygame.draw.rect(screen, c["vu_hot"], pygame.Rect(r).inflate(pulse, pulse), 3, border_radius=10)
        pygame.draw.rect(screen, c["bevel_hi"], pygame.Rect(r), 1, border_radius=8)
    x, y, w, h = card
    P.glow(screen, card, c["lit"], spread=10, alpha=90)
    P.panel(screen, card, r=12)
    P.text(screen, P.f_label, "%d / %d" % (i + 1, len(STEPS)), (x + w - 60, y + 13), c["led"], center=False, engrave=True)
    title = P.f_btn.render(STEPS[i][0], True, c["label"])
    screen.blit(title, (x + 14, y + 12))
    for k, line in enumerate(lines):
        P.text(screen, P.f_lcd2, line, (x + 14, y + 44 + k * 19), c["lcd_text"], center=False)
    last = i == len(STEPS) - 1
    for wid, tw_ in tw.items():
        if wid == "tour_back" and i == 0:
            continue
        if wid == "tour_skip" and last:
            continue
        P.button(screen, tw_, lit=(wid == "tour_next"), pressed=pressed.get(wid, -1) >= tick,
                 text=("DONE" if last else "NEXT >") if wid == "tour_next" else None)
