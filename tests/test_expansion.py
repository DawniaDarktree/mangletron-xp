"""Expansion round 1: 3D -> PS1 mesh, sound <-> picture (GBA synesthesia), Mega Drive art cart, the front
door (`romrot make`), named regions + drop-in engines (hood), console sound capture."""
import json
import os
import struct
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from romrot import factory, hood, mdart, ps1mesh, synesthesia, ways
from romrot.corrupt import corrupt_ranges, make_recipe, run_layers
from romrot.formats import detect
from romrot.frames import common_size, conform
from romrot.mipsasm import A0, T0, T1, ZERO, Asm

ROOT = Path(__file__).resolve().parent.parent


def _py(code, *args, env=None):
    """Run emulator code in its own process (one core per process); returns stdout."""
    e = dict(os.environ, PYTHONPATH=str(ROOT), **(env or {}))
    r = subprocess.run([sys.executable, "-c", code, *[str(a) for a in args]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, env=e, stdin=subprocess.DEVNULL, cwd=str(ROOT), timeout=300)
    assert r.returncode == 0, r.stderr[-800:]
    return r.stdout


def _art(path, seed=1, size=(320, 240)):
    rng = np.random.RandomState(seed)
    y, x = np.mgrid[0:size[1], 0:size[0]]
    a = np.stack([(x * 255 // size[0]), (y * 255 // size[1]), ((x // 24 + y // 24) % 2) * 200], -1).astype(np.uint8)
    a[40:120, 60:200] = rng.randint(0, 255, 3)
    Image.fromarray(a).save(str(path))
    return path


def _wav(path, seconds=2.0, rate=22050):
    t = np.arange(int(rate * seconds)) / rate
    x = np.sin(2 * np.pi * (220 + 400 * t) * t) * (0.4 + 0.6 * (np.sin(2 * np.pi * 3 * t) > 0))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((x * 30000).astype("<i2").tobytes())
    return path


CUBE = """v -1 -1 -1\nv 1 -1 -1\nv 1 1 -1\nv -1 1 -1\nv -1 -1 1\nv 1 -1 1\nv 1 1 1\nv -1 1 1
vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1
f 1/1 2/2 3/3 4/4\nf 6/1 5/2 8/3 7/4\nf 5/1 1/2 4/3 8/4\nf 2/1 6/2 7/3 3/4\nf 4/1 3/2 7/3 8/4\nf -4/1 -3/2 -7/3 -8/4
"""


# ------------------------------------------------------------------ mipsasm
def test_mipsasm_labels_and_branches():
    a = Asm(0x80010000)
    a.li(T0, 0x1F801000)
    a.label("loop")
    a.lw(T1, 0x70, T0)
    a.nop()
    a.beq(T1, ZERO, "loop")
    a.nop()
    a.la(A0, "data")
    a.j("loop")
    a.nop()
    a.label("data")
    a.data(b"\x01\x02\x03")
    a.align()
    w = struct.unpack("<10I", a.assemble()[:40])
    assert w[0] == 0x3C081F80 and w[1] == 0x35081000            # lui t0 / ori t0
    assert w[2] == 0x8D090070                                    # lw t1,0x70(t0)
    assert w[4] == 0x1120FFFD                                    # beq t1,zero,-3
    assert w[6] == 0x3C048001 and w[7] == 0x34840028             # la a0,data (0x80010028)
    assert w[8] == 0x08004002                                    # j 0x80010008
    assert a.addr("data") == 0x80010028 and len(a.assemble()) == 44
    with pytest.raises(ValueError):
        b = Asm(0)
        b.j("nowhere")
        b.assemble()


# ------------------------------------------------------------------ PS1 mesh
def test_obj_loader_and_shapes(tmp_path):
    p = tmp_path / "cube.obj"
    p.write_text(CUBE)
    v, uv, f, fuv = ps1mesh.load_obj(p)
    assert v.shape == (8, 3) and len(f) == 12 and len(fuv) == 12 and uv.shape == (4, 2)
    assert f[-2] == (4, 5, 1)                                    # negative indices count from the end
    v2, f2, cuv = ps1mesh.prepare(v, uv, f, fuv)
    assert abs(np.linalg.norm(v2, axis=1).max() - 1) < 1e-9 and cuv.shape == (12, 3, 2)
    for name in ("torus", "sphere", "knot", "sheet"):
        sv, suv, sf = ps1mesh.shape(name, detail=8)
        assert len(sf) > 20 and max(max(t) for t in sf) < len(sv)
    with pytest.raises(ValueError):
        ps1mesh.shape("relief")                                  # needs a picture
    (tmp_path / "pts.obj").write_text("v 0 0 0\nv 1 0 0\n")
    with pytest.raises(ValueError):
        ps1mesh.load_obj(tmp_path / "pts.obj")


def test_decimate_brings_big_models_under_the_limit():
    v, uv, f = ps1mesh.shape("torus", detail=34)
    v2, f2, cuv = ps1mesh.prepare(v, uv, f, None, max_faces=300)
    assert 20 < len(f2) <= 300 and max(max(t) for t in f2) < len(v2)


def test_mesh_exe_layout_and_map(tmp_path):
    art = _art(tmp_path / "a.png")
    meta = ps1mesh.make_mesh(art, tmp_path / "r.exe", frames=12, detail=8, log=lambda m: None)
    exe = (tmp_path / "r.exe").read_bytes()
    assert exe[:8] == b"PS-X EXE" and len(exe) % 2048 == 0 and meta["shape"] == "relief"
    regs = hood.regions(tmp_path / "r.exe")
    assert set(regs) == {"pre", "lens", "timing", "frames", "verts", "faces", "order", "xy", "texture"}
    assert regs["frames"]["ranges"][0][1] - regs["frames"]["ranges"][0][0] == 12 * 32
    s, e = regs["faces"]["ranges"][0]
    assert (e - s) == meta["faces"] * 36 and exe[s + 3] == 0x34   # first packet: textured Gouraud triangle
    s, e = regs["order"]["ranges"][0]
    first = struct.unpack_from("<%dH" % (meta["faces"] + 1), exe, s)
    assert sorted(first[:-1]) == list(range(meta["faces"])) and first[-1] == 0xFFFF
    assert meta["ram_regions"]["verts"][0] == regs["verts"]["ranges"][0][0] - 0x800 + 0x10000


def test_mesh_runs_and_survives_heavy_packet_damage(tmp_path):
    (tmp_path / "cube.obj").write_text(CUBE)
    art = _art(tmp_path / "a.png")
    exe = tmp_path / "cube.exe"
    ps1mesh.make_mesh(tmp_path / "cube.obj", exe, texture=art, frames=24, log=lambda m: None)
    fr = ps1mesh.play(exe, 60)
    assert fr.shape[1:] == (240, 256, 3) and fr[30].std() > 10
    assert np.abs(fr[10].astype(int) - fr[40].astype(int)).mean() > 1      # it moves
    data = exe.read_bytes()
    buf = data
    for region, kw in (("faces", dict(engine="nightmare", step=4, intensity=10)), ("pre", dict(engine="nightmare", step=4, intensity=8)),
                       ("order", dict(engine="nightmare", step=2, intensity=40)), ("verts", dict(engine="nightmare", step=2, intensity=12))):
        buf, _ = corrupt_ranges(buf, hood.region_ranges(exe, region), seed=5, **kw)
    bad = tmp_path / "bad.exe"
    bad.write_bytes(bytes(buf))
    fr2 = ps1mesh.play(bad, 60)                                   # the emulator must not fall over
    assert np.abs(fr2[40].astype(int) - fr[40].astype(int)).mean() > 0.5


# ------------------------------------------------------------------ synesthesia
def test_synesthesia_sound_is_the_samples(tmp_path):
    rom = tmp_path / "s.gba"
    meta = synesthesia.make([_wav(tmp_path / "t.wav")], rom, log=lambda m: None)
    d = rom.read_bytes()
    fmt = detect(d)
    assert fmt.name == "gba" and fmt.zones["samples"][0] == 0x2400 and d[0x2000:0x2004] == b"RSYN"
    assert meta["regions"]["samples"]["length"] % meta["bytes_per_refresh"] == 0
    out = _py("""
import sys, json, numpy as np, os
from romrot.emu import Emu
rom = sys.argv[1]; meta = json.load(open(rom + '.map.json'))
e = Emu(rom); assert e.audio is None
e.capture_audio(); fr = e.run(100)
a = np.frombuffer(e.take_audio(), '<i2').reshape(-1, 2)[:, 0].astype(float); sr = e.sample_rate
d = open(rom, 'rb').read(); r = meta['regions']['samples']
pcm = np.frombuffer(d[r['offset']:r['offset'] + r['length']], np.int8).astype(float)
hz = meta['sample_rate']
ad = np.interp(np.arange(int(len(a) * hz / sr)) * sr / hz, np.arange(len(a)), a)
best = max(np.corrcoef(ad[lag:lag + 20000], pcm[:20000])[0, 1] for lag in range(0, 60))
print(round(best, 3), fr[60].std() > 5)
sys.stdout.flush(); os._exit(0)
""", rom)
    corr, seen = out.split()
    assert float(corr) > 0.95 and seen == "True"


def test_synesthesia_pictures_and_rates(tmp_path):
    a, b = _art(tmp_path / "a.png", 1), _art(tmp_path / "b.png", 2)
    meta = synesthesia.make([a, b], tmp_path / "p.gba", log=lambda m: None)
    assert meta["way_in"] == "picture" and meta["snap"] == synesthesia.PAGE and meta["regions"]["samples"]["length"] == 2 * 38400
    d = (tmp_path / "p.gba").read_bytes()
    pal = np.frombuffer(d[0x2100:0x2300], "<u2").astype(int)
    lum = ((pal & 31) * 3 + ((pal >> 5) & 31) * 6 + ((pal >> 10) & 31))
    order = np.concatenate([lum[128:], lum[:128]])               # stored byte = brightness rank - 128
    assert np.corrcoef(order, np.arange(256))[0, 1] > 0.97       # dark to bright (5-bit rounding wobbles a little)
    assert synesthesia.pick_rate(18000)[0] == 304 and synesthesia.pick_rate(99999)[0] == 532
    for n in synesthesia.RATES:
        assert synesthesia.CYCLES_PER_REFRESH % n == 0            # whole samples per refresh: no drift
    with pytest.raises(ValueError):
        synesthesia.make([a, tmp_path / "t.wav"], tmp_path / "x.gba")


# ------------------------------------------------------------------ Mega Drive
def test_md_cart_header_checksum_and_screen(tmp_path):
    art = _art(tmp_path / "a.png")
    rom = tmp_path / "s.gen"
    meta = mdart.make_art_rom([art], rom, seconds=2, previews=tmp_path / "pv", log=lambda m: None)
    d = bytearray(rom.read_bytes())
    assert d[0x100:0x110] == b"SEGA MEGA DRIVE " and struct.unpack_from(">I", d, 4)[0] == 0x200
    fmt = detect(d)
    assert fmt.name == "md" and fmt.is_protected(0x100, 0x102)
    want = d[0x18E:0x190]
    d[0x18E:0x190] = b"\0\0"
    fmt.fix(d)
    assert d[0x18E:0x190] == want
    assert set(meta["regions"]) == {"vars", "regs", "vscroll", "hscroll", "palette", "tiles", "map"}
    out = _py("""
import sys, numpy as np, os
from romrot.emu import Emu
from PIL import Image
e = Emu(sys.argv[1]); fr = e.run(80)
ref = np.asarray(Image.open(sys.argv[2])).astype(float)
print(fr[-1].shape, round(float(np.abs(fr[-1].astype(float) - ref).mean()), 2))
sys.stdout.flush(); os._exit(0)
""", rom, tmp_path / "pv" / "a.md.png")
    assert out.startswith("(224, 320, 3)") and float(out.split()[-1]) < 16


def test_md_quantize_obeys_the_hardware():
    rng = np.random.RandomState(3)
    rgb = rng.randint(0, 255, (224, 320, 3)).astype(np.uint8)
    pals, assign, idx = mdart.quantize(rgb, iters=2)
    assert pals.shape == (4, 15, 3) and pals.max() <= 7 and assign.max() <= 3
    assert idx.min() >= 1 and idx.max() <= 15                    # colour 0 is never used: plane B stays hidden


# ------------------------------------------------------------------ hood
def test_regions_for_old_and_new_carts(tmp_path):
    for name, want in (("favourites.gba", {"regs", "palette", "map", "tiles"}),
                       ("favourites.gbc", {"regs", "palette", "map", "attr", "tiles"}),
                       ("favourites.nes", {"tiles", "nametable", "attributes", "palette"})):
        regs = hood.regions(ROOT / "roms" / "starters" / name)
        assert set(regs) == want
        size = (ROOT / "roms" / "starters" / name).stat().st_size
        assert all(0 <= s < e <= size for r in regs.values() for s, e in r["ranges"])
    assert set(hood.regions(ROOT / "roms" / "hello" / "gba" / "hello.gba")) == {"header", "body"}  # derived from the format
    with pytest.raises(ValueError):
        hood.region_ranges(ROOT / "roms" / "hello" / "gba" / "hello.gba", "tiles")
    with pytest.raises(ValueError):
        hood.region_ranges(ROOT / "roms" / "starters" / "favourites.gba", "nope")


def test_region_corruption_stays_inside_and_replays():
    rom = ROOT / "roms" / "starters" / "favourites.gba"
    data = rom.read_bytes()
    ranges = hood.region_ranges(rom, "palette")
    buf, layers = corrupt_ranges(data, ranges, "nightmare", intensity=64, seed=9, step=2)
    assert len(layers) == len(ranges) and sum(len(L["units"]) for L in layers) > 40
    for L in layers:
        for u in L["units"]:
            assert any(s <= u["addr"] and u["addr"] + len(u["data"]) // 2 <= e for s, e in ranges)
    rec = make_recipe(rom, data, layers, buf)
    assert bytes(run_layers(data, rec["layers"])) == bytes(buf)
    again, _ = corrupt_ranges(data, ranges, "nightmare", intensity=64, seed=9, step=2)
    assert bytes(again) == bytes(buf)


def test_drop_in_engine_loads_and_its_recipe_replays_without_it(tmp_path):
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "ones.py").write_text('NAME = "all ones"\nABOUT = "a run of 0xFF"\n'
                                 'def blast(buf, lo, hi, rng, p):\n'
                                 '    a = rng.randrange(lo, hi - p["length"])\n'
                                 '    return [(a, b"\\xff" * p["length"]), (hi + 10, b"x"), ("junk",)]\n')
    (eng / "broken.py").write_text("def blast(:\n")
    found, problems = hood.load_engines([eng])
    assert list(found) == ["all_ones"] and len(problems) == 1 and "broken.py" in problems[0]
    code = """
import sys, json
from romrot.corrupt import ENGINES, USER_ENGINES, corrupt
assert 'all_ones' in ENGINES and ENGINES['all_ones'].startswith('yours:')
data = bytes(range(256)) * 16
buf, layer = corrupt(data, 'all_ones', intensity=3, seed=4, length=8)
print(json.dumps(layer['units']))
"""
    units = json.loads(_py(code, env={"ROMROT_ENGINES": str(eng)}))
    assert len(units) == 3 and all(u["data"] == "ff" * 8 for u in units)   # the out-of-range and junk writes were dropped
    from romrot.corrupt import ENGINES
    assert "all_ones" not in ENGINES                              # this process never loaded it ...
    data = bytes(range(256)) * 16
    out = run_layers(data, [{"units": units}])                    # ... and the recipe still replays
    assert out != bytearray(data) and out.count(0xFF) >= 24


# ------------------------------------------------------------------ front door
def test_ways_table_is_consistent():
    ids = [w[0] for w in ways.WAYS]
    assert len(ids) == len(set(ids))
    for w in ways.WAYS:
        assert w[1] in ways.EXT and w[2] in ways.PREFER and callable(w[5])
    for kind in ways.PREFER:
        assert ways.choose(kind)[2] == kind
    assert ways.choose("picture")[0] == "nes-picture" and ways.choose("picture", "md")[0] == "md-picture"
    assert ways.choose("sound")[1] == "gba" and ways.choose("model")[1] == "psx"
    with pytest.raises(ValueError, match="can't take a sound"):
        ways.choose("sound", "nes")
    with pytest.raises(ValueError, match="takes a sound"):
        ways.choose("picture", way="gba-seen-sound")
    assert "You have a sound:" in "\n".join(ways.listing())


def test_make_front_door_builds_and_explains(tmp_path):
    art = _art(tmp_path / "a.png")
    out, used, others = ways.make([art], tmp_path / "x.gen", console="md")
    assert used == "md-picture" and "ps1-relief" in others and detect(out.read_bytes()).name == "md"
    (tmp_path / "cube.obj").write_text(CUBE)
    out, used, _ = ways.make([tmp_path / "cube.obj", art], tmp_path / "c.exe")
    assert used == "ps1-mesh" and json.loads(Path(str(out) + ".map.json").read_text())["texture"].endswith("a.png")
    out, used, _ = ways.make([_wav(tmp_path / "t.wav", 1.0)], tmp_path / "t.gba")
    assert used == "gba-seen-sound"
    with pytest.raises(ValueError, match="can't tell"):
        ways.make([art, tmp_path / "t.wav"], tmp_path / "no.gba")
    with pytest.raises(ValueError, match="no such file"):
        ways.make([tmp_path / "missing.png"])


def test_factory_takes_sounds_models_and_new_consoles(tmp_path):
    assert factory.is_art("x.WAV") and factory.is_art("m.obj") and factory.is_art("x.PNG") and not factory.is_art("game.nes")
    assert factory.CONSOLES[:3] == ("nes", "gbc", "gba")          # the old order is kept; new consoles follow
    art = _art(tmp_path / "a.png")
    rom, note = factory.make_rom(str(art), "md", tmp_path / "o1")
    assert rom.suffix == ".gen" and "mega drive" in note
    rom, note = factory.make_rom(str(art), "psx", tmp_path / "o2")
    assert rom.suffix == ".exe" and "relief" in note
    rom, note = factory.make_rom(str(_wav(tmp_path / "t.wav", 1.0)), "nes", tmp_path / "o3")
    assert rom.suffix == ".gba" and note.startswith("Sounds go to a Game Boy Advance cart")
    (tmp_path / "cube.obj").write_text(CUBE)
    rom, note = factory.make_rom([str(tmp_path / "cube.obj")], "gbc", tmp_path / "o4")
    assert rom.suffix == ".exe" and note.startswith("Models go to a PlayStation cart")


# ------------------------------------------------------------------ frames
def test_conform_and_common_size():
    a, b = np.zeros((192, 256, 3), np.uint8), np.ones((224, 320, 3), np.uint8)
    assert common_size([a, b, b]) == (224, 320)
    assert conform(b, (224, 320)) is b and conform(a, (224, 320)).shape == (224, 320, 3)


# ------------------------------------------------------------------ formula engine
def test_expr_engine_is_deterministic_safe_and_replayable():
    from romrot.corrupt import compile_expr, corrupt
    data = bytes(range(256)) * 8
    buf, layer = corrupt(data, "expr", intensity=1, seed=2, length=2048, expr="(t * (t >> 5 | t >> 8)) & 255")
    assert layer["params"]["expr"].startswith("(t *") and bytes(buf) != data
    u = layer["units"][0]
    t0 = u["addr"]
    want = bytes(((t0 + i) * ((t0 + i) >> 5 | (t0 + i) >> 8)) & 255 for i in range(2048))
    assert bytes.fromhex(u["data"]) == want                      # the range starts at 0, so t is the file offset
    assert bytes(run_layers(data, [layer])) == bytes(buf)
    same, _ = corrupt(data, "expr", intensity=1, seed=2, length=2048, expr="(t * (t >> 5 | t >> 8)) & 255")
    assert bytes(same) == bytes(buf)
    keep, _ = corrupt(data, "expr", intensity=3, seed=2, length=64, expr="b / 0")      # errors leave bytes alone
    assert bytes(keep) == data
    for bad in ("__import__('os')", "b.real", "open", "'x'", "b ** 9999", "[b]", "min(b=1)", "b +"):
        with pytest.raises(ValueError):
            compile_expr(bad)
    compile_expr("max(0, min(255, int(128 + 100 * sin(t / 9)))) if i < n / 2 else b ^ r")
