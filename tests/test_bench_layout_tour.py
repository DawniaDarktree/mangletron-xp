"""Workbench face layout (nothing sits on the game well, nothing overlaps) and the "?" tour (every control is
explained; the tour runs under SDL's dummy driver and never touches the game)."""
import os
import subprocess
import sys
from pathlib import Path

from romrot.bench import MINI_KNOBS, SCREEN, W, H, layout
from romrot.tour import STEPS, RECTS, target_rect

ROOT = Path(__file__).resolve().parent.parent
NES = ROOT / "roms" / "thirdparty" / "nrom-template.nes"


def _box(w):
    if w.kind == "knob":  # rect = (cx, cy, r); include the LED ring
        cx, cy, r = w.rect
        return (cx - r - 13, cy - r - 13, 2 * r + 26, 2 * r + 26)
    return w.rect


def _hit(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def test_no_control_sits_on_the_game_well_or_off_the_face():
    well = (SCREEN[0] - 12, SCREEN[1] - 12, SCREEN[2] + 24, SCREEN[3] + 24)
    for w in layout().values():
        if w.kind in ("slot", "pin", "pinctl"):  # drawer thumbnails and the DIRTY PINS tray live on the well by design (hidden until opened)
            continue
        b = _box(w)
        assert not _hit(b, well), "%s overlaps the game well" % w.id
        assert b[0] >= 0 and b[1] >= 0 and b[0] + b[2] <= W and b[1] + b[3] <= H, "%s is off the face" % w.id


def test_no_two_controls_overlap():
    ws = [w for w in layout().values() if w.kind != "slot"]
    for i, a in enumerate(ws):
        for b in ws[i + 1:]:
            ba, bb = _box(a), _box(b)
            if a.kind == "knob":  # LED rings may graze a neighbour's bevel: compare the knob discs only
                ba = (a.rect[0] - a.rect[2], a.rect[1] - a.rect[2], 2 * a.rect[2], 2 * a.rect[2])
            if b.kind == "knob":
                bb = (b.rect[0] - b.rect[2], b.rect[1] - b.rect[2], 2 * b.rect[2], 2 * b.rect[2])
            assert not _hit(ba, bb), "%s overlaps %s" % (a.id, b.id)


def test_tour_explains_every_control():
    ids = {i for s in STEPS if s[2] and s[2][0] == "ids" for i in s[2][1]}
    pads = {w.id for w in layout().values() if w.kind == "pad"}
    skip = {"help"} | pads | {w.id for w in layout().values() if w.kind == "slot"}
    missing = [w for w in layout() if w not in ids and w not in skip]
    assert not missing, "tour does not cover: %s" % missing
    assert set(MINI_KNOBS) <= ids
    ws = layout()
    for s in STEPS:  # every spotlight stays on the face
        for r in target_rect(s, ws) or ():
            assert r[0] >= 0 and r[1] >= 0 and r[0] + r[2] <= W and r[1] + r[3] <= H, s[0]
    assert set(RECTS) >= {"screen", "pads"}


def test_tour_runs_headless_and_leaves_the_game_alone(tmp_path):
    n = len(STEPS)
    rows = ["5:click:help"] + ["%d:key:right" % (8 + 3 * i) for i in range(n)]
    rows += ["%d:shot:%s" % (20, tmp_path / "mid.png"), "%d:quit" % (8 + 3 * (n + 2))]
    env = dict(os.environ, SDL_VIDEODRIVER="dummy")
    r = subprocess.run([sys.executable, "-m", "romrot", "bench", str(NES), "--skin", "hypercandy", "--script", ",".join(rows)],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stderr[-800:]
    assert "0 bus changes" in r.stdout + r.stderr  # tour keys/clicks never reach the control bus
    assert (tmp_path / "mid.png").exists()
