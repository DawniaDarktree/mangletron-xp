""" part 1: --stride / --offset / --bitmask on nightmare, shift, lerp, swap."""
import random

import pytest

from romrot.corrupt import corrupt, run_layers

HDR = b"NES\x1a" + bytes([2, 1, 0, 0]) + bytes(8)


def rom():
    r = random.Random(1)
    return HDR + bytes(r.randrange(256) for _ in range(2 * 16384 + 8192))


@pytest.mark.parametrize("engine", ["nightmare", "shift", "lerp", "swap"])
def test_defaults_are_byte_identical(engine):
    d = rom()
    a, la = corrupt(d, engine, zone="chr", intensity=40, seed=5, length=16)
    b, lb = corrupt(d, engine, zone="chr", intensity=40, seed=5, length=16, stride=None, offset=0, bitmask=None)
    assert a == b and la == lb and "stride" not in la["params"]


@pytest.mark.parametrize("engine", ["nightmare", "shift", "lerp", "swap"])
@pytest.mark.parametrize("stride,offset,mask", [(16, 0, None), (8, 3, None), (None, 0, 0x0F), (16, 8, 0x81)])
def test_only_grid_bytes_and_mask_bits_change(engine, stride, offset, mask):
    d = rom()
    out, layer = corrupt(d, engine, zone="chr", intensity=60, seed=9, length=32, stride=stride, offset=offset, bitmask=mask)
    lo = layer["start"]
    diff = [i for i in range(len(d)) if out[i] != d[i]]
    assert diff, "nothing changed"
    for i in diff:
        if stride:
            assert (i - lo - offset) % stride == 0
        if mask is not None:
            assert (out[i] ^ d[i]) & ~mask & 0xFF == 0
    assert run_layers(d, [layer]) == out
    assert layer["params"]["stride"] == stride and layer["params"]["bitmask"] == mask


def test_rejected_on_other_engines_and_bad_values():
    d = rom()
    with pytest.raises(ValueError):
        corrupt(d, "smash", zone="chr", intensity=4, seed=1, stride=16)
    with pytest.raises(ValueError):
        corrupt(d, "nightmare", zone="chr", intensity=4, seed=1, bitmask=0x100)
    with pytest.raises(ValueError):
        corrupt(d, "nightmare", zone="chr", intensity=4, seed=1, stride=8, offset=8)
