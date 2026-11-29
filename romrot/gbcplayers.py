"""Original GBC machine code with verified operands and generated data tables.

RGBDS is a developer-only dependency. No compiler/network fallback is allowed.
"""
import hashlib
import json
import operator
import struct
import zlib

from .runtime import frozen, resource_root

BANK = 16384
PATCH_SHIFTS = {
    "video": {"count": [0, 8], "frame_size": [0, 8], "per_bank": [0], "map_at": [0, 8]},
    "tiles-single": {"delay": [0, 8]},
    "tiles-multi": {"delay": [0, 0, 8, 8], "count": [0, 0]},
}


def _template(kind):
    root = resource_root()
    directory = root / "roms" / "players" / "gbc"
    hint = ("Reinstall the complete app." if frozen() else
            "Run python3 scripts/build_gbc_players.py --write after reviewing source changes.")
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
        if manifest["schema"] != 1 or manifest["file"] != "players.bin.zlib":
            raise ValueError("unsupported GBC manifest")
        packed = (directory / "players.bin.zlib").read_bytes()
        if len(packed) != manifest["size"] or hashlib.sha256(packed).hexdigest() != manifest["sha256"]:
            raise ValueError("GBC asset checksum mismatch")
        banks = zlib.decompress(packed)
        if len(banks) != 3 * BANK or manifest["unpacked_size"] != len(banks):
            raise ValueError("invalid GBC bank collection")
        entry = manifest["players"][kind]
        if entry["offset"] != list(PATCH_SHIFTS).index(kind) * BANK:
            raise ValueError("invalid GBC bank offset")
        bank = bytearray(banks[entry["offset"]:entry["offset"] + BANK])
        if hashlib.sha256(bank).hexdigest() != entry["sha256"]:
            raise ValueError("GBC bank checksum mismatch")
        limit = entry["data_at"] if kind == "video" else BANK
        if type(limit) is not int or not 0x150 < limit <= BANK:
            raise ValueError("invalid GBC data offset")
        if kind == "video" and any(bank[limit:]):
            raise ValueError("GBC video template data must be empty")
        fields = entry["patches"]
        if set(fields) != set(PATCH_SHIFTS[kind]):
            raise ValueError("invalid GBC operand fields")
        used = set()
        for field, expected in PATCH_SHIFTS[kind].items():
            if [p["shift"] for p in fields[field]] != expected:
                raise ValueError("invalid GBC operand widths")
            for patch in fields[field]:
                at = patch["offset"]
                if (type(at) is not int or not 0x150 <= at < limit or at in used or
                        bank[at] != patch["original"]):
                    raise ValueError("invalid GBC operand position")
                used.add(at)
        if not frozen():
            for name in ("gbvideo.asm", "tiles.asm"):
                if hashlib.sha256((root / "romrot" / "gb" / name).read_bytes()).hexdigest() != manifest["sources"][name]:
                    raise ValueError("stale GBC assembly: %s" % name)
        return bank, entry
    except (OSError, ValueError, KeyError, TypeError, zlib.error) as exc:
        raise RuntimeError("GBC player assets are missing, damaged or stale. %s" % hint) from exc


def _fill(bank, entry, values, title):
    for field, patches in entry["patches"].items():
        for patch in patches:
            bank[patch["offset"]] = (values[field] >> patch["shift"]) & 255
    # Match rgbfix -C -t title[:11], including UTF-8 truncation at 15 bytes.
    title = title[:11]
    if "\0" in title:
        raise ValueError("embedded null byte in GBC title")
    bank[0x134:0x143] = title.encode("utf-8")[:15].ljust(15, b"\0")
    # The complete-cart builder refreshes header/global checksums after data.
    return bytes(bank)


def video_player(count, frame_size, ops, map_bytes, title="ROMROT VIDEO"):
    count, frame_size = operator.index(count), operator.index(frame_size)
    if not 1 <= count <= 65535 or not 0 < frame_size <= BANK:
        raise ValueError("invalid GBC frame count or size")
    if ops is None:
        raise ValueError("GBC video schedule does not fit; use more VBlanks")
    data = bytearray()
    for op in ops:
        if op[0] == 0:
            _, off, vbk, dest_a, dest_b, blocks = op
            data.extend(struct.pack("<BHBHHB", 0, off, vbk, dest_a, dest_b, blocks - 1))
        else:
            data.append(op[0])
    if len(map_bytes) != 2304:
        raise ValueError("invalid GBC initial tile maps")
    bank, entry = _template("video")
    start = entry["data_at"]
    map_at = start + len(data)
    data.extend(map_bytes)
    if start + len(data) > BANK:
        raise ValueError("GBC video schedule exceeds the player bank; use fewer VBlanks")
    bank[start:start + len(data)] = data
    return _fill(bank, entry, dict(count=count, frame_size=frame_size,
                                   per_bank=BANK // frame_size, map_at=map_at), title)


def tile_player(count, vblanks, title="ROMROT TILE"):
    count, vblanks = operator.index(count), operator.index(vblanks)
    if not 1 <= count <= 255:
        raise ValueError("GBC tile carts need 1 to 255 pictures")
    bank, entry = _template("tiles-single" if count == 1 else "tiles-multi")
    return _fill(bank, entry, dict(count=count, delay=vblanks), title)
