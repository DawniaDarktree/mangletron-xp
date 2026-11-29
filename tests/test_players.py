"""compiler-free GBA carts match the old compiler path, including playback."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image
import pytest

from romrot import factory, gbatiles, gbavideo, players
from scripts.build_gba_players import compile_player


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("source", ["player.c", "tiles.c"])
def test_players_reproduce_original_compiler_bytes(source):
    assert players.gba_player(source) == compile_player(source)


@pytest.mark.parametrize("mode", [4, 5])
def test_video_carts_match_compiler_with_no_runtime_subprocess(mode, monkeypatch):
    compiled = compile_player("player.c")
    w, h = gbavideo.MODES[mode]
    pixels = np.random.RandomState(9).randint(0, 256, (h, w, 3)).astype(np.uint8)
    blob = gbavideo.encode_frame(pixels, mode)
    for count, vblanks in ((1, 1), (3, 4), (7, 60)):
        with monkeypatch.context() as patch:
            patch.setattr(gbavideo, "build_player", lambda: compiled)
            expected = gbavideo.build_rom([blob] * count, mode, vblanks, "PARITY TEST")
        with monkeypatch.context() as patch:
            patch.setenv("PATH", "/usr/bin:/bin")
            patch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))
            assert gbavideo.build_rom([blob] * count, mode, vblanks, "PARITY TEST") == expected


def test_tile_carts_match_compiler_with_no_runtime_subprocess(monkeypatch):
    compiled = compile_player("tiles.c")
    blobs = [bytes(gbatiles.SCREEN_SIZE)] * 3
    with monkeypatch.context() as patch:
        patch.setattr(gbatiles, "build_player", lambda source: compiled)
        expected = gbatiles.build_rom(blobs, 30, "TILE PARITY")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))
    assert gbatiles.build_rom(blobs, 30, "TILE PARITY") == expected


def frozen_assets(tmp_path, monkeypatch):
    root = tmp_path / "Moved App.app" / "Contents" / "Resources"
    assets = root / "roms" / "players" / "gba"
    shutil.copytree(ROOT / "roms" / "players" / "gba", assets)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    return assets


def test_frozen_assets_need_neither_source_nor_compiler(tmp_path, monkeypatch):
    expected = [players.gba_player(source) for source in ("player.c", "tiles.c")]
    frozen_assets(tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))
    assert [players.gba_player(source) for source in ("player.c", "tiles.c")] == expected


@pytest.mark.parametrize("damage", ["missing", "bytes", "manifest", "schema"])
def test_frozen_damage_fails_without_fallback(tmp_path, monkeypatch, damage):
    assets = frozen_assets(tmp_path, monkeypatch)
    if damage == "missing":
        (assets / "video.bin").unlink()
    elif damage == "bytes":
        binary = bytearray((assets / "video.bin").read_bytes())
        binary[-1] ^= 1
        (assets / "video.bin").write_bytes(binary)
    elif damage == "manifest":
        (assets / "manifest.json").write_text("not json")
    else:
        manifest = json.loads((assets / "manifest.json").read_text())
        manifest["schema"] = 99
        (assets / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("compiler fallback called"))
    with pytest.raises(RuntimeError, match="Reinstall the complete app"):
        players.gba_player()


def test_source_change_requires_explicit_rebuild(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "roms" / "players", tmp_path / "roms" / "players")
    shutil.copytree(ROOT / "romrot" / "gba", tmp_path / "romrot" / "gba")
    (tmp_path / "romrot" / "gba" / "player.c").write_text("changed source")
    monkeypatch.setattr(players, "resource_root", lambda: tmp_path)
    with pytest.raises(RuntimeError, match="build_gba_players.py --write"):
        players.gba_player()


def test_unknown_player_is_rejected():
    with pytest.raises(ValueError, match="unknown GBA player"):
        players.gba_player("../other.c")


def test_factory_picture_and_video_without_arm_tools(tmp_path, monkeypatch):
    # ffmpeg is still a separately tracked packaging dependency. Expose only it,
    # not Homebrew's compiler directory, to the real Workbench conversion path.
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "existing media tests require ffmpeg"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (binaries / "ffmpeg").symlink_to(ffmpeg)
    monkeypatch.setenv("PATH", str(binaries) + ":/usr/bin:/bin")
    assert shutil.which("arm-none-eabi-gcc") is None
    yy, xx = np.mgrid[:160, :240]
    rgb = np.stack([xx % 256, yy % 256, (xx ^ yy) % 256], -1).astype(np.uint8)
    picture = tmp_path / "picture.png"
    Image.fromarray(rgb).save(picture)
    video = tmp_path / "video.mp4"
    factory._still_to_video(picture, video, 0.25)
    for source in (picture, video):
        cart, _ = factory.make_rom(source, "gba", tmp_path / source.stem, seconds=0.25)
        meta = json.loads(Path(str(cart) + ".map.json").read_text())
        assert meta["frames"] > 0
        assert cart.read_bytes()[0xAC:0xB0] == b"RVID"
        # Real mGBA rendering; existing playback tests cover sequence/timing.
        code = """
import hashlib, json, sys
from romrot.emu import Emu
frame = Emu(sys.argv[1]).run(30)[-1]
print(json.dumps({'sha256': hashlib.sha256(frame.tobytes()).hexdigest(), 'std': float(frame.std())}))
"""
        result = subprocess.run([sys.executable, "-c", code, str(cart)], check=True,
                                capture_output=True, text=True, timeout=30)
        report = json.loads(result.stdout.strip().splitlines()[-1])
        assert report["std"] > 0  # reject a blank frame; no artistic quality claim
