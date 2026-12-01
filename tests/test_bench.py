"""romrot bench: every Workbench action goes through the control bus and replays headlessly; skins paint;
a scripted mouse session runs under SDL's dummy video driver."""
import json
import os
import subprocess
import sys
from pathlib import Path

from romrot.bench import Bench, layout, load_skin, paint_face, parse_script, skin_names
from romrot.controls import HashSink, replay

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"


def _hashes(frames):
    h = HashSink()
    for f in frames:
        h.write(f)
    return h


def test_bench_actions_are_bus_events_that_replay_identically(tmp_path):
    b = Bench(str(NES), seed=3, stash_dir=str(tmp_path / "st"))
    plan = {5: [("blast",)], 12: [("knob", "intensity", 0.6)], 20: [("engine", 1)], 26: [("radius", -1)],
            30: [("pad", 2, True)], 45: [("knob", "every", 0.2)], 50: [("rewind_step",)], 52: [("rewind_step",)],
            60: [("pad", 2)], 70: [("next",)], 80: [("dice",)], 90: [("stash",)], 95: [("domain", 1)], 100: [("restore",)]}
    frames = []
    for t in range(120):
        for a in plan.get(t, []):
            if a[0] == "knob":
                b.knob(a[1], a[2])
            elif a[0] == "pad":
                b.act("pad", a[1], shift=len(a) > 2)
            else:
                b.act(*a)
        frames.append(b.frame())
    log = b.bus.log
    names = [e["name"] for e in log]
    for n in ("start", "intensity", "engine", "radius", "save_slot", "every", "rewind_to", "load_slot", "reseed", "stash",
              "domain", "restore"):
        assert n in names, n
    assert all(e["source"] in ("bench", "preset") for e in log)
    assert list((tmp_path / "st").glob("*.live.json"))
    assert b.preset_name != "(none)"
    b.close()
    h = HashSink()
    lv = replay(str(NES), log, 120, [h], seed=3)
    lv.close()
    assert h.each == _hashes(frames).each


def test_layout_and_script():
    ws = layout()
    for wid in ("blast", "rewind", "restore", "stash", "rec", "open", "prev", "next", "dice", "intensity", "every",
                "engine", "domain", "radius", "pad1", "pad9"):
        assert wid in ws, wid
    assert ws["pad3"].hit(ws["pad3"].center()) and not ws["pad3"].hit(ws["pad4"].center())
    assert ws["intensity"].hit(ws["intensity"].rect[:2])
    rows = parse_script("30:click:blast, 10:drag:intensity:80,40:key:shift+e,50:quit")
    assert [r[0] for r in rows] == [10, 30, 40, 50] and rows[0] == (10, "drag", "intensity", "80")
    win = parse_script("20:drop:C:\\temp\\a b\\drop.png,30:shot:D:\\x.png,40:quit")
    assert win[0] == (20, "drop", "C:\\temp\\a b\\drop.png", None) and win[1][2] == "D:\\x.png"


def test_skins_paint():
    assert {"chrome", "hypercandy"} <= set(skin_names())
    for n in ("chrome", "hypercandy"):
        img = paint_face(load_skin(n), 64, 48)
        assert img.shape == (48, 64, 3) and img.std() > 3


def test_scripted_bench_both_skins(tmp_path):
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    script = ("5:click:blast,10:drag:intensity:60,25:wheel:every:-2,30:click:engine+,35:shiftclick:pad4,45:click:pad4,"
              "50:hold:rewind:10,65:click:dice,70:key:e,75:click:rec,95:click:rec,100:shot:%s,110:quit")
    for skin in ("chrome", "hypercandy"):
        log = tmp_path / ("%s.json" % skin)
        shot = tmp_path / ("%s.png" % skin)
        subprocess.check_call([sys.executable, "-m", "romrot", "bench", str(NES), "--skin", skin, "--script", script % shot,
                               "--log", str(log), "--rec-dir", str(tmp_path / "rec"), "--stash-dir", str(tmp_path / "st")],
                              cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        names = [e["name"] for e in json.loads(log.read_text())["sessions"][0]["log"]]
        for n in ("start", "intensity", "every", "engine", "save_slot", "load_slot", "rewind_to", "reseed"):
            assert n in names, (skin, n)
        assert names.count("engine") >= 2  # the button and the E key
        assert shot.stat().st_size > 10000
    assert len(list((tmp_path / "rec").glob("*.mp4"))) == 2


# ---------------------------------------------------------------- factory buttons
def _still(path):
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(5)
    Image.fromarray((rng.random((60, 80, 3)) * 255).astype("uint8")).save(str(path))
    return path


def test_factory_make_harvest_recall(tmp_path):
    from romrot.bench import DRAWER_SLOTS  # noqa: F401
    b = Bench(str(NES), seed=3, stash_dir=str(tmp_path / "st"), harvest_dir=str(tmp_path / "h"), session="session-test")
    try:
        assert b.act("make_console", 1) == "make for GBC"
        b.act("make_console", -1)
        msg = b.act("make", str(_still(tmp_path / "art.png")))
        assert msg.startswith("made art.nes") and b.rom.suffix == ".nes" and b.console == "nes"
        b.act("blast")
        for t in range(40):
            b.frame()
        assert b.act("harvest", None).startswith("harvested piece 1")
        for t in range(10):
            b.frame()
        b.act("harvest", None)
        b.harvest_finish()
        d = tmp_path / "h" / "session-test" / "piece-01-art"
        for n in ("recipe.live.json", "still-4x.png", "thumb.png", "meta.json", "clip.mp4"):
            assert (d / n).exists(), n
        cart = d / "cart.nes"
        assert cart.exists() and cart.read_bytes()[:4] == b"NES\x1a"
        from PIL import Image
        assert Image.open(d / "still-4x.png").size[0] % 4 == 0
        meta = json.loads((d / "meta.json").read_text())
        assert meta["frames"] == 40 and meta["source_art"].endswith("art.png")
        assert len(b.stockpile()) == 2
        frames_then = b.stockpile()[1][0]["frames"]
        msg = b.act("recall", 1)  # slot 2 = the older piece
        assert msg.startswith("recalled piece 1") and b.lv.n == frames_then and b.lv.active
        assert b.act("recall", 5).endswith("is empty")
    finally:
        b.close()


def test_make_video_falls_back_to_gbc_and_rejects_junk(tmp_path):
    import shutil
    from romrot import factory
    assert factory.is_art("x.PNG") and factory.is_art(tmp_path) and not factory.is_art("game.nes")
    with __import__("pytest").raises(ValueError):
        factory.make_rom(str(tmp_path), "nes", tmp_path / "o")  # empty folder
    if shutil.which("ffmpeg"):
        rom, note = factory.make_rom(str(_still(tmp_path / "s.png")), "gbc", tmp_path / "o2", seconds=1.0)
        assert rom.suffix == ".gbc" and rom.stat().st_size > 1000


def test_scripted_drop_and_harvest_headless(tmp_path):
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    art = _still(tmp_path / "drop.png")
    shot = tmp_path / "s.png"
    script = "3:drop:%s,20:click:blast,40:click:harvest,50:click:drawer,60:shot:%s,70:click:slot1,90:quit" % (art, shot)
    subprocess.check_call([sys.executable, "-m", "romrot", "bench", str(NES), "--script", script, "--harvest-dir", str(tmp_path / "h"),
                           "--stash-dir", str(tmp_path / "st"), "--rec-dir", str(tmp_path / "rec"), "--log", str(tmp_path / "l.json")],
                          cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert shot.exists() and list((tmp_path / "h").glob("session-*/piece-01-*/clip.mp4"))
    assert len(json.loads((tmp_path / "l.json").read_text())["sessions"]) == 3  # test cart, made ROM, recalled


# ---------------------------------------------------------------- MASH panel
def test_mash_two_pieces_preview_keep(tmp_path):
    b = Bench(str(NES), seed=3, stash_dir=str(tmp_path / "st"), harvest_dir=str(tmp_path / "h"), session="session-test")
    try:
        for n in range(2):
            b.bus.set("domain", "chr" if "chr" in b.lv.domains else "rom", "bench")
            b.knob("intensity", 0.5 + 0.2 * n)
            b.act("blast")
            for t in range(40):
                b.frame()
            b.act("blast")
            b.act("harvest", None)
            b.act("restore")
            for t in range(5):
                b.frame()
        b.harvest_finish()
        assert len(b.stockpile()) == 2
        assert b.act("mash_mode", 1) == "mash mode GRAFT"
        b.act("mash_mode", -1)
        assert b.act("mash_pick", 1).startswith("parent A = #2")
        msg = b.act("mash_pick", 0)
        assert msg.startswith("BREED #2 x #1"), msg
        rp = Path(b.mashed["recipe"])
        rec = json.loads(rp.read_text())
        assert rec["mash"]["mode"] == "breed" and len(rec["mash"]["sources"]) == 2
        assert b.rom == Path(b.mashed["rom"]) and b.rom.read_bytes()[:16] == NES.read_bytes()[:16]
        from romrot import mash as M
        again, _ = M.rebuild(rec)
        assert M.sha1(again) == rec["output_sha1"] == M.sha1(b.rom.read_bytes())
        for t in range(10):
            b.frame()
        b.act("harvest", None)
        b.harvest_finish()
        meta = b.stockpile()[0][0]
        assert meta["mash"]["mode"] == "breed" and len(meta["mash"]["parents"]) == 2
        b.act("mash_mode", 1)  # graft: A's glitched CHR into B
        assert b.act("mash_pick", 1).startswith("parent A")
        assert b.act("mash_pick", 2).startswith("GRAFT #2 x #3"), "graft"
    finally:
        b.close()


def test_harvest_cart_remakes_game_boy_checksums(tmp_path):
    import types
    from romrot import formats
    from romrot.bench import Bench
    d = bytearray(32768)
    d[0x104:0x134] = formats._NINTENDO_LOGO
    d[0x148] = 0
    formats._fix_gb(d)
    orig = bytes(d)
    d[0x200] = 0x55  # ROM damage: the global checksum is now stale
    d[0x14D] ^= 0xFF  # and the header checksum
    stub = types.SimpleNamespace(lv=types.SimpleNamespace(rom=types.SimpleNamespace(orig=orig, current=lambda: bytes(d))),
                                 rom=Path("x.gb"))
    name, notes = Bench._write_cart(stub, tmp_path)
    out = (tmp_path / name).read_bytes()
    assert name == "cart.gb" and out[0x200] == 0x55
    assert formats.gb_header_problems(out) == [] and notes == ["header checksums re-made"]
