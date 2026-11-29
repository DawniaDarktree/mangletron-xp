"""Where things live inside each core's savestate (, freeze-frame surgery).

`locate(core, blob, sizes)` -> {stretch name: [(lo, hi), ...]} in blob offsets. Every map was found by experiment
(scripts/state_probe.py: poke a known memory byte and see which state byte moves, diff states across frames, damage
a stretch and watch the picture) and is written up in docs/STATE-MAPS.md. A map only applies when the blob still
looks like the one we measured (magic bytes, size, section table); otherwise the blob is offered whole as `all`.

SAFE names the stretches that took heavy damage on every seed we tried without the core refusing or crashing;
surgery there loads directly. Anything else is first loaded in a throwaway worker process (`check_in_worker`)."""
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# stretches that survived the damage sweep in docs/STATE-MAPS.md (0 refusals, 0 crashes)
SAFE = {
    "fceumm": ("cpu", "ram", "vram", "video", "palette", "oam", "sound", "cartram", "mapper", "pad"),
    "sameboy": ("cpu", "dma", "mbc", "io", "timing", "sound", "rtc", "video", "misc", "ram", "vram", "oam", "hram", "palette"),
    "mgba": ("cpu", "sound", "video", "io", "palette", "oam", "vram", "ram", "ewram"),
    "blastem": ("z80", "sound", "bus", "pad", "z80ram", "vram"),
    "pcsx_rearmed": ("vram", "gpu", "sound", "bios"),  # cpu and io also passed but steer the program: still checked
}


def _u32le(b, p):
    return struct.unpack_from("<I", b, p)[0]


def _u32be(b, p):
    return struct.unpack_from(">I", b, p)[0]


# -- fceumm: "FCS" + 13 header bytes, then chunks (type u8, size u32le) of items (4-char name, size u32le, data)
FCEU_CHUNKS = {1: "cpu", 2: "cpu", 3: "video", 4: "pad", 5: "sound", 6: "movie", 0x10: "mapper"}
FCEU_ITEMS = {"RAM": "ram", "NTAR": "vram", "CHRR": "vram", "PRAM": "palette", "SPRA": "oam", "WRAM": "cartram"}


def fceumm_items(b):
    """[(chunk type, item name, lo, hi)] for every item in the state."""
    out, p = [], 16
    while p + 5 <= len(b):
        t, n = b[p], _u32le(b, p + 1)
        end = p + 5 + n
        if end > len(b) or t not in FCEU_CHUNKS:
            break
        q = p + 5
        while q + 8 <= end:
            name = bytes(b[q:q + 4]).rstrip(b"\0").decode("latin1")
            m = _u32le(b, q + 4)
            if q + 8 + m > end:
                break
            out.append((t, name, q + 8, q + 8 + m))
            q += 8 + m
        p = end
    return out


def _fceumm(b, sizes):
    if bytes(b[:3]) != b"FCS":
        return {}
    out = {}
    for t, name, lo, hi in fceumm_items(b):
        if hi > lo:
            out.setdefault(FCEU_ITEMS.get(name) or FCEU_CHUNKS[t], []).append((lo, hi))
            if FCEU_ITEMS.get(name) in ("palette", "oam", "vram"):
                out.setdefault("video", []).append((lo, hi))
    return out


# -- sameboy: "SAME" magic + version, sections (u32le size, data), cart RAM, work RAM, video RAM, then the BESS
# blocks, whose CORE block lists (size, offset) for RAM / VRAM / cart RAM / OAM / HRAM / palettes (we read those)
SAMEBOY_SECTIONS = ("cpu", "dma", "mbc", "io", "timing", "sound", "rtc", "video", "misc")
BESS_PAIRS = ("ram", "vram", "cartram", "oam", "hram", "palette", "palette")


def sameboy_sections(b):
    out, p = [], 8
    for name in SAMEBOY_SECTIONS:
        if p + 4 > len(b):
            return []
        n = _u32le(b, p)
        if n > 0x10000 or p + 4 + n > len(b):
            return []
        out.append((name, p + 4, p + 4 + n))
        p += 4 + n
    return out


def sameboy_bess(b):
    """[(name, lo, hi)] from the BESS CORE block (the footer is the last 'BESS' in the blob)."""
    i = bytes(b).rfind(b"BESS")
    if i < 4:
        return []
    q, out = _u32le(b, i - 4), []
    while 0 < q < i - 4:
        name, n = bytes(b[q:q + 4]), _u32le(b, q + 4)
        if name == b"CORE" and n >= 0x98 + 56:
            for k, nm in enumerate(BESS_PAIRS):
                size, off = struct.unpack_from("<II", b, q + 8 + 0x98 + 8 * k)
                if size and off + size <= len(b):
                    out.append((nm, off, off + size))
        q += 8 + n
    return out


def _sameboy(b, sizes):
    sec = sameboy_sections(b)
    if bytes(b[:4]) != b"EMAS" or not sec:
        return {}
    out = {name: [(lo, hi)] for name, lo, hi in sec if hi > lo}
    for name, lo, hi in sameboy_bess(b):
        out.setdefault(name, []).append((lo, hi))
    return out


# -- mgba (GBA): one fixed struct, GBASerializedState (0x61000 bytes), then extra data blocks
MGBA_GBA = {"cpu": (0x20, 0x130), "sound": (0x130, 0x200), "video": (0x200, 0x400), "io": (0x400, 0x800),
            "palette": (0x800, 0xC00), "oam": (0xC00, 0x1000), "vram": (0x1000, 0x19000), "ram": (0x19000, 0x21000),
            "ewram": (0x21000, 0x61000)}


def _mgba(b, sizes):
    if len(b) < 0x61000 or bytes(b[1:4]) != b"\x00\x00\x01":
        return {}
    return {k: [v] for k, v in MGBA_GBA.items()}


# -- blastem: 8 header bytes (payload size), then sections (id u16be, size u32be, data). The video section is
# a version byte, a size byte, 64 KB of VRAM, 64 colours (2 bytes each), 40 column-scroll words, the sprite cache, 24 registers, latches
BLASTEM_SECTIONS = {1: "cpu", 2: "z80", 3: "video", 4: "sound", 5: "sound", 6: "bus", 7: "pad", 8: "pad", 9: "pad",
                    10: "ram", 11: "z80ram", 12: "mapper", 13: "cartram", 14: "cartram"}


def blastem_sections(b, start=8):
    out, p = [], start
    while p + 6 <= len(b):
        t, n = struct.unpack_from(">HI", b, p)
        if t not in BLASTEM_SECTIONS or p + 6 + n > len(b):
            break
        out.append((t, p + 6, p + 6 + n))
        p += 6 + n
    return out


def _blastem(b, sizes):
    sec = blastem_sections(b)
    if not any(t == 10 and hi - lo == 0x10001 for t, lo, hi in sec):
        return {}
    out = {}
    for t, lo, hi in sec:
        if t in (10, 11):
            lo += 1  # RAM sections start with one size byte (in KB)
        if hi > lo:
            out.setdefault(BLASTEM_SECTIONS[t], []).append((lo, hi))
        if t == 3 and hi - lo > 0x10002 + 128 + 80 + 24 and b[lo + 1] == 64:
            v = lo + 2 + 0x10000
            out["vram"] = [(lo + 2, v)]
            out["palette"] = [(v, v + 128)]
            out["vscroll"] = [(v + 128, v + 208)]
            out["latches"] = [(v + 208, hi)]
    return out


# -- pcsx_rearmed: fixed layout. 32-byte header + version + HLE flag + 96x128 thumbnail, RAM, BIOS ROM, the hardware
# page (scratchpad + I/O), CPU + GTE registers, the GPU freeze (version, status, 256 control words, 1 MB of VRAM), the
# SPU freeze (16 header bytes, 0x200 register bytes, 512 KB of sound RAM), then CD / MDEC / timers
PCSX_VRAM = 0x299745
PCSX_SPU = PCSX_VRAM + 0x100000 + 4 + 16
PCSX_SIZE = 0x440000
PCSX = {"ram": (0x9025, 0x209025), "bios": (0x209025, 0x289025), "io": (0x289025, 0x299025),
        "cpu": (0x299025, PCSX_VRAM - 0x408), "gpu": (PCSX_VRAM - 0x408, PCSX_VRAM),
        "vram": (PCSX_VRAM, PCSX_VRAM + 0x100000), "sound": (PCSX_SPU, PCSX_SPU + 0x200 + 0x80000),
        "tail": (PCSX_SPU + 0x200 + 0x80000, PCSX_SIZE)}


def _pcsx(b, sizes):
    if bytes(b[:11]) != b"STv4 PCSXra" or len(b) != PCSX_SIZE:
        return {}
    return {k: [v] for k, v in PCSX.items()}


_LOCATORS = {"fceumm": _fceumm, "sameboy": _sameboy, "mgba": _mgba, "blastem": _blastem, "pcsx_rearmed": _pcsx}


def locate(core, blob, sizes=None):
    """{name: [(lo, hi), ...]} for this blob; always has 'all'. Ranges are sorted and inside the blob."""
    out = {"all": [(0, len(blob))]}
    fn = _LOCATORS.get(core)
    if fn:
        try:
            found = fn(blob, sizes or {})
        except (struct.error, IndexError, ValueError):
            found = {}
        for k, v in found.items():
            v = sorted((lo, hi) for lo, hi in v if 0 <= lo < hi <= len(blob))
            if v:
                out[k] = v
    return out


def is_safe(core, name):
    return name in SAFE.get(core, ())


# -- the throwaway worker
CHECK_FRAMES = 4
CHECK_SECONDS = 20


def _worker_cmd():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--romrot-worker", "_statecheck"]
    return [sys.executable, "-m", "romrot", "_statecheck"]


def _end(p):
    """Kill the check child for good. A traced child sitting in a signal stop ignores SIGKILL from its parent
    (measured on macOS 26: it stayed in state TX); the parent has to end it through ptrace(PT_KILL)."""
    import ctypes
    import time
    try:
        p.kill()
        ctypes.CDLL(None).ptrace(8, p.pid, None, 0)  # PT_KILL; fails harmlessly when the child is not traced
    except (OSError, AttributeError):
        pass
    end = time.time() + 2
    while time.time() < end:
        try:
            pid, status = os.waitpid(p.pid, os.WNOHANG | os.WUNTRACED)
        except ChildProcessError:
            return
        if pid and not os.WIFSTOPPED(status):
            return
        time.sleep(0.01)


def worker_main(argv):
    """`_statecheck ROM STATE CORE WARMUP`: exit 0 = a fresh process loaded the state and kept running; anything
    else (refused 3, hung 4, crashed 5 or a signal) = poisonous.
    Two processes: this one never loads a core and only supervises; a child (same command, ROMROT_STATECHECK=1) does
    the load. That is needed because the PlayStation and Mega Drive cores leave their process traced (see
    emu._block_sigchld): a crash signal there does not kill the child, it STOPS it for ever, and nothing inside a
    stopped process can time out. The supervisor sees the stop (or the time limit) and kills it."""
    if os.environ.get("ROMROT_STATECHECK") != "1":
        import time
        p = subprocess.Popen(_worker_cmd() + list(argv), env=dict(os.environ, ROMROT_STATECHECK="1"),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + CHECK_SECONDS
        while True:
            pid, status = os.waitpid(p.pid, os.WNOHANG | os.WUNTRACED)
            if pid:
                if os.WIFSTOPPED(status):
                    _end(p)
                    os._exit(5)
                os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 5)
            if time.time() > end:
                _end(p)
                os._exit(4)
            time.sleep(0.01)
    rom, state, core, warm = argv[0], argv[1], argv[2], int(argv[3])
    from .emu import Emu
    emu = Emu(rom, core=core)
    emu.run(max(1, warm))
    try:
        emu.load_state(Path(state).read_bytes())
    except RuntimeError:
        os._exit(3)
    emu.run(CHECK_FRAMES)
    os._exit(0)


def check_in_worker(rom_name, rom_bytes, core, blob, warm=2):
    """True if a fresh process could load `blob` and run on. Never raises; cleans up its own temp folder."""
    from . import spawn
    try:
        with tempfile.TemporaryDirectory(prefix="romrot-statecheck-") as td:
            rp = Path(td) / ("rom" + Path(rom_name).suffix)
            sp = Path(td) / "state.bin"
            rp.write_bytes(rom_bytes)
            sp.write_bytes(blob)
            cmd = _worker_cmd()
            env_root = str(Path(__file__).resolve().parent.parent)
            if spawn._srv is None:
                env = dict(os.environ, PYTHONPATH=env_root + os.pathsep + os.environ.get("PYTHONPATH", ""))
                p = subprocess.run(cmd + [str(rp), str(sp), core, str(warm)], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                   timeout=CHECK_SECONDS + 10)
                return p.returncode == 0
            spawn.capture(cmd + [str(rp), str(sp), core, str(warm)])
            return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
