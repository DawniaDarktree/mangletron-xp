""" first-launch foundation. These are NOT tests of a packaged .app."""
import json
import os
from pathlib import Path
import shutil
import site
import subprocess
import sys

import pytest

from romrot import app, cores, runtime

ROOT = Path(__file__).resolve().parent.parent


def test_starters_survive_repeat_launch_and_refuse_overwrite(tmp_path):
    installed = app.install_starters(tmp_path / "Starter ROMs")
    assert set(installed) == {"nes", "gbc", "gba"}
    assert app.install_starters(tmp_path / "Starter ROMs") == installed
    for path in installed.values():
        assert Path(str(path) + ".map.json").is_file()
    installed["nes"].write_bytes(b"user edit")
    with pytest.raises(ValueError, match="was edited"):
        app.install_starters(tmp_path / "Starter ROMs")
    assert installed["nes"].read_bytes() == b"user edit"


def test_corrupt_resource_is_rejected_before_install(tmp_path, monkeypatch):
    root = tmp_path / "Resources"
    shutil.copytree(ROOT / "roms" / "starters", root / "roms" / "starters")
    (root / "roms" / "starters" / "favourites.gbc").write_bytes(b"damaged")
    monkeypatch.setattr(app, "resource_root", lambda: root)
    with pytest.raises(ValueError, match="damaged starter cart"):
        app.install_starters(tmp_path / "User")
    assert not (tmp_path / "User").exists()


def test_frozen_resources_ignore_cwd_and_core_cache(tmp_path, monkeypatch):
    root = tmp_path / "Mangletron XP.app" / "Contents" / "Resources"
    (root / "cores").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ROMROT_CORES", "/not-a-bundled-core")
    monkeypatch.setattr(cores.urllib.request, "urlretrieve", lambda *a: pytest.fail("network fetch in app"))
    assert runtime.resource_root() == root
    with pytest.raises(FileNotFoundError, match="Reinstall"):
        cores.fetch_core("fceumm")
    core = root / "cores" / "fceumm_libretro.dylib"
    core.write_bytes(b"placeholder: path test only")
    assert cores.fetch_core("fceumm") == core
    assert runtime.worker_command("_mashgrab", "cart.nes")[1:] == ["--romrot-worker", "_mashgrab", "cart.nes"]


def test_app_environment_restores_overrides_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("ROMROT_SYSTEM", "old-system")
    monkeypatch.setenv("PATH", "old-path")
    monkeypatch.setattr(app, "frozen", lambda: True)
    with pytest.raises(RuntimeError):
        with app.app_environment(tmp_path):
            assert runtime.system_dir() == tmp_path
            assert os.environ["PATH"] == str(runtime.resource_root() / "bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"
            raise RuntimeError("test")
    assert os.environ["ROMROT_SYSTEM"] == "old-system"
    assert os.environ["PATH"] == "old-path"


@pytest.mark.parametrize("console", ["nes", "gbc", "gba"])
def test_app_starters_play_outside_repo_with_fresh_home(tmp_path, console):
    home, cwd = tmp_path / "Home", tmp_path / "Applications"
    home.mkdir()
    cwd.mkdir()
    # Dependencies are supplied by the source interpreter here. No claim of a
    # clean-user binary: PYTHONPATH and ROMROT_CORES are deliberately explicit.
    env = dict(HOME=str(home), PYTHONPATH=os.pathsep.join([str(ROOT), site.getusersitepackages()]),
               PATH="/usr/bin:/bin", TMPDIR=str(tmp_path), PYTHONDONTWRITEBYTECODE="1",
               ROMROT_CORES=str(cores.CORE_DIR), SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    script = "20:click:blast,40:hold:rewind:8,55:click:next,65:click:dice,300:quit"
    result = subprocess.run([sys.executable, "-m", "romrot.app", "--demo", console,
                    "--skin", "hypercandy" if console == "gbc" else "chrome", "--script", script],
                            cwd=cwd, env=env, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr.decode()
    support = home / "Library" / "Application Support" / "Mangletron XP"
    logs = list((support / "Logs").glob("*.json"))
    assert len(logs) == 1
    session = json.loads(logs[0].read_text())["sessions"][0]
    assert Path(session["rom"]).is_relative_to(support / "Starter ROMs")
    assert session["frames"] == 300
    names = [event["name"] for event in session["log"]]
    assert {"start", "rewind_to", "reseed"} <= set(names)
    assert not list((support / "Runtime").iterdir())
    assert not list(cwd.iterdir())
    assert not (home / ".romrot").exists()


def test_worker_dispatch_does_not_open_window(tmp_path):
    output = tmp_path / "frames.npz"
    subprocess.run([sys.executable, "-m", "romrot.app", "--romrot-worker", "_mashgrab",
                    str(ROOT / "roms" / "starters" / "favourites.nes"), str(output), "60"],
                   check=True, capture_output=True, timeout=30)
    import numpy as np
    with np.load(output) as data:
        frame = data["f60"]
    assert frame.shape == (240, 256, 3) and frame.std() > 10
    with pytest.raises(ValueError, match="unsupported app worker"):
        app.main(["--romrot-worker", "bench"])


SESSION = r'''
import hashlib, json, os, sys
from pathlib import Path
import numpy as np
from PIL import Image
from romrot import app
from romrot.bench import Bench, run_bench
root, mode, skin = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
root.mkdir(parents=True, exist_ok=True)
image = root / "drop.png"
Image.fromarray(np.random.default_rng(5).integers(0, 256, (60, 80, 3), dtype=np.uint8)).save(image)
digest, frame_count = hashlib.sha256(), [0]
original = Bench.frame
def observe(self):
    frame = original(self)
    digest.update(frame.tobytes())
    frame_count[0] += 1
    return frame
Bench.frame = observe
script = ("20:click:blast,40:hold:rewind:8,55:click:next,65:click:dice,"
          "85:click:rec,100:shot:%s,110:click:rec,120:click:harvest,"
          "140:drop:%s,160:click:blast,180:click:harvest,210:quit") % (root / "screen.png", image)
if mode == "app":
    bench = app.run(app.parser().parse_args(["--seed", "3", "--skin", skin, "--script", script]))
    support = Path.home() / "Library" / "Application Support" / "Mangletron XP"
    harvest = Path.home() / "Movies" / "Mangletron XP" / "Harvest"
    recordings = Path.home() / "Movies" / "Mangletron XP" / "Recordings"
    assert len(list((support / "Logs").glob("*.json"))) == 1
    assert not list((support / "Runtime").iterdir())
else:
    from romrot.runtime import resource_root
    harvest, recordings = root / "Harvest", root / "Recordings"
    bench = run_bench(str(resource_root() / "roms" / "starters" / "favourites.nes"),
                      seed=3, skin=skin, script=script, stash_dir=root / "Stockpile",
                      rec_dir=recordings, harvest_dir=harvest, log_path=root / "session.json")
pieces = sorted(harvest.glob("session-*/piece-*"))
assert len(pieces) == 2, pieces
for piece in pieces:
    for name in ("recipe.live.json", "still-4x.png", "clip.mp4", "becoming.gif", "becoming.mp4"):
        assert (piece / name).stat().st_size > 100, (piece, name)
assert len(list(recordings.glob("*.mp4"))) == 1
assert len(bench.sessions) == 2
(root / "result.json").write_text(json.dumps({"frames": frame_count[0], "sha256": digest.hexdigest()}))
sys.stdout.flush()
os._exit(0)
'''


@pytest.mark.parametrize("skin", ["chrome", "hypercandy"])
def test_app_matches_source_frames_with_factory_harvest_and_rec(tmp_path, skin):
    results = []
    for mode in ("bench", "app"):
        root = tmp_path / mode
        home = root / "Home"
        home.mkdir(parents=True)
        env = dict(HOME=str(home), PYTHONPATH=os.pathsep.join([str(ROOT), site.getusersitepackages()]),
                   PATH=os.environ["PATH"], TMPDIR=str(tmp_path), PYTHONDONTWRITEBYTECODE="1",
                   ROMROT_SYSTEM=str(root / "system"), ROMROT_CORES=str(cores.CORE_DIR),
                   SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
        p = subprocess.run([sys.executable, "-c", SESSION, str(root), mode, skin],
                           cwd=tmp_path, env=env, capture_output=True, timeout=120)
        assert p.returncode == 0, p.stderr.decode()
        results.append(json.loads((root / "result.json").read_text()))
    assert results[0] == results[1]
    assert results[0]["frames"] == 210


def test_licences_and_source_offer_ship_with_the_app(capsys):
    """every bundled part has its licence text and a pinned source revision, and the app prints them."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("pin_sources", ROOT / "scripts" / "pin_sources.py")
    pin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pin)
    data = pin.load()
    folder = ROOT / "packaging" / "licences"
    assert set(data["cores"]) == {"fceumm", "sameboy", "mgba", "pcsx_rearmed", "blastem"}
    assert "genesis_plus_gx" not in data["cores"]
    for part in pin.all_parts(data):
        for name in [part["licence_file"]] + list(part.get("also", [])):
            assert (folder / name).stat().st_size > 500, name
    for core in data["cores"].values():
        assert len(core["sha256"]) == 64 and core["commit"] and not core["commit"].startswith("UNRESOLVED")
        short = pin.version_hash(core["version"])
        assert short is None or core["commit"].startswith(short)
    assert (folder / "SOURCES.txt").read_text() == pin.render(data)
    assert '"licences"' in (ROOT / "packaging" / "mangletron.spec").read_text()
    core_dir = Path(os.environ.get("ROMROT_CORES", Path.home() / ".romrot" / "cores"))
    if all((core_dir / ("%s_libretro.dylib" % n)).is_file() for n in data["cores"]):
        assert pin.check(data, core_dir) == []
    assert app.main(["--licences"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Mangletron XP 2.0.05")
    for needle in ("GNU GENERAL PUBLIC LICENSE", "Mozilla Public License", "libretro-fceumm/tree/", "x264", "pygame-LGPL.txt"):
        assert needle in out
    assert app.main(["--credits"]) == 0
    assert "--licences" in capsys.readouterr().out


def test_video_drop_after_mega_drive_and_playstation_sessions_exits_clean(tmp_path):
    """forking ffmpeg from a process that ran pcsx_rearmed/BlastEm froze it (exit by signal -20)."""
    import numpy as np
    from PIL import Image
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("needs ffmpeg")
    Image.fromarray(np.random.default_rng(5).integers(0, 256, (60, 80, 3), dtype=np.uint8)).save(tmp_path / "drop.png")
    subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=15", "-t", "2",
                    "-pix_fmt", "yuv420p", str(tmp_path / "clip.mp4")], check=True)
    d = lambda n: "%s/%s" % (tmp_path, n)
    # NES -> GBC -> GBA -> MD (picture), -> PSX (picture), -> NES -> GBC (video)
    script = ",".join(["10:click:make_console+", "13:click:make_console+", "16:click:make_console+", "30:drop:" + d("drop.png"),
                       "60:click:make_console+", "70:drop:" + d("drop.png"), "90:click:make_console+", "93:click:make_console+",
                       "100:drop:" + d("clip.mp4"), "200:quit"])
    home = tmp_path / "Home"
    home.mkdir()
    env = dict(HOME=str(home), PYTHONPATH=os.pathsep.join([str(ROOT), site.getusersitepackages()]),
               PATH=str(Path(ff).parent) + ":" + os.environ["PATH"], TMPDIR=str(tmp_path), ROMROT_SYSTEM=str(tmp_path / "system"),
               ROMROT_CORES=str(cores.CORE_DIR), SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    for core in ("blastem_libretro", "pcsx_rearmed_libretro"):
        if not (Path(cores.CORE_DIR) / (core + ".dylib")).exists():
            pytest.skip("needs the %s core" % core)
    p = subprocess.run([sys.executable, "-m", "romrot.app", "--seed", "3", "--script", script],
                       cwd=tmp_path, env=env, capture_output=True, timeout=150)
    assert p.returncode == 0, p.stderr.decode()[-2000:]


def test_changed_map_sidecar_is_refreshed_but_edited_cart_is_not(tmp_path):
    installed = app.install_starters(tmp_path / "Starter ROMs")
    side = Path(str(installed["gba"]) + ".map.json")
    original = side.read_bytes()
    side.write_bytes(b"{}")  # a sidecar left by an older release
    app.install_starters(tmp_path / "Starter ROMs")
    assert side.read_bytes() == original
