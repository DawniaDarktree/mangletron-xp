""" ONE BYTE WONDERS."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from romrot import onebyte as OB
from romrot.corrupt import replay, sha1

ROOT = Path(__file__).resolve().parent.parent
ACID = ROOT / "roms" / "thirdparty" / "cgb-acid2.gbc"


def nes_cart(tmp):
    from romrot.nesart import make_art_rom
    y, x = np.mgrid[0:240, 0:256]
    a = np.stack([x % 256, (y * 2) % 256, ((x + y) // 2) % 256], -1).astype(np.uint8)
    a[60:180, 80:176] = [250, 220, 40]
    Image.fromarray(a).save(tmp / "a.png")
    make_art_rom([str(tmp / "a.png")], str(tmp / "art.nes"), "none", 4.0)
    return tmp / "art.nes"


def test_plan_is_seeded_single_edits_inside_zones(tmp_path):
    rom = nes_cart(tmp_path)
    data = rom.read_bytes()
    zones = OB.zones_for(rom, data)
    assert [z[0] for z in zones] == ["tiles", "nametable", "attributes", "palette", "code"]
    a, b, c = OB.plan(data, zones, 80, 3), OB.plan(data, zones, 80, 3), OB.plan(data, zones, 80, 4)
    assert a == b and a != c
    for e in a:
        lo, hi = [(l, h) for n, l, h in zones if n == e["zone"]][0]
        assert lo <= e["addr"] < hi and e["old"] == data[e["addr"]] != e["new"]
        if e["how"].startswith("bit"):
            assert bin(e["old"] ^ e["new"]).count("1") == 1
        out, layer = OB.apply_edit(data, e)
        assert sum(x != y for x, y in zip(out, data)) == 1 and len(layer["units"]) == 1
    # tile bytes are drawn from tiles the nametable actually shows
    nt = set(data[zones[1][1]:zones[1][2]])
    assert all((e["addr"] - zones[0][1]) // 16 in nt for e in a if e["zone"] == "tiles")


def test_padding_is_skipped():
    data = bytes(100) + bytes(range(1, 40)) + b"\xff" * 50
    live = OB.live_bytes(data, 0, len(data))
    assert live.min() >= 100 and live.max() < 139


def test_gb_edit_keeps_header_checksum_valid():
    from romrot.formats import gb_header_problems
    data = ACID.read_bytes()
    e = OB.plan(data, OB.zones_for(ACID, data), 10, 1)[0]
    out, _ = OB.apply_edit(data, e)
    assert not gb_header_problems(out)


def test_same_look_and_distinct_pick():
    m = np.zeros((15, 16), bool)
    m[:5] = True
    a, b = (m, np.array([10.0, 10, 10])), (m.copy(), np.array([12.0, 11, 10]))
    c = (m, np.array([200.0, 10, 10]))
    m2 = np.zeros_like(m)
    m2[10:] = True
    d = (m2, np.array([10.0, 10, 10]))
    assert OB.same_look(a, b) and not OB.same_look(a, c) and not OB.same_look(a, d)
    E = lambda addr, zone="tiles": {"addr": addr, "new": 1, "zone": zone}
    kept = OB.pick_distinct([(0.5, E(1), a), (0.4, E(2), b), (0.3, E(3), c), (0.2, E(4), d)], 10)
    assert [k[1]["addr"] for k in kept] == [1, 3, 4]
    # one zone may not take the whole sheet while others have finds
    many = [(1.0 - i / 100.0, E(i, "palette"), (m, np.array([i * 20.0, 0, 0]))) for i in range(10)]
    many.append((0.01, E(99, "map"), d))
    assert "map" in [k[1]["zone"] for k in OB.pick_distinct(many, 4)]


def test_hunt_finds_replayable_distinct_looks(tmp_path):
    out = tmp_path / "ob"
    p = subprocess.run([sys.executable, "-m", "romrot", "onebyte", str(ACID), "--out", str(out), "--top", "6",
                        "--budget", "40", "--seed", "2", "--gallery", "--jobs", "4"],
                       cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    assert p.returncode == 0, p.stderr
    m = json.loads((out / "onebyte.json").read_text())
    assert m["tried"] >= 30 and 1 <= m["kept"] <= 6
    assert (out / "sheet.png").exists() and (out / "gallery.html").exists()
    for f in m["finds"]:
        rp = out / "finds" / (f["name"] + ".recipe.json")
        res, ok = replay(str(rp), tmp_path / "r.gbc", str(ACID))
        assert ok and sha1(res) == f["output_sha1"]
        assert (out / "finds" / (f["name"] + ".gif")).exists()
    # deterministic per seed
    out2 = tmp_path / "ob2"
    OB.onebyte(ACID, out2, top=6, seed=2, budget=40, jobs=2)
    m2 = json.loads((out2 / "onebyte.json").read_text())
    assert [f["output_sha1"] for f in m2["finds"]] == [f["output_sha1"] for f in m["finds"]]
