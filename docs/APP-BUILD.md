# — Mac app preparation

2026-11-15: **the app builds and passes a clean-user smoke test** (see “The app build”). 2026-11-05 history follows. The first run delivered the first-launch runtime and three starter art carts. Follow-ups deliver compiler-free GBA picture/video and tile-cart players, NES picture/slideshow conversion, and GBC video/tile conversion (details below). remains the first open queue item. No signing, keychain access, entitlements, notarization or uploads were performed.

## Try the source entry point

From the checkout, with the existing development dependencies:

```sh
/usr/bin/python3 -m romrot.app
/usr/bin/python3 -m romrot.app --demo gbc --skin hypercandy
/usr/bin/python3 -m romrot.app --demo gba
/usr/bin/python3 -m romrot.app --credits
```

This is a source preview, **not** the requested double-clickable application. It still needs the developer's Python packages, cached cores and tools. `python -m romrot bench` retains its existing defaults and output locations.

The new entry point keeps the v2.0.02 controls and both skins. It opens the NES favourites slideshow by default; `--demo gbc|gba` selects the other starter cart. All three were built in from Dawnia's ten recovered favourites. Their original bytes are preserved; `roms/starters/manifest.json` records their hashes and origin. Only provenance maps have been edited, replacing machine-specific source paths with image names.

| Saved work | New entry point's default location |
| --- | --- |
| HARVEST and MAKE ROM | `~/Movies/Mangletron XP/Harvest/session-…/` |
| REC | `~/Movies/Mangletron XP/Recordings/` |
| STASH | `~/Library/Application Support/Mangletron XP/Stockpile/` |
| Session logs | `~/Library/Application Support/Mangletron XP/Logs/` |
| Stable copies of starter carts and maps | `~/Library/Application Support/Mangletron XP/Starter ROMs/` |
| Core scratch files | A per-launch directory inside `…/Mangletron XP/Runtime/`, deleted on normal exit and Python exceptions |

Starter copies use a content-hash prefix so saved recipes survive an app move or upgrade. Launches never overwrite an edited starter file: they report its exact path so it can be moved aside. Existing user ROMs are read in place, as before. An abruptly killed process can leave its runtime directory; normal and exception cleanup use `TemporaryDirectory`.

## Packaging decision and contract

Decision: use PyInstaller in `onedir`, arm64 mode because it can collect the Python interpreter, extension modules and explicitly listed libretro libraries; revisit if its pygame event handling fails the real app tests. No packager was installed or invoked in this run.

`runtime.resource_root()` uses the source root in development and `sys._MEIPASS` under PyInstaller. The eventual collection must include:

- `romrot/skins/` including the hypercandy painter, `presets/`, `roms/starters/` and `docs/APP-CREDITS.txt`.
- `roms/players/gba/` (both `.bin` files and `manifest.json`); these are required by GBA conversion in source and frozen runs. Do not include ARM GCC/binutils in the app.
- `roms/players/nes/` (`slideshow.bin.zlib` and `manifest.json`); required by NES picture/slideshow conversion. These replace its ca65/ld65 calls with verified prebuilt banks and two timer-byte patches.
- `roms/players/gbc/` (`players.bin.zlib` and `manifest.json`); required by GBC video, picture-drop and tile conversion. These replace rgbasm/rgblink/rgbfix with verified player templates and generated data tables.
- `cores/fceumm_libretro.dylib`, `sameboy_libretro.dylib`, `mgba_libretro.dylib`. Frozen core lookup never downloads or uses `~/.romrot/cores`.
- `bin/ffmpeg`, plus verified player support for MAKE ROM. The app's frozen PATH is bundled `bin` plus Apple's standard system paths. The vendored provenance helper still has absolute Homebrew fallbacks; the packaging preflight must reject missing bundled ffmpeg, and an integration adapter must address those fallbacks without editing the byte-identical vendored file.
- Python, numpy, Pillow, pygame and **all** their native dependencies and licence notices. This source-run audit is not a complete binary manifest.

The future executable wrapper must import and call `romrot.app.main()`, then flush available output streams and exit as the source module does. Do not point PyInstaller directly at `romrot/app.py` without a wrapper: it uses package-relative imports. HARVEST invokes the same frozen executable with `--romrot-worker _mashgrab …`; this is handled before GUI setup. Other CLI worker entry points are outside this app milestone and are not exposed by that dispatch.

Decision: keep user work outside resources and copy starter ROMs to stable user paths because saved recipes reference ROM filenames; revisit if a future portable-project format replaces these references.

Decision: preserve the three existing cart binaries because they already contain Dawnia's picks and avoid a new visual conversion decision.

## The app build (2026-11-15)

`Mangletron XP.app` now exists. Build it with:

```sh
scripts/build_app.sh                    # ad-hoc signed .app + zip in /tmp/mangletron-xp-build (MXP_BUILD_ROOT)
/usr/bin/python3 packaging/smoke_app.py "Mangletron XP.app"
```

- `packaging/mangletron.spec` + `packaging/mangletron_main.py` (wrapper), pinned `packaging/requirements-app.txt`
  installed into a scratch venv made from `/usr/bin/python3` (the Python the tests use). ~40 s build, 121 MB app.
- Collected: the five Workbench cores (fceumm, sameboy, mgba, pcsx_rearmed, blastem; never genesis_plus_gx) into
  `Contents/Frameworks/cores/`, Homebrew's ffmpeg relinked with all its libraries into `Contents/Frameworks/bin/`
  (PyInstaller rewrites every library path to `@rpath` and ad-hoc signs each file), every `romrot` module, skins,
  presets, starters, all three player folders, credits and licences.
- The script refuses to finish if any Mach-O in the bundle links outside it (`/opt`, `/usr/local`, `/Users`, Xcode),
  if a core is missing, or if the bundled ffmpeg does not run.
- `--sign` signs with a "Developer ID Application" identity (hardened runtime; library validation off and
  unsigned executable memory allowed, for the cores) **only if one exists**; `--notarize PROFILE` notarizes and
  staples **only if** that notarytool profile exists. Neither was run by the agent.
- `romrot.app --frame-hash FILE` (hidden test option) writes a SHA-256 over every emulated frame.

Decision: bundle Homebrew's GPL ffmpeg, relinked into the app, instead of a separate static build, because
it is the exact binary the source runs use (identical output) and PyInstaller makes it self-contained; revisit if
the GPL source offer is unwanted (then build an LGPL-only ffmpeg and switch REC/clips off libx264).

What the smoke test proves (2026-11-15): the app copied into an Applications-like folder and run with a
scrubbed environment (fresh HOME, `PATH=/usr/bin:/bin:/usr/sbin:/sbin`, no PYTHONPATH, no `~/.romrot`) went
through BLAST, held REWIND, next preset, DICE, REC on/off, a screenshot, two HARVESTs, picture drops made into
NES, Mega Drive and PlayStation carts, a video drop, a walk through every ENGINE including a user drop-in engine
from `~/Library/Application Support/Mangletron XP/Engines/`, and quit. 440 frames, SHA-256
`58cc7fef…b50c`, identical to the same session from source. A LaunchServices launch (`open -n`, real window, no
dummy video driver) also ran and quit cleanly.

Not yet proven: a human double-click and drag-and-drop on the real window; a Mac with no Homebrew/Xcode at all
(the bundle links nothing outside itself, but no second machine was used); the declared macOS 13 minimum.

Licences and source pins (2026-11-15, attempt 3): `packaging/licences/` (every licence text + `SOURCES.txt`) is
collected to `Contents/Resources/licences/`; `packaging/sources.json` pins each core's sha256, version string and
upstream commit. The build preflight runs `scripts/pin_sources.py`, so a core that was re-downloaded (new
version string or hash) stops the build until it is re-pinned with `--write` and its commit re-resolved. The smoke
test runs the frozen app with `--licences` in the scrubbed environment and expects all 18 texts. Rebuilt and
re-smoked after these changes: same 440-frame hash `58cc7fef…b50c`. `scripts/fetch_gpl_sources.sh` makes the
source archive folder for the itch page (see APP-LICENCES.md).

Found while testing (also in the queue): a **video drop straight after a PlayStation or Mega Drive session**
killed the process in a source run too (exit by signal), so it is a Workbench bug, not a packaging one.

## Owner steps (not run by the agent)

```sh
security find-identity -v -p codesigning   # 1. shows whether a "Developer ID Application" certificate exists
xcrun notarytool store-credentials         # 2. interactive; makes a keychain profile (never paste secrets anywhere else)
scripts/build_app.sh --sign --notarize <profile-name>
```

Publishing on itch.io is hers; the page kit is `release/itch/PAGE.md`. Before uploading, run
`scripts/fetch_gpl_sources.sh` once (downloads ~150 MB of source archives into the evidence folder), zip that
folder and attach it to the page as the GPL source offer.

## Compiler-free GBA players (follow-up, 2026-11-05)

`roms/players/gba/video.bin` (556 bytes) and `tiles.bin` (812 bytes) were built
from the unchanged `romrot/gba/` sources with the original compiler flags. Both
players read variable frame counts, timings and layouts from the cartridge header,
so no per-picture or per-video compilation is needed. `romrot.players` verifies
their sizes and SHA-256s before use. Source runs additionally check source hashes;
frozen runs need only the two binaries and manifest under the resource root.
Missing or damaged assets fail with a reinstall/rebuild instruction, never a
compiler download or fallback. This does not remove the separate ffmpeg dependency.

```sh
# Developer check: reproduces both binaries and the entire manifest, changes nothing.
python3 scripts/build_gba_players.py
# After intentionally changing a player or toolchain, review and refresh:
python3 scripts/build_gba_players.py --write
```

The build script needs only the Python standard library plus ARM GCC/binutils.
It cleans its temporary ELF/binary intermediates on success and exceptions and
respects `TMPDIR`. The manifest records source hashes, compiler/linker flags, tool
versions and output hashes without timestamps or local paths. Verification also
rejects a tool-version change even if its output happens to match. Source edits
require `--write`; ordinary art conversion no longer compiles anything for GBA.
See APP-VALIDATION.md for parity, playback and conversion evidence.

Decision: prebuild the existing GBA players because all per-cart settings
already live in data headers; revisit if a new mode needs generated machine code.
This preserves existing cartridge bytes and visuals while removing the ARM
compiler requirement from the shipped runtime.

## Compiler-free NES slideshow players (follow-up, 2026-11-05)

`roms/players/nes/slideshow.bin.zlib` is an 8,585-byte compressed collection of
89 fixed cartridge banks built from the unchanged `romrot/nes/slideshow.s` and
`slideshow.cfg`: one single-image bank, and timed/manual variants for counts
2–45. Each bank retains the original machine code, image tables, vectors and
padding. The two immediate delay operands are identified by comparing two fresh
compiler outputs; generation refuses a different instruction/patch layout. The
runtime patches those two bytes only. Original nonpositive-delay and positive
16-bit wrap behavior is preserved, including single-image timer suppression.

The adjacent manifest records compressed and per-bank hashes, source hashes,
tool versions and patch positions. `romrot.players.nes_player` validates assets
and checks source freshness during development. Frozen resource lookup works
without assembly sources or tools. Missing/damaged/stale assets fail with a
reinstall/rebuild instruction; there is no compiler or network fallback.

```sh
# Recompile every variant and compare the entire collection and manifest.
python3 scripts/build_nes_players.py
# Only after reviewing intentional source/tool changes:
python3 scripts/build_nes_players.py --write
```

Only the developer rebuild needs ca65/ld65. Intermediates use
`TemporaryDirectory`, respect `TMPDIR`, and are removed on success or failure.
Python's standard-library zlib decompresses the collection; no extra package is
needed. Keep Python's zlib native dependency in the eventual bundle audit.

Decision: preserve every existing NES assembly layout as a compact bank
collection because the assembly conditionally changes code and table addresses
with image count and timer mode; revisit if a new player format intentionally
changes cartridge bytes. This avoids a timing/visual change while eliminating
the compiler from NES MAKE ROM and picture drops. GBC conversion is covered
below; ffmpeg and the separate graffiti CLI builder's compiler remain separate
dependencies.

## Compiler-free GBC video and tile players (follow-up, 2026-11-05)

`roms/players/gbc/players.bin.zlib` contains three original 16 KB player-bank
layouts in **908 compressed bytes**: video, single-picture tiles and multi-picture
tiles. The adjacent manifest records source/tool/output hashes, operand positions
and the video data-table location. No assembly was changed. The developer build
compares controlled compiler outputs to locate every varying operand and refuses
an unexpected layout. RGBDS 1.0.4 is needed only to reproduce these templates:

```sh
python3 scripts/build_gbc_players.py         # verify, no source-tree writes
python3 scripts/build_gbc_players.py --write # refresh after reviewed changes
```

The build script uses the existing Python/numpy environment and installed RGBDS.
Its compiler intermediates use `TemporaryDirectory`, respect `TMPDIR`, and clean
up on success or exceptions. No tools are installed or downloaded.

`romrot.gbcplayers` verifies the compressed collection, each template, operand
metadata and (in source runs) assembly hashes. At runtime it fills the original
count/timer operands and recreates the video transfer schedule and initial tile
maps as data. Title handling and the existing cart-level checksum calculation
preserve RGBDS's header bytes. Missing, damaged or stale assets fail with a
reinstall/rebuild instruction; there is no compiler fallback. Frozen layouts
need only the compressed file and manifest, not the assembly or RGBDS tools.

The same original layout limits apply: video data/schedule must fit in bank 0,
video carts fit MBC5's 8 MB capacity, and the tile converter still accepts up to
200 pictures. Invalid video schedules now report a direct error. The direct tile
player loader rejects counts outside 1–255; the public converter retains its
stricter 1–200 limit. Existing low-16-bit timer behavior is preserved.

Decision: retain the original GBC machine-code layouts and fill only
verified operands/data because this removes the final Workbench compiler
requirement while preserving cartridge bytes and playback; revisit if a new
player format deliberately changes timing or layout. This milestone does not
supply portable ffmpeg, a standalone app, or release evidence. See
APP-VALIDATION.md for compiler parity, playback and picture-drop checks.

## Lower-cost handoff

The core packaging work warrants the current high-effort tier. Once binaries are fixed, licence inventory and page-copy preparation can use **GPT-6.1 Sol, low effort**. Handoff prompt:

> Read AGENTS.md, docs/APP-BUILD.md, docs/APP-LICENCES.md and the actual bundle manifest. Do one documentation-only pass: resolve each binary's upstream licence and source revision, record every source URL in docs/RESEARCH.md, and draft itch text that claims only verified behavior. Do not change code, install, sign, inspect credentials, publish, or mark complete. Flag unresolved rights and missing evidence explicitly. Follow the runner's JSON finish format.

## Windows build (unsigned, files only)

`scripts/build_app_win.ps1` fetches the pinned Windows cores and an LGPL `ffmpeg.exe` (`scripts/fetch_windows_deps.py`), builds with `packaging/mangletron_win.spec` (onedir, windowed; cores in `_internal/cores/*.dll`, `ffmpeg.exe` in `_internal/bin/`, same data as the Mac spec) and zips `Mangletron-XP-<version>-win-x64.zip`. `.github/workflows/windows-build.yml` runs it on `windows-latest` (Python 3.11), runs `packaging/smoke_app.py` against the built folder (headless, SDL dummy drivers), and uploads the zip as an artifact. It is manual (`workflow_dispatch`) or on pull requests touching packaging.

Not yet run on Windows: the spec, the PowerShell script, the workflow and the smoke test's Windows branch were written and syntax-checked on a Mac. Expect to fix small things on the first CI run. Only a real desktop can confirm the window opens, the cores load, file dialogs, drag-and-drop, and that SmartScreen/antivirus allow an unsigned exe.
