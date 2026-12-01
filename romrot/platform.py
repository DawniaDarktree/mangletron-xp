"""The one place that knows which operating system we are on.

Everything that differs between macOS and Windows (where user data lives, what a core file is called, how to ask
the user for a file, how to show a file in the file manager, how to raise a notification, where ffmpeg hides)
goes through here, so the rest of romrot stays platform-free. Each function reads `sys.platform` when it is
called, which lets tests exercise both branches. The macOS branches keep the behaviour the app has always had."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

APP_NAME = "Mangletron XP"


def is_mac():
    return sys.platform == "darwin"


def is_windows():
    return sys.platform.startswith("win")


# ---- folders
def user_data_dir():
    """Settings, engines, system files: ~/Library/Application Support/<app> on a Mac, %APPDATA%/<app> on Windows."""
    if is_windows():
        return Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / APP_NAME
    if is_mac():
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / APP_NAME


def user_video_dir():
    """Where recordings and harvests land: ~/Movies/<app> on a Mac, ~/Videos/<app> elsewhere."""
    return Path.home() / ("Movies" if is_mac() else "Videos") / APP_NAME


# ---- emulator cores
def core_suffix():
    return ".dll" if is_windows() else ".dylib" if is_mac() else ".so"


def core_filename(name):
    return "%s_libretro%s" % (name, core_suffix())


# ---- ffmpeg
def install_hint():
    return "brew install ffmpeg" if is_mac() else "install ffmpeg and put it on your PATH"


def ffmpeg_missing_message():
    return "ffmpeg not found (%s)" % install_hint()


def ffmpeg_name():
    return "ffmpeg.exe" if is_windows() else "ffmpeg"


def bundled_ffmpeg():
    """An ffmpeg shipped next to the app (`bin/ffmpeg[.exe]`), or None. Checked beside the frozen app, then the repo."""
    roots = [getattr(sys, "_MEIPASS", None), Path(sys.executable).parent, Path(__file__).resolve().parent.parent]
    for r in roots:
        if r:
            c = Path(r) / "bin" / ffmpeg_name()
            if c.is_file():
                return str(c)
    return None


def which_ffmpeg():
    """ffmpeg on PATH (`ffmpeg.exe` on Windows), else a bundled copy."""
    return shutil.which("ffmpeg") or bundled_ffmpeg()


def find_ffmpeg():
    """ffmpeg on PATH, else a bundled copy, else the usual install spots (a double-clicked app has a bare PATH)."""
    spots = ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"]
    if is_windows():
        spots = [str(Path(d) / "ffmpeg" / "bin" / "ffmpeg.exe") for d in
                 (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")) if d]
    for c in [shutil.which("ffmpeg"), bundled_ffmpeg()] + spots:
        if c and os.path.exists(c):
            return c
    return None


def mono_fonts():
    """Monospace font files to try, best first (for drawn labels)."""
    if is_windows():
        root = Path(os.environ.get("WINDIR") or "C:/Windows") / "Fonts"
        return [str(root / n) for n in ("consola.ttf", "cour.ttf")]
    return ["/System/Library/Fonts/Menlo.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]


# ---- user-facing desktop actions
def pick_file(prompt):
    """Ask for one file with the system dialog. Returns a path string, or None when cancelled or unsupported."""
    if is_mac():
        r = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "%s")' % prompt],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        return r.stdout.strip() or None
    if is_windows():
        return _pick_file_windows(prompt)
    return _pick_file_tk(prompt)


_TK_SNIPPET = ("import sys, tkinter\nfrom tkinter import filedialog\nr = tkinter.Tk()\nr.withdraw()\n"
               "r.attributes('-topmost', True)\nprint(filedialog.askopenfilename(title=sys.argv[1]) or '')\n")


def _pick_file_tk(prompt):
    """Tk dialog in a child process, so pygame's window and event loop are left alone. Frozen apps have no
    separate interpreter to run it with, so they return None here."""
    if getattr(sys, "frozen", False):
        return None
    try:
        r = subprocess.run([sys.executable, "-c", _TK_SNIPPET, prompt], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None


def _pick_file_windows(prompt):
    """Tk in a subprocess when running from source; the built-in Open dialog (comdlg32) in a frozen app, which does
    not need Tk bundled."""
    if not getattr(sys, "frozen", False):
        got = _pick_file_tk(prompt)
        if got:
            return got
    try:
        import ctypes
        from ctypes import wintypes

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND),
                        ("hInstance", wintypes.HINSTANCE), ("lpstrFilter", wintypes.LPCWSTR),
                        ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
                        ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
                        ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR),
                        ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                        ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                        ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD),
                        ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM),
                        ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR)]

        buf = ctypes.create_unicode_buffer(32768)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.lpstrFile, ofn.nMaxFile = ctypes.cast(buf, wintypes.LPWSTR), len(buf)
        ofn.lpstrFilter = "All files\0*.*\0\0"
        ofn.lpstrTitle = prompt
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008  # explorer, file must exist, path must exist, no cwd change
        if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return buf.value or None
    except Exception:  # noqa: no comdlg32
        pass
    return None


def reveal(path, folder_fallback=None):
    """Show `path` in the file manager (selected, where the system can). Falls back to opening `folder_fallback`."""
    path = Path(path)
    if is_mac():
        subprocess.Popen(["open", "-R", str(path)] if path.exists() else ["open", str(folder_fallback)])
    elif is_windows():
        subprocess.Popen(["explorer", "/select,%s" % path] if path.exists() else ["explorer", str(folder_fallback)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if path.exists() else folder_fallback)])


def notify(msg):
    """A desktop notification. On Windows a console line; silent no-op elsewhere."""
    if is_windows():
        print("%s: %s" % (APP_NAME, msg), flush=True)
        return
    if is_mac():
        subprocess.run(["osascript", "-e", 'display notification "%s" with title "%s"' % (msg.replace('"', "'"), APP_NAME)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)


# ---- emulator host (cores loaded into this process)
def buildbot_url():
    """Where the libretro buildbot keeps the latest cores for this OS."""
    if is_windows():
        return "https://buildbot.libretro.com/nightly/windows/x86_64/latest/"
    if is_mac():
        return "https://buildbot.libretro.com/nightly/apple/osx/arm64/latest/"
    return "https://buildbot.libretro.com/nightly/linux/x86_64/latest/"


def load_library(path):
    """Load a core. On Windows the core's own folder is added to the DLL search path first, so DLLs shipped
    next to it resolve."""
    import ctypes
    path = Path(path)
    if is_windows() and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(str(path.resolve().parent))
        except OSError:
            pass
    return ctypes.CDLL(str(path))


def flush_c_stdio():
    """Push the C library's buffered text out (fflush(NULL)). Raises OSError/AttributeError when unavailable."""
    import ctypes
    if is_windows():
        ctypes.cdll.msvcrt._flushall()
    else:
        ctypes.CDLL(None).fflush(None)


def block_child_exit_signal():
    """Keep SIGCHLD away from this thread (POSIX only). Windows has no such signal, so nothing to do."""
    if is_windows():
        return
    import signal
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    except (AttributeError, ValueError, OSError):
        pass


def kill_process(p):
    """End a child for good. Windows: TerminateProcess through Popen.kill(). Mac: SIGKILL, then ptrace(PT_KILL)
    because a traced child in a signal stop ignores SIGKILL; then reap it, tolerating a stopped state."""
    import time
    try:
        p.kill()
        if not is_windows():
            import ctypes
            ctypes.CDLL(None).ptrace(8, p.pid, None, 0)  # PT_KILL; harmless when not traced
    except (OSError, AttributeError):
        pass
    end = time.time() + 2
    while time.time() < end:
        if is_windows():
            if p.poll() is not None:
                return
        else:
            try:
                pid, status = os.waitpid(p.pid, os.WNOHANG | os.WUNTRACED)
            except ChildProcessError:
                return
            if pid and not os.WIFSTOPPED(status):
                return
        time.sleep(0.01)


def poll_child(p):
    """(finished, stopped, exit_code) for a child, without blocking. `stopped` is POSIX-only (always False on Windows)."""
    if is_windows():
        rc = p.poll()
        return (rc is not None, False, rc if rc is not None else 0)
    pid, status = os.waitpid(p.pid, os.WNOHANG | os.WUNTRACED)
    if not pid:
        return (False, False, 0)
    if os.WIFSTOPPED(status):
        return (True, True, 0)
    return (True, False, os.WEXITSTATUS(status) if os.WIFEXITED(status) else 5)


def needs_spawn_helper():
    """The pre-started helper process for ffmpeg exists because fork/exec freezes after a PS1/MD core ran
    (a macOS tracing quirk). Windows uses CreateProcess, so it is not needed."""
    return not is_windows()
