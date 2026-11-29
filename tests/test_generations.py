"""generations, a photocopy of a photocopy across consoles (2-step chains: a picture chain, a sound chain)."""
import json
import wave

import numpy as np
import pytest
from PIL import Image

from romrot import generations as G
from romrot.gbvideo import candidates


def art(tmp_path):
    y, x = np.mgrid[0:96, 0:128]
    a = np.stack([x * 2, y * 2, (x + y) % 256], -1).astype(np.uint8)
    p = tmp_path / "art.png"
    Image.fromarray(a).save(p)
    return p


def test_two_step_chain_crosses_consoles_and_is_deterministic(tmp_path):
    src = art(tmp_path)
    a = G.generations(src, tmp_path / "a", steps=2, chain="nes,gba", seed=5, log=lambda m: None)
    b = G.generations(src, tmp_path / "b", steps=2, chain="nes,gba", seed=5, log=lambda m: None)
    assert a == b  # same seed: every cart, recipe and frame hash-identical
    assert [g["console"] for g in a["generations"]] == ["nes", "gba"]
    assert a["generations"][1]["source"] == "frame.png"  # gen 2 was made from gen 1's frame
    for g in a["generations"]:
        assert (tmp_path / "a" / g["cart"]).exists() and (tmp_path / "a" / g["cart"]).with_name("recipe.json").exists()
        fr = np.asarray(Image.open(tmp_path / "a" / g["frame"]))
        assert fr.std() > 5  # a real picture, not a blank screen
        assert (tmp_path / "a" / (g["cart"] + ".provenance.json")).exists()
    rec = json.loads((tmp_path / "a" / "g02-gba" / "cart.gba.provenance.json").read_text())
    assert rec["parent"] == "a/g01-nes"  # the provenance chain links each generation to the one before
    for k in ("strip", "gif", "mp4"):
        assert (tmp_path / "a" / a[k]).exists()
    c = G.generations(src, tmp_path / "c", steps=2, chain="nes,gba", seed=6, log=lambda m: None)
    assert c["generations"][0]["cart_sha1"] != a["generations"][0]["cart_sha1"]


def test_two_step_sound_chain_feeds_recorded_audio_forward(tmp_path):
    m = G.generations(art(tmp_path), tmp_path / "s", steps=2, sound=True, seed=2, log=lambda m: None)
    assert [g["way"] for g in m["generations"]] == ["gba-heard-picture", "gba-seen-sound"]
    assert m["generations"][1]["source"] == "sound.wav"
    with wave.open(str(tmp_path / "s" / m["generations"][0]["sound"])) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    assert w.getnchannels() == 2 and len(pcm) > 0 and pcm.std() > 100  # the console's real sound, not silence


def test_bad_chain_and_low_colour_gbc_input(tmp_path):
    with pytest.raises(ValueError):
        G.generations(art(tmp_path), tmp_path / "x", steps=1, chain="nes,snes", log=lambda m: None)
    f = np.zeros((144, 160, 3), np.uint8)
    f[:72] = 255  # two colours only: the GBC converter used to crash on pictures with < 64 colours
    assert candidates([f]).tolist() == [[0, 0, 0], [31, 31, 31]]
