"""GBC cartridge parity against fresh RGBDS, without runtime tools."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image
import pytest

from romrot import factory, gbcplayers, gbctiles, gbvideo
from romrot.formats import gb_header_problems
from scripts.build_gbc_players import compile_tiles, compile_video

ROOT = Path(__file__).resolve().parent.parent


def no_tools(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))


@pytest.mark.parametrize("rows", range(1, 19))
def test_complete_video_carts_match_compilation(rows, monkeypatch):
    fsz = gbvideo.frame_size(rows)
    per_bank = gbvideo.BANK // fsz
    minimum = next(v for v in range(1, 5) if gbvideo.schedule(rows, v))
    # One frame, exact bank fill, spill, both count bytes, variable schedule/map
    # pointer including its high byte, full-height and letterboxed pictures.
    for count, delay in ((1, minimum), (per_bank, 4), (per_bank + 1, 6), (255, 256), (256, 60)):
        blobs = [bytes([i % 256]) * fsz for i in range(count)]
        compiled = compile_video(count, rows, delay, "PARITY VIDEO")[0]
        with monkeypatch.context() as patch:
            patch.setattr(gbvideo, "video_player", lambda *a: compiled)
            expected = gbvideo.build_rom(blobs, rows, delay, "PARITY VIDEO")
        with monkeypatch.context() as patch:
            no_tools(patch)
            actual = gbvideo.build_rom(blobs, rows, delay, "PARITY VIDEO")
        assert actual == expected
        assert gb_header_problems(actual[0]) == []


@pytest.mark.parametrize("count", [1, 2, 3, 7, 16, 127, 128, 199, 200])
def test_complete_tile_carts_match_compilation(count, monkeypatch):
    blobs = [bytes([i % 256]) * gbctiles.SSZ for i in range(count)]
    for delay in (-1, 0, 8, 255, 256, 65535, 65536):
        compiled = compile_tiles(count, delay, "PARITY TILE")
        with monkeypatch.context() as patch:
            patch.setattr(gbctiles, "tile_player", lambda *a: compiled)
            expected = gbctiles.build_rom(blobs, delay, "PARITY TILE")
        with monkeypatch.context() as patch:
            no_tools(patch)
            actual = gbctiles.build_rom(blobs, delay, "PARITY TILE")
        assert actual == expected
        assert gb_header_problems(actual) == []


@pytest.mark.parametrize("title", ["", "aBc-123", "LONG TITLE THAT GETS CUT", "ééééééééééé"])
def test_title_matches_rgbfix(title, monkeypatch):
    compiled = compile_tiles(1, 8, title)
    with monkeypatch.context() as patch:
        patch.setattr(gbctiles, "tile_player", lambda *a: compiled)
        expected = gbctiles.build_rom([bytes(gbctiles.SSZ)], 8, title)
    no_tools(monkeypatch)
    assert gbctiles.build_rom([bytes(gbctiles.SSZ)], 8, title) == expected


@pytest.mark.parametrize("rows", [1, 18])
def test_video_capacity_and_large_schedule(rows, monkeypatch):
    fsz = gbvideo.frame_size(rows)
    count = (gbvideo.MAX_BANKS - 1) * (gbvideo.BANK // fsz)
    blobs = [bytes(fsz)] * count
    compiled = compile_video(count, rows, 13000)[0]
    with monkeypatch.context() as patch:
        patch.setattr(gbvideo, "video_player", lambda *a: compiled)
        expected = gbvideo.build_rom(blobs, rows, 13000)
    no_tools(monkeypatch)
    assert gbvideo.build_rom(blobs, rows, 13000) == expected
    with pytest.raises(ValueError, match="MBC5 holds"):
        gbvideo.build_rom(blobs + [bytes(fsz)], rows, 4)
    with pytest.raises(ValueError, match="exceeds the player bank"):
        gbvideo.build_rom([bytes(fsz)], rows, 14000)


def frozen_assets(tmp_path, monkeypatch):
    root = tmp_path / "Moved App.app" / "Contents" / "Resources"
    assets = root / "roms" / "players" / "gbc"
    shutil.copytree(ROOT / "roms" / "players" / "gbc", assets)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    monkeypatch.chdir(tmp_path)
    no_tools(monkeypatch)
    return assets


def carts():
    return [gbctiles.build_rom([bytes(gbctiles.SSZ)] * n, 256) for n in (1, 3)] + [
        gbvideo.build_rom([bytes(gbvideo.frame_size(18))] * 3, 18, 4)[0]]


def test_frozen_assets_work_without_source_or_compilers(tmp_path, monkeypatch):
    expected = carts()
    frozen_assets(tmp_path, monkeypatch)
    assert carts() == expected


@pytest.mark.parametrize("damage", ["missing", "bytes", "manifest", "schema", "offset", "patch", "data", "field"])
def test_bad_assets_refuse_without_compiler_fallback(tmp_path, monkeypatch, damage):
    assets = frozen_assets(tmp_path, monkeypatch)
    if damage == "missing":
        (assets / "players.bin.zlib").unlink()
    elif damage == "bytes":
        (assets / "players.bin.zlib").write_bytes(b"broken")
    elif damage == "manifest":
        (assets / "manifest.json").write_text("not JSON")
    else:
        path = assets / "manifest.json"
        manifest = json.loads(path.read_text())
        entry = manifest["players"]["video"]
        if damage == "schema":
            manifest["schema"] = 99
        elif damage == "offset":
            entry["offset"] = -gbvideo.BANK
        elif damage == "patch":
            entry["patches"]["count"][0]["offset"] = gbvideo.BANK
        elif damage == "data":
            entry["data_at"] = -1
        else:
            del entry["patches"]["map_at"]
        path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="Reinstall the complete app"):
        gbvideo.build_rom([bytes(gbvideo.frame_size(18))], 18, 4)


def test_stale_assembly_requires_rebuild(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "roms" / "players" / "gbc", tmp_path / "roms" / "players" / "gbc")
    shutil.copytree(ROOT / "romrot" / "gb", tmp_path / "romrot" / "gb")
    (tmp_path / "romrot" / "gb" / "tiles.asm").write_text("changed source")
    monkeypatch.setattr(gbcplayers, "resource_root", lambda: tmp_path)
    no_tools(monkeypatch)
    with pytest.raises(RuntimeError, match="build_gbc_players.py --write"):
        gbctiles.build_rom([bytes(gbctiles.SSZ)], 8)


def test_impossible_schedule_fails_without_tools(monkeypatch):
    no_tools(monkeypatch)
    with pytest.raises(ValueError, match="schedule does not fit"):
        gbvideo.build_rom([bytes(gbvideo.frame_size(18))], 18, 1)


def test_factory_picture_and_video_without_rgbds(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "ffmpeg").symlink_to(ffmpeg)
    monkeypatch.setenv("PATH", str(tools) + ":/usr/bin:/bin")
    assert all(shutil.which(name) is None for name in ("rgbasm", "rgblink", "rgbfix"))
    run = subprocess.run

    def ffmpeg_only(args, *a, **kw):
        assert Path(args[0]).name == "ffmpeg", args
        return run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", ffmpeg_only)
    # Existing selected artwork, decoded to a temporary input; originals untouched.
    starter = (ROOT / "roms" / "starters" / "favourites.gbc").read_bytes()
    at = gbctiles.screen_offset(0)
    picture = tmp_path / "picture.png"
    Image.fromarray(gbctiles.decode_screen(starter[at:at + gbctiles.SSZ])).save(picture)
    for source in (picture, tmp_path / "input.mp4"):
        if source.suffix == ".mp4":
            factory._still_to_video(picture, source, 0.25)
        cart, _ = factory.make_rom(source, "gbc", tmp_path / source.stem, seconds=0.25)
        assert gb_header_problems(cart.read_bytes()) == []
        assert Path(str(cart) + ".map.json").is_file()
