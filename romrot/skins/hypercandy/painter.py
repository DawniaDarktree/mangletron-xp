"""Hypercandy faceplate: marbled rainbow plastic, flame band at the bottom, a glossy top highlight and sparkles.
paint(w, h, skin, rng) -> HxWx3 uint8. (np is provided by the loader.)"""
import numpy as np


def paint(w, h, skin, rng):
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    swirl = np.sin(xx / 41.0 + 2.2 * np.sin(yy / 57.0)) + np.sin(yy / 23.0 + 1.7 * np.sin(xx / 71.0))
    hue = (xx / w * 0.7 + yy / h * 0.35 + 0.12 * swirl) % 1.0
    sat = 0.78 + 0.12 * np.sin(swirl * 3)
    val = 0.82 + 0.1 * np.cos(swirl * 2)
    i = np.floor(hue * 6).astype(int) % 6
    f = hue * 6 - np.floor(hue * 6)
    p, q, t = val * (1 - sat), val * (1 - sat * f), val * (1 - sat * (1 - f))
    r = np.choose(i, [val, q, p, p, t, val])
    g = np.choose(i, [t, val, val, q, p, p])
    b = np.choose(i, [p, p, t, val, val, q])
    img = np.dstack([r, g, b]) * 255
    # flames licking up from the bottom edge
    flame = np.clip(1 - (h - yy) / (110 + 40 * np.sin(xx / 17.0) + 25 * np.sin(xx / 5.3)), 0, 1)[..., None]
    img = img * (1 - flame) + np.array([255, 120, 0]) * flame * (1 - flame) * 2 + np.array([255, 230, 60]) * flame ** 2
    # glossy plastic highlight across the top third
    gloss = np.clip(1 - yy / (h * 0.32), 0, 1) ** 2 * 0.45
    img = img * (1 - gloss[..., None]) + 255 * gloss[..., None]
    # sparkles
    n = int(w * h / 900)
    sy, sx = rng.integers(0, h, n), rng.integers(0, w, n)
    img[sy, sx] = 255
    img[np.clip(sy + 1, 0, h - 1), sx] = 230
    img[sy, np.clip(sx + 1, 0, w - 1)] = 230
    return np.clip(img, 0, 255).astype(np.uint8)
