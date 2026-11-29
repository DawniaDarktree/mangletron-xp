import sys

from romrot import dockicon


def test_icon_asset_ships():
    assert dockicon.ICON.is_file()


def test_set_dock_icon_never_raises(tmp_path):
    assert dockicon.set_dock_icon(tmp_path / "missing.png") is False
    if sys.platform == "darwin":
        assert dockicon.set_dock_icon() is True
