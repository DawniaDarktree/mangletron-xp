"""`--as`: run a cart as the WRONG console. Core options as a corruption knob.

A preset is a handful of core options. They are checked against the option list the core publishes at start-up
(Emu.core_options), so a core update that renames or drops an option is reported instead of silently doing nothing.
The Workbench selector, `frames --as`, `live --as` and the recipe all use the preset names below.
"""

# core -> preset name -> (what it does, {option key: value})
PRESETS = {
    "fceumm": {
        "pal": ("PAL timing: 50 Hz, longer vblank, slower music", {"fceumm_region": "PAL"}),
        "dendy": ("Dendy (Russian clone) timing", {"fceumm_region": "Dendy"}),
        "ntsc": ("force NTSC timing even on a PAL cart", {"fceumm_region": "NTSC"}),
        "nosprites": ("sprite limit off: no flicker, nothing hidden after 8 per line", {"fceumm_nospritelimit": "enabled"}),
        "overclock": ("extra CPU time every frame (2x in vblank): games run loose", {"fceumm_overclocking": "2x-VBlank"}),
        "overclock-post": ("extra CPU time after the picture (2x post-render)", {"fceumm_overclocking": "2x-Postrender"}),
        "ram-random": ("power on with random RAM instead of $FF", {"fceumm_ramstate": "random"}),
        "ram-zero": ("power on with RAM filled with $00", {"fceumm_ramstate": "fill $00"}),
    },
    "sameboy": {
        "dmg": ("run as a plain original Game Boy (a colour cart loses its colour)", {"sameboy_model": "Game Boy"}),
        "pocket": ("run as a Game Boy Pocket", {"sameboy_model": "Game Boy Pocket"}),
        "gbc": ("run as a Game Boy Color (a plain cart gets the colour-console treatment)", {"sameboy_model": "Game Boy Color C"}),
        "sgb": ("run as a Super Game Boy (border + SGB palette)", {"sameboy_model": "Auto (SGB)", "sameboy_border": "always"}),
        "lime": ("DMG with the lime-green LCD", {"sameboy_model": "Game Boy", "sameboy_mono_palette": "lime"}),
        "teal": ("DMG with the teal LCD", {"sameboy_model": "Game Boy", "sameboy_mono_palette": "teal"}),
    },
    "mgba": {
        "gba-color": ("GBA LCD colour correction (washed, greenish)", {"mgba_color_correction": "GBA"}),
        "ghost": ("LCD ghosting: frames smear into each other", {"mgba_interframe_blending": "lcd_ghosting"}),
        "ghost-fast": ("fast LCD ghosting", {"mgba_interframe_blending": "lcd_ghosting_fast"}),
        "idle-keep": ("keep idle loops (no speed hack): the same picture, slower core", {"mgba_idle_optimization": "Don't Remove"}),
        "frameskip": ("skip every 4th frame: stuttery", {"mgba_frameskip": "fixed_interval", "mgba_frameskip_interval": "3"}),
    },
    "blastem": {
        "pal": ("European console: 50 Hz PAL timing, forced", {"blastem_region": "E", "blastem_force_region": "on"}),
        "jp": ("Japanese console: forced region J", {"blastem_region": "J", "blastem_force_region": "on"}),
        "overclock": ("68000 clock divider 4 (faster CPU)", {"blastem_m68k_divider": "4"}),
        "underclock": ("68000 clock divider 8 (slower CPU)", {"blastem_m68k_divider": "8"}),
        "ram-random": ("power on with random work RAM", {"blastem_ram_init": "random"}),
        "pad3": ("plug in 3-button pads instead of 6-button", {"blastem_io_1": "gamepad3.1", "blastem_io_2": "gamepad3.2"}),
    },
}

# a preset can name a couple of friendlier aliases
ALIASES = {"sgb": "sgb"}


def names(core):
    return sorted(PRESETS.get(core, {}))


def describe(core):
    return ["%-14s %s" % (k, v[0]) for k, v in sorted(PRESETS.get(core, {}).items())]


def options_for(core, name, core_options):
    """-> {key: value} for preset `name`, checked against the core's published options. Raises ValueError with a plain reason."""
    pre = PRESETS.get(core, {})
    if name not in pre:
        raise ValueError("no --as preset %r for core %s (have: %s)" % (name, core, ", ".join(sorted(pre)) or "none"))
    out = {}
    for k, v in pre[name][1].items():
        o = core_options.get(k)
        if o is None:
            raise ValueError("preset %s: core %s no longer offers option %s" % (name, core, k))
        if o["values"] and v not in o["values"]:
            raise ValueError("preset %s: core %s does not accept %r for %s (offers %s)" % (name, core, v, k, ", ".join(o["values"][:8])))
        out[k] = v
    return out
