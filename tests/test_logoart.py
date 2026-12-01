""" boot logo art: the Pan Docs logo layout round-trips, words/pictures fit 48x8, checksums stay valid, and
SameBoy's boot draws the new logo then runs the cart exactly as before. Emulator runs are their own processes."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from romrot import logoart as LA

ROOT = Path(__file__).resolve().parent.parent
GBC = ROOT / "roms" / "thirdparty" / "cgb-acid2.gbc"
DMG = ROOT / "roms" / "thirdparty" / "dmg-acid2.gb"

BOOT = r'''
import sys, json, hashlib
from pathlib import Path
from romrot.logoart import boot_frames
fr = boot_frames(Path(sys.argv[1]).read_bytes(), sys.argv[2], frames=300, every=1, path=sys.argv[1])
print(json.dumps([hashlib.sha1(f.tobytes()).hexdigest() for f in fr]))
'''


def boot(rom, model):
    out = subprocess.check_output([sys.executable, "-c", BOOT, str(rom), model], cwd=str(ROOT),
                                  stderr=subprocess.DEVNULL, universal_newlines=True)
    return json.loads(out.strip().splitlines()[-1])


def test_layout_matches_pan_docs():
    # one lit pixel at a time lands where Pan Docs says: half, 4-pixel column, nibble (MSB = leftmost)
    for y, x, byte, bit in [(0, 0, 0, 7), (1, 0, 0, 3), (2, 0, 1, 7), (3, 3, 1, 0), (0, 4, 2, 7), (4, 0, 24, 7), (7, 47, 47, 0)]:
        bits = np.zeros((8, 48), dtype=bool)
        bits[y, x] = True
        enc = LA.encode(bits)
        assert enc[byte] == 1 << bit and sum(enc) == 1 << bit, (y, x)


def test_round_trip_and_real_logo_reads_as_a_word():
    real = LA.read_logo(GBC.read_bytes())
    assert LA.encode(LA.decode(real)) == real
    rnd = bytes(np.random.RandomState(3).randint(0, 256, 48).astype(np.uint8))
    assert LA.encode(LA.decode(rnd)) == rnd
    # the stock logo decodes to "Nintendo": the N's left stem is a full-height lit column, the gap after the N is empty
    b = LA.decode(real)
    assert b[:, 0].all() and not b[:, 7].any() and b.sum() == 179


def test_text_fits_and_centres():
    for w in ["MANGLE", "LETSGLITCHIT", "a"]:
        b = LA.from_text(w)
        assert b.shape == (8, 48) and b.any()
        cols = np.where(b.any(axis=0))[0]
        assert abs(cols[0] - (47 - cols[-1])) <= 2
    assert LA.from_text("ROT")[:, :].sum() == 2 * sum(LA.FONT[c].sum() for c in "ROT")  # short words get 2x-wide letters
    with pytest.raises(ValueError):
        LA.from_text("THIRTEEN CHAR")
    with pytest.raises(ValueError):
        LA.from_text("é")


def test_picture_and_flat_picture(tmp_path):
    g = np.zeros((60, 360), dtype=np.uint8)
    g[:, :180] = 255  # left white, right black
    Image.fromarray(g).save(tmp_path / "half.png")
    b = LA.from_image(tmp_path / "half.png", fit="squash")
    assert not b[:, :20].any() and b[:, 28:].all()
    assert (LA.from_image(tmp_path / "half.png", fit="squash", invert=True) == ~b).all()
    Image.fromarray(np.full((50, 50), 128, np.uint8)).save(tmp_path / "flat.png")
    assert not LA.from_image(tmp_path / "flat.png").any()


def test_glitch_is_seeded():
    real = LA.read_logo(GBC.read_bytes())
    assert LA.glitch(real, 7) == LA.glitch(real, 7) != LA.glitch(real, 8)
    assert LA.glitch(real, 7) != real


def test_patch_keeps_checksums_valid():
    rom = GBC.read_bytes()
    out = LA.patch(rom, LA.encode(LA.from_text("MANGLE")))
    assert len(out) == len(rom) and out[:0x104] == rom[:0x104] and out[0x150:] == rom[0x150:]
    assert out[0x14D] == LA.header_checksum(out) == rom[0x14D]  # logo is outside the header checksum
    assert (out[0x14E] << 8 | out[0x14F]) == LA.global_checksum(out)
    with pytest.raises(ValueError):
        LA.patch(b"\0" * 0x100, bytes(48))


@pytest.mark.parametrize("rom,model", [(GBC, "gbc"), (DMG, "dmg")])
def test_sameboy_shows_new_logo_then_runs_the_same_game(tmp_path, rom, model):
    new = tmp_path / ("logo" + rom.suffix)
    r = subprocess.run([sys.executable, "-m", "romrot", "logo-art", "--text", "MANGLE", "--in", str(rom), "--out", str(new)],
                       cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    assert r.returncode == 0 and "lit" in r.stdout
    a, b = boot(rom, model), boot(new, model)
    assert sum(x != y for x, y in zip(a[:100], b[:100])) > 20  # the boot screen differs while the logo is up
    assert a[-30:] == b[-30:]  # and the game, once running, is pixel-identical


def test_cli_needs_a_source(tmp_path):
    r = subprocess.run([sys.executable, "-m", "romrot", "logo-art", "--in", str(GBC), "--out", str(tmp_path / "x.gbc")],
                       cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    assert r.returncode == 2 and "give a picture" in r.stderr
