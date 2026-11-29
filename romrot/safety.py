"""Crash and freeze safety for the Workbench.

Glitch art breaks emulator cores on purpose, so sometimes the core itself dies. What we saw on macOS (2026-11-14, a
PlayStation model + VECTOR on RAM): the core SEGFAULTs, the OS crash handler then freezes the process in a "stopped"
state that `kill -9` and Force Quit cannot clear, and the window hangs around until a reboot. Four layers:

1. `install_crash_exit()` - SIGSEGV / SIGBUS / SIGILL / SIGFPE / SIGABRT call libc `_exit(signal number)` straight
   away (no Python runs, nothing to deadlock), so the process really ends and the window closes.
2. `Watchdog` - a thread that notices the main loop has not ticked for a while (a core stuck inside one frame) and
   `_exit`s with code 70. Waiting on dialogs or the art factory is wrapped in `suspended()`.
3. `Journal` - a few hundred bytes of "what was I doing" (ROM, seed, settings, frame) rewritten every half second,
   so a crash can say what it was.
4. `supervise()` - `romrot bench` runs the real Workbench as a child; if the child dies of one of the above, the
   crash is logged (Logs/crashes.log), a notification says so, and the same ROM is reopened clean.
"""
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .runtime import support_dir

CRASH_SIGNALS = tuple(getattr(signal, n) for n in ("SIGSEGV", "SIGBUS", "SIGILL", "SIGFPE", "SIGABRT") if hasattr(signal, n))
HANG_EXIT = 70
CRASH_CODES = {int(s) for s in CRASH_SIGNALS} | {HANG_EXIT}
WATCHDOG_SECONDS = 30
MAX_RESTARTS = 3          # per RESTART_WINDOW seconds
RESTART_WINDOW = 600


def logs_dir():
    d = support_dir() / "Logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def journal_path():
    return logs_dir() / "last-session.json"


# ------------------------------------------------------------------ 1. die cleanly on a native crash
def install_crash_exit():
    """Make a native crash end the process at once. Safe to call repeatedly (SDL / cores may reinstall handlers)."""
    try:
        libc = ctypes.CDLL(None)
        libc.signal.argtypes = [ctypes.c_int, ctypes.c_void_p]
        libc.signal.restype = ctypes.c_void_p
        exit_fn = ctypes.cast(libc._exit, ctypes.c_void_p).value
        for s in CRASH_SIGNALS:
            libc.signal(int(s), exit_fn)  # the handler is `_exit` itself: it receives the signal number as its status
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ 2. freeze watchdog
_state = {"beat": time.monotonic(), "suspended": 0, "thread": None}


def beat():
    _state["beat"] = time.monotonic()


@contextmanager
def suspended():
    """Dialogs and the art factory may legitimately take minutes: the watchdog stays quiet inside this block."""
    _state["suspended"] += 1
    try:
        yield
    finally:
        _state["suspended"] -= 1
        beat()


def start_watchdog(seconds=WATCHDOG_SECONDS):
    if _state["thread"] is not None:
        return

    def run():
        while True:
            time.sleep(1.0)
            if _state["suspended"] <= 0 and time.monotonic() - _state["beat"] > seconds:
                try:
                    os.write(2, b"romrot: the emulator core froze inside one frame; closing the window\n")
                except OSError:
                    pass
                os._exit(HANG_EXIT)

    t = threading.Thread(target=run, name="romrot-watchdog", daemon=True)
    _state["thread"] = t
    beat()
    t.start()


# ------------------------------------------------------------------ 3. journal
class Journal:
    """Rewrites last-session.json at most twice a second."""

    def __init__(self, path=None):
        self.path, self.t = Path(path) if path else journal_path(), 0.0

    def note(self, bench, force=False):
        now = time.monotonic()
        if not force and now - self.t < 0.5:
            return
        self.t = now
        try:
            lv = bench.lv
            data = {"rom": str(bench.rom), "frame": lv.n, "seed": bench.seed, "active": bool(lv.active),
                    "preset": bench.preset_name, "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "settings": {k: v for k, v in lv.s.items() if isinstance(v, (int, float, str, bool, type(None)))}}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)
        except Exception:
            pass

    def clear(self):
        try:
            self.path.unlink()
        except OSError:
            pass


def read_journal():
    try:
        return json.loads(journal_path().read_text())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ 4. supervisor
def notify(msg):
    try:
        subprocess.run(["osascript", "-e", 'display notification "%s" with title "Mangletron XP"' % msg.replace('"', "'")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        pass


def describe(code):
    if code == HANG_EXIT:
        return "froze inside one frame"
    try:
        return "the emulator core crashed (%s)" % signal.Signals(code).name
    except ValueError:
        return "crashed (code %s)" % code


def supervise(child_args, rom=None):
    """Run `python -m romrot <child_args>` as the Workbench; reopen it clean if it dies of a crash or freeze.
    Returns the exit code of the last run."""
    starts, resume = [], rom
    while True:
        env = dict(os.environ, ROMROT_SUPERVISED="1")
        if resume:
            env["ROMROT_RESUME_ROM"] = str(resume)
        journal_path().unlink(missing_ok=True)  # so a crash report only ever describes this run
        rc = subprocess.call([sys.executable, "-m", "romrot"] + list(child_args), env=env)
        if rc not in CRASH_CODES:
            return rc
        j = read_journal() or {}
        line = "%s  %s  rom=%s frame=%s seed=%s settings=%s" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), describe(rc), j.get("rom"), j.get("frame"), j.get("seed"),
            json.dumps(j.get("settings", {}), sort_keys=True))
        try:
            with open(logs_dir() / "crashes.log", "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
        starts = [t for t in starts if time.time() - t < RESTART_WINDOW] + [time.time()]
        if len(starts) > MAX_RESTARTS:
            notify("It keeps crashing, so I stopped reopening it. Details: Logs/crashes.log")
            return rc
        eng = (j.get("settings") or {}).get("engine", "?")
        dom = (j.get("settings") or {}).get("domain", "?")
        notify("Crashed on %s/%s at frame %s (%s). Reopening clean. Details saved to Logs/crashes.log." % (
            eng.upper(), dom.upper(), j.get("frame", "?"), describe(rc)))
        resume = j.get("rom") or resume
