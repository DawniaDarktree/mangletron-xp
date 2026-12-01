"""PS1 MESH (3D -> ROM): a 3D model, or a picture pushed out into relief, becomes a PS-X EXE that spins it
on the real PlayStation geometry engine (GTE) and draws it as textured Gouraud triangles.

    python3 -m romrot ps1-mesh model.obj --texture art.png --out mesh.exe
    python3 -m romrot ps1-mesh art.png --out relief.exe            # a picture alone: luminance becomes height
    python3 -m romrot ps1-mesh --shape knot --texture art.png --out knot.exe

Nothing is baked into pictures: every frame the console re-reads all of these from its own RAM, so each is a
separate thing to corrupt (file offsets are in <out>.map.json under "regions"):

    verts     the model: 8 bytes per corner (x, y, z as signed 16-bit). Damage = spikes and torn skin.
    frames    the camera path: one 3x3 rotation matrix + position per animation frame. Damage = space bends.
    lens      screen centre and focal length. Damage = zoom / off-centre lurches.
    faces     one 36-byte GPU packet per triangle: command+colour, three corner slots, texture coordinates.
              Damage = wrong colours, swapped corners, triangles that turn into other GPU commands.
    order     which triangle is drawn when (back to front), per frame. Damage = inside-out, missing skin.
    texture the picture, 256x256, 15-bit. Damage = classic pixel rot, but wrapped round the model.
    pre       the two screen set-up lists (draw area, clear colour, which buffer shows). Damage = feedback trails.
    timing    how many screen refreshes each frame is held.

The player is hand-assembled MIPS (romrot/mipsasm.py), needs no SDK and no BIOS file, and reads every corner
slot through a 64 KB mask so a damaged index shows wrong geometry instead of stopping the machine.
"""
import json
import math
import os
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .mipsasm import (A0, A1, A2, A3, S0, S1, S2, S3, S4, S5, S6, T1, T2, T3, T9, V0, ZERO, Asm)

BASE = 0x80010000
W, H = 256, 240
TEX = 256
MAX_FACES, MAX_VERTS, MAX_FRAMES = 2400, 4096, 360
SHAPES = ("relief", "torus", "sphere", "knot", "sheet")
IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
FACE_BYTES, VERT_BYTES, FRAME_BYTES = 36, 8, 32
PATHS = ("spin", "tumble", "wobble", "orbit")


# ------------------------------------------------------------------ geometry in
def load_obj(path):
    """Wavefront OBJ -> (verts (N,3) float, corner_uv list or None, faces [(a,b,c)], face_uv [(ta,tb,tc)] or None).
    Polygons are fan-triangulated; negative indices are honoured; everything else in the file is ignored."""
    vs, vts, faces, fuv = [], [], [], []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        p = line.split()
        if not p:
            continue
        if p[0] == "v" and len(p) >= 4:
            vs.append([float(p[1]), float(p[2]), float(p[3])])
        elif p[0] == "vt" and len(p) >= 3:
            vts.append([float(p[1]), float(p[2])])
        elif p[0] == "f" and len(p) >= 4:
            vi, ti = [], []
            for c in p[1:]:
                q = c.split("/")
                i = int(q[0])
                vi.append(i - 1 if i > 0 else len(vs) + i)
                if len(q) > 1 and q[1]:
                    t = int(q[1])
                    ti.append(t - 1 if t > 0 else len(vts) + t)
            for k in range(1, len(vi) - 1):
                faces.append((vi[0], vi[k], vi[k + 1]))
                fuv.append((ti[0], ti[k], ti[k + 1]) if len(ti) == len(vi) else None)
    if not vs or not faces:
        raise ValueError("%s has no faces (export it as a Wavefront .obj with faces, not a point cloud)" % path)
    v = np.array(vs, float)
    if vts and all(f is not None for f in fuv):
        return v, np.array(vts, float), faces, fuv
    return v, None, faces, None


def _grid(nu, nv, fn, wrap_u, wrap_v):
    """Parametric surface on a (nu x nv) grid -> verts, uv per vertex, faces."""
    us = np.linspace(0, 1, nu, endpoint=not wrap_u)
    vs = np.linspace(0, 1, nv, endpoint=not wrap_v)
    verts = np.array([fn(u, v) for v in vs for u in us], float)
    uv = np.array([[u, v] for v in vs for u in us], float)
    faces = []
    for j in range(nv if wrap_v else nv - 1):
        for i in range(nu if wrap_u else nu - 1):
            a, b = j * nu + i, j * nu + (i + 1) % nu
            c, d = ((j + 1) % nv) * nu + i, ((j + 1) % nv) * nu + (i + 1) % nu
            faces += [(a, c, b), (b, c, d)]
    return verts, uv, faces


def shape(name, image=None, detail=24, depth=0.45):
    """Built-in models, so a picture alone is enough. Returns verts, per-vertex uv, faces."""
    n = max(4, min(34, int(detail)))
    tau = 2 * math.pi
    if name == "torus":
        return _grid(n, max(4, n * 2 // 3), lambda u, v: (
            (1 + .42 * math.cos(tau * v)) * math.cos(tau * u), .42 * math.sin(tau * v),
            (1 + .42 * math.cos(tau * v)) * math.sin(tau * u)), True, True)
    if name == "sphere":
        return _grid(n, max(4, n * 2 // 3), lambda u, v: (
            math.sin(math.pi * v) * math.cos(tau * u), math.cos(math.pi * v),
            math.sin(math.pi * v) * math.sin(tau * u)), True, False)
    if name == "knot":
        def knot(u, v):
            t = tau * u
            c = np.array([math.sin(t) + 2 * math.sin(2 * t), math.cos(t) - 2 * math.cos(2 * t), -math.sin(3 * t)])
            d = np.array([math.cos(t) + 4 * math.cos(2 * t), -math.sin(t) + 4 * math.sin(2 * t), -3 * math.cos(3 * t)])
            d /= np.linalg.norm(d)
            nrm = np.cross(d, [0, 0, 1.0])
            nrm /= np.linalg.norm(nrm) + 1e-9
            bi = np.cross(d, nrm)
            return tuple(c + .55 * (math.cos(tau * v) * nrm + math.sin(tau * v) * bi))
        return _grid(min(96, n * 3), 8, knot, True, True)
    if name in ("relief", "sheet"):
        hgt = np.zeros((n + 1, n + 1))
        if name == "relief":
            if image is None:
                raise ValueError("relief needs a picture (its brightness becomes the height)")
            g = Image.open(image).convert("L").resize((n + 1, n + 1), Image.LANCZOS)
            hgt = np.asarray(g, float) / 255.0
        return _grid(n + 1, n + 1, lambda u, v: (
            u * 2 - 1, 1 - v * 2, depth * 2 * (hgt[int(round(v * n)), int(round(u * n))] - .5)), False, False)
    raise ValueError("unknown shape %r (have: %s)" % (name, ", ".join(SHAPES)))


def decimate(verts, faces, limit):
    """Vertex clustering: snap corners to a coarser and coarser grid until the triangle count fits. Crude on
    purpose (chunky is the look) and deterministic. Returns verts, faces, index map old->new."""
    lo, span = verts.min(0), np.ptp(verts, 0).max() or 1.0
    cells, remap = 64, np.arange(len(verts))
    out_v, out_f = verts, faces
    while len(out_f) > limit and cells >= 3:
        key = np.floor((verts - lo) / span * (cells - 1e-6)).astype(int)
        flat = key[:, 0] * cells * cells + key[:, 1] * cells + key[:, 2]
        uniq, remap = np.unique(flat, return_inverse=True)
        out_v = np.array([verts[remap == k].mean(0) for k in range(len(uniq))])
        seen, out_f = set(), []
        for a, b, c in faces:
            t = (remap[a], remap[b], remap[c])
            if len(set(t)) == 3 and tuple(sorted(t)) not in seen:
                seen.add(tuple(sorted(t)))
                out_f.append(t)
        cells = int(cells * .8)
    if len(out_f) > limit:
        raise ValueError("could not simplify the model below %d triangles; decimate it in Blender first" % limit)
    return out_v, out_f, remap


def prepare(verts, uv, faces, fuv, max_faces=MAX_FACES):
    """Normalise to radius 1 and return verts, faces, per-corner uv (len(faces), 3, 2) in 0..1."""
    verts = np.asarray(verts, float)
    verts = verts - (verts.max(0) + verts.min(0)) / 2
    verts = verts / (np.linalg.norm(verts, axis=1).max() or 1.0)
    if len(faces) > max_faces or len(verts) > MAX_VERTS:
        verts, faces, _ = decimate(verts, faces, max_faces)
        uv = fuv = None  # the old corners are gone: fall back to wrapping the picture round the model
    if uv is not None and fuv is not None:
        cuv = np.array([[uv[t] for t in tri] for tri in fuv], float)
        cuv[..., 1] = 1 - cuv[..., 1]           # OBJ v runs upward
    elif uv is not None:
        cuv = np.array([[uv[i] for i in tri] for tri in faces], float)
    else:                                       # spherical wrap from the corner's direction
        d = verts / (np.linalg.norm(verts, axis=1, keepdims=True) + 1e-9)
        sph = np.stack([np.arctan2(d[:, 2], d[:, 0]) / (2 * math.pi) + .5, np.arccos(np.clip(d[:, 1], -1, 1)) / math.pi], 1)
        cuv = np.array([[sph[i] for i in tri] for tri in faces], float)
        seam = np.ptp(cuv[..., 0], axis=1) > .5  # triangles straddling the wrap seam
        cuv[seam, :, 0] = np.where(cuv[seam, :, 0] < .5, cuv[seam, :, 0] + 1, cuv[seam, :, 0])
    return verts, [tuple(int(i) for i in f) for f in faces], np.clip(cuv, 0, 1)


def shade(verts, faces, light=(.4, .7, -.6)):
    """Per-corner brightness baked from smooth normals; 128 leaves the texture colour as it is."""
    nrm = np.zeros_like(verts)
    for a, b, c in faces:
        n = np.cross(verts[b] - verts[a], verts[c] - verts[a])
        nrm[a] += n; nrm[b] += n; nrm[c] += n
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-9
    lv = np.array(light, float)
    lv /= np.linalg.norm(lv)
    return np.clip(88 + 78 * np.abs(nrm @ lv), 40, 200).astype(int)   # abs: both sides of a sheet are lit


# ------------------------------------------------------------------ camera path
def _rot(ax, ay, az):
    cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return rz @ rx @ ry


def camera(path, n, dist=2.75):
    """n loop-closing frames of (3x3 matrix, translation) in model units (radius 1)."""
    out = []
    for k in range(n):
        t = 2 * math.pi * k / n
        if path == "spin":
            m, tr = _rot(.35, t, 0), (0, 0, dist)
        elif path == "tumble":
            m, tr = _rot(t, 2 * t, .5 * math.sin(t)), (0, 0, dist)
        elif path == "wobble":
            m, tr = _rot(.5 * math.sin(t), .9 * math.sin(2 * t), .15 * math.sin(3 * t)), (0, 0, dist + .5 * math.sin(t))
        elif path == "orbit":
            m, tr = _rot(.25 + .2 * math.sin(t), t, 0), (.55 * math.sin(2 * t), .25 * math.cos(t), dist + .9 * math.cos(t))
        else:
            raise ValueError("unknown camera path %r (have: %s)" % (path, ", ".join(PATHS)))
        m = np.diag([1.0, -1.0, 1.0]) @ m       # screen y runs downward
        out.append((m, np.array(tr, float)))
    return out


# ------------------------------------------------------------------ packing
SCALE = 1024       # model radius 1 = 1024 units
FOCAL = 256        # GTE projection distance H


def _s16(x):
    return int(max(-32768, min(32767, round(x)))) & 0xFFFF


def texture_bytes(image):
    if image is None:  # no picture: a hard checker with a colour sweep, so the geometry still reads
        y, x = np.mgrid[0:TEX, 0:TEX]
        chk = ((x // 32 + y // 32) & 1) * 120 + 60
        a = np.stack([chk, (x * 255 // TEX), (y * 255 // TEX)], -1).astype(np.uint16)
    else:
        a = np.asarray(ImageOps.fit(Image.open(image).convert("RGB"), (TEX, TEX), Image.LANCZOS), dtype=np.uint16)
    px = (a[..., 0] >> 3) | ((a[..., 1] >> 3) << 5) | ((a[..., 2] >> 3) << 10)
    px[px == 0] = 0x0421        # pure 0 is the PS1's transparent colour; nudge it to near-black
    return px.astype("<u2").tobytes()


def pack(verts, faces, cuv, bright, cams, cull=False):
    """-> dict of region name -> bytes (verts, frames, faces, order) + order stride."""
    iv = np.round(verts * SCALE).astype(int)
    vb = b"".join(struct.pack("<HHHH", _s16(x), _s16(y), _s16(z), 0) for x, y, z in iv)
    fr = bytearray()
    orders = []
    stride = (len(faces) + 1) * 2
    stride += -stride % 4
    fa = np.array(faces)
    for m, tr in cams:
        q = [_s16(v * 4096) for v in m.flatten()]
        fr += struct.pack("<8I", q[0] | q[1] << 16, q[2] | q[3] << 16, q[4] | q[5] << 16, q[6] | q[7] << 16, q[8],
                          int(round(tr[0] * SCALE)) & 0xFFFFFFFF, int(round(tr[1] * SCALE)) & 0xFFFFFFFF,
                          int(round(tr[2] * SCALE)) & 0xFFFFFFFF)
        p = verts @ m.T + tr
        z = p[fa].mean(1)[:, 2]
        idx = np.argsort(-z, kind="stable")                    # far first: painter's order
        if cull:
            s = p[:, :2] / p[:, 2:3]
            a, b, c = s[fa[:, 0]], s[fa[:, 1]], s[fa[:, 2]]
            front = ((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])) < 0
            idx = [i for i in idx if front[i]]
        o = struct.pack("<%dH" % len(idx), *[int(i) for i in idx]) + b"\xff\xff"
        orders.append(o.ljust(stride, b"\xff"))
    fb = bytearray()
    tpage = 8 | (2 << 7)                                        # texture page at VRAM x=512, 15-bit colour
    for k, (a, b, c) in enumerate(faces):
        uv = np.clip(np.round(cuv[k] * (TEX - 1)), 0, TEX - 1).astype(int)
        col = [int(bright[i]) * 0x010101 for i in (a, b, c)]
        fb += struct.pack("<9I", 0x34000000 | col[0], a * 4, uv[0][0] | uv[0][1] << 8,
                          col[1], b * 4, uv[1][0] | uv[1][1] << 8 | tpage << 16,
                          col[2], c * 4, uv[2][0] | uv[2][1] << 8)
    return {"verts": vb, "frames": bytes(fr), "faces": bytes(fb), "order": b"".join(orders)}, stride


def build_exe(parts, stride, n_verts, n_frames, texture, hold=2, clear=0x180818):
    """Assemble the player + data. Returns (exe bytes, {region: (file offset, length)})."""
    a = Asm(BASE)
    gp0, gp1, istat = 0x810, 0x814, 0x070
    n_faces = len(parts["faces"]) // FACE_BYTES
    face_mask = (1 << max(1, (n_faces - 1).bit_length())) - 1   # the texture after the tables is big enough to absorb it
    a.li(S0, 0x1F801000)
    a.mfc0(T1, 12); a.nop()
    a.lui(T2, 0x4000); a.or_(T1, T1, T2)                        # status bit 30: coprocessor 2 (GTE) usable
    a.mtc0(T1, 12); a.nop()
    for cmd in (0x00000000, 0x08000000, 0x06C60260, 0x07040010, 0x05000000, 0x03000000):
        a.li(T1, cmd); a.sw(T1, gp1, S0)
    a.la(S5, "xy"); a.la(S6, "faces"); a.li(T9, 0xFFFF); a.li(S4, 0)
    a.label("restart")
    a.la(S2, "frames"); a.la(S3, "order"); a.li(S1, n_frames)
    a.label("frame")
    for w in (0xA0000000, 0x00000200, (TEX << 16) | TEX):       # texture RAM -> VRAM (512,0) every frame
        a.li(T1, w); a.sw(T1, gp0, S0)
    a.la(A0, "texture"); a.li(A1, TEX * TEX // 2)
    a.label("tex")
    a.lw(V0, 0, A0); a.addiu(A0, A0, 4); a.sw(V0, gp0, S0); a.addiu(A1, A1, -1)
    a.bne(A1, ZERO, "tex"); a.nop()
    a.la(A0, "lens")
    a.lw(T1, 0, A0); a.lw(T2, 4, A0); a.lw(T3, 8, A0); a.nop()
    a.ctc2(T1, 24); a.ctc2(T2, 25); a.ctc2(T3, 26)
    for n in range(8):                                          # this frame's rotation matrix + translation
        a.lw(T1, 4 * n, S2); a.nop(); a.ctc2(T1, n)
    a.la(A0, "verts"); a.move(A1, S5); a.li(A2, n_verts)
    a.label("vert")
    a.lwc2(0, 0, A0); a.lwc2(1, 4, A0); a.addiu(A0, A0, 8); a.nop()
    a.cop2(0x180001)                                            # RTPS: rotate, translate, perspective
    a.swc2(14, 0, A1)                                           # screen x,y already in GPU vertex format
    a.addiu(A2, A2, -1)
    a.bne(A2, ZERO, "vert"); a.addiu(A1, A1, 4)
    a.la(A3, "pre"); a.addu(A3, A3, S4)
    for k, cmd in enumerate((0xE1, 0xE3, 0xE4, 0xE5, 0x02, None, None)):
        a.lw(T1, 4 * k, A3); a.nop()
        if cmd is not None:                                     # the command byte lives in code, never in the table:
            a.sll(T1, T1, 8); a.srl(T1, T1, 8)                  # a damaged table can change numbers, not turn into
            a.lui(T2, cmd << 8); a.or_(T1, T1, T2)              # a different GPU command (those can stop an emulator)
        a.sw(T1, gp0, S0)
    a.move(A0, S3)
    a.label("face")
    a.lhu(T1, 0, A0); a.addiu(A0, A0, 2)
    a.beq(T1, T9, "shown"); a.nop()
    a.andi(T1, T1, face_mask)                                   # a damaged number still lands on packet-shaped data
    a.sll(T2, T1, 5); a.sll(T3, T1, 2); a.addu(T2, T2, T3); a.addu(T2, T2, S6)   # faces + index*36
    for k in range(9):
        a.lw(V0, 4 * k, T2); a.nop()
        if k in (1, 4, 7):                                      # a corner slot: look the screen position up
            a.andi(V0, V0, 0xFFFC); a.addu(V0, V0, S5); a.lw(V0, 0, V0); a.nop()
        if k == 0:                                              # keep it a 9-word textured Gouraud triangle; the low
            a.sll(V0, V0, 6); a.srl(V0, V0, 6)                  # two command bits (see-through, raw texture) stay free
            a.lui(T3, 0x3400); a.or_(V0, V0, T3)
        a.sw(V0, gp0, S0)
    a.j("face"); a.nop()
    a.label("shown")
    a.la(A0, "timing"); a.lw(T3, 0, A0); a.nop()
    a.andi(T3, T3, 0x1F); a.addiu(T3, T3, 1)                    # 1-32 refreshes, whatever the byte says
    a.label("wait")
    a.lw(T2, istat, S0); a.nop(); a.andi(T2, T2, 1)
    a.beq(T2, ZERO, "wait"); a.nop()
    a.sw(ZERO, istat, S0); a.addiu(T3, T3, -1)
    a.bne(T3, ZERO, "wait"); a.nop()
    a.lw(T1, 28, A3); a.nop()
    a.sll(T1, T1, 8); a.srl(T1, T1, 8); a.lui(T2, 0x0500); a.or_(T1, T1, T2)
    a.sw(T1, gp1, S0)                                           # show the buffer just drawn
    a.addiu(S4, S4, 32); a.andi(S4, S4, 32)
    a.addiu(S2, S2, FRAME_BYTES); a.li(T1, stride); a.addu(S3, S3, T1)
    a.addiu(S1, S1, -1)
    a.bne(S1, ZERO, "frame"); a.nop()
    a.j("restart"); a.nop()

    regions = {}

    def blob(name, data):
        a.align(4)
        a.label(name)
        regions[name] = (0x800 + a.size, len(data))
        a.data(data)

    pre = b""
    for y in (0, 256):                                          # two screen buffers stacked in VRAM
        pre += struct.pack("<8I", 0xE1000000 | 0x708, 0xE3000000 | y << 10, 0xE4000000 | (y + H - 1) << 10 | (W - 1),
                           0xE5000000 | y << 11, 0x02000000 | clear, y << 16, H << 16 | W, 0x05000000 | y << 10)
    blob("pre", pre)
    blob("lens", struct.pack("<3I", (W // 2) << 16, (H // 2) << 16, FOCAL))
    blob("timing", struct.pack("<I", max(1, min(32, hold)) - 1))
    for name in ("frames", "verts", "faces", "order"):
        blob(name, parts[name])
    blob("xy", b"\0" * (n_verts * 4))
    blob("texture", texture)
    body = a.assemble()
    body += b"\0" * (-len(body) % 2048)
    if len(body) > 0x1E0000:
        raise ValueError("this model is too big for the PS1's 2 MB (fewer frames or triangles)")
    hdr = (b"PS-X EXE" + b"\0" * 8 + struct.pack("<IIIIIIIIII", BASE, 0, BASE, len(body), 0, 0, 0, 0, 0x801FFFF0, 0)).ljust(0x800, b"\0")
    return hdr + body, regions


WHAT = {
    "verts": "the model: x, y, z per corner (signed 16-bit each, then 2 spare bytes)",
    "frames": "camera path: per frame a 3x3 rotation matrix (4.12 fixed point) and x, y, z position",
    "lens": "screen centre x, y (16.16) and focal length",
    "faces": "one GPU packet per triangle: command+colour, corner slot, texture u,v (x3)",
    "order": "per frame: triangle numbers in drawing order, 0xFFFF ends the frame",
    "texture": "the picture, 256x256 pixels, 15-bit colour, 2 bytes per pixel",
    "pre": "two screen set-up lists: draw area, offset, clear colour and size, which buffer is shown",
    "timing": "screen refreshes per animation frame, minus one (low 5 bits)",
    "xy": "scratch: screen positions the console works out each frame (changes while it runs)",
}
UNIT = {"verts": VERT_BYTES, "frames": FRAME_BYTES, "lens": 4, "faces": FACE_BYTES, "order": 2, "texture": 2, "pre": 4,
        "timing": 4, "xy": 4}


def make_mesh(src=None, out="mesh.exe", texture=None, shape_name=None, frames=120, path="spin", fps=30,
              max_faces=1200, detail=24, depth=0.45, cull=False, dist=2.75, log=print):
    """Front door. src may be an .obj, a picture (-> relief unless shape_name is given), or None with shape_name."""
    src = Path(src) if src else None
    if src is not None and src.suffix.lower() in IMG_EXTS:
        texture = texture or src
        shape_name = shape_name or "relief"
        src = None
    if src is not None:
        v, uv, f, fuv = load_obj(src)
        kind = "obj"
    else:
        shape_name = shape_name or "torus"
        v, uv, f = shape(shape_name, texture, detail, depth)
        fuv, kind = None, shape_name
    frames = max(1, min(MAX_FRAMES, int(frames)))
    v, f, cuv = prepare(v, uv, f, fuv, min(max_faces, MAX_FACES))
    parts, stride = pack(v, f, cuv, shade(v, f), camera(path, frames, dist), cull)
    hold = max(1, min(32, int(round(60 / fps))))
    exe, regions = build_exe(parts, stride, len(v), frames, texture_bytes(texture), hold)
    out = Path(out)
    out.write_bytes(exe)
    meta = {"kind": "ps1-mesh", "console": "psx", "source": str(src) if src else None, "shape": kind,
            "texture": str(texture) if texture else None, "verts": len(v), "faces": len(f), "frames": frames,
            "path": path, "refreshes_per_frame": hold, "order_stride": stride, "exe_bytes": len(exe),
            "ram_offset_of_file_offset": "ram = file - 0x800 + 0x10000",
            "ram_regions": {n: [o - 0x800 + 0x10000, o - 0x800 + 0x10000 + ln] for n, (o, ln) in regions.items()},
            "regions": {n: {"offset": o, "length": ln, "unit": UNIT[n], "what": WHAT[n]} for n, (o, ln) in regions.items()}}
    Path(str(out) + ".map.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    log("%s: %s, %d corners, %d triangles, %d frames (%s), %d KB" % (out, kind, len(v), len(f), frames, path, len(exe) // 1024))
    return meta


# ------------------------------------------------------------------ headless play
def _worker(exe, out_npy, n, skip):
    from .emu import Emu
    e = Emu(exe)
    e.run(skip)
    fr = [e.step().copy() for _ in range(n)]
    np.save(out_npy, np.stack(fr))
    sys.stdout.flush()
    os._exit(0)  # pcsx_rearmed stalls the process on close (see ps1live)


def play(exe, n=240, skip=20):
    """Run the EXE in its own process (one core per process) and return the frames as an array."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="romrot-ps1mesh-") as td:
        npy = Path(td) / "f.npy"
        subprocess.run([sys.executable, "-m", "romrot.ps1mesh", "--worker", str(exe), str(npy), str(n), str(skip)],
                       check=True, stdin=subprocess.DEVNULL, cwd=str(Path(__file__).resolve().parent.parent), timeout=600)
        return np.load(npy)


def preview(exe, out_dir, n=240, name="mesh"):
    """Write <name>.mp4 and <name>-sheet.png (8 moments) into out_dir."""
    from .frames import write_mp4
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    fr = play(exe, n)
    write_mp4(list(fr), out / (name + ".mp4"), fps=60, scale=3)
    sheet = Image.new("RGB", (W * 4, H * 2), "black")
    for k in range(8):
        sheet.paste(Image.fromarray(fr[min(len(fr) - 1, k * len(fr) // 8)]), ((k % 4) * W, (k // 4) * H))
    sheet.save(out / (name + "-sheet.png"))
    return out / (name + ".mp4"), out / (name + "-sheet.png")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--worker":
    _worker(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]))
