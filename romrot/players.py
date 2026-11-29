"""Verified, prebuilt cartridge players; no compiler is needed at runtime."""
import hashlib
import json
import operator
import zlib

from .runtime import frozen, resource_root


GBA_PLAYERS = {"player.c": "video.bin", "tiles.c": "tiles.bin", "synesthesia.c": "synesthesia.bin"}


def nes_player(count, delay_frames=240):
    """Exact original fixed bank, with its two timer operands filled in.

    Preserve the assembly's behavior: nonpositive delays disable the timer,
    and positive delays use their low 16 bits. A single image has no timer.
    """
    count, delay_frames = operator.index(count), operator.index(delay_frames)
    if not 1 <= count <= 45:
        raise ValueError("NES slideshows need 1 to 45 images")
    timed = count > 1 and delay_frames > 0
    key = "%d-%s" % (count, "timed" if timed else "manual")
    root = resource_root()
    directory = root / "roms" / "players" / "nes"
    hint = ("Reinstall the complete app." if frozen() else
            "Run python3 scripts/build_nes_players.py --write after reviewing source changes.")
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
        if manifest["schema"] != 1 or manifest["file"] != "slideshow.bin.zlib":
            raise ValueError("unsupported NES manifest")
        packed = (directory / "slideshow.bin.zlib").read_bytes()
        if (len(packed) != manifest["size"] or
                hashlib.sha256(packed).hexdigest() != manifest["sha256"]):
            raise ValueError("NES asset checksum mismatch")
        banks = zlib.decompress(packed)
        if len(banks) != 89 * 16384 or len(banks) != manifest["unpacked_size"]:
            raise ValueError("invalid NES bank collection size")
        entry = manifest["players"][key]
        offset = entry["offset"]
        if not isinstance(offset, int) or offset < 0 or offset % 16384:
            raise ValueError("invalid NES bank offset")
        bank = bytearray(banks[offset:offset + 16384])
        if len(bank) != 16384 or hashlib.sha256(bank).hexdigest() != entry["sha256"]:
            raise ValueError("NES bank checksum mismatch")
        patches = entry["delay_offsets"]
        if not isinstance(patches, list) or len(patches) != (2 if timed else 0):
            raise ValueError("invalid NES timer patches")
        if timed:
            for position, opcode, original, value in zip(
                    patches, (0xC9, 0xE9), (0x34, 0x12),
                    (delay_frames & 255, (delay_frames >> 8) & 255)):
                if (not isinstance(position, int) or not 1 <= position < 16384 or
                        bank[position - 1] != opcode or bank[position] != original):
                    raise ValueError("invalid NES timer operand")
                bank[position] = value
        if not frozen():
            for name in ("slideshow.s", "slideshow.cfg"):
                actual = hashlib.sha256((root / "romrot" / "nes" / name).read_bytes()).hexdigest()
                if actual != manifest["sources"][name]:
                    raise ValueError("stale NES player source: %s" % name)
        return bytes(bank)
    except (OSError, ValueError, KeyError, TypeError, zlib.error) as exc:
        raise RuntimeError("NES player assets are missing, damaged or stale. %s" % hint) from exc


def gba_player(source="player.c"):
    if source not in GBA_PLAYERS:
        raise ValueError("unknown GBA player: %s" % source)
    root = resource_root()
    directory = root / "roms" / "players" / "gba"
    hint = ("Reinstall the complete app." if frozen() else
            "Run python3 scripts/build_gba_players.py --write after reviewing source changes.")
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
        if manifest["schema"] != 1:
            raise ValueError("unsupported manifest")
        entry = manifest["players"][source]
        if entry["file"] != GBA_PLAYERS[source]:
            raise ValueError("unexpected player filename")
        data = (directory / GBA_PLAYERS[source]).read_bytes()
        if not 0 < len(data) <= 0x2000 or len(data) != entry["size"]:
            raise ValueError("invalid player size")
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("player checksum mismatch")
        # Source runs must not silently use stale code after an assembly/C edit.
        # Frozen builds need only the binary and manifest, not build-time sources.
        if not frozen():
            for name in ("crt0.s", "gba.ld", source):
                actual = hashlib.sha256((root / "romrot" / "gba" / name).read_bytes()).hexdigest()
                if actual != manifest["sources"][name]:
                    raise ValueError("stale player source: %s" % name)
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("GBA player assets are missing, damaged or stale. %s" % hint) from exc
