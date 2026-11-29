"""the Workbench's frame pacer holds the console rate and skips drawing, not emulation, when late."""
from romrot.bench import Pacer


def _run(draw_cost, frames=600, fps=60.0):
    t = [0.0]
    pc = Pacer(clock=lambda: t[0], sleep=lambda d: t.__setitem__(0, t[0] + d))
    drawn = 0
    for _ in range(frames):
        t[0] += 0.001  # emulation
        if not pc.behind():
            t[0] += draw_cost
            drawn += 1
        pc.wait(fps)
    return t[0], drawn, pc


def test_fast_draw_runs_at_console_rate_without_skips():
    t, drawn, pc = _run(0.004)
    assert abs(t - 10.0) < 0.05 and drawn == 600 and pc.skipped == 0


def test_slow_draw_still_hits_console_rate_by_skipping_draws():
    t, drawn, pc = _run(0.033)  # drawing the face costs two frames
    assert abs(t - 10.0) < 0.2, t
    assert 150 < drawn < 600 and pc.skipped == 600 - drawn


def test_never_more_than_three_skips_in_a_row():
    t = [0.0]
    pc = Pacer(clock=lambda: t[0], sleep=lambda d: t.__setitem__(0, t[0] + d))
    run = worst = 0
    for _ in range(300):
        t[0] += 0.1  # hopelessly slow
        if pc.behind():
            run += 1
        else:
            run = 0
        worst = max(worst, run)
        pc.wait(60)
    assert worst <= Pacer.MAX_SKIP
