"""Headless libretro host over ctypes (system Python 3.9, numpy only).

    emu = Emu("roms/hello/nes/hello.nes")        # core chosen from the extension
    frames = emu.run(60)                          # list of (H, W, 3) uint8 arrays
    emu.write("ram", 0x10, b"\\x01")              # poke a region between frames
"""
import contextlib
import ctypes as C
import os
import sys
from pathlib import Path

import numpy as np

from .cores import core_for_rom, fetch_core
from .runtime import system_dir

ENV_GET_CAN_DUPE = 3
ENV_SET_PIXEL_FORMAT = 10
ENV_GET_SYSTEM_DIRECTORY = 9
ENV_GET_VARIABLE = 15
ENV_SET_VARIABLES = 16
ENV_SET_CORE_OPTIONS = 53
ENV_SET_CORE_OPTIONS_INTL = 54
ENV_SET_CORE_OPTIONS_V2 = 67
ENV_SET_CORE_OPTIONS_V2_INTL = 68
ENV_GET_VARIABLE_UPDATE = 17
ENV_GET_SAVE_DIRECTORY = 31
ENV_SET_MEMORY_MAPS = 36
ENV_EXPERIMENTAL = 0x10000

MEM_SAVE_RAM, MEM_RTC, MEM_SYSTEM_RAM, MEM_VIDEO_RAM = 0, 1, 2, 3
MEMDESC_CONST = 1
BUTTONS = {n: i for i, n in enumerate(['b', 'y', 'select', 'start', 'up', 'down', 'left', 'right', 'a', 'x', 'l', 'r'])}


class _GameInfo(C.Structure):
    _fields_ = [("path", C.c_char_p), ("data", C.c_void_p), ("size", C.c_size_t), ("meta", C.c_char_p)]


class _SysInfo(C.Structure):
    _fields_ = [("library_name", C.c_char_p), ("library_version", C.c_char_p), ("valid_extensions", C.c_char_p),
                ("need_fullpath", C.c_bool), ("block_extract", C.c_bool)]


class _AvInfo(C.Structure):
    _fields_ = [("base_width", C.c_uint), ("base_height", C.c_uint), ("max_width", C.c_uint),
                ("max_height", C.c_uint), ("aspect_ratio", C.c_float), ("fps", C.c_double),
                ("sample_rate", C.c_double)]


class _Variable(C.Structure):
    _fields_ = [("key", C.c_char_p), ("value", C.c_char_p)]


class _OptVal(C.Structure):
    _fields_ = [("value", C.c_char_p), ("label", C.c_char_p)]


class _OptDefV1(C.Structure):
    _fields_ = [("key", C.c_char_p), ("desc", C.c_char_p), ("info", C.c_char_p),
                ("values", _OptVal * 128), ("default_value", C.c_char_p)]


class _OptDefV2(C.Structure):
    _fields_ = [("key", C.c_char_p), ("desc", C.c_char_p), ("desc_categorized", C.c_char_p), ("info", C.c_char_p),
                ("info_categorized", C.c_char_p), ("category_key", C.c_char_p),
                ("values", _OptVal * 128), ("default_value", C.c_char_p)]


class _OptsV2(C.Structure):
    _fields_ = [("categories", C.c_void_p), ("definitions", C.POINTER(_OptDefV2))]


class _MemDesc(C.Structure):
    _fields_ = [("flags", C.c_uint64), ("ptr", C.c_void_p), ("offset", C.c_size_t), ("start", C.c_size_t),
                ("select", C.c_size_t), ("disconnect", C.c_size_t), ("len", C.c_size_t),
                ("addrspace", C.c_char_p)]


class _MemMap(C.Structure):
    _fields_ = [("descriptors", C.POINTER(_MemDesc)), ("num_descriptors", C.c_uint)]


_ENV_CB = C.CFUNCTYPE(C.c_bool, C.c_uint, C.c_void_p)
_VIDEO_CB = C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_uint, C.c_size_t)
_AUDIO_CB = C.CFUNCTYPE(None, C.c_int16, C.c_int16)
_AUDIO_BATCH_CB = C.CFUNCTYPE(C.c_size_t, C.c_void_p, C.c_size_t)
_POLL_CB = C.CFUNCTYPE(None)
_INPUT_CB = C.CFUNCTYPE(C.c_int16, C.c_uint, C.c_uint, C.c_uint, C.c_uint)

_ALIVE = []  # a core's callbacks must outlive it; one core per process is the supported case


def _to_rgb(buf, w, h, pitch, fmt):
    if fmt == 1:  # XRGB8888
        a = np.frombuffer(buf, dtype=np.uint8, count=pitch * h).reshape(h, pitch)[:, :w * 4].reshape(h, w, 4)
        return a[:, :, [2, 1, 0]].copy()
    a = np.frombuffer(buf, dtype=np.uint16, count=pitch // 2 * h).reshape(h, pitch // 2)[:, :w].astype(np.uint32)
    if fmt == 2:  # RGB565
        r, g, b = (a >> 11) & 31, (a >> 5) & 63, a & 31
        r, g, b = (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)
    else:  # 0RGB1555
        r, g, b = (a >> 10) & 31, (a >> 5) & 31, a & 31
        r, g, b = (r << 3) | (r >> 2), (g << 3) | (g >> 2), (b << 3) | (b >> 2)
    return np.stack([r, g, b], axis=-1).astype(np.uint8)


@contextlib.contextmanager
def _core_chatter_to_stderr():
    """Some cores (BlastEm) print start-up notes with C printf on stdout, which would land in the middle of our own
    command output. While a core starts or loads, file descriptor 1 points at stderr instead."""
    try:
        sys.stdout.flush()
        saved = os.dup(1)
    except (OSError, ValueError, AttributeError):
        yield
        return
    try:
        os.dup2(2, 1)
        yield
    finally:
        try:
            C.CDLL(None).fflush(None)   # push the C library's buffered text out while fd 1 is still redirected
        except (OSError, AttributeError):
            pass
        os.dup2(saved, 1)
        os.close(saved)


def _block_sigchld():
    """Keep "a child process exited" (SIGCHLD) away from this thread and the threads a core starts from it.
    The PlayStation and Mega Drive cores mark the process as traced (ps shows state TX; measured in ), and a
    traced process is STOPPED by every signal that reaches it, even ignored ones. So the first helper that exited
    (ffmpeg, the state-check worker) froze the whole run: the freeze. A blocked signal is never delivered.
    Python's subprocess does not need it (it waits on the child directly). Threads that already exist (a GUI's)
    are not covered, which is why the Workbench still routes helpers through romrot.spawn."""
    import signal
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    except (AttributeError, ValueError, OSError):
        pass


class Emu:
    def __init__(self, rom, core=None, sysdir=None, rom_bytes=None, options=None, as_=None):
        self.rom_path = str(rom)
        # core options answered via GET_VARIABLE, e.g. {"sameboy_color_correction_mode": "off"}; others use defaults
        self.core_options = {}  # what the core says it offers: key -> {desc, values, default} (filled at start-up)
        self.options = {k.encode(): str(v).encode() for k, v in (options or {}).items()}
        self.rom = bytes(rom_bytes) if rom_bytes is not None else Path(rom).read_bytes()
        self.core_name = core or core_for_rom(rom)
        self.as_ = as_  # a named --as preset, resolved against the core's own option list at start-up
        _block_sigchld()
        self.lib = C.CDLL(str(fetch_core(self.core_name)))
        self.pixel_format = 0
        self.last = None
        self.buttons = 0  # bitmask of held joypad buttons (see BUTTONS)
        self.audio = None  # None = sound is dropped (the default); capture_audio() makes it a bytearray of s16le stereo
        self.sample_rate = 0.0
        self.memmap = []  # list of dicts: start, len, flags, ptr, offset, addrspace
        d = Path(sysdir) if sysdir is not None else system_dir()
        d.mkdir(parents=True, exist_ok=True)
        self._sysdir_path = d
        self._sysdir = str(d).encode()
        self._bufs = []
        self._loaded = False
        self._setup()

    # -- plumbing
    def _env(self, cmd, data):
        base = cmd & ~ENV_EXPERIMENTAL
        if base == ENV_GET_CAN_DUPE:
            C.cast(data, C.POINTER(C.c_bool))[0] = True
            return True
        if base == ENV_SET_PIXEL_FORMAT:
            self.pixel_format = C.cast(data, C.POINTER(C.c_int))[0]
            return True
        if base in (ENV_GET_SYSTEM_DIRECTORY, ENV_GET_SAVE_DIRECTORY):
            C.cast(data, C.POINTER(C.c_char_p))[0] = self._sysdir
            return True
        if base == ENV_SET_VARIABLES:
            try:
                p = C.cast(data, C.POINTER(_Variable))
                i = 0
                while p[i].key:
                    desc, _, vals = (p[i].value or b"").decode("utf-8", "replace").partition("; ")
                    vl = vals.split("|")
                    self.core_options[p[i].key.decode()] = {"desc": desc, "values": vl, "default": vl[0]}
                    i += 1
            except Exception:  # noqa: an odd option table must never stop a core from starting
                pass
            return True
        if base in (ENV_SET_CORE_OPTIONS, ENV_SET_CORE_OPTIONS_V2):
            try:
                v2 = base == ENV_SET_CORE_OPTIONS_V2
                p = C.cast(data, C.POINTER(_OptsV2)).contents.definitions if v2 else C.cast(data, C.POINTER(_OptDefV1))
                i = 0
                while p[i].key:
                    vals = []
                    for v in p[i].values:
                        if not v.value:
                            break
                        vals.append(v.value.decode("utf-8", "replace"))
                    dv = p[i].default_value.decode() if p[i].default_value else (vals[0] if vals else "")
                    self.core_options[p[i].key.decode()] = {"desc": (p[i].desc or b"").decode("utf-8", "replace"),
                                                            "values": vals, "default": dv}
                    i += 1
            except Exception:  # noqa
                pass
            return True
        if base in (ENV_SET_CORE_OPTIONS_INTL, ENV_SET_CORE_OPTIONS_V2_INTL):
            return True
        if base == ENV_GET_VARIABLE:
            var = C.cast(data, C.POINTER(_Variable))[0]
            val = self.options.get(var.key or b"")
            if val is None:
                return False
            C.cast(data, C.POINTER(_Variable))[0].value = val  # bytes live in self.options
            return True
        if base == ENV_SET_MEMORY_MAPS:
            mm = C.cast(data, C.POINTER(_MemMap))[0]
            self.memmap = [dict(start=d.start, len=d.len, flags=d.flags, ptr=d.ptr, offset=d.offset,
                                addrspace=(d.addrspace or b"").decode())
                           for d in (mm.descriptors[i] for i in range(mm.num_descriptors))]
            return True
        return False  # GET_VARIABLE etc: core uses defaults

    def _input(self, port, device, index, key):
        if port != 0 or (device & 0xFF) != 1:
            return 0
        if key == 256:  # RETRO_DEVICE_ID_JOYPAD_MASK: every button in one bitmask
            return self.buttons & 0xFFFF
        return (self.buttons >> key) & 1 if key < 16 else 0

    def _video(self, data, w, h, pitch):
        if data:
            self.video_frames = getattr(self, "video_frames", 0) + 1  # dupes (NULL) don't count: the break detector's "stalled"
            self.last = _to_rgb(C.string_at(data, pitch * h), w, h, pitch, self.pixel_format)

    def _audio_one(self, left, right):
        if self.audio is not None:
            self.audio += (left & 0xFFFF).to_bytes(2, "little") + (right & 0xFFFF).to_bytes(2, "little")

    def _audio_batch(self, data, frames):
        if self.audio is not None and data and frames:
            self.audio += C.string_at(data, frames * 4)
        return frames

    def capture_audio(self, on=True):
        """Keep the console's real sound (16-bit stereo at self.sample_rate) from now on; take_audio() empties it."""
        self.audio = bytearray() if on else None

    def take_audio(self):
        out = bytes(self.audio or b"")
        if self.audio is not None:
            self.audio = bytearray()
        return out

    def _setup(self):
        L = self.lib
        self._cbs = (_ENV_CB(self._env), _VIDEO_CB(self._video), _AUDIO_CB(self._audio_one),
                     _AUDIO_BATCH_CB(self._audio_batch), _POLL_CB(lambda: None), _INPUT_CB(self._input))
        _ALIVE.append(self._cbs)
        L.retro_get_memory_data.restype = C.c_void_p
        L.retro_get_memory_size.restype = C.c_size_t
        L.retro_serialize_size.restype = C.c_size_t
        with _core_chatter_to_stderr():
            L.retro_set_environment(self._cbs[0])
            L.retro_init()
        if self.as_:
            # some cores (sameboy, mgba) publish their option list before load, others (fceumm) during it:
            # apply the preset up front, then check it against the list once the core has said what it offers
            from .asmode import PRESETS
            for k, v in PRESETS.get(self.core_name, {}).get(self.as_, ("", {}))[1].items():
                self.options[k.encode()] = v.encode()
        L.retro_set_video_refresh(self._cbs[1])
        L.retro_set_audio_sample(self._cbs[2])
        L.retro_set_audio_sample_batch(self._cbs[3])
        L.retro_set_input_poll(self._cbs[4])
        L.retro_set_input_state(self._cbs[5])
        self.load(self.rom)

    def load(self, rom_bytes):
        """(Re)load a ROM image from memory; use after editing ROM/CHR bytes."""
        L = self.lib
        if self._loaded:
            L.retro_unload_game()
        buf = C.create_string_buffer(bytes(rom_bytes), len(rom_bytes))
        self._bufs.append(buf)
        self.memmap = []
        path = self.rom_path
        si = _SysInfo()
        L.retro_get_system_info(C.byref(si))
        self.need_fullpath = bool(si.need_fullpath)
        if self.need_fullpath:  # e.g. fceumm re-reads the file: hand it a temp copy of the (possibly patched) image
            tmp = self._sysdir_path / ("_romrot_tmp" + Path(self.rom_path).suffix)
            tmp.write_bytes(bytes(rom_bytes))
            path = str(tmp)
        gi = _GameInfo(path.encode(), C.cast(buf, C.c_void_p), len(rom_bytes), None)
        with _core_chatter_to_stderr():
            ok = L.retro_load_game(C.byref(gi))
        if not ok:
            raise RuntimeError("core %s refused the ROM" % self.core_name)
        self._loaded = True
        av = _AvInfo()
        L.retro_get_system_av_info(C.byref(av))
        self.fps, self.size = av.fps, (av.base_width, av.base_height)
        self.sample_rate = av.sample_rate
        if self.as_:
            from .asmode import options_for
            options_for(self.core_name, self.as_, self.core_options)  # raises a plain ValueError for a missing preset/option/value

    # -- running
    def step(self):
        self.lib.retro_run()
        if self.last is None:  # a core that skips its very first frame (mGBA frameskip): show black, not None
            import numpy as np
            self.last = np.zeros((self.size[1], self.size[0], 3), np.uint8)
        return self.last

    def run(self, n):
        return [self.step() for _ in range(n)]

    # -- memory
    def region_sizes(self):
        """retro_get_memory_data sizes by name."""
        out = {}
        for name, i in (("save_ram", MEM_SAVE_RAM), ("rtc", MEM_RTC), ("ram", MEM_SYSTEM_RAM), ("vram", MEM_VIDEO_RAM)):
            out[name] = (self.lib.retro_get_memory_data(i) or 0, self.lib.retro_get_memory_size(i))
        return out

    def _region(self, name):
        i = {"save_ram": MEM_SAVE_RAM, "rtc": MEM_RTC, "ram": MEM_SYSTEM_RAM, "vram": MEM_VIDEO_RAM}[name]
        ptr, size = self.lib.retro_get_memory_data(i), self.lib.retro_get_memory_size(i)
        if not ptr or not size:
            raise KeyError("core %s exposes no %s" % (self.core_name, name))
        return ptr, size

    def read(self, region, offset, n):
        ptr, size = self._region(region)
        if offset < 0 or offset + n > size:
            raise IndexError("%s is %d bytes" % (region, size))
        return C.string_at(ptr + offset, n)

    def write(self, region, offset, data):
        ptr, size = self._region(region)
        if offset < 0 or offset + len(data) > size:
            raise IndexError("%s is %d bytes" % (region, size))
        C.memmove(ptr + offset, bytes(data), len(data))

    def read_desc(self, index, offset, n):
        d = self.memmap[index]
        return C.string_at(d["ptr"] + d["offset"] + offset, n)

    def write_desc(self, index, offset, data):
        """Write through a SET_MEMORY_MAPS descriptor pointer (in-process, so CONST is only advisory)."""
        d = self.memmap[index]
        if offset < 0 or offset + len(data) > d["len"]:
            raise IndexError("descriptor %d is %d bytes" % (index, d["len"]))
        C.memmove(d["ptr"] + d["offset"] + offset, bytes(data), len(data))

    # -- savestates
    def save_state(self):
        n = self.lib.retro_serialize_size()
        buf = C.create_string_buffer(n)
        if not self.lib.retro_serialize(buf, C.c_size_t(n)):
            raise RuntimeError("serialize failed")
        return buf.raw

    def load_state(self, blob):
        buf = C.create_string_buffer(bytes(blob), len(blob))
        if not self.lib.retro_unserialize(buf, C.c_size_t(len(blob))):
            raise RuntimeError("unserialize failed")

    def close(self):
        self.lib.retro_unload_game()
        self.lib.retro_deinit()
