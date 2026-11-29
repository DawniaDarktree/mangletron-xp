"""compiler-free NES conversion preserves every original player layout."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from PIL import Image

from romrot import factory, nesart, players
from scripts.build_nes_players import compile_player


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("count", range(1, 46))
def test_complete_carts_match_original_compiler(count, monkeypatch):
    # All bank/table transitions, both conditional assembly branches, and both
    # timer bytes. Include the assembly's original negative/overflow behavior.
    screens = [dict(source="screen-%d" % i, chr=bytes([i]) * 4096,
                    nametable=bytes([i + 1]) * 960, attributes=bytes([i + 2]) * 64,
                    palette=bytes([i + 3]) * 16) for i in range(count)]
    for delay in (-1, 0, 1, 240, 255, 256, 65535, 65536):
        compiled = compile_player(count, delay)
        with monkeypatch.context() as patch:
            patch.setattr(nesart, "nes_player", lambda n, d: compiled)
            expected = nesart.build_rom(screens, delay)
        with monkeypatch.context() as patch:
            patch.setenv("PATH", "/usr/bin:/bin")
            patch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))
            assert nesart.build_rom(screens, delay) == expected


def frozen_assets(tmp_path, monkeypatch):
    root = tmp_path / "Moved App.app" / "Contents" / "Resources"
    assets = root / "roms" / "players" / "nes"
    shutil.copytree(ROOT / "roms" / "players" / "nes", assets)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("runtime compiler called"))
    return assets


def test_frozen_players_work_without_sources_or_compiler(tmp_path, monkeypatch):
    expected = [players.nes_player(n, d) for n, d in ((1, 240), (4, 0), (45, 65535))]
    frozen_assets(tmp_path, monkeypatch)
    assert [players.nes_player(n, d) for n, d in ((1, 240), (4, 0), (45, 65535))] == expected


@pytest.mark.parametrize("damage", ["missing", "bytes", "manifest", "schema", "offset", "patch"])
def test_damaged_assets_fail_without_fallback(tmp_path, monkeypatch, damage):
    assets = frozen_assets(tmp_path, monkeypatch)
    if damage == "missing":
        (assets / "slideshow.bin.zlib").unlink()
    elif damage == "bytes":
        (assets / "slideshow.bin.zlib").write_bytes(b"broken")
    elif damage == "manifest":
        (assets / "manifest.json").write_text("not json")
    else:
        path = assets / "manifest.json"
        manifest = json.loads(path.read_text())
        if damage == "schema":
            manifest["schema"] = 99
        elif damage == "offset":
            manifest["players"]["4-timed"]["offset"] = -16384
        else:
            manifest["players"]["4-timed"]["delay_offsets"] = [16384, 12]
        path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="Reinstall the complete app"):
        players.nes_player(4)


def test_source_change_requires_explicit_rebuild(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "roms" / "players" / "nes", tmp_path / "roms" / "players" / "nes")
    shutil.copytree(ROOT / "romrot" / "nes", tmp_path / "romrot" / "nes")
    (tmp_path / "romrot" / "nes" / "slideshow.s").write_text("changed assembly")
    monkeypatch.setattr(players, "resource_root", lambda: tmp_path)
    with pytest.raises(RuntimeError, match="build_nes_players.py --write"):
        players.nes_player(1)


@pytest.mark.parametrize("count", [0, 46])
def test_invalid_image_count(count):
    with pytest.raises(ValueError, match="1 to 45"):
        nesart.build_rom([{}] * count)


def test_factory_picture_drop_without_any_external_tools(tmp_path, monkeypatch):
    # Reconstruct an existing starter screen, so this follows Dawnia's actual
    # art-cart pipeline. Original artwork and starter cart remain read-only.
    rom = ROOT / "roms" / "starters" / "favourites.nes"
    data = rom.read_bytes()
    layout = json.loads(Path(str(rom) + ".map.json").read_text())["images"][0]
    parts = {name: data[slice(*layout[name])] for name in ("tiles", "nametable", "attributes", "palette")}
    picture = tmp_path / "picture.png"
    Image.fromarray(nesart.render(parts["tiles"], parts["nametable"], parts["attributes"], parts["palette"])).save(picture)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert shutil.which("ca65") is None and shutil.which("ld65") is None
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("external tool called"))
    cart, note = factory.make_rom(picture, "nes", tmp_path / "factory")
    assert note == "1 stills on the cart"
    assert cart.read_bytes()[:8] == b"NES\x1a\x02\x00\x21\x00"
    assert Path(str(cart) + ".map.json").is_file()
