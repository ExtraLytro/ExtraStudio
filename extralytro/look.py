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
DARK = 0.70                 # from HUE at this display brightness down to 0 at black: richer dark colours
FADE = (0.5, 1.2)           # light (1 = the auto exposure's white) where colours start to fade, and end
LOST = (1.0, 1.2)           # sensor value, evened out for the lens' shading, where a colour is full
FULL = (0.80, 0.95)         # sensor value where red starts to be full (averaged over the views)
TINT = 0.25                 # ln(green / blue) that still counts as the same colour, to work out a full red
REACH = ((6.0, 1.0), (20.0, 0.1))      # from how far, in 1/165 of the picture, and how much that counts
SPENT = (1.1, 1.25)         # sensor value of green from which red can't be worked out
WARM = (0.75, 0.95)         # third colour over the second, balanced, from which two full ones make white
GLOW = 0.7                  # how much of the warmth beside a flame or lamp its glow gets
SOFT = 35.0                 # how gently shadows run into black (higher = harder)
SHOULDER = (0.75, 0.45)     # above this display brightness, the curve climbs only this fast
COLOUR = 1.08               # colour strength: Lytro's over what the steps above give
FLOOR, CEILING = 1.23, 16.0 # the exposure stays between these, with soft corners (see exposed())
GAIN_MAX = 15.875           # the sensor's highest gain
UNSURE = 0.0015             # at that gain, light (1 = sensor full) at which half the colour is left: the
                            # black level is known to 1-2 of 4096 levels, so below this colour is a guess


LIGHT = (0.415, -1.343)     # ln(blue gain) = a + b ln(red gain), green gain 1
SUNNY = (0.06, -2.2)       # from this ln(red gain) on, towards sunlight, blue falls faster (b): greens turned cool
SURE = (0.06, 0.11)        # ln(red gain) the camera sets where its word starts to count more, and counts most
BLUEST = 2.15               # warm lamps (2700 K) need no more blue than this
REDS = (0.62, 1.32)         # the part of that line to consider (0.62 = warm lamps)
GREYISH = 0.16              # how far from grey still counts as greyish
NEARER = 0.5               # of NEAR, where the camera is that sure of sunlight
NEAR = 0.20                 # how far to stray from the camera's setting (in ln)
LAMP = 0.1                  # further, for warm lamps, if less than this share is greyish near that setting


def _light(r):
    """ln(blue gain) of the light with this ln(red gain)."""
    top = np.log(BLUEST)
    line = LIGHT[0] + LIGHT[1] * r + (SUNNY[1] - LIGHT[1]) * np.maximum(r - SUNNY[0], 0)
    return top - np.logaddexp(0, (top - line) * 12) / 12


def white_balance(rgb_linear, cc, gain=GAIN_MAX):
    """(r, g, b) gains for a whole linear picture, to use instead of cc.wb. gain: the
    sensor's; in good light the camera's own setting is worth more."""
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
        x = (p * np.exp([q, 0, _light(q)])) @ m
        off = ((x / np.maximum(x.mean(1), 1e-5)[:, None] - 1) ** 2).mean(1)
        score.append((np.exp(-off / (2 * GREYISH ** 2)) * w).sum() / max(w.sum(), 1e-9))
    sun = np.clip((np.log(cam[0]) - SURE[0]) / (SURE[1] - SURE[0]), 0, 1) * np.clip(5 - 10 * gain / GAIN_MAX, 0, 1)
    score, far = np.array(score), ((r - near) / (NEAR * (1 - (1 - NEARER) * sun))) ** 2 / 2
    # the camera barely notices warm lamps: nothing is grey near its setting, much is further on
    lamp = (np.clip(1 - score[np.abs(r - near) < 0.1].max(initial=0) / LAMP, 0, 1)
            * np.clip((score.max() - 0.2) / 0.15, 0, 1) * (r < near))
    s = np.log(score + 0.01) - (1 - lamp) * far - lamp * np.log1p(2 * far) / 2
    s = np.exp(s - s.max())
    q = float((s * r).sum() / s.sum())
    return tuple(np.array([np.exp(q), 1.0, np.exp(_light(q))]) * cc.wb[1])


def exposed(auto, strength=1.0):
    """The auto exposure (color.exposure_for) -> about what Lytro Desktop uses. The
    auto exposure puts the brightest 1% just below white, so a strip of blown-out sky
    turns the rest of the photo dark: Lytro lets the sky go and stays above FLOOR. It
    also leaves a photo taken in the dark dark (CEILING). Fitted on 86 photos of 28
    scenes it had processed, a third of them outdoors; any scene left out gives the same."""
    x = (auto ** 4 + FLOOR ** 4) ** 0.25
    x = (x ** -3 + CEILING ** -3) ** (-1 / 3)
    return auto * (x / auto) ** strength


def shading(shape, strength=1.0):
    H, W = shape
    y = (np.arange(H, dtype=np.float32) - (H - 1) / 2) / (H / 2)
    x = (np.arange(W, dtype=np.float32) - (W - 1) / 2) / (W / 2)
    r2 = y[:, None] ** 2 + x[None] ** 2
    return 1 + strength * (SHADING[0] * r2 + SHADING[1] * r2 * r2)


def curve(v, gamma, strength=1.0, shoulder=True):
    """Display brightness -> with contrast. Black stays 0. With the shoulder, bright
    parts keep their detail: 1 becomes 0.86, and white is reached at about 1.25, where
    the sensor runs out. Without it 1 stays 1."""
    if strength <= 0:
        return np.clip(v, 0, 1)
    gain, black = GAIN ** (strength * gamma), BLACK * strength

    def f(q):
        return np.logaddexp(0, (gain * q - black) * SOFT) / SOFT
    out = (f(v) - f(0.0)) / (f(1.0) - f(0.0))
    if shoulder:
        (knee, slope), r = SHOULDER, 12.0          # r: how sharp the bend is
        out = out - strength * (1 - slope) * np.logaddexp(0, (out - knee) * r) / r
    return np.clip(out, 0, 1)


PALE = 0.20                 # display brightness of the darkest 5%: above this a photo looks pale
DEEPER = 0.65               # how much of what is above it to take off
MIDDLE = 0.7                # display brightness from which nothing changes


def paleness(rgb_linear, cc, exposure, wb=None):
    """How far to pull the shadows of a whole photo down, for develop(pale=). Not 0 only
    where nothing is dark although the light allows it (a gravestone on sunlit grass):
    not for one even surface, nor in the dark, where it would bring up the noise."""
    p = np.asarray(rgb_linear, np.float32)
    k = max(1, min(p.shape[:2]) // 160)
    out = develop(p[::k, ::k], cc, exposure, wb=wb)
    m = max(1, min(out.shape[:2]) // 40)
    low, high = np.quantile(out[m:-m, m:-m] @ np.array([0.2126, 0.7152, 0.0722]), (0.05, 0.95))
    even = 1 - np.clip((high - low - 0.2) / 0.15, 0, 1)
    dim = np.clip((exposed(exposure) - 3) / 3, 0, 1)
    low = min(low, MIDDLE - 0.15)
    return float(DEEPER * max(low - PALE, 0) * (1 - even) * (1 - dim) / (1 - low / MIDDLE) ** 1.5)


def deepen(out, pale):
    """Display RGB with the shadows pulled down by `pale` (at black; nothing at MIDDLE)."""
    y = (out @ np.array([0.2126, 0.7152, 0.0722], np.float32))[..., None]
    low = 0.35 * y                                      # detail in the darkest parts stays
    to = low + np.logaddexp(0, (y - pale * np.clip(1 - y / MIDDLE, 0, 1) ** 1.5 - low) * 30) / 30
    return np.clip(out + np.minimum(to - y, 0), 0, 1)


def _refill(x, raw):
    """`x` (white-balanced colours) with red made up where it was full on the sensor: it
    was really at least that bright. Up to the lower of the other two, as for something
    white: a wall by a warm lamp runs out of red first and turned light blue."""
    full = np.clip((raw[..., 0] - FULL[0]) / (FULL[1] - FULL[0]), 0, 1)
    out = x.copy()
    out[..., 0] += full * np.maximum(np.minimum(x[..., 1], x[..., 2]) - x[..., 0], 0)
    return out


def _beside(full, level):
    """`full` (0..1), also for what is bright right beside it: a pixel there is part full,
    part not, and left alone it drew a pale outline around what was put right."""
    from .direct import _gauss
    near = _gauss(full.astype(np.float32), 0.4 * max(1, min(full.shape) // 165))
    return np.maximum(full, np.clip(4 * near, 0, 1) * np.clip((level - 0.45) / 0.2, 0, 1))


def _true_red(x, raw):
    """`x` (white-balanced colours) with red worked out where it was full on the sensor,
    from parts around with the same green to blue where it wasn't: a pink shirt in the sun
    went white. Worked out small, as it's a broad thing."""
    from .direct import _gauss, enlarge
    H, W = x.shape[:2]
    k = max(1, min(H, W) // 165)
    full = np.clip((raw[..., 0] - FULL[0]) / (FULL[1] - FULL[0]), 0, 1)
    if min(H, W) < 48 or full.mean() < 1e-4:
        return x
    h, w = H // k, W // k

    def small(a):
        return a[:h * k, :w * k].reshape(h, k, w, k, -1).mean((1, 3))
    s, f = small(x), small(full[..., None])[..., 0]
    rest = np.maximum(s[..., 1:].mean(-1), 1e-4)
    tint = np.log(np.maximum(s[..., 1], 1e-4) / np.maximum(s[..., 2], 1e-4))
    red = np.log(np.maximum(s[..., 0], 1e-4) / rest)
    # brighter parts tell more; those partly full tell nothing
    good = ((1 - np.clip(4 * f, 0, 1)) * np.clip(s.max(-1) / 0.4, 0, 1) ** 2).astype(np.float32)
    got = np.zeros((h, w), np.float32)
    seen = np.zeros((h, w), np.float32)
    for t in np.arange(-1.2, 1.21, TINT):               # tint by tint
        near = np.maximum(1 - np.abs(np.clip(tint, -1.2, 1.2) - t) / TINT, 0).astype(np.float32)
        if (near * f).max() <= 0:
            continue
        num, den = 0.0, 0.0
        for reach, share in REACH:
            num = num + share * _gauss((good * near * red).astype(np.float32), reach)
            den = den + share * _gauss(good * near, reach)
        got += near * num / np.maximum(den, 1e-9)
        seen += near * np.clip(den / 0.002, 0, 1)
    up = np.zeros((h * k, w * k, 2), np.float32)
    up[:] = enlarge(np.stack([got, seen], -1), k) if k > 1 else np.stack([got, seen], -1)
    up = np.pad(up, ((0, H - h * k), (0, W - w * k), (0, 0)), mode="edge")
    rest = x[..., 1:].mean(-1)
    # with green full as well, there's nothing left to go by
    sure = _beside(full, raw[..., 0]) * np.clip(up[..., 1], 0, 1) * np.clip((SPENT[1] - raw[..., 1]) / (SPENT[1] - SPENT[0]), 0, 1)
    out = x.copy()
    out[..., 0] += sure * np.clip(np.exp(up[..., 0]) * rest - x[..., 0], 0, 2 * x[..., 0])
    return out


def _glow(out, raw):
    """Around a flame or a lamp two colours are full on the sensor and its warmth is gone:
    give it that of what is right beside it, where that is warm. White beside white, and
    the lamp itself (all three full), stay white."""
    from .direct import _gauss
    s = np.sort(raw, -1)
    two = np.clip((s[..., 1] - 0.95) / 0.15, 0, 1) * (1 - np.clip((s[..., 0] - 0.9) / 0.2, 0, 1))
    if two.max() <= 0:
        return out
    two = _beside(two, s[..., 1])
    reach = 2.0 * max(1, min(out.shape[:2]) // 165)
    good = (np.clip((0.95 - s[..., 2]) / 0.15, 0, 1) * np.clip((s[..., 2] - 0.35) / 0.25, 0, 1)).astype(np.float32)
    den = _gauss(good, reach)
    top = np.maximum(out.max(-1), 0.02)
    r, g, b = (_gauss((good * np.log(np.maximum(out[..., k], 0.02) / top)).astype(np.float32), reach)
               / np.maximum(den, 1e-6) for k in range(3))
    warm = np.clip(-b / 0.15, 0, 1) * np.clip(1 + r / 0.1, 0, 1) * np.clip((g - b) / 0.08, 0, 1)
    w = two * np.clip(den / 0.03, 0, 1) * warm
    to = out.max(-1, keepdims=True) * np.minimum(np.exp(GLOW * np.stack([r, g, b], -1)), 1)
    return out + w[..., None] * np.minimum(to - out, 0)


def develop(rgb_linear, cc, exposure, strength=1.0, wb=None, white=None, full=1.0, pale=0.0, gain=0.0):
    """Whole linear picture (sensor colours) -> display RGB in [0, 1].
    strength: 1 = like Lytro Desktop, 0 = as color.develop(). wb: white_balance()'s
    gains; None = the camera's. A picture keeps its brightness when they change.
    white: for a merged bracket, see color.develop(). full: the value at which the
    sensor was full. pale: paleness(). gain: the sensor's (of GAIN_MAX), for UNSURE."""
    bent = white is None                                # a merge has a shoulder already
    if white is not None:
        white = max(white * exposed(exposure, strength) / exposure, 1.0)
    exposure = exposed(exposure, strength)
    gains = np.asarray(cc.wb if wb is None else wb, np.float32)
    x = np.asarray(rgb_linear, np.float32) * gains
    if bent and strength > 0:
        x += strength * (_true_red(x, np.asarray(rgb_linear, np.float32) / full) - x)
        balanced = x
        x = x + strength * (_refill(x, np.asarray(rgb_linear, np.float32) / full) - x)
    x = np.maximum(x @ np.asarray(cc.ccm, np.float32).reshape(3, 3).T, 0)
    if gain > 0 and strength > 0:
        y = x @ np.array([0.2126, 0.7152, 0.0722], np.float32)
        sure = y * y / (y * y + (UNSURE * full * gain / GAIN_MAX) ** 2 + 1e-20)
        x = y[..., None] + (1 - strength * (1 - sure))[..., None] * (x - y[..., None])
    x = x * exposure
    if white is not None:
        x = np.maximum(rolloff(x, white), 0).astype(np.float32)
    x *= shading(x.shape[:2], strength)[..., None]
    alone = curve(x ** cc.gamma, cc.gamma, strength, bent)
    luma = np.maximum(x @ np.array([0.2126, 0.7152, 0.0722], np.float32), 1e-6)
    to = curve(luma ** cc.gamma, cc.gamma, strength, bent) ** (1 / cc.gamma)
    together = np.clip(x * (to / luma)[..., None], 0, 1) ** cc.gamma
    # towards white, colours fade: each one runs into the shoulder on its own
    blown = np.clip((luma - FADE[0]) / (FADE[1] - FADE[0]), 0, 1)[..., None]
    k = HUE * strength * (1 - blown) * np.clip(luma ** cc.gamma / DARK, 0, 1)[..., None]
    out = k * together + (1 - k) * alone
    grey = (out @ np.array([0.2126, 0.7152, 0.0722], np.float32))[..., None]
    more = 1 + (COLOUR - 1) * strength
    if more > 1:                    # as far as the colour fits, so that it keeps its hue and detail
        d = out - grey
        room = np.minimum((1 - grey) / np.maximum(d.max(-1, keepdims=True), 1e-4),
                          grey / np.maximum(-d.min(-1, keepdims=True), 1e-4))
        more = np.clip(room, 1, more)
    out = grey + (out - grey) * more
    if bent:
        # two colours full on the sensor: the third says nothing about the real colour
        lost = np.clip((np.sort(np.asarray(rgb_linear, np.float32), -1)[..., 1] / full - LOST[0]) / (LOST[1] - LOST[0]), 0, 1)
        if strength > 0:        # unless it's the lowest even so: a flame, a lamp
            s = np.sort(balanced, -1)
            even = np.clip((s[..., 0] / np.maximum(s[..., 1], 1e-6) - WARM[0]) / (WARM[1] - WARM[0]), 0, 1)
            # all three full: white
            third = np.clip((np.min(rgb_linear, -1) / full - 0.95) / 0.1, 0, 1)
            lost = lost * np.maximum(even, third)
        out = out + (strength * lost)[..., None] * (out.max(-1, keepdims=True) - out)
        if strength > 0:
            out = out + strength * (_glow(out, np.asarray(rgb_linear, np.float32) / full) - out)
    if pale * strength > 0:
        out = deepen(out, pale * strength)
    return out.astype(np.float32)
