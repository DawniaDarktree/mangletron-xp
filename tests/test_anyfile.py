"""any file in: raw bytes as tiles, samples, texture or corners; the source is never touched."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from romrot import anyfile, ways


def blob(tmp_path, n=40000, seed=1):
    p = tmp_path / "thing.pdf"
    p.write_bytes(np.random.RandomState(seed).randint(0, 256, n, dtype=np.uint8).tobytes())
    return p


def test_skip_stride_and_corners_read_bytes_literally(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(bytes(range(256)) * 4)
    assert anyfile.read_bytes(p, skip=10)[0] == 10
    assert list(anyfile.read_bytes(p, 0, 4)[:3]) == [0, 4, 8]
    obj, n = anyfile.corners_obj(p, skip=0, stride=6)
    assert n == 170 and obj.count("f ") == n - 2
    tex = anyfile.texture_picture(p)
    assert tex.shape == (256, 256, 3) and tex[0, 0, 0] == 0 and tex[0, 1, 0] == (2 & 31) << 3


def test_tile_pages_use_the_whole_file_in_screens(tmp_path):
    pages = anyfile.tile_pages(blob(tmp_path, 240 * 160 * 2 + 5), width=240)
    assert len(pages) == 3 and pages[0].shape == (160, 240, 3)
    with pytest.raises(ValueError):
        anyfile.tile_pages(blob(tmp_path, 10), skip=50)


@pytest.mark.parametrize("way,ext", [("any-tiles", "gba"), ("any-sound", "gba"), ("any-texture", "exe"), ("any-corners", "exe")])
def test_every_way_builds_and_leaves_source_alone(tmp_path, way, ext):
    src = blob(tmp_path)
    before = hashlib.sha1(src.read_bytes()).hexdigest()
    out, used, _ = ways.make([src], tmp_path / ("o." + ext), way=way, seconds=2)
    assert used == way and out.stat().st_size > 1000
    assert hashlib.sha1(src.read_bytes()).hexdigest() == before
    assert json.loads(Path(str(out) + ".map.json").read_text())


def test_unknown_type_offers_the_any_ways_but_known_types_do_not(tmp_path):
    with pytest.raises(ValueError, match="any-tiles"):
        ways.make([blob(tmp_path)], tmp_path / "o.gba")
    lines = "\n".join(ways.listing())
    assert "any-corners" in lines
    assert all(w[0].startswith("any-") for w in ways.fitting("any"))
    assert ways.choose("picture")[0] not in {w[0] for w in ways.fitting("any")}


def test_any_way_needs_one_file(tmp_path):
    with pytest.raises(ValueError):
        ways.make([blob(tmp_path), blob(tmp_path)], tmp_path / "o.gba", way="any-tiles")
