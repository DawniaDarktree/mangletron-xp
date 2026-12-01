import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from romrot import mashart
from romrot.corrupt import replay, sha1

ROOT = Path(__file__).resolve().parent.parent


def pics(tmp, n):
    out = []
    for i in range(n):
        rng = np.random.RandomState(i)
        a = np.kron(rng.randint(0, 255, (12, 16, 3)), np.ones((20, 20, 1))).astype(np.uint8)
        p = Path(tmp) / ("p%d.png" % i)
        Image.fromarray(a).save(p)
        out.append(p)
    return out


def test_same_seed_same_png_and_sizes(tmp_path):
    ps = pics(tmp_path, 2)
    a = mashart.mash_art(ps, tmp_path / "a.png", 3, "nes")
    b = mashart.mash_art(ps, tmp_path / "b.png", 3, "nes")
    assert (tmp_path / "a.png").read_bytes() == (tmp_path / "b.png").read_bytes()
    assert Image.open(a["image"]).size == (960, 1200)
    assert a["console"] == "nes" and "2 pictures" in a["desc"]


def test_six_pictures_gba_and_recipe_replay(tmp_path):
    ps = pics(tmp_path, 6)
    keep = tmp_path / "keep"
    r = mashart.mash_art(ps, tmp_path / "six.png", 4, "gba", keep_rom=keep)
    rec = json.loads(Path(r["recipe"]).read_text())
    assert [s["name"] for s in rec["mash_art"]["sources"]] == [p.name for p in ps]
    res, ok = replay(r["recipe"], tmp_path / "out.gba", keep / "CLEAN.gba")
    assert ok and sha1(res) == rec["mash_art"]["corrupted_rom_sha1"]
    with pytest.raises(ValueError):
        mashart.mash_art([], tmp_path / "x.png")
    with pytest.raises(ValueError):
        mashart.mash_art(ps + ps[:1], tmp_path / "x.png")


def test_bad_frames_are_retried(tmp_path, monkeypatch):
    real, calls = mashart.judge, []

    def judge(frame, clean):
        calls.append(1)
        return "blank" if len(calls) < 3 else real(frame, clean)
    monkeypatch.setattr(mashart, "judge", judge)
    mashart.mash_art(pics(tmp_path, 2), tmp_path / "r.png", 1, "nes")
    rec = json.loads((tmp_path / "r.recipe.json").read_text())["mash_art"]
    assert [t["rejected"] for t in rec["attempts"]][:2] == ["blank", "blank"] and rec["used_seed"] == rec["attempts"][-1]["seed"]
    assert rec["used_seed"] != 1
    monkeypatch.setattr(mashart, "judge", lambda f, c: "blank")
    with pytest.raises(RuntimeError):
        mashart.mash_art(pics(tmp_path, 2), tmp_path / "z.png", 1, "nes")


def test_cli_json_is_one_line_and_no_temp_left(tmp_path):
    import tempfile
    before = set(Path(tempfile.gettempdir()).glob("romrot-mashart-*"))
    ps = pics(tmp_path, 2)
    p = subprocess.run([sys.executable, "-m", "romrot", "mash-art"] + [str(x) for x in ps] +
                       ["--seed", "2", "--out", str(tmp_path / "o.png"), "--console", "nes", "--json"],
                       cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.strip().splitlines()
    assert len(lines) == 1
    d = json.loads(lines[0])
    assert set(d) == {"image", "recipe", "console", "desc"} and Path(d["image"]).is_absolute()
    assert set(Path(tempfile.gettempdir()).glob("romrot-mashart-*")) == before


def test_one_picture_is_enough(tmp_path):
    """ field note: "a single-image mash-art"."""
    r = mashart.mash_art(pics(tmp_path, 1), tmp_path / "one.png", 5, "nes")
    rec = json.loads(Path(r["recipe"]).read_text())["mash_art"]
    assert len(rec["sources"]) == 1 and rec["picture_shown"] == 1
    assert r["desc"].startswith("1 picture burned") and Image.open(r["image"]).size == (960, 1200)


def test_mostly_one_colour_is_rejected_unless_the_clean_frame_was_too():
    """"rom-mash can land mostly flat green" -> a frame 80% one green is thrown away..."""
    rng = np.random.RandomState(0)
    clean = rng.randint(0, 255, (120, 160, 3)).astype(np.uint8)
    green = clean.copy()
    green[:96] = [0, 168, 0]
    assert mashart.judge(green, clean) == "mostly-flat"
    # ...but a picture that was already mostly backdrop is judged on its change, not its backdrop
    clean2 = clean.copy()
    clean2[:90] = [0, 168, 0]
    assert mashart.judge(green, clean2) is None
    grey = np.full_like(clean, 116)
    grey[:5, :5] = 0
    assert mashart.judge(grey, clean) == "crash-grey"
