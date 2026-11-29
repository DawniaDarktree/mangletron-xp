# Mangletron XP

A real-time ROM corruptor for the Mac. Drop a picture, video, sound or 3D model on the window and it builds a cartridge
for the NES, Game Boy Color, Game Boy Advance, Mega Drive or PlayStation, boots it in a real emulator core, and gives
you the controls to damage it while it runs.

This is the source for the app. The download is on itch.io; this folder is what that app is built from.

## Run it from source
You need macOS on Apple Silicon, the system Python 3 (`/usr/bin/python3`) with numpy, Pillow and pygame installed,
and the libretro cores in `~/.romrot/cores` (FCEUmm, SameBoy, mGBA, PCSX ReARMed, BlastEm).

    /usr/bin/python3 -m romrot bench                 # the Workbench window
    /usr/bin/python3 -m romrot -h                    # every command line tool
    /usr/bin/python3 -m pytest -q                    # the tests (a while)

`docs/CONTROL-BUS.md` explains the control bus every knob goes through. `docs/HOOD.md` covers writing your own
corruption engine. The in-app **?** tour and `romrot -h` explain the rest.

## Build the .app
`scripts/build_app.sh` builds the standalone Apple Silicon app with PyInstaller. Notes are in `docs/APP-BUILD.md`.
Third-party parts and their source revisions are in `packaging/licences/SOURCES.txt`.

## Licence
The code is GPL-2.0-or-later: use it, change it, build on it. If you hand a changed version to other people, free or
paid, they get the source and the same licence. See `packaging/licences/Mangletron-LICENSE.txt` and `COPYING`.

The starter artwork, the icon and the name "Mangletron XP" are mine and not covered by the GPL: a modified version
needs its own name, icon and starter art.

Made by Dawnia Darkstone (Letsglitchit).
