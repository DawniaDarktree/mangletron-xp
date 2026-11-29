"""Frame dumping helpers: PNG sequences and ffmpeg MP4."""
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image


def save_png(frame, path):
    Image.fromarray(np.asarray(frame, dtype=np.uint8)).save(str(path))


def dump_frames(frames, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(frames):
        save_png(f, out / ("frame_%05d.png" % i))
    return out


def find_ffmpeg():
    """ffmpeg on PATH, else the usual Homebrew spots (a double-clicked app has a bare PATH and cannot see Homebrew)."""
    for c in (shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if c and Path(c).exists():
            return c
    return None


class Mp4Writer:
    """Stream frames into ffmpeg one at a time (nearest-neighbour upscale, yuv420p for QuickTime).
    The size is fixed by the first frame."""

    def __init__(self, path, fps=60, scale=3, audio=None, size=None):
        """audio: (path of a raw s16le stereo file, sample rate) to mux in as the sound track, or None.
        size: (h, w) every frame is conformed to; default = the first frame's. Some consoles change their picture
        size while running (a Mega Drive leaving its start-up mode, or a damaged mode register)."""
        self.path, self.fps, self.scale, self.p, self.audio, self.size = Path(path), fps, scale, None, audio, size

    def add(self, f):
        if self.size is None:
            self.size = f.shape[:2]
        f = conform(f, self.size)
        if self.p is None:
            ff = find_ffmpeg()
            if not ff:
                raise RuntimeError("ffmpeg not found (brew install ffmpeg)")
            h, w = f.shape[:2]
            cmd = [ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (w, h),
                   "-r", str(self.fps), "-i", "-"]
            if self.audio:
                cmd += ["-f", "s16le", "-ar", str(int(round(self.audio[1]))), "-ac", "2", "-i", str(self.audio[0])]
            cmd += ["-vf", "scale=iw*%d:ih*%d:flags=neighbor" % (self.scale, self.scale), "-pix_fmt", "yuv420p"]
            if self.audio:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
            cmd.append(str(self.path))
            self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        self.p.stdin.write(np.ascontiguousarray(f, dtype=np.uint8).tobytes())

    def close(self):
        if self.p is None:
            return self.path
        self.p.stdin.close()
        if self.p.wait() != 0:
            raise RuntimeError("ffmpeg failed")
        return self.path


class AvWriter:
    """Mp4Writer plus the console's sound, fed one frame at a time (live --record --audio, Workbench REC and
    HARVEST). The picture streams into ffmpeg as usual; the sound collects in a scratch file; close() muxes the two
    through Mp4Writer's own audio path settings (AAC 192k, -shortest) without re-encoding the picture.
    rate: the core's sample rate. emu_fps: the console's real refresh (the file plays at `fps`, a whole number), so
    the sound is declared at rate * fps / emu_fps and lasts exactly as long as the picture: no drift."""

    def __init__(self, path, fps=60, scale=3, rate=44100.0, emu_fps=None, size=None):
        import tempfile
        self.path, self.fps = Path(path), fps
        self.rate = float(rate) * fps / float(emu_fps or fps)
        self.tmp = Path(tempfile.mkdtemp(prefix="romrot-av-"))
        self.video = Mp4Writer(self.tmp / "picture.mp4", fps, scale, size=size)
        self.raw = open(str(self.tmp / "sound.s16"), "wb")
        self.frames = self.bytes = 0

    def add(self, f, audio=b""):
        self.video.add(f)
        self.frames += 1
        if audio:
            self.raw.write(audio)
            self.bytes += len(audio)

    def close(self):
        try:
            self.raw.close()
            if self.video.p is None:
                return self.path
            v = self.video.close()
            if self.bytes < 4:  # a silent stretch: keep the picture as it is
                shutil.move(str(v), str(self.path))
                return self.path
            cmd = [find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(v),
                   "-f", "s16le", "-ar", str(int(round(self.rate))), "-ac", "2", "-i", str(self.tmp / "sound.s16"),
                   "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(self.path)]
            from . import spawn  # the Workbench's clean helper process (no fork after a PSX/MD core ran)
            try:
                spawn.capture(cmd)
            except subprocess.CalledProcessError:
                raise RuntimeError("ffmpeg failed muxing the sound")
            return self.path
        finally:
            shutil.rmtree(str(self.tmp), ignore_errors=True)


def wants_sound(rom):
    """carts whose map says kind: synesthesia (bytes that are both picture and sound) record their sound
    unless told not to; everything else stays silent unless asked (old outputs stay byte-identical)."""
    try:
        import json
        return json.loads(Path(str(rom) + ".map.json").read_text()).get("kind") == "synesthesia"
    except (OSError, ValueError, AttributeError):
        return False


def conform(f, size):
    """Nearest-neighbour stretch of a frame to (h, w); a frame already that size is returned untouched."""
    h, w = size
    if f.shape[0] == h and f.shape[1] == w:
        return f
    ys = np.arange(h) * f.shape[0] // h
    xs = np.arange(w) * f.shape[1] // w
    return f[ys][:, xs]


def common_size(frames):
    """The picture size most of the frames have (ties: the later one)."""
    counts = {}
    for f in frames:
        counts[f.shape[:2]] = counts.get(f.shape[:2], 0) + 1
    return max(counts, key=lambda k: counts[k]) if counts else None


def write_mp4(frames, path, fps=60, scale=3, audio=None, rate=None):
    """Pipe raw RGB frames into ffmpeg (nearest-neighbour upscale, yuv420p for QuickTime).
    audio: the console's own sound as raw s16le stereo bytes at `rate` Hz (Emu.take_audio()); None = silent, as before."""
    size = common_size(frames) if isinstance(frames, (list, tuple)) else None
    if not audio:
        w = Mp4Writer(path, fps, scale, size=size)
        for f in frames:
            w.add(f)
        return w.close()
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".s16", delete=False) as t:
        t.write(audio)
    try:
        w = Mp4Writer(path, fps, scale, audio=(t.name, rate), size=size)
        for f in frames:
            w.add(f)
        return w.close()
    finally:
        Path(t.name).unlink()


def write_wav(audio, rate, path):
    """Raw s16le stereo bytes -> a .wav file."""
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(round(rate)))
        w.writeframes(audio)
    return Path(path)
