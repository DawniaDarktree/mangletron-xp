from pathlib import Path

import pytest

from romrot.fromart import collect, render_html


def test_collect_sorts_stills_and_videos(tmp_path):
    for n in ("b.png", "a.jpg", "c.mp4", "notes.txt", ".hidden.png"):
        (tmp_path / n).write_bytes(b"x")
    stills, vids = collect(tmp_path)
    assert [p.name for p in stills] == ["a.jpg", "b.png"]
    assert [p.name for p in vids] == ["c.mp4"]
    assert collect(tmp_path / "c.mp4")[1][0].name == "c.mp4"


def test_collect_rejects_empty(tmp_path):
    (tmp_path / "x.txt").write_text("x")
    with pytest.raises(ValueError):
        collect(tmp_path)


def test_html_lists_recipe_and_rerender_command(tmp_path):
    summary = {"nes": {"entries": [
        dict(name="00-original", title="ORIGINAL (clean)", dir="nes/00-original", stills=["f1.png"], video="v", recipe=None),
        dict(name="P01", title="PICK 01", dir="nes/P01", stills=["f1.png", "f2.png"], recipe="recipes/nes-P01.recipe.json",
             stack="swap/burst(9)", changed=12.3, damaged=0.5, rom="nes/P01/corrupted.nes")]}}
    page = render_html(summary, [("nes", tmp_path / "roms/art.nes", "nes", ["a.png"])], [], Path("art"), 7, tmp_path)
    assert "gallery/recipes/nes-P01.recipe.json" in page and "romrot replay" in page and "nes/P01/f2.png" in page
