"""encoder failures must surface as errors, not hangs, and must not take the emulator down."""
import stat
import numpy as np
import pytest
from romrot import frames


def _fake_ffmpeg(tmp_path, body):
    p = tmp_path / "ffmpeg"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def test_encoder_that_dies_at_once_is_reported_not_hung(tmp_path, monkeypatch):
    monkeypatch.setattr(frames, "find_ffmpeg", lambda: _fake_ffmpeg(tmp_path, "exit 3"))
    w = frames.Mp4Writer(tmp_path / "x.mp4", fps=30, scale=1)
    f = np.zeros((20, 30, 3), np.uint8)
    with pytest.raises((RuntimeError, OSError)):
        for _ in range(2000):  # a closed pipe shows up as BrokenPipeError on a later write, or as a failed close
            w.add(f)
        w.close()


def test_failed_close_raises_runtime_error(tmp_path, monkeypatch):
    monkeypatch.setattr(frames, "find_ffmpeg", lambda: _fake_ffmpeg(tmp_path, "cat > /dev/null; exit 1"))
    w = frames.Mp4Writer(tmp_path / "x.mp4", fps=30, scale=1)
    w.add(np.zeros((20, 30, 3), np.uint8))
    with pytest.raises(RuntimeError):
        w.close()


def test_normal_encode_still_works(tmp_path):
    if not frames.find_ffmpeg():
        pytest.skip("no ffmpeg")
    out = frames.write_mp4([np.full((20, 30, 3), i * 20, np.uint8) for i in range(5)], tmp_path / "ok.mp4", fps=15, scale=2)
    assert out.exists() and out.stat().st_size > 500
