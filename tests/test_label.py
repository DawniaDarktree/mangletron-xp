""" CART LABEL MAKER."""
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from romrot import label as L
from romrot.formats import gb_header_problems, gba_complement

ROOT = Path(__file__).resolve().parent.parent
ROMS = ROOT / "roms"


def piece(tmp, name, rom=None, seed=5):
    rng = np.random.RandomState(1)
    Image.fromarray(np.kron(rng.randint(0, 255, (10, 8, 3)), np.ones((30, 30, 1))).astype(np.uint8)).save(tmp / (name + ".png"))
    (tmp / (name + ".recipe.json")).write_text(json.dumps({"seed": seed, "console": "nes"}))
    if rom:
        shutil.copy(rom, tmp / (name + Path(rom).suffix))
    return tmp / name


def test_titles_are_seeded_and_fit():
    assert L.make_title(3) == L.make_title(3)
    assert len({L.make_title(s) for s in range(20)}) > 12
    for s in range(50):
        t = L.make_title(s)
        assert t == L.clean_title(t) and len(t) <= 24
        assert len(L.fit_title(t, 11)) <= 11
    assert L.fit_title("the haunted picnic!", 15) == "HAUNTED PICNIC"
    assert L.fit_title("Haunted Picnic of Moths", 11) == "HAUNTEDPICN"


def test_cgb_cart_title_keeps_cgb_flag_and_checksums(tmp_path):
    src = ROMS / "thirdparty" / "cgb-acid2.gbc"
    p = piece(tmp_path, "a", src)
    r = L.label(p, title="Velvet Heart XL")
    new = (tmp_path / "a.gbc").read_bytes()
    old = src.read_bytes()
    assert gb_header_problems(new) == [] and r["cart"]["header_problems"] == []
    assert new[0x134:0x13F] == b"VELVETHEART" and new[0x13F:0x144] == old[0x13F:0x144]
    assert L.read_title(new) == "VELVETHEART"
    diff = [i for i in range(len(new)) if new[i] != old[i]]
    assert all(0x134 <= i < 0x13F or i in (0x14D, 0x14E, 0x14F) for i in diff)


def test_dmg_cart_gets_15_characters(tmp_path):
    src = ROMS / "hello" / "gb" / "hello.gb"
    p = piece(tmp_path, "b", src)
    L.label(p, title="Feral Static Dogs")
    new = (tmp_path / "b.gb").read_bytes()
    assert gb_header_problems(new) == []
    assert new[0x134:0x143] == b"FERALSTATICDOGS" and new[0x143] == src.read_bytes()[0x143]


def test_gba_title_and_complement(tmp_path):
    src = ROMS / "hello" / "gba" / "hello.gba"
    p = piece(tmp_path, "c", src)
    r = L.label(p, seed=9)
    new = (tmp_path / "c.gba").read_bytes()
    assert new[0xBD] == gba_complement(new) and r["cart"]["complement_ok"]
    assert new[0xA0:0xAC].rstrip(b"\0").decode() == L.fit_title(r["title"], 12)


def test_nes_title_in_file_name_and_sidecar_pictures_deterministic(tmp_path):
    p = piece(tmp_path, "d", ROMS / "hello" / "nes" / "hello.nes")
    r = L.label(p, seed=4)
    slug = r["title"].replace(" ", "-")
    cart = tmp_path / ("d.%s.nes" % slug)
    assert cart.read_bytes() == (ROMS / "hello" / "nes" / "hello.nes").read_bytes()
    side = json.loads((tmp_path / "d.label.json").read_text())
    assert side["title"] == r["title"] and side["cart"]["file"] == cart.name
    assert Image.open(tmp_path / "d.label.png").size == (600, 480)
    assert Image.open(tmp_path / "d.box.png").size == (600, 840)
    assert Image.open(tmp_path / "d.sticker.png").size == (240, 192)
    first = [(tmp_path / ("d.%s.png" % k)).read_bytes() for k in ("label", "box", "sticker")]
    L.label(p, seed=4)
    assert [(tmp_path / ("d.%s.png" % k)).read_bytes() for k in ("label", "box", "sticker")] == first
    # no cart: labels only, title from the recipe's seed
    q = piece(tmp_path, "e", None, seed=4)
    assert "cart" not in L.label(q) and L.label(q)["title"] == r["title"]
