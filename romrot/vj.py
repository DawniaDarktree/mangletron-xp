"""`romrot vj`: an unattended auto-VJ loop (seed of the north star).

plan_timeline() is pure and seeded: it cuts the run into segments, each one a ROM, a length, a transition into the
next segment (crossfade or hard cut) and a list of live events. The events are slow LFOs (intensity and Error Delay
breathe on sine waves with their own period and phase) plus occasional jumps (engine, domain, restore). The timeline
is written next to the MP4 as JSON, and `--timeline` re-renders it exactly.

render() plays each segment headlessly in its own process (one libretro core per process), then mixes the frames:
letterboxed onto one canvas, crossfaded or cut, written as one long MP4. `--window` also shows it fullscreen.
"""
import json
import math
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .corrupt import sha1
from .frames import Mp4Writer

VJ_VERSION = 1
FPS = 60
CANVAS = (768, 720)  # W x H, 4:3-ish; NES 256x240 lands on an exact 3x
ENGINE_POOL = ["nightmare", "hellgenie", "freeze", "pipe", "distortion", "cluster", "lerp", "smash", "shift", "swap", "vector"]
DOMAIN_WEIGHT = {"ram": 3, "vram": 3, "palette": 3, "nametable": 3, "oam": 1, "hram": 1, "chr": 2, "bank0": 1, "banked": 1,
                 "prg": 1, "rom": 1, "save_ram": 0}
FADE_FRAMES = 90


def probe_domains(rom):
    out = subprocess.run([sys.executable, "-m", "romrot", "live", str(rom), "--list-domains"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, universal_newlines=True).stdout
    names = [ln.split()[0] for ln in out.splitlines() if (" live memory" in ln or " ROM," in ln) and ln.split()]
    names = [n for n in names if DOMAIN_WEIGHT.get(n, 1) > 0]
    return names or ["ram"]


def _pick_domain(rng, doms):
    return rng.choices(doms, [DOMAIN_WEIGHT.get(d, 1) for d in doms])[0]


def _preset_segment(rng, preset, favs, rejs):
    """The part of a segment that comes from a preset: a frozen copy of its recipe, so a saved timeline re-renders the
    same even if the library changes later."""
    r = preset["recipe"]
    return {"slug": preset["slug"], "name": preset["name"], "seed": r.get("seed", 1), "warm": r.get("warm", 0),
            "static": r.get("static", []), "live": r.get("live"), "made_on_sha1": preset["made_on"]["sha1"]}


def plan_timeline(roms, minutes, seed=1, domains=None, seg_seconds=(8, 16), fade_chance=0.6, presets=None, favs=(), rejs=()):
    """roms: list of paths; domains: {path: [names]}. presets: {rom path: [preset dicts that suit it]}; when given,
    each segment plays a preset (favourites likelier, rejects never) instead of a raw random engine/domain.
    Returns the timeline dict (JSON-able)."""
    rng = random.Random(seed)
    total = int(round(minutes * 60 * FPS))
    segs, t, last = [], 0, None
    order = []
    while t < total:
        if not order:
            order = list(range(len(roms)))
            rng.shuffle(order)
            if len(order) > 1 and order[0] == last:
                order.append(order.pop(0))
        i = order.pop(0)
        last = i
        n = min(int(rng.uniform(*seg_seconds) * FPS), total - t)
        if total - t - n < 4 * FPS:  # don't leave a stub
            n = total - t
        rom = str(roms[i])
        doms = (domains or {}).get(rom) or ["ram"]
        if presets is not None:
            from . import presets as PR
            pr = PR.pick(rng, presets[rom], favs, rejs)[0]
            ps = _preset_segment(rng, pr, favs, rejs)
            ps["rom_is_made_on"] = sha1(Path(rom).read_bytes()) == pr["made_on"]["sha1"]
            lay = ((pr["recipe"].get("live") or {}).get("layers") or [{}])[0]
            s = {"rom": rom, "sha1": sha1(Path(rom).read_bytes()), "start": t, "frames": n, "seed": ps["seed"], "preset": ps,
                 "engine": lay.get("engine", "-"), "domain": lay.get("domain", "static"), "intensity": lay.get("intensity", 0),
                 "every": lay.get("every", 0), "warm": rng.randrange(0, 10 * FPS) if not ps["warm"] else ps["warm"],
                 "transition": "fade" if (rng.random() < fade_chance and n > 2 * FADE_FRAMES) else "cut", "events": [], "lfo": None}
            segs.append(s)
            t += n
            continue
        s = {"rom": rom, "sha1": sha1(Path(rom).read_bytes()), "start": t, "frames": n, "seed": rng.randrange(1, 10 ** 6),
             "engine": rng.choice(ENGINE_POOL), "domain": _pick_domain(rng, doms),
             "warm": rng.randrange(0, 10 * FPS),  # clean frames played unseen first, so slideshows aren't always on slide 1
             "transition": "fade" if (rng.random() < fade_chance and n > 2 * FADE_FRAMES) else "cut", "events": []}
        base_i, amp_i = rng.randint(4, 24), rng.randint(2, 20)
        per_i, ph_i = rng.uniform(5, 14) * FPS, rng.uniform(0, 2 * math.pi)
        base_e, amp_e = rng.randint(24, 60), rng.randint(0, 20)
        per_e, ph_e = rng.uniform(8, 20) * FPS, rng.uniform(0, 2 * math.pi)
        s["lfo"] = {"intensity": [base_i, amp_i, round(per_i), round(ph_i, 3)], "every": [base_e, amp_e, round(per_e), round(ph_e, 3)]}
        s["intensity"] = max(1, base_i)
        s["every"] = base_e
        ev, cur_i, cur_e = [], s["intensity"], s["every"]
        step = 30
        jumps = {f for f in range(2 * FPS, n, FPS) if rng.random() < 0.18}  # about one jump per 5 s
        for f in range(step, n, step):
            ii = max(1, int(round(base_i + amp_i * math.sin(2 * math.pi * f / per_i + ph_i))))
            ee = max(8, int(round(base_e + amp_e * math.sin(2 * math.pi * f / per_e + ph_e))))
            if ii != cur_i:
                ev.append([f, "intensity=%d" % ii])
                cur_i = ii
            if ee != cur_e:
                ev.append([f, "every=%d" % ee])
                cur_e = ee
            for j in sorted(x for x in jumps if f - step < x <= f):
                kind = rng.choice(["engine", "engine", "domain", "restore"])
                if kind == "engine":
                    ev.append([j, "engine=" + rng.choice(ENGINE_POOL)])
                elif kind == "domain":
                    ev.append([j, "domain=" + _pick_domain(rng, doms)])
                else:
                    ev.append([j, "restore"])
        ev.sort(key=lambda e: e[0])
        s["events"] = ev
        segs.append(s)
        t += n
    return {"romrot_vj": VJ_VERSION, "seed": seed, "fps": FPS, "frames": total, "canvas": list(CANVAS), "fade_frames": FADE_FRAMES,
            "segments": segs}


# -- segment worker (runs in its own process) ---------------------------------------------------------------------
def render_segment(seg, out_npy, extra=0):
    """Play one segment (+ `extra` trailing frames for the crossfade) and save the RGB frames as .npy."""
    if seg.get("preset"):
        with tempfile.TemporaryDirectory(prefix="romrot-vjpreset-") as td:
            return _render_preset_segment(seg, out_npy, extra, td)
    return _render_plain_segment(seg, out_npy, extra)


def _render_preset_segment(seg, out_npy, extra, td):
    """A preset segment: its static layers go into a patched copy of the ROM, its live layers play with their own
    swap schedule (layer 0 first, the rest as timed events) from `start_at` (after the warm-up frames)."""
    from . import presets as PR
    from .live import Live
    p = seg["preset"]
    x = {"slug": p["slug"], "console": None, "made_on": {"sha1": p["made_on_sha1"]},
         "recipe": {"static": p["static"], "live": p["live"], "seed": p["seed"], "warm": 0}}
    from . import hunt as H
    kind = H.kind_of(seg["rom"])
    x["console"] = kind
    rom = Path(td) / Path(seg["rom"]).name
    PR.materialize(x, seg["rom"], rom)
    x["recipe"]["warm"] = 0
    st, evs, start, seed = PR.live_plan(x, seg["frames"] + extra)
    lv = Live(str(rom), seed=seed, options=H.GBC_OPTIONS if kind == "gbc" else None, **st)
    for _ in range(seg.get("warm", 0)):
        lv.frame()
    pending = sorted([(start, "start")] + evs if start is not None else [], key=lambda e: e[0])
    k, n, arr = 0, seg["frames"] + extra, None
    try:
        for i in range(n):
            while k < len(pending) and pending[k][0] <= i:
                try:
                    lv.event(pending[k][1])
                except ValueError:
                    pass
                k += 1
            f = lv.frame()
            if arr is None:
                arr = np.lib.format.open_memmap(out_npy, mode="w+", dtype=np.uint8, shape=(n,) + f.shape)
            arr[i] = f
        arr.flush()
    finally:
        lv.close()
    return n


def _render_plain_segment(seg, out_npy, extra=0):
    from .live import Live
    lv = Live(seg["rom"], seed=seg["seed"], engine=seg["engine"], domain=seg["domain"], intensity=seg["intensity"], every=seg["every"])
    for _ in range(seg.get("warm", 0)):
        lv.frame()
    lv.start()
    evs = list(seg["events"])
    k, n = 0, seg["frames"] + extra
    arr = None
    for i in range(n):
        while k < len(evs) and evs[k][0] <= i:
            try:
                lv.event(evs[k][1])
            except ValueError:  # e.g. a domain this core doesn't have: skip the jump, keep going
                pass
            k += 1
        f = lv.frame()
        if arr is None:
            arr = np.lib.format.open_memmap(out_npy, mode="w+", dtype=np.uint8, shape=(n,) + f.shape)
        arr[i] = f
    arr.flush()
    return n


def _fit(frames, size=CANVAS):
    """Nearest-neighbour letterbox of (n,h,w,3) onto a black canvas."""
    cw, ch = size
    h, w = frames.shape[1:3]
    sc = min(cw / w, ch / h)
    if sc >= 1:
        sc = int(sc)  # integer scale keeps pixels crisp
    nw, nh = int(w * sc), int(h * sc)
    ox, oy = (cw - nw) // 2, (ch - nh) // 2
    out = np.zeros((len(frames), ch, cw, 3), np.uint8)
    for i, f in enumerate(frames):
        out[i, oy:oy + nh, ox:ox + nw] = np.asarray(Image.fromarray(f).resize((nw, nh), Image.NEAREST))
    return out


def render(timeline, out_mp4, window=False, log=None):
    """Render every segment in a subprocess and mix them into one MP4. Returns frames written."""
    segs = timeline["segments"]
    fade = timeline.get("fade_frames", FADE_FRAMES)
    w = Mp4Writer(out_mp4, fps=timeline.get("fps", FPS), scale=1)
    win = _Window() if window else None
    written, tail = 0, None  # tail: the faded-out frames of the previous segment
    tmp = Path(tempfile.mkdtemp(prefix="romrot-vj-"))
    try:
        for si, seg in enumerate(segs):
            nxt = segs[si + 1] if si + 1 < len(segs) else None
            ov = fade if (nxt and nxt["transition"] == "fade") else 0
            npy = tmp / ("seg%03d.npy" % si)
            p = subprocess.run([sys.executable, "-m", "romrot", "_vjseg", json.dumps(seg), str(npy), str(ov)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, universal_newlines=True)
            if not npy.exists():
                raise RuntimeError("segment %d (%s) failed: %s" % (si, Path(seg["rom"]).name, p.stderr.strip()[-300:]))
            data = _fit(np.load(npy, mmap_mode="r"))
            n = seg["frames"]
            body = data[:n]
            if tail is not None:  # crossfade the previous segment's overlap into this one's opening
                m = len(tail)
                a = np.linspace(0, 1, m, dtype=np.float32)[:, None, None, None]
                mix = (tail.astype(np.float32) * (1 - a) + body[:m].astype(np.float32) * a).astype(np.uint8)
                body = np.concatenate([mix, body[m:]])
            for f in body:
                w.add(f)
                if win:
                    win.show(f)
            written += len(body)
            tail = data[n:n + ov] if ov else None
            if log:
                log("segment %d/%d %s %s %d frames, then %s" % (
                    si + 1, len(segs), Path(seg["rom"]).name,
                    ("preset " + seg["preset"]["slug"]) if seg.get("preset") else "%s/%s" % (seg["engine"], seg["domain"]),
                    n, nxt["transition"] if nxt else "end"))
            npy.unlink()
    finally:
        w.close()
        if win:
            win.close()
        for f in tmp.glob("*"):
            f.unlink()
        tmp.rmdir()
    return written


class _Window:
    """Optional fullscreen preview (pygame). Esc closes it; the render carries on."""

    def __init__(self):
        import os
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import pygame
        self.pg = pygame
        pygame.init()
        self.scr = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        self.alive = True

    def show(self, f):
        if not self.alive:
            return
        pg = self.pg
        for e in pg.event.get():
            if e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE:
                self.alive = False
                pg.display.quit()
                return
        surf = pg.surfarray.make_surface(np.ascontiguousarray(f.swapaxes(0, 1)))
        sw, sh = self.scr.get_size()
        sc = min(sw / surf.get_width(), sh / surf.get_height())
        surf = pg.transform.scale(surf, (int(surf.get_width() * sc), int(surf.get_height() * sc)))
        self.scr.fill((0, 0, 0))
        self.scr.blit(surf, ((sw - surf.get_width()) // 2, (sh - surf.get_height()) // 2))
        pg.display.flip()

    def close(self):
        if self.alive:
            self.pg.quit()


def run_vj(roms, minutes, out, seed=1, timeline=None, window=False, log=None, presets=None):
    """Plan (or load) the timeline, write <out>.timeline.json, render <out>. Returns the timeline."""
    if timeline:
        tl = json.loads(Path(timeline).read_text())
        if tl.get("romrot_vj") != VJ_VERSION:
            raise ValueError("%s is not a romrot vj timeline" % timeline)
        for s in tl["segments"]:
            if not Path(s["rom"]).exists() or sha1(Path(s["rom"]).read_bytes()) != s["sha1"]:
                raise ValueError("ROM %s is missing or changed since the timeline was planned" % s["rom"])
    else:
        roms = [Path(r) for r in roms]
        for r in roms:
            if not r.is_file():
                raise ValueError("no such ROM: %s" % r)
        if minutes <= 0:
            raise ValueError("--minutes must be above 0")
        if presets:
            from . import presets as PR
            from . import hunt as H
            pool = PR.resolve(presets, log=log)
            if not pool:
                raise ValueError("no presets match %r" % presets)
            if not roms:  # presets bring their own ROMs: the ones they were made on, where they still exist
                seen = {}
                for x in pool:
                    rp = PR.rom_path(x)
                    if rp.is_file() and sha1(rp.read_bytes()) == x["made_on"]["sha1"]:
                        seen.setdefault(str(rp), rp)
                roms = list(seen.values())
            by_rom = {}
            for r in roms:
                kind = H.kind_of(r)
                suit = [x for x in pool if x["console"] == kind]
                if suit:
                    by_rom[str(r)] = suit
            if not by_rom:
                raise ValueError("none of the presets suit these ROMs (or their ROMs are missing); give a ROM of the same console")
            favs, rejs = PR.lists()
            tl = plan_timeline(list(by_rom), minutes, seed, presets=by_rom, favs=favs, rejs=rejs)
        else:
            if not roms:
                raise ValueError("give at least one ROM (or --presets) and --minutes > 0")
            doms = {str(r): probe_domains(r) for r in roms}
            tl = plan_timeline([str(r) for r in roms], minutes, seed, doms)
    Path(str(out) + ".timeline.json").write_text(json.dumps(tl, indent=1) + "\n")
    n = render(tl, out, window=window, log=log)
    tl["written_frames"] = n
    try:  # the long MP4 + timeline carry a record: each segment's ROM and its live settings, in order
        from . import prov
        steps = [dict(tool="live %s/%s x%s" % (s.get("engine"), s.get("domain"), s.get("intensity")),
                      rom=Path(s["rom"]).name, seed=s.get("seed"), frames=s.get("frames")) for s in tl["segments"]]
        srcs = list(dict.fromkeys(Path(s["rom"]).name for s in tl["segments"]))
        rec = prov.record("vj", steps, seed=seed, sources=srcs, params={"segments": len(steps), "frames": n})
        prov.stamp([out, str(out) + ".timeline.json"], rec, log=log)
    except Exception as e:
        (log or print)("vj: provenance skipped: %s" % e)
    return tl
