"""named parts everywhere: converters write `regions`, `live --region`, the Workbench PART selector, derived parts."""
import json
import shutil
from pathlib import Path

from romrot import hood
from romrot.bench import Bench, layout
from romrot.controls import HashSink, replay
from romrot.live import Live

ROOT = Path(__file__).resolve().parent.parent
TP = ROOT / "roms" / "thirdparty"
NES = TP / "nrom-template.nes"


def test_third_party_roms_always_have_parts():
    for name, want in (("nrom-template.nes", {"prg", "chr"}), ("dmg-acid2.gb", {"bank0", "banked"}),
                       ("cgb-acid2.gbc", {"bank0", "banked"})):
        r = hood.regions(TP / name)
        assert want <= set(r), name
        assert all(v["what"] and v["ranges"][0][0] < v["ranges"][0][1] for v in r.values())


def test_mega_drive_and_other_formats_derive_parts(tmp_path):
    md = tmp_path / "x.gen"
    md.write_bytes(bytes(0x100) + b"SEGA MEGA DRIVE " + bytes(0x1F0))
    assert {"vectors", "header", "body"} <= set(hood.regions(md))
    ps = tmp_path / "x.exe"
    ps.write_bytes(b"PS-X EXE" + bytes(0x800))
    assert {"header", "body"} <= set(hood.regions(ps))


def test_with_regions_keeps_old_keys_and_covers_video():
    gba = {"mode": 4, "frame_size": 1000, "frame_offsets": [100, 1100], "palette_bytes": 512}
    r = hood.with_regions(gba)
    assert r["frame_size"] == 1000 and r["frame_offsets"] == [100, 1100]
    assert r["regions"]["palette"]["ranges"] == [[100, 612], [1100, 1612]]
    assert r["regions"]["pixels"]["ranges"] == [[612, 1100], [1612, 2100]]
    assert "frames" in r["regions"]
    gb = {"rows": 18, "frames_per_bank": 3, "frame_size": 2000, "frame_offsets": [0x4000]}
    g = hood.with_regions(gb)["regions"]
    assert set(g) == {"frames", "palette", "attr", "tiles"} and g["attr"]["ranges"][0] == [0x4000 + 64, 0x4000 + 64 + 32 * 18]


def test_starters_maps_read(tmp_path):
    for f in ("favourites.nes", "favourites.gbc", "favourites.gba"):
        assert hood.regions(ROOT / "roms" / "starters" / f)


def test_live_region_resolves_to_rom_range_and_replays(tmp_path):
    lv = Live(str(NES), seed=2, region="chr", intensity=6, every=1)
    lo, hi = hood.regions(NES)["chr"]["ranges"][0]
    assert lv.s["region"] == "chr" and lv.s["domain"] in ("rom", "prg", "chr", "bank0", "banked")
    lv.start()
    for _ in range(6):
        lv.frame()
    assert lv.log and all(b["region"] == "chr" for b in lv.log)
    for b in lv.log:
        for u in b["units"]:
            assert lo <= u["addr"] < hi
    lv.close()


def test_live_region_unknown_is_an_error():
    try:
        Live(str(NES), region="nope")
    except ValueError as e:
        assert "no part" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_region_all_means_whole_domain():
    lv = Live(str(NES), region="all")
    assert lv.s["region"] is None
    lv.close()


def test_bench_part_selector_picks_a_part_and_replays(tmp_path):
    b = Bench(str(NES), seed=3, stash_dir=str(tmp_path / "st"), harvest_dir=str(tmp_path / "h"))
    assert list(b.parts())[:2] == ["header", "prg"]
    msg = b.act("region", 1)  # all -> header
    assert "HEADER" in msg
    b.act("region", 1)
    b.act("region", 1)  # chr
    assert b.lv.s["region"] == "chr"
    h = HashSink()
    for t in range(40):
        if t == 5:
            b.act("blast")
        h.write(b.frame())
    log = list(b.bus.log)
    assert any(e["name"] == "region" and e["value"] == "chr" for e in log)
    b.close()
    h2 = HashSink()
    replay(str(NES), log, 40, [h2], seed=3).close()
    assert h2.each == h.each
    b = Bench(str(NES), seed=3, stash_dir=str(tmp_path / "st"), harvest_dir=str(tmp_path / "h"))
    b.act("region", -1)  # wraps from all to the last part
    b.act("region", 1)
    assert b.lv.s["region"] is None
    b.close()


def test_part_widgets_exist_in_layout():
    ws = layout()
    assert {"region", "region-", "region+"} <= set(ws)
