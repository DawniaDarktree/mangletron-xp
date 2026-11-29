"""Crash and freeze safety (romrot/safety.py) and the PlayStation player-code fence (live.py)."""
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from romrot import safety

ROOT = Path(__file__).resolve().parent.parent
CUBE = "v -1 -1 -1\nv 1 -1 -1\nv 1 1 -1\nv -1 1 -1\nv -1 -1 1\nv 1 -1 1\nv 1 1 1\nv -1 1 1\n" \
       "f 1 2 3 4\nf 5 8 7 6\nf 1 5 6 2\nf 2 6 7 3\nf 3 7 8 4\nf 5 1 4 8\n"


def _py(code, timeout=60):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)


def test_native_crash_ends_the_process_instead_of_freezing_it():
    r = _py("import os, signal\nfrom romrot import safety\nsafety.install_crash_exit()\nos.kill(os.getpid(), signal.SIGSEGV)\n"
            "import time; time.sleep(30)")
    assert r.returncode == int(signal.SIGSEGV)


def test_watchdog_closes_a_frozen_window():
    r = _py("import time\nfrom romrot import safety\nsafety.start_watchdog(2)\ntime.sleep(30)", timeout=30)
    assert r.returncode == safety.HANG_EXIT


def test_watchdog_waits_while_a_dialog_is_open():
    r = _py("import time\nfrom romrot import safety\nsafety.start_watchdog(1)\n"
            "with safety.suspended():\n    time.sleep(4)\nprint('alive')", timeout=30)
    assert r.returncode == 0 and "alive" in r.stdout


def test_supervisor_reopens_after_a_crash_and_logs_it(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "support_dir", lambda: tmp_path)
    notes, runs = [], []
    monkeypatch.setattr(safety, "notify", notes.append)
    codes = iter([int(signal.SIGSEGV), 0])

    def fake_call(cmd, env=None):
        runs.append(env.get("ROMROT_RESUME_ROM"))
        if len(runs) == 1:  # the crashing run left its "what was I doing" note
            (tmp_path / "Logs").mkdir(exist_ok=True)
            (tmp_path / "Logs" / "last-session.json").write_text(
                '{"rom": "/x/art.exe", "frame": 155, "seed": 1, "settings": {"engine": "vector", "domain": "ram"}}')
        return next(codes)

    monkeypatch.setattr(safety.subprocess, "call", fake_call)
    assert safety.supervise(["bench"], "/start.nes") == 0
    assert runs == [ "/start.nes", "/x/art.exe"]  # reopened the cart that was loaded when it died
    log = (tmp_path / "Logs" / "crashes.log").read_text()
    assert "SIGSEGV" in log and "frame=155" in log and "vector" in log
    assert notes and "VECTOR/RAM" in notes[0]


def test_supervisor_gives_up_on_a_crash_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "support_dir", lambda: tmp_path)
    monkeypatch.setattr(safety, "notify", lambda m: None)
    monkeypatch.setattr(safety.subprocess, "call", lambda cmd, env=None: int(signal.SIGSEGV))
    assert safety.supervise(["bench"]) == int(signal.SIGSEGV)


@pytest.fixture(scope="module")
def cube_cart(tmp_path_factory):
    from romrot import ways
    d = tmp_path_factory.mktemp("cube")
    (d / "cube.obj").write_text(CUBE)
    out, _, _ = ways.make([d / "cube.obj"], d / "cube.exe", log=lambda m: None)
    assert Path(str(out) + ".map.json").exists()
    return str(out)


def test_psx_player_code_is_fenced_off_from_ram_blasts(cube_cart):
    from romrot.live import Live
    lv = Live(cube_cart, seed=1)
    ram = lv.domains["ram"]
    assert (0x10000, 0x10000) != ram.prot.protected[0] and ram.prot.protected[0][0] == 0x10000
    before = ram.read(0x100C0, 1)
    lv._apply({"kind": "set", "addr": 0x100C0, "data": "ff" if before != b"\xff" else "00", "domain": "ram"})
    assert ram.read(0x100C0, 1) == before  # the byte that used to segfault pcsx_rearmed (VECTOR, seed 1, blast 32)
    lv._apply({"kind": "set", "addr": 0x20000, "data": "5a", "domain": "ram"})
    assert ram.read(0x20000, 1) == b"\x5a"  # everything past the code still breaks


def test_psx_wiggle_hits_the_art_not_the_player(cube_cart):
    from romrot.live import Live
    lv = Live(cube_cart, seed=1)
    dom = lv.wiggle_dom()
    assert dom.name == "ram" and dom.lo >= 0x10000 + 0x100 and dom.hi <= dom.size


def test_psx_survives_vector_and_wiggle(cube_cart):
    from romrot.controls import ControlBus
    from romrot.live import Live
    lv = Live(cube_cart, seed=1, engine="vector", domain="ram", radius="chunk", step=32, length=1024, intensity=744, every=5)
    bus = ControlBus(lv)
    bus.fire("start", source="t")
    bus.fire("wiggle", "on", "t")
    for _ in range(400):
        lv.frame()
    assert lv.n == 400
