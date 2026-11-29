"""presets, hunts, gallery  for the Mega Drive, PlayStation and synesthesia carts."""
import json
import sys
from pathlib import Path

import pytest

from romrot import batch as BT
from romrot import gallery as G
from romrot import hunt as H
from romrot import presets as PR

ROOT = Path(__file__).resolve().parent.parent
STARTERS = ROOT / "roms" / "starters"
CARTS = {"md": STARTERS / "round1-md.gen", "psx": STARTERS / "round1-psx.exe", "syn": STARTERS / "round1-syn.gba"}


def test_kind_of_tells_the_new_carts_apart():
    assert {k: H.kind_of(v) for k, v in CARTS.items()} == {"md": "md", "psx": "psx", "syn": "syn"}
    assert H.kind_of(STARTERS / "favourites.gba") == "gba"  # an ordinary GBA cart stays gba
    assert H.kind_of(Path("x.md")) == "md" and H.kind_of(Path("x.bin")) == "raw"


def test_console_tables_are_appended_not_reordered():
    assert PR.CONSOLES[:3] == ("nes", "gbc", "gba") and PR.CONSOLES[3:] == ("md", "psx", "syn")
    assert BT.CONSOLES == ("nes", "gbc", "gba")  # the default factory rotation (old seeds) is unchanged
    assert BT.ALL_CONSOLES == BT.CONSOLES + ("md", "psx", "syn")


@pytest.mark.parametrize("kind,named", [("md", {"tiles", "map", "palette", "hscroll"}), ("psx", {"verts", "faces", "texture"}),
                                        ("syn", {"samples", "palette"})])
def test_hunt_zones_are_the_named_regions(kind, named):
    rom = CARTS[kind]
    zones = H.static_zones(rom.read_bytes(), kind, rom)
    assert named <= set(zones)
    assert all(lo < hi <= rom.stat().st_size for lo, hi in zones.values())


@pytest.mark.parametrize("kind", ["md", "psx", "syn"])
def test_each_new_cart_has_6_to_10_named_presets(kind):
    got = [x for _, x in PR.all_presets() if x["console"] == kind]
    assert 6 <= len(got) <= 10
    for x in got:
        assert x["name"] and x["description"] and x["look"] in PR.LOOKS
        assert PR.rom_path(x).exists() and PR.rom_path(x).parent == STARTERS
        assert PR.find(x["name"], [(None, y) for y in got])["slug"] == x["slug"]


def test_a_new_cart_preset_replays_identically():
    x = PR.load("hot-brick")
    assert PR.render(x)["identical"]


def test_preset_reaims_on_another_md_cart_by_region(tmp_path):
    from romrot import ways
    src = ROOT / "roms" / "thirdparty"  # any picture works: make a tiny cart from a generated one
    from PIL import Image
    im = tmp_path / "a.png"
    Image.effect_noise((64, 64), 40).convert("RGB").save(im)
    rom = tmp_path / "other.gen"
    ways.make([im], rom, console="md", way="md-picture")
    x = PR.load("plum-wash")
    layers = PR.static_layers(x, rom.read_bytes(), "md", rom)
    zones = H.region_zones(rom, "md")
    assert layers and all((L["start"], L["end"]) == zones[L["zone_name"]] for L in layers)


def test_aim_preset_puts_damage_on_the_named_region():
    pre = PR.load("blue-scribble")  # live-only look: gets one seeded static layer on the region
    aimed = BT.aim_preset(pre, CARTS["md"], "palette", 5)
    zones = H.region_zones(CARTS["md"], "md")
    assert [(L["start"], L["end"], L["zone_name"]) for L in aimed["recipe"]["static"]][-1] == (*zones["palette"], "palette")
    with pytest.raises(ValueError):
        BT.aim_preset(pre, CARTS["md"], "samples", 5)


def test_gallery_layers_land_in_regions():
    import random
    for kind in ("md", "psx", "syn"):
        zones = H.region_zones(CARTS[kind], kind)
        for i in range(6):
            for L in G.make_layers(CARTS[kind].read_bytes(), kind, random.Random(i), i, rom=CARTS[kind]):
                assert any((L["start"] >= lo and L["end"] <= hi) for lo, hi in zones.values())
        L = G.ladder_layer(CARTS[kind].read_bytes(), kind, "nightmare", 10, rom=CARTS[kind])
        assert (L["start"], L["end"]) == zones[G.LADDER_REGION[kind]]


def test_a_piece_per_new_cart_keeps_its_story_and_syn_keeps_its_sound(tmp_path):
    from PIL import Image
    im = tmp_path / "s.png"
    Image.effect_noise((96, 96), 60).convert("RGB").save(im)
    for console, preset in (("md", "hot-brick"), ("syn", "dust-lines"), ("psx", "ghost-square")):
        res = BT.make_piece([im], console, 4, tmp_path / ("p-" + console), preset=preset, size=(240, 300), region=None)
        assert res["console"] == console and res["presets_tried"][0] == preset  # a blank frame may fall through to another preset
        assert (tmp_path / ("p-" + console + ".png")).exists() and (tmp_path / ("p-%s.recipe.json" % console)).exists()
        assert bool(res["sound"]) == (console == "syn")
        if console == "syn":
            assert (tmp_path / res["sound"]).stat().st_size > 10000


def test_region_piece_is_seeded_and_recorded(tmp_path):
    from PIL import Image
    im = tmp_path / "s.png"
    Image.effect_noise((96, 96), 60).convert("RGB").save(im)
    a = BT.make_piece([im], "md", 9, tmp_path / "a", size=(240, 300), region="palette")
    b = BT.make_piece([im], "md", 9, tmp_path / "b", size=(240, 300), region="palette")
    assert a["region"] == "palette" and a["output_sha1"] == b["output_sha1"]
    with pytest.raises(ValueError):
        BT.make_piece([im], "nes", 1, tmp_path / "c", region="tiles")



def test_bench_lists_presets_on_a_mega_drive_cart(tmp_path):
    from romrot.bench import Bench
    b = Bench(str(CARTS["md"]), seed=1, stash_dir=str(tmp_path / "st"))
    assert b.console == "md" and len(b.presets) >= 3
    b.lv.close()
