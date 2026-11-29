"""provenance records on romrot outputs + the becoming GIF/MP4/filmstrip."""
import json
from pathlib import Path

import numpy as np
from PIL import Image

from romrot import becoming, prov
from romrot import provenance as P
from romrot.corrupt import corrupt, make_recipe, save_recipe

ROOT = Path(__file__).resolve().parent.parent


def pic(tmp, i=0):
    rng = np.random.RandomState(i)
    a = np.kron(rng.randint(0, 255, (12, 16, 3)), np.ones((20, 20, 1))).astype(np.uint8)
    p = Path(tmp) / ("p%d.png" % i)
    Image.fromarray(a).save(p)
    return p




def test_record_is_clean_and_names_the_process():
    rec = prov.record("corrupt", ["nes-quantize", "chr-pack", {"tool": "nightmare/tiles x12", "seed": 5}], seed=5,
                      sources=["shrine.jpg", "ai-notes.txt"], params={"model": "x", "zone": "chr"})
    assert rec["module"] == "nes-quantize -> chr-pack -> nightmare/tiles x12"
    assert rec["sources"] == ["shrine.jpg"]  # basenames only; a source carrying banned wording is dropped
    assert "model" not in rec["params"] and rec["params"]["zone"] == "chr"
    assert P.banned_hits(json.dumps(rec)) == []


def test_story_renders_gif_mp4_strip_with_records(tmp_path):
    st = becoming.Story(tmp_path / "x.becoming", piece="x")
    st.add("starter", np.full((240, 256, 3), 200, np.uint8), "source")
    st.add("moving", [np.full((144, 160, 3), k * 20, np.uint8) for k in range(5)], "gbc-cart")
    st.add("final", np.zeros((160, 240, 3), np.uint8), "final")
    st.set(record=prov.record("becoming-still", ["source", "gbc-cart", "nightmare/tiles x3"], seed=9, sources=["a.png"]))
    out = becoming.render(becoming.Story(tmp_path / "x.becoming"), tmp_path / "x", log=lambda m: None)  # from kept thumbs
    gif, mp4, strip = Path(out["gif"]), Path(out["mp4"]), Path(out["strip"])
    assert gif.stat().st_size < becoming.GIF_LIMIT and mp4.stat().st_size > 0
    assert Image.open(gif).n_frames >= 3 + 2 * 4
    for f in (gif, mp4, strip):
        assert P.read(f)["module"] == "source -> gbc-cart -> nightmare/tiles x3", f
        assert P.check(f) == []
    d = prov.read_dag(strip)
    kinds = [n["kind"] for n in d["nodes"]]
    assert kinds[0] == "source" and "chain-step" in kinds and kinds[-1] == "producer"
    assert len(d["edges"]) == len(d["nodes"]) - 1
    assert json.loads(prov.sidecar(tmp_path / "x").read_text())["seed"] == 9


def test_every_saved_recipe_gets_a_sidecar(tmp_path):
    from romrot.nesart import make_art_rom
    rom = tmp_path / "art.nes"
    _, meta = make_art_rom([str(pic(tmp_path))], rom)
    data = rom.read_bytes()
    lo, hi = meta["images"][0]["tiles"]
    buf, layer = corrupt(data, "nightmare", start=lo, end=hi, intensity=12, seed=3)
    rp = tmp_path / "bad.recipe.json"
    save_recipe(rp, make_recipe(rom, data, [layer], buf))
    rec = json.loads(prov.sidecar(rp).read_text())
    assert rec["tool"] == "rom-workshop" and rec["kind"] == "corrupt" and rec["seed"] == 3
    assert rec["module"] == "nes-quantize -> chr-pack -> nes-cart -> nightmare/rom x12"
    assert rec["sources"] == ["p0.png"]  # the art the cart was made from, via its .map.json
    assert P.banned_hits(json.dumps(rec)) == []


def test_nes_still_becoming_end_to_end(tmp_path):
    out = becoming.becoming(pic(tmp_path), tmp_path / "piece", "nes", seed=2, log=lambda m: None)
    st = json.loads((tmp_path / "piece.becoming" / "story.json").read_text())
    procs = [s["process"] for s in st["steps"]]
    assert procs[:4] == ["source", "nes-quantize", "chr-pack", "nes-cart"] and procs[-1] == "final"
    assert len(procs) == 4 + 3 + 1
    rec = P.read(out["gif"])
    assert rec["kind"] == "becoming-still" and rec["sources"] == ["p0.png"] and rec["module"].startswith("nes-quantize -> chr-pack")
    assert all((tmp_path / "piece.becoming" / t).exists() for s in st["steps"] for t in s["thumbs"])
