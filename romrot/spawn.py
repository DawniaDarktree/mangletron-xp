"""Run helper programs (ffmpeg) from a process that has loaded a PlayStation or Mega Drive core.

Once pcsx_rearmed or BlastEm has run in this process, fork/exec from it can freeze both the child and the parent
(a video drop after a PSX/MD session left the Workbench stopped). So the Workbench starts a tiny helper
process first, while the process is still clean, and `capture` asks that helper to run the program. With no helper
running (tests, command line) `capture` is a plain subprocess.run."""
import atexit
import struct
import subprocess
import sys
import threading

from . import platform

_srv = None
_lock = threading.Lock()

def serve():
    """The helper's loop: read length-prefixed commands on stdin, answer with exit code, length and stdout."""
    i, o = sys.stdin.buffer, sys.stdout.buffer
    while True:
        h = i.read(4)
        if len(h) < 4:
            break
        cmd = i.read(struct.unpack("<I", h)[0]).decode().split("\0")
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
            rc, out = p.returncode, p.stdout
        except OSError:
            rc, out = 127, b""
        o.write(struct.pack("<iI", rc, len(out)) + out)
        o.flush()


def start():
    """Start the helper. Call before the first emulator core loads."""
    global _srv
    if not platform.needs_spawn_helper():
        return
    with _lock:
        if _srv is None:
            # frozen app: sys.executable is the app itself, which dispatches --romrot-worker (see app.main)
            argv = [sys.executable, "--romrot-worker", "_spawnd"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "romrot.spawn"]
            _srv = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            atexit.register(stop)


def stop():
    global _srv
    with _lock:
        s, _srv = _srv, None
    if s is not None:
        try:
            s.stdin.close()
            s.wait(timeout=5)
        except Exception:  # noqa
            s.kill()


def capture(cmd):
    """Run cmd (stdin closed), return its stdout bytes; CalledProcessError on a non-zero exit."""
    with _lock:
        s = _srv
        if s is None:
            return subprocess.run(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, check=True).stdout
        blob = "\0".join(str(c) for c in cmd).encode()
        s.stdin.write(struct.pack("<I", len(blob)) + blob)
        s.stdin.flush()
        rc, n = struct.unpack("<iI", s.stdout.read(8))
        out = s.stdout.read(n)
    if rc:
        raise subprocess.CalledProcessError(rc, cmd, out)
    return out


if __name__ == "__main__":
    serve()
