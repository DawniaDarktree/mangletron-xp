"""`romrot gb-video`: turn a video into a real Game Boy Color ROM (MBC5, up to 8 MB) that plays it.

Per frame: 160 x (8*rows) pixels as 8x8 tiles, 8 BG palettes of 4 colours (15-bit RGB), one palette per tile;
every tile is stored (no dedupe), so the screen is always full detail. The player (romrot/gb/gbvideo.asm)
double-buffers two screens in VRAM and copies each frame with VBlank-only HDMA, per a schedule built here.
Trade-off: VBlanks per frame (fps) vs tile rows per frame (picture height); see plan().
Deterministic: fixed ffmpeg filters, seeded k-means, no other randomness."""
from . import platform
import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np

from . import spawn
from .formats import _fix_gb
from .gbcplayers import video_player
from .nesart import oklab

W, COLS, MAX_ROWS = 160, 20, 18
GB_FPS = 4194304 / 70224  # 59.7275
BANK = 16384
MAX_BANKS = 512  # MBC5 8 MB
EMU_OPTIONS = {"sameboy_color_correction_mode": "off"}  # show the ROM's true 15-bit colours

# VBlank time in "HDMA block" units (16 bytes = 32 dots; VBlank = 4560 dots). Kept below the 142 maximum.
BUDGET, OP_COST, PAL_COST = 120, 1, 16
OP_DMA, OP_WAIT, OP_SWAP, OP_END = 0, 1, 2, 3


def blocks_needed(rows):
    n = COLS * rows
    return 2 * rows + n  # attribute rows (32 B) + tiles (16 B)


def schedule(rows, vblanks):
    """List of ops for one video frame, or None if it does not fit in `vblanks` VBlanks."""
    n, top = COLS * rows, (MAX_ROWS - rows) // 2
    half = (n + 1) // 2
    segs = [[64, 1, 0x9800 + top * 32, 0x9C00 + top * 32, 2 * rows],          # attributes -> VRAM bank 1 map
            [64 + 32 * rows, 0, 0x8000, 0x8C00, half],                        # tiles -> VRAM bank 0
            [64 + 32 * rows + 16 * half, 1, 0x8000, 0x8C00, n - half]]        # tiles -> VRAM bank 1
    segs = [s for s in segs if s[4]]
    ops = []
    for slot in range(vblanks):
        ops.append((OP_WAIT,))
        room = BUDGET - (PAL_COST if slot == vblanks - 1 else 0)
        while segs and room > OP_COST:
            s = segs[0]
            k = min(s[4], room - OP_COST, 128)
            ops.append((OP_DMA, s[0], s[1], s[2], s[3], k))
            room -= k + OP_COST
            s[0] += 16 * k
            s[2] += 16 * k
            s[3] += 16 * k
            s[4] -= k
            if not s[4]:
                segs.pop(0)
    if segs:
        return None
    return ops + [(OP_SWAP,), (OP_END,)]


def plan(fps=15.0, rows=None):
    """(vblanks per frame, tile rows): fps sets the VBlanks; rows default to the most that fit."""
    v = max(1, int(round(GB_FPS / fps)))
    if rows is None:
        rows = next((r for r in range(MAX_ROWS, 0, -1) if schedule(r, v)), None)
        if rows is None:
            raise ValueError("%.1f fps is too fast; try 30 or lower" % fps)
    elif not 1 <= rows <= MAX_ROWS or not schedule(rows, v):
        best = next((r for r in range(MAX_ROWS, 0, -1) if schedule(r, v)), 0)
        raise ValueError("%d tile rows do not fit at %.1f fps (max %d rows; lower --fps for more)" % (rows, GB_FPS / v, best))
    return v, rows


def frame_size(rows):
    return 64 + 32 * rows + 16 * COLS * rows


# ---------------------------------------------------------------- video in
def read_video(path, fps, rows, seconds=None, start=0.0):
    """ffmpeg -> list of (8*rows, 160, 3) uint8 frames; centre-cropped, looped if the clip is shorter."""
    ff = platform.which_ffmpeg()
    if not ff:
        raise RuntimeError(platform.ffmpeg_missing_message())
    h = 8 * rows
    cmd = [ff, "-v", "error", "-nostdin"]
    if seconds:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-ss", str(start), "-i", str(path)]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-an", "-vf", "fps=%.6f,scale=%d:%d:force_original_aspect_ratio=increase:flags=area,crop=%d:%d" % (fps, W, h, W, h),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = spawn.capture(cmd)
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, W, 3)
    if not len(frames):
        raise ValueError("no frames decoded from %s" % path)
    return list(frames)


# ---------------------------------------------------------------- colour
def rgb15_to_rgb8(c):
    """15-bit GBC colours (..., 3) of 0-31 -> 0-255, as SameBoy shows them with colour correction off."""
    c = np.asarray(c, np.int64)
    return ((c << 3) | (c >> 2)).astype(np.uint8)


def candidates(frames, k=64, seed=0):
    """Clip-wide colour candidates: k-means in OKLab over sampled pixels, snapped to 15-bit and deduped."""
    px = np.concatenate([f.reshape(-1, 3) for f in frames[::max(1, len(frames) // 24)]]).astype(np.float64) / 255
    r = np.random.RandomState(seed)
    px = px[r.choice(len(px), min(len(px), 40000), replace=False)]
    lab = oklab(px)
    cent = lab[r.choice(len(lab), 1)]
    for _ in range(k - 1):  # k-means++ seeding
        d = ((lab[:, None] - cent[None]) ** 2).sum(2).min(1)
        if not d.sum() > 0:  # fewer distinct colours than k (a re-fed console frame): every one is a centre already
            break
        cent = np.vstack([cent, lab[r.choice(len(lab), 1, p=d / d.sum())]])
    k = len(cent)
    for _ in range(12):
        a = ((lab[:, None] - cent[None]) ** 2).sum(2).argmin(1)
        for j in range(k):
            if (a == j).any():
                cent[j] = lab[a == j].mean(0)
    # back to sRGB via the mean member colour (avoids an inverse OKLab), snap to 5 bits
    a = ((lab[:, None] - cent[None]) ** 2).sum(2).argmin(1)
    cols = [np.round(px[a == j].mean(0) * 31) for j in range(k) if (a == j).any()]
    cols += [np.zeros(3), np.full(3, 31.0)]  # always offer black and white
    return np.unique(np.array(cols, np.int64), axis=0)


def _greedy(E, picks=4, passes=2):
    """Choose `picks` columns of E (pixels x candidates) minimising sum of per-pixel min."""
    S = []
    for _ in range(picks):
        cur = E[:, S].min(1) if S else np.full(len(E), np.inf)
        S.append(int(np.minimum(cur[:, None], E).sum(0).argmin()))
    for _ in range(passes):
        for i in range(picks):
            rest = S[:i] + S[i + 1:]
            cur = E[:, rest].min(1)
            S[i] = int(np.minimum(cur[:, None], E).sum(0).argmin())
    return S


def fit_palettes(lab, cand_lab, npal, prev=None, iters=6):
    """Per frame: npal palettes (4 candidate indices each) + palette per tile. lab: (H, 160, 3)."""
    rows = lab.shape[0] // 8
    E = ((lab.reshape(-1, 1, 3) - cand_lab[None]) ** 2).sum(2)                    # pixels x candidates
    ET = E.reshape(rows, 8, COLS, 8, -1).swapaxes(1, 2).reshape(rows * COLS, 64, -1)  # tiles x 64 x cands

    def tile_err(pals):
        return np.stack([ET[:, :, p].min(2).sum(1) for p in pals], 1)

    def refine(pals):
        for _ in range(iters):
            assign = tile_err(pals).argmin(1)
            new = [_greedy(ET[assign == j].reshape(-1, E.shape[1])) if (assign == j).any() else pals[j] for j in range(npal)]
            if new == pals:
                break
            pals = new
        te = tile_err(pals)
        return te.min(1).sum(), pals, te.argmin(1)

    pals = [_greedy(E)]
    while len(pals) < npal:
        worst = np.argsort(-tile_err(pals).min(1), kind="stable")[:max(4, len(ET) // npal)]
        pals.append(_greedy(ET[worst].reshape(-1, E.shape[1])))
    best = refine(pals)
    if prev is not None:  # warm start from the last frame: steadier colours when it is as good
        warm = refine([list(p) for p in prev])
        if warm[0] <= best[0] * 1.02:
            best = warm
    return best[1], best[2]


BAYER4 = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) + 0.5) / 16 - 0.5


def convert_frame(rgb, cands, npal, prev=None, dither="none"):
    """One frame -> dict(palettes (npal x 4 x 3 15-bit), tile_pal (tiles,), idx (H, 160) 0-3) + chosen candidates."""
    h = rgb.shape[0]
    f = rgb.astype(np.float64) / 255
    cand_lab = oklab(cands / 31.0)
    pals, tpal = fit_palettes(oklab(f), cand_lab, npal, prev)
    if dither == "ordered":
        f = np.clip(f + np.tile(BAYER4, (h // 4, W // 4))[:, :, None] * (1 / 8), 0, 1)
    lab = oklab(f)
    plab = cand_lab[np.array(pals)]                                                 # npal x 4 x 3
    pt = np.repeat(np.repeat(tpal.reshape(h // 8, COLS), 8, 0), 8, 1)                # (H, 160) palette of each pixel
    idx = ((lab[:, :, None] - plab[pt]) ** 2).sum(3).argmin(2).astype(np.uint8)
    return dict(pal_cands=pals, palettes=cands[np.array(pals)], tile_pal=tpal, idx=idx)


# ---------------------------------------------------------------- encode / decode
def encode_frame(fr, rows):
    """Frame bytes as stored in ROM: palettes, attribute rows, bank-0 tiles, bank-1 tiles."""
    n = COLS * rows
    half = (n + 1) // 2
    pal = np.zeros((8, 4, 3), np.int64)
    pal[:len(fr["palettes"])] = fr["palettes"]
    pal_b = (pal[:, :, 0] | pal[:, :, 1] << 5 | pal[:, :, 2] << 10).astype("<u2").tobytes()
    attr = np.zeros((rows, 32), np.uint8)
    k = np.arange(n).reshape(rows, COLS)
    attr[:, :COLS] = fr["tile_pal"].reshape(rows, COLS) | ((k >= half) << 3)
    t = fr["idx"].reshape(rows, 8, COLS, 8).swapaxes(1, 2).reshape(n, 8, 8)
    tiles = np.stack([np.packbits(t & 1, axis=2)[:, :, 0], np.packbits(t >> 1, axis=2)[:, :, 0]], 2)  # n x 8 rows x (lo, hi)
    return pal_b + attr.tobytes() + tiles.tobytes()


def decode_frame(blob, rows):
    """What the GBC shows for one stored frame: (144, 160, 3) uint8 (letterbox rows black)."""
    n = COLS * rows
    b = np.frombuffer(blob, np.uint8)
    pal = np.frombuffer(b[:64].tobytes(), "<u2").astype(np.int64).reshape(8, 4)
    pal = rgb15_to_rgb8(np.stack([pal & 31, (pal >> 5) & 31, (pal >> 10) & 31], 2))
    attr = b[64:64 + 32 * rows].reshape(rows, 32)[:, :COLS] & 7
    tiles = b[64 + 32 * rows:64 + 32 * rows + 16 * n].reshape(n, 8, 2)
    bits = np.unpackbits(tiles, axis=2).reshape(n, 8, 2, 8)
    idx = (bits[:, :, 0] | (bits[:, :, 1] << 1)).reshape(rows, COLS, 8, 8).swapaxes(1, 2).reshape(8 * rows, W)
    pt = np.repeat(np.repeat(attr, 8, 0), 8, 1)
    out = np.zeros((8 * MAX_ROWS, W, 3), np.uint8)
    top = (MAX_ROWS - rows) // 2
    out[8 * top:8 * (top + rows)] = pal[pt, idx]
    return out


def map_init(rows):
    """Static tile maps (tile numbers) + initial attributes for buffers A and B: 4 x 576 bytes."""
    n, top = COLS * rows, (MAX_ROWS - rows) // 2
    half = (n + 1) // 2
    out = []
    for buf in (0, 1):
        tm = np.full((MAX_ROWS, 32), 191 if buf == 0 else 127, np.uint8)    # blank slot 191 of each buffer
        at = np.full((MAX_ROWS, 32), 7, np.uint8)                          # letterbox: palette 7 (black)
        k = np.arange(n).reshape(rows, COLS)
        slot = np.where(k >= half, k - half, k)
        tm[top:top + rows, :COLS] = slot if buf == 0 else (192 + slot) & 255
        at[top:top + rows] = 0
        at[top:top + rows, :COLS] = (k >= half) << 3
        out += [tm.tobytes(), at.tobytes()]
    return b"".join(out)


# ---------------------------------------------------------------- ROM
def build_rom(blobs, rows, vblanks, title="ROMROT VIDEO"):
    """MBC5 GBC ROM bytes + layout dict."""
    fsz = frame_size(rows)
    per_bank = BANK // fsz
    data_banks = math.ceil(len(blobs) / per_bank)
    banks = 2
    while banks < data_banks + 1:
        banks *= 2
    if banks > MAX_BANKS:
        raise ValueError("%d frames need %d banks; MBC5 holds 8 MB (%d frames at this size). Use fewer --seconds or --fps."
                         % (len(blobs), data_banks + 1, (MAX_BANKS - 1) * per_bank))
    ops = schedule(rows, vblanks)
    bank0 = video_player(len(blobs), fsz, ops, map_init(rows), title)
    rom = bytearray(bank0) + bytearray(b"\xff" * (BANK * (banks - 1)))
    layout = []
    for i, blob in enumerate(blobs):
        b, j = divmod(i, per_bank)
        off = BANK * (1 + b) + j * fsz
        rom[off:off + fsz] = blob
        layout.append(off)
    rom[0x148] = int(math.log2(banks)) - 1
    rom[0x149] = 0
    _fix_gb(rom)
    return bytes(rom), dict(frame_size=fsz, frames_per_bank=per_bank, banks=banks, frame_offsets=layout, ops=len(ops))


def make_video_rom(video, out, fps=15.0, rows=None, seconds=None, start=0.0, dither="none", previews=None, log=None):
    vblanks, rows = plan(fps, rows)
    real_fps = GB_FPS / vblanks
    frames = read_video(video, real_fps, rows, seconds, start)
    npal = 8 if rows == MAX_ROWS else 7  # palette 7 = black letterbox
    cands = candidates(frames)
    blobs, prev = [], None
    for i, f in enumerate(frames):
        fr = convert_frame(f, cands, npal, prev, dither)
        prev = fr["pal_cands"]
        blobs.append(encode_frame(fr, rows))
        if log and i % 25 == 0:
            log("frame %d/%d" % (i, len(frames)))
    rom, lay = build_rom(blobs, rows, vblanks)
    out = Path(out)
    out.write_bytes(rom)
    meta = dict(source=str(video), fps=real_fps, vblanks_per_frame=vblanks, rows=rows, height=8 * rows,
                frames=len(blobs), dither=dither, seconds=seconds, start=start, colours_in_clip=len(cands), **lay)
    from .hood import with_regions
    meta = with_regions(meta)
    out.with_name(out.name + ".map.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if previews:
        from .frames import write_mp4
        write_mp4([decode_frame(b, rows) for b in blobs], previews, fps=real_fps, scale=3)
    return blobs, meta


# ---------------------------------------------------------------- checking playback
def stored_frames(rom, meta):
    """Decode every frame stored in a gb-video ROM (what the screen should show)."""
    fsz, rows = meta["frame_size"], meta["rows"]
    return [decode_frame(rom[o:o + fsz], rows) for o in meta["frame_offsets"]]


def playback_indices(captured, expected):
    """For each captured emulator frame: index of the stored frame it equals exactly, -1 if blank, None if neither."""
    keyed = {}
    for i, e in enumerate(expected):
        keyed.setdefault(e.tobytes(), i)
    return [keyed.get(np.ascontiguousarray(f).tobytes(), -1 if f.max() < 10 else None) for f in captured]
