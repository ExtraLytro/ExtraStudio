"""Contrast and corner brightness like Lytro Desktop's own pictures.

color.develop() applies only what the camera recorded: white balance, colour matrix,
gamma. Lytro Desktop's pictures of the same shots also have the haze taken out (a
black point), brighter light parts, and the lens's darker corners evened out. The
numbers here were measured from its pictures of four F01 photos, by comparing
brightness and colour; nothing comes from Lytro's code.

    out = look.develop(lin, cc, exposure)       # in place of color.develop()

White balance: the camera's own setting often leaves white paper yellow (measured on
67 checkerboard photos), and Lytro Desktop doesn't use it as it is either. Both the
paper and Lytro's pictures put the right setting on one line from cool to warm light.
white_balance() picks the point on it that makes most of the picture's greyish parts
grey, staying near the camera's setting.
"""
from __future__ import annotations
import numpy as np

from .color import rolloff

BLACK = 0.187               # taken off after gamma (0..1)
GAIN = 1.45                 # linear, on top of the auto exposure
SHADING = (0.135, 0.068)    # corner brightening: 1 + a r^2 + b r^4, r = 1 at the sides' middle
HUE = 0.74                  # 1 = contrast on brightness only, 0 = on each colour alone
SOFT = 35.0                 # how gently shadows run into black (higher = harder)
COLOUR = 0.9                # colour strength after the contrast, which makes colours stronger


LIGHT = (0.415, -1.343)     # ln(blue gain) = a + b ln(red gain), green gain 1
REDS = (0.62, 1.32)         # the part of that line to consider (0.62 = warm lamps)
GREYISH = 0.16              # how far from grey still counts as greyish
NEAR = 0.20                 # how far to stray from the camera's setting (in ln)


def white_balance(rgb_linear, cc):
    """(r, g, b) gains for a whole linear picture, to use instead of cc.wb."""
    a, b = LIGHT
    cam = np.asarray(cc.wb, np.float64) / cc.wb[1]
    near = (np.log(cam[0]) + b * (np.log(cam[2]) - a)) / (1 + b * b)       # nearest on the line
    p = np.asarray(rgb_linear, np.float64)
    k = max(1, min(p.shape[:2]) // 110)
    p = p[:p.shape[0] // k * k, :p.shape[1] // k * k]
    p = p.reshape(p.shape[0] // k, k, p.shape[1] // k, k, 3)
    full = p.max((1, 3, 4)) >= 0.9                                         # blown out
    p = p.mean((1, 3))[~full]
    if len(p) < 50:
        return tuple(cam * cc.wb[1])
    y = p.mean(1)
    p = p[y > np.quantile(y, 0.1)]
    w = np.sqrt(np.maximum(p.mean(1), 0))
    r = np.linspace(np.log(REDS[0]), np.log(REDS[1]), 70)
    m = np.asarray(cc.ccm, np.float64).reshape(3, 3).T
    score = []
    for q in r:
        x = (p * np.exp([q, 0, a + b * q])) @ m
        off = ((x / np.maximum(x.mean(1), 1e-5)[:, None] - 1) ** 2).mean(1)
        score.append((np.exp(-off / (2 * GREYISH ** 2)) * w).sum() / max(w.sum(), 1e-9))
    s = np.log(np.array(score) + 0.01) - (r - near) ** 2 / (2 * NEAR ** 2)
    s = np.exp(s - s.max())
    q = float((s * r).sum() / s.sum())
    return tuple(np.array([np.exp(q), 1.0, np.exp(a + b * q)]) * cc.wb[1])


def shading(shape, strength=1.0):
    H, W = shape
    y = (np.arange(H, dtype=np.float32) - (H - 1) / 2) / (H / 2)
    x = (np.arange(W, dtype=np.float32) - (W - 1) / 2) / (W / 2)
    r2 = y[:, None] ** 2 + x[None] ** 2
    return 1 + strength * (SHADING[0] * r2 + SHADING[1] * r2 * r2)


def curve(v, gamma, strength=1.0):
    """Display brightness 0..1 -> with contrast. Black stays 0 and white stays 1."""
    if strength <= 0:
        return np.clip(v, 0, 1)
    gain, black = GAIN ** (strength * gamma), BLACK * strength

    def f(q):
        return np.logaddexp(0, (gain * q - black) * SOFT) / SOFT
    return np.clip((f(v) - f(0.0)) / (f(1.0) - f(0.0)), 0, 1)


def develop(rgb_linear, cc, exposure, strength=1.0, wb=None, white=None):
    """Whole linear picture (sensor colours) -> display RGB in [0, 1].
    strength: 1 = like Lytro Desktop, 0 = as color.develop(). wb: white_balance()'s
    gains; None = the camera's. A picture keeps its brightness when they change.
    white: for a merged bracket, see color.develop()."""
    gains = np.asarray(cc.wb if wb is None else wb, np.float32)
    x = np.asarray(rgb_linear, np.float32) * gains
    x = np.maximum(x @ np.asarray(cc.ccm, np.float32).reshape(3, 3).T, 0) * exposure
    if white is not None:
        x = np.maximum(rolloff(x, white), 0).astype(np.float32)
    x *= shading(x.shape[:2], strength)[..., None]
    alone = curve(x ** cc.gamma, cc.gamma, strength)
    luma = np.maximum(x @ np.array([0.2126, 0.7152, 0.0722], np.float32), 1e-6)
    to = curve(luma ** cc.gamma, cc.gamma, strength) ** (1 / cc.gamma)
    together = np.clip(x * (to / luma)[..., None], 0, 1) ** cc.gamma
    # blown out: brightness is capped at white but a colour may still be short of it
    blown = np.clip((luma - 0.8) / 0.4, 0, 1)[..., None]
    k = HUE * strength * (1 - blown)
    out = k * together + (1 - k) * alone
    grey = (out @ np.array([0.2126, 0.7152, 0.0722], np.float32))[..., None]
    return (grey + (out - grey) * (1 - (1 - COLOUR) * strength)).astype(np.float32)
