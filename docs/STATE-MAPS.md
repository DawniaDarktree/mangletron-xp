# State maps: what lives where in each core's savestate

Freeze-frame surgery corrupts a stretch of the console's whole frozen state and loads it back:
`romrot state <rom> --stretch vram --at 120 --out clip.mp4`, or live with `--domain state:vram` / the bus trigger
`surgery=state:vram`. `romrot state <rom> --map` prints the table for the cart in hand. Code: `romrot/statemap.py`
(the maps, the safe list, the worker check), `StateSurgeon` in `romrot/live.py`. Tests: `tests/test_state_surgery.py`.

How every map was measured (`scripts/state_probe.py`, one cart per run, cores from the libretro buildbot as of 2026-11-21):
- `map`: walk the blob's own section table, then **known pokes**: flip one byte of each memory region the core
  exposes, serialize again, and note which state byte moved; then diff states 1 and 31 frames apart.
- `mark`: fill a range with 0xFF, load, look at the frame.
- `sweep`: 8 seeds of heavy random damage per stretch (up to 4096 bytes), load, run 20 frames. "Known-safe" below
  means 0 refusals and 0 crashes in that sweep. Everything else is test-loaded in a throwaway worker process first.

A map is only used when the blob still has the measured signature; otherwise only `state:all` is offered.

## fceumm (NES) - 21,976 bytes on the starter cart
"FCS" header (16 bytes), then chunks (type byte, u32 size) of items (4-letter name, u32 size, data). Offsets come
from walking that table, so mapper carts with other sizes still map.

| stretch | where (starter cart) | found by | sweep |
|---|---|---|---|
| cpu | chunk 1 items PC A X Y S P DB (0x1D-0x55) + chunk 2 (0x86A-0x8A8) | item names; changes every frame | safe, 5/8 changed picture |
| ram | item RAM 0x5D-0x85D | poke ram 0x10 -> 0x6D | safe |
| vram | NTAR 0x8B5-0x10B5 (nametables) + CHRR 0x15AE-0x35AE (tile RAM) | poke NTARAM 0x10 -> 0x8C5 | safe, 8/8 |
| palette | PRAM 0x10BD-0x10DD | poke PALRAM | safe, 8/8 |
| oam | SPRA 0x10E5-0x11E5 | poke OAM | safe |
| video | all of chunk 3 (the above + PPU registers and scroll latches) | poke $2000 -> 0x11ED | safe, 8/8 |
| sound | chunk 5 (0x1275-0x15A1) | item names (PSG, envelopes, DMC) | safe |
| cartram / mapper / pad | chunk 0x10 WRAM 0x35B6-0x55B6, mapper latches, chunk 4 | poke $6000 -> 0x35C6 | safe |
| all | whole blob | | **8/8 refused** (header damage): worker-checked |

## SameBoy (GB/GBC) - 252,666 bytes
"SAME" magic + version, nine sections (u32 size, data), then RAM and VRAM, then BESS blocks. RAM / VRAM / OAM / HRAM /
palette offsets are read from the BESS `CORE` block's own (size, offset) table.

| stretch | where (starter GBC cart) | found by | sweep |
|---|---|---|---|
| cpu | 0xC-0xA4 | poke IE -> 0x19; changes every frame | safe, 4/8 |
| dma, mbc, timing, rtc | 0xA8-0xC0, 0xC4-0x124, 0x22C-0x26C, 0x2DC-0x2FC | section order in SameBoy's gb.h | safe (dma 7/8, timing 2/8) |
| io (+ hram 0x128-0x1A7) | 0x128-0x228 | poke $FF80 -> 0x138, $FF00 -> 0x1B7 | safe, 7/8 |
| sound | 0x270-0x2D8 | section order | safe |
| video (pixel pipeline, + oam 0x305, palette 0x3A5-0x425) | 0x300-0x4D0 | poke OAM -> 0x315; BESS table | safe, 2/8 |
| misc | 0x4D4-0x847C | unidentified ninth section, never changed between frames | safe, 0/8 |
| ram | 0x847C-0x1047C | poke ram 0x10 -> 0x848C | safe |
| vram | 0x1047C-0x1447C | poke vram 0x10 -> 0x1048C | safe, 8/8 |
| all | whole blob | | 2/8 refused: worker-checked |

## mGBA (GBA) - 528,448 bytes
One fixed struct (mGBA's `GBASerializedState`, 0x61000 bytes), then the save data.

| stretch | where | found by | sweep |
|---|---|---|---|
| cpu 0x20-0x130, sound 0x130-0x200, video 0x200-0x400 | | mGBA's serialize.h layout; all per-frame changes fall in 0xC-0x3D4 | safe (cpu 3/8) |
| io 0x400-0x800 | | poke $4000010 -> 0x410 | safe |
| palette 0x800-0xC00, oam 0xC00-0x1000 | | pokes -> 0x810, 0xC10 | safe |
| vram 0x1000-0x19000 | | poke -> 0x1010 | safe, 8/8 |
| ram (IWRAM) 0x19000-0x21000, ewram 0x21000-0x61000 | | pokes -> 0x19010, 0x21010 | safe |
| all | | | 2/8 refused: worker-checked |

## BlastEm (Mega Drive) - 141,709 bytes
8 header bytes, then sections (u16 id, u32 size, both big-endian).

| stretch | where (md-art cart) | found by | sweep |
|---|---|---|---|
| cpu (68000) | 0xE-0x68 | section id 1 | **process died** (BlastEm quits on a bad address): worker-checked |
| z80 | 0x6E-0xAB | id 2 | safe |
| video (VDP) | 0xB1-0x105E2 | id 3 | 0 refused / 8 changed on the 11-22 re-sweep, but a damaged version byte makes BlastEm complain: still worker-checked |
| vram | 0xB3-0x100B3 | BlastEm's vdp_serialize order + the size byte (64) at 0xB2. BlastEm exposes no video RAM to poke, so it was verified the other way round (2026-11-22): 1,299 of the 32-byte tiles in this stretch are found byte-for-byte in the cart's ROM, the first at stretch offset 0 = ROM 0x886, and overwriting 16 tiles changed two 8-pixel rows of the picture and nothing else | safe, 8/8 |
| palette / vscroll / latches | next 128 / next 80 / rest of the video section | vdp_serialize order. Held damage in `latches` (`--engine hellgenie`) tears the picture into static (megadrive-state-latches.mp4) | worker-checked (1 of 11 latch surgeries in the clips was rejected) |
| sound (YM2612 + PSG) | 0x105E8-0x10873 | ids 4, 5 | safe |
| bus, pad | 0x10879-0x1093F | ids 6-9 | safe (bus 8/8 changed picture) |
| ram | 0x10946-0x20946 | poke ram 0x10 -> 0x10957 (byte-swapped pairs) | process died: worker-checked |
| z80ram | 0x2094D-0x2294D | id 11 | safe |
| all | | | process died: worker-checked |

The md-art cart re-sends registers, colours and scroll tables from RAM every refresh, so palette / vscroll surgery is
overwritten within a frame there; `vram` (tiles, name tables) and `latches` persist.

## PCSX ReARMed (PlayStation) - 4,456,448 bytes
Fixed layout; used only when the blob starts "STv4 PCSXra" and has this size.

| stretch | where | found by |
|---|---|---|
| ram | 0x9025-0x209025 | poke ram 0x10 -> 0x9035 |
| bios | 0x209025-0x289025 | size of the BIOS ROM after RAM |
| io (scratchpad + hardware registers) | 0x289025-0x299025 | poke scratchpad 0x10 -> 0x289035 |
| cpu (+ GTE) | 0x299025-0x29933D | changes every frame |
| gpu (status + 256 control words) | 0x29933D-0x299745 | the 0x408 bytes before VRAM |
| vram (1024x512, 2 bytes a pixel) | 0x299745-0x399745 | the mesh cart's texture rows 16 and 100 found at VRAM (512, row); a 0xFF band written 100 rows down showed on screen as a white band |
| sound (SPU registers + 512 KB sound RAM) | 0x399759-0x419959 | struct sizes after VRAM; not audibly verified |
| tail (CD, MDEC, timers) | 0x419959-end | the rest |

Sweep, rerun 2026-11-22 one stretch per process with a time limit (8 seeds, 4096 damaged bytes each):
`vram`, `gpu`, `sound`, `bios`, `io`, `cpu`: 0 refused, 0 crashed. `ram`, `tail`, `all`: the core crashed.
Safe list: `vram`, `gpu`, `sound`, `bios`. `cpu` and `io` passed but steer the running program, so they stay
worker-checked with `ram`, `tail` and `all`.

What shows on the mesh cart: the texture page is re-uploaded from RAM and the frame redrawn every animation frame, so
one-shot damage in `state:vram` lasts under a frame. Held engines keep it up: `--engine pipe --length 512
--max-infinite 600` copies rows of video memory over each other every frame and streaks the frame buffer
(ps1-mesh-state-vram.mp4). `state:gpu` damage (a few bytes, `nightmare`) changes how the texture is read: the relief
turns striped (ps1-mesh-state-gpu.mp4). `freeze` on `state:vram` showed nothing in a first try (not investigated).

## Safety rules (what the code does)
- Stretch on the safe list: the edited state is loaded directly. If the core refuses it, the previous state is
  loaded back and the surgery is logged as rejected.
- Any other stretch: the edited state and the current ROM bytes go to a temp folder (deleted afterwards) and a
  supervisor process starts a child that loads them and runs 4 frames. Refused (exit 3), over 20 s (4), crashed or
  stopped by a signal (5) = rejected; the game carries on untouched. A crash is answered in about 0.3 s. Limit: a
  state that crashes later than 4 frames in is not caught.
- Held units (`hellgenie` / `freeze` / `pipe`) are checked when made, then re-applied each frame without a new check.
- Every surgery is in the recipe (`surgeries`: frame, stretch, bytes changed, how checked, verdict) and replays from
  the same events + seed (`romrot live --recipe`).

## Why PlayStation and Mega Drive runs used to freeze (found 2026-11-22; this was the freeze)
`pcsx_rearmed` and `blastem` leave their process **traced** (`ps` shows state `TX`). A traced process is *stopped*,
not killed or left alone, by every signal that reaches it, even ignored ones. So:
- the first helper process that exited (ffmpeg, the state-check worker, the spawn helper) sent "child exited"
  (SIGCHLD, number 20 on macOS: the "exit by signal -20" of ) and the whole run sat stopped. `romrot state
  <ps1 exe> --map` hung with no recording involved. Fix: `Emu` blocks SIGCHLD in its thread before loading any core
  (`emu._block_sigchld`); a blocked signal is never delivered. Threads that already exist (the Workbench's) are not
  covered, so the Workbench keeps `romrot.spawn`.
- a state that crashes the core does not kill the check worker, it stops it for ever, `signal.alarm` cannot fire, and
  even SIGKILL from the parent leaves it in `TX`. Fix: the worker is two processes; the supervisor sees the stop with
  `waitpid(WUNTRACED)` and ends the child with `ptrace(PT_KILL)`.
- still true: in a PlayStation / Mega Drive run, Ctrl-C or `kill` stops the process instead of ending it (use
  `kill -9`), and a crash while loading a *safe-listed* stretch directly would freeze rather than quit. None of the
  safe-listed stretches crashed in the sweeps.

Evidence (previews/rom-workshop//, carts in `carts/`, every `.live.json` replays to the same frame hash with
`romrot live --recipe`): ps1-mesh-clean / -state-vram / -state-gpu, megadrive-clean / -state-latches / -state-vram,
gbc-clean / -state-vram / -state-video.
