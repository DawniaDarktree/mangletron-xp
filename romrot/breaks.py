"""Break detector: notice when a corrupted game has died so the caller can rewind to just before.

Fed one frame at a time, it keeps a per-frame metric and flags "broke at frame N" when, for `hold` frames in a row,
the picture is:
- black:  mean brightness under `black_luma` and nothing brighter than `black_max`;
- flat:   a single colour (any colour, e.g. a solid backdrop after the PPU gives up);
- frozen: identical to the previous frame, but only if the picture changed at least `min_moves` times in the
          `motion_window` frames before the freeze began (a still title screen or test card is not a break);
- stalled: the core stopped delivering new video (it ran but sent no frame), when the caller passes `advanced`.
Bad runs only count while `armed` (callers pass `armed=live.active`), and a freeze only counts if it began while
armed: a boot logo that scrolls and then stops before corruption starts is not a crash. N is the first frame of the run, so `Live.rewind_to(N - margin)` lands before the trouble started.
"""
from collections import deque

import numpy as np

KINDS = ("black", "flat", "frozen", "stalled")


def frame_metric(f, prev=None):
    """Cheap per-frame numbers: mean luma, max luma, single colour?, same as the previous frame?"""
    a = np.asarray(f, dtype=np.uint8)
    luma = a[..., :3].astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    flat = bool((a == a[:1, :1]).all())
    same = prev is not None and prev.shape == a.shape and bool(np.array_equal(prev, a))
    return {"luma": float(luma.mean()), "max": float(luma.max()), "flat": flat, "same": same}


MOSTLY_FLAT = 0.7   # one colour covering more than this share of the screen = a mostly-flat wash
MOSTLY_FLAT_GAIN = 0.15  # ...unless the clean picture was already that flat (a logo on a plain backdrop)


def dominant_share(f):
    """Share of the screen covered by its most common colour (0..1)."""
    a = np.asarray(f, dtype=np.uint8)[..., :3].reshape(-1, 3).astype(np.int32)
    _, counts = np.unique(a[:, 0] * 65536 + a[:, 1] * 256 + a[:, 2], return_counts=True)
    return counts.max() / float(len(a))


def flat_reason(frame, clean=None):
    """Why a kept still would read as "nothing there", or None (mash-art, graffiti):
    blank (one colour / no contrast), black, crash-grey (one colour over 90%), mostly-flat (one colour over 70%,
    and clearly flatter than `clean` when given). Field note 2026-10-26: graffiti landed flat grey, mash mostly green."""
    m = frame_metric(frame)
    if m["flat"] or np.asarray(frame).std() < 3:
        return "blank"
    if m["luma"] < 6.0 and m["max"] < 24.0:
        return "black"
    share = dominant_share(frame)
    if share > 0.9:
        return "crash-grey"
    if share > MOSTLY_FLAT and (clean is None or share > dominant_share(clean) + MOSTLY_FLAT_GAIN):
        return "mostly-flat"
    return None


class BreakDetector:
    def __init__(self, hold=90, black_luma=6.0, black_max=24.0, motion_window=120, min_moves=10):
        self.hold, self.black_luma, self.black_max, self.motion_window = hold, black_luma, black_max, motion_window
        self.min_moves = min_moves
        self.reset()

    def reset(self, frame=0):
        """Forget history (call after a rewind). `frame` = number of the next frame you'll feed."""
        self.n = frame
        self.prev = None
        self.runs = dict.fromkeys(KINDS, 0)
        self.moves = deque(maxlen=max(1, self.min_moves))  # frame numbers where the picture last changed
        self.still_since = None   # first frame of the current unchanged stretch
        self.armed_since = None   # first frame of the current armed stretch
        self.broke = None      # (frame, kind) once flagged
        self.metric = None     # the latest per-frame metric

    def _was_moving(self, since):
        """Did the picture change `min_moves` times in the window before frame `since`?"""
        return len(self.moves) >= self.min_moves and self.moves[0] >= since - self.motion_window

    def update(self, f, advanced=True, armed=True):
        """Feed the next frame. Returns (frame, kind) the first time a break is confirmed, else None."""
        m = frame_metric(f, self.prev)
        m["frame"] = self.n
        if not m["same"]:
            self.still_since = self.n + 1
            if self.prev is not None:
                self.moves.append(self.n)
        if not armed:
            self.armed_since = None
        elif self.armed_since is None:
            self.armed_since = self.n
        frozen = (m["same"] and armed and self.still_since >= self.armed_since and self._was_moving(self.still_since))
        flags = {"black": m["luma"] < self.black_luma and m["max"] < self.black_max, "flat": m["flat"],
                 "frozen": frozen, "stalled": not advanced}
        for k in KINDS:
            self.runs[k] = self.runs[k] + 1 if flags[k] and armed else 0
        m["runs"] = dict(self.runs)
        # 0..1 "how dead" score: the longest bad run as a fraction of `hold`
        m["score"] = min(1.0, max(self.runs.values()) / float(self.hold))
        self.metric = m
        self.prev = np.asarray(f, dtype=np.uint8).copy()
        hit = None
        if self.broke is None:
            for k in KINDS:
                if self.runs[k] >= self.hold:
                    # a freeze shows its picture once before the identical copies start: report that first frame
                    self.broke = (self.n - self.runs[k] + 1 - (k == "frozen"), k)
                    hit = self.broke
                    break
        self.n += 1
        return hit
