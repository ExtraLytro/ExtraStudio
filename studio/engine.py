"""Light-field rendering engine for ExtraLytro Studio.

Builds on extralytro.pipeline (raw -> calibrated linear sub-aperture views) and
adds what the app needs:

* rectification — the F01 microlens grid is hexagonal and slightly rotated, so
  each sub-aperture view is resampled ("splatted") from the real lens centres
  onto a square pixel grid. That removes the zig-zag and the squashed aspect;
* fast interactive refocus / aperture / perspective on the rectified views;
* light-field super-resolution — the 3x HQ render goes back to the sensor pixels,
  puts each at its refocused position and undoes the microlens blur
  (extralytro.direct); it keeps only detail that opposite sides of the lens agree on;
* Lytro Desktop's contrast and a white balance worked out from the photo
  (extralytro.look);
* click-to-focus (local sharpness sweep), focal stacks, all-in-focus and depth
  (light-field disparity, optionally fused with Depth Anything v2).

Everything here is numpy only; heavy steps run in worker threads in the UI.
"""
from __future__ import annotations
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from extralytro import pipeline, decode, depth as lfdepth
from extralytro import color as _color
from extralytro import depthvote, direct, lfp_meta, look

HQ = direct.UP              # size of the high-quality render, output pixels per lenslet

# ---------------------------------------------------------------------------
# splatting


def _splat(y, x, vals, H, W, weights=None):
    """Bilinear-splat samples at float (y, x) into (H, W, C). Returns (acc, wsum)."""
    C = vals.shape[1]
    y0 = np.floor(y).astype(np.int64)
    x0 = np.floor(x).astype(np.int64)
    fy = (y - y0).astype(np.float32)
    fx = (x - x0).astype(np.float32)
    base_w = np.ones_like(fy) if weights is None else weights.astype(np.float32)
    acc = np.zeros((H * W, C), np.float64)
    wsum = np.zeros(H * W, np.float64)
    for dy, dx, w in ((0, 0, (1 - fy) * (1 - fx)), (0, 1, (1 - fy) * fx),
                      (1, 0, fy * (1 - fx)), (1, 1, fy * fx)):
        yy, xx = y0 + dy, x0 + dx
        ok = (yy >= 0) & (yy < H) & (xx >= 0) & (xx < W)
        idx = (yy * W + xx)[ok]
        ww = (w * base_w)[ok]
        wsum += np.bincount(idx, ww, H * W)
        for c in range(C):
            acc[:, c] += np.bincount(idx, ww * vals[ok, c], H * W)
    return acc.reshape(H, W, C), wsum.reshape(H, W)


def _box(a, k=3):
    """Mean of the k x k pixels around each (the edges are repeated)."""
    p = k // 2
    ap = np.pad(a, [(p, p), (p, p)] + [(0, 0)] * (a.ndim - 2), mode="edge")
    H, W = a.shape[:2]
    if k <= 9:                              # down, then across
        rows = ap[:H].copy()
        for d in range(1, k):
            rows += ap[d:d + H]
        out = rows[:, :W].copy()
        for d in range(1, k):
            out += rows[:, d:d + W]
    else:                                   # the same by running sums, whose cost doesn't grow with k
        q = np.cumsum(ap, 0, dtype=np.float64)
        q[k:] -= q[:-k].copy()
        q = np.cumsum(q[k - 1:], 1)
        q[:, k:] -= q[:, :-k].copy()
        out = q[:, k - 1:].astype(a.dtype)
    return out / (k * k)


def _normalize(acc, wsum, fill=None, min_w=0.05):
    """acc/wsum, filling empty pixels from `fill` (or by normalized convolution)."""
    w = wsum[..., None]
    img = np.where(w > min_w, acc / np.maximum(w, 1e-9), 0)
    hole = wsum <= min_w
    if hole.any():
        if fill is not None:
            img[hole] = fill[hole]
        else:
            a, ws = acc.copy(), wsum.copy()
            for _ in range(6):
                a, ws = _box(a), _box(ws)
                still = hole & (ws > 1e-6)
                img[still] = (a / np.maximum(ws[..., None], 1e-9))[still]
    return img.astype(np.float32)


def shift_bilinear(img, dy, dx):
    """Shift an (H,W[,C]) image by a fractional (dy, dx); the edges are repeated."""
    for axis, d in ((0, dy), (1, dx)):
        i = int(np.floor(d))
        f, n = d - i, img.shape[axis]
        at = np.arange(n) - i
        if i:
            a = np.take(img, np.clip(at, 0, n - 1), axis)
        else:
            a = img
        img = a if f == 0 else a * (1 - f) + np.take(img, np.clip(at - 1, 0, n - 1), axis) * f
    return img


def _even_tap(img, f, axis):
    """3-tap blur adding variance 0.25 - f(1-f) along `axis`, so a bilinear shift
    with fractional part f plus this always smooths by the same amount."""
    v = 0.25 - f * (1 - f)
    if v <= 1e-6:
        return img
    return (1 - v) * img + 0.5 * v * (np.roll(img, 1, axis) + np.roll(img, -1, axis))


def shift_even(img, dy, dx):
    """shift_bilinear with the same smoothing at every shift.

    Bilinear resampling blurs by f(1-f) (f = fractional part), so integer and
    half-integer refocus slopes keep the views sharper than the slopes between
    them. Sharpness measures then snap to multiples of 0.5 (0 above all). Use
    this for measuring focus, not for display.
    """
    out = shift_bilinear(img, dy, dx)
    out = _even_tap(out, dy - np.floor(dy), 0)
    return _even_tap(out, dx - np.floor(dx), 1)


def despeckle(img, k=4.0):
    """Clamp isolated hot/cold pixels to the 3x3 median (per channel)."""
    H, W = img.shape[:2]
    p = np.pad(img, [(1, 1), (1, 1)] + [(0, 0)] * (img.ndim - 2), mode="edge")
    nb = np.stack([p[dy:dy + H, dx:dx + W] for dy in range(3) for dx in range(3)])
    med = np.partition(nb, 4, axis=0)[4]          # = median of 9, ~1.5x faster
    mad = np.partition(np.abs(nb - med), 4, axis=0)[4] + 0.01 * (np.abs(med) + 1e-3)
    return np.where(np.abs(img - med) > k * mad + 0.02, med, img).astype(img.dtype)


def despeckle_views(L):
    """despeckle() every sub-aperture view of L (S,S,ny,nx[,3]); float32 copy."""
    L = np.array(L, np.float32)
    for a in range(L.shape[0]):
        for b in range(L.shape[1]):
            L[a, b] = despeckle(L[a, b])
    return L


def _sharpness(img):
    g = img.mean(-1) if img.ndim == 3 else img
    gy = np.diff(g, axis=0, append=g[-1:])
    gx = np.diff(g, axis=1, append=g[:, -1:])
    return gy * gy + gx * gx



def _blur(a, k, times=2):
    for _ in range(times):
        a = _box(a, k)
    return a


def _centred(H, W):
    """How much each pixel counts towards the default focus: the middle most."""
    yy, xx = np.mgrid[0:H, 0:W]
    return np.exp(-(((yy - H / 2) / (H / 3)) ** 2 + ((xx - W / 2) / (W / 3)) ** 2))


def _eighths(nearest):
    """Focus steps of 1/8 from the far end of the range."""
    return np.linspace(SLOPE_RANGE[0], nearest, int(round((nearest - SLOPE_RANGE[0]) * 8)) + 1)


def _peak(slopes, scores):
    """The slope of the highest score, refined between steps."""
    k = int(np.argmax(scores))
    if 0 < k < len(slopes) - 1:
        c0, c1, c2 = scores[k - 1:k + 2]
        den = c0 - 2 * c1 + c2
        d = 0.5 * (c0 - c2) / den if abs(den) > 1e-12 else 0.0
        return float(slopes[k] + np.clip(d, -1, 1) * (slopes[1] - slopes[0]))
    return float(slopes[k])


def fuse_focal_stack(frames, k_lo=2.0, k_hi=8.0, fill_k=15, smooth_k=5, pre=3):
    """All-in-focus image from a focal stack (n,H,W,3) by depth from focus.

    A plain per-pixel argmax of sharpness picks noise on flat areas (walls,
    sky), which shows as blotches of a wrong slice. Instead: measure sharpness
    on a lightly blurred image above each slice's noise floor, refine the peak
    between slices, trust a pixel's pick only where its peak stands clearly
    above the stack's typical sharpness, fill the rest from confident
    neighbours (coarse to fine), smooth the index a little and blend the two
    nearest slices. Returns (image, fractional slice index, confidence 0..1).
    """
    frames = np.asarray(frames, np.float32)
    n = len(frames)
    sh = []
    for f in frames:
        g = _blur(f.mean(-1) if f.ndim == 3 else f, pre, 1)
        s = _box(_box(_sharpness(g), 5), 5)
        sh.append(s - np.median(s))
    sh = np.stack(sh)
    noise = float(np.median([np.median(np.abs(s)) for s in sh])) + 1e-12
    best = np.argmax(sh, 0)
    if n < 3:
        idx = best.astype(np.float32)
    else:
        i0 = np.clip(best, 1, n - 2)
        a, b, c = (np.take_along_axis(sh, (i0 + d)[None], 0)[0] for d in (-1, 0, 1))
        den = a - 2 * b + c
        off = np.where(den < 0, 0.5 * (a - c) / np.where(den < 0, den, -1), 0.0)
        idx = np.where((best > 0) & (best < n - 1), i0 + np.clip(off, -0.5, 0.5), best).astype(np.float32)
    contrast = (sh.max(0) - np.median(sh, 0)) / noise
    w = (np.clip((contrast - k_lo) / (k_hi - k_lo), 0, 1) ** 2).astype(np.float32)
    est = idx.copy()
    for k in (fill_k * 9, fill_k * 3, fill_k):
        bw = _blur(w, k)
        est = np.where(bw > 1e-3, _blur(idx * w, k) / np.maximum(bw, 1e-6), est)
    idx = np.clip(_blur(w * idx + (1 - w) * est, smooth_k, 1), 0, n - 1).astype(np.float32)
    lo = np.floor(idx).astype(int)
    hi = np.minimum(lo + 1, n - 1)
    t = (idx - lo)[..., None] if frames.ndim == 4 else idx - lo
    ex = (lambda i: i[None, ..., None]) if frames.ndim == 4 else (lambda i: i[None])
    out = (np.take_along_axis(frames, ex(lo), 0)[0] * (1 - t)
           + np.take_along_axis(frames, ex(hi), 0)[0] * t)
    return out.astype(np.float32), idx, w


def focus_map(R, slopes, reach=2.3, weak=0.6, strong=4.0, cap=12.0, progress=None, use=None):
    """Which focus makes the views (S,S,H,W,3) agree, per pixel: (slope, confidence 0..1).

    Sharpness in a focal stack is fooled by strong edges: out of focus, a bright sky
    or lamp spreads a sharp-rimmed halo over its surroundings, which then get a wrong
    focus and come out smeared. Views only agree at the right focus. Weak spots
    follow their neighbours: a focus step of one costs `weak`, any jump `strong`
    (semi-global matching, Hirschmuller 2008), in units of the noise. `use`: (S,S) mask
    of the views to go by."""
    S, c, n = R.shape[0], (R.shape[0] - 1) / 2.0, len(slopes)
    views = []
    for a in range(S):
        for b in range(S):
            if np.hypot(a - c, b - c) <= reach and (use is None or use[a, b]):
                g = np.sqrt(np.maximum(R[a, b].mean(-1), 0) + 1e-3)      # even noise
                views.append((a - c, b - c, g))

    def spread(s):
        one = two = 0
        for da, db, g in views:
            v = _box(shift_even(g, s * da, s * db), 3)
            v = v - _box(v, 15)                          # vignetting is no disagreement
            one, two = one + v, two + v * v
        k = len(views)
        return _box(two / k - (one / k) ** 2, 5)
    V = []
    with ThreadPoolExecutor(4) as pool:
        for v in pool.map(spread, slopes):
            V.append(v)
            if progress:
                progress(0.9 * len(V) / n)
    V = np.stack(V).astype(np.float32)
    low = V.min(0)
    noise = max(float(np.quantile(low, 0.25)), 1e-9)
    conf = np.clip((np.median(V, 0) - low) / noise / 6, 0, 1)
    cost = np.minimum((V - low) / noise, cap)
    total = np.zeros_like(cost)
    for axis in (1, 2):
        for way in (1, -1):
            at = np.moveaxis(cost, axis, 0)[::way]
            out = np.empty_like(at)
            out[0] = at[0]
            for i in range(1, len(at)):
                p = out[i - 1]
                least = p.min(0, keepdims=True)
                best = np.minimum(p, least + strong)
                best[:-1] = np.minimum(best[:-1], p[1:] + weak)
                best[1:] = np.minimum(best[1:], p[:-1] + weak)
                out[i] = at[i] + best - least
            total += np.moveaxis(out[::way], 0, axis)
    k = total.argmin(0)
    # beyond the range at one end, specks jump to the other end: put them back
    near, far = k >= n - 1, k <= 0
    for specks, rest, end in ((near, far, 0), (far, near, n - 1)):
        k = np.where(specks & (_blur(rest.astype(np.float32), 21) > 0.5), end, k)
    i = np.clip(k, 1, n - 2)
    a, b, d = (np.take_along_axis(total, (i + o)[None], 0)[0] for o in (-1, 0, 1))
    den = a - 2 * b + d
    off = np.where((k == i) & (den > 1e-6), 0.5 * (a - d) / np.maximum(den, 1e-6), 0)
    idx = (k + np.clip(off, -0.5, 0.5)).astype(np.float32)
    # blank walls: take the focus of what is certain nearby
    est, w = idx, (conf ** 2).astype(np.float32)
    for size in (61, 31, 15):
        bw = _blur(w, size)
        est = np.where(bw > 0.02, _blur(idx * w, size) / np.maximum(bw, 1e-6), est)
    t = _smoothstep(np.clip(conf / 0.4, 0, 1))
    idx = _blur(t * idx + (1 - t) * est, 3, 1)
    if progress:
        progress(1.0)
    return np.interp(idx, np.arange(n), slopes).astype(np.float32), conf.astype(np.float32)


# ---------------------------------------------------------------------------
# edits (non-destructive develop settings)

@dataclass
class Edits:
    exposure: float = 0.0       # EV
    temperature: float = 0.0    # -100..100 (blue..amber)
    tint: float = 0.0           # -100..100 (green..magenta)
    contrast: float = 0.0       # -100..100
    highlights: float = 0.0     # -100..100
    shadows: float = 0.0        # -100..100
    saturation: float = 0.0     # -100..100
    vibrance: float = 0.0       # -100..100
    sharpen: float = 50.0       # 0..100
    denoise: float = 40.0       # 0..100
    vignette: float = 0.0       # -100..100
    grain: float = 0.0          # 0..100
    bw: bool = False
    look: float = 100.0         # 0..100: contrast and even corners like Lytro Desktop's
    auto_wb: bool = True        # white balance from the photo (off: the camera's)
    match_jpg: bool = False     # colour-match to the camera's own JPG
    rotate: int = 0             # 0/90/180/270
    flip: bool = False

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        e = cls()
        for k, v in (d or {}).items():
            if hasattr(e, k):
                setattr(e, k, type(getattr(e, k))(v))
        return e

    @classmethod
    def from_saved(cls, saved):
        """The edits of an edits.json. Photos whose colours were adjusted before
        `look` and `auto_wb` existed (version 3) keep the look they were adjusted to."""
        d, v = saved.get("edits") or {}, saved.get("v", 1)
        e, plain = cls.from_dict(d), cls()
        if v < 2 and e.sharpen == 20.0:
            e.sharpen = plain.sharpen            # old, too-soft default
        if v < 3 and any(getattr(e, k) != getattr(plain, k) for k in _TONE):
            e.look, e.auto_wb = 0.0, False
        return e


_TONE = ("exposure", "temperature", "tint", "contrast", "highlights", "shadows", "saturation",
         "vibrance", "vignette", "bw", "match_jpg")


PRESETS = {
    "Original": {},
    "Natural": {"contrast": 8, "vibrance": 15, "sharpen": 55, "denoise": 45},
    "Vivid": {"contrast": 20, "saturation": 18, "vibrance": 15, "sharpen": 60, "denoise": 50},
    "Clean (low light)": {"denoise": 85, "sharpen": 35, "contrast": 5},
    "Warm": {"temperature": 30, "vibrance": 10},
    "Cool": {"temperature": -30, "tint": -5},
    "Faded film": {"contrast": -20, "shadows": 30, "saturation": -15, "grain": 25,
                   "temperature": 10},
    "Camera colours": {"look": 0, "auto_wb": False},
    "High contrast B&W": {"bw": True, "contrast": 40, "sharpen": 50},
    "Soft B&W": {"bw": True, "contrast": -10, "shadows": 20, "grain": 15},
    "Dreamy": {"highlights": 20, "contrast": -15, "vignette": -25, "temperature": 12},
}


def _smoothstep(x):
    return x * x * (3 - 2 * x)


def apply_edits_linear(rgb_lin, e: Edits):
    """Edits that belong before the camera colour pipeline (linear light)."""
    out = rgb_lin * (2.0 ** e.exposure)
    t, g = e.temperature / 100.0, e.tint / 100.0
    if t or g:
        out = out * np.array([1 + 0.35 * t + 0.1 * g, 1 - 0.25 * g, 1 - 0.35 * t + 0.1 * g],
                             np.float32)
    return out


def apply_edits_display(rgb, e: Edits, seed=0, trust=None, broad=1.0):
    """Edits in display (gamma) space. rgb float [0,1] (H,W,3). `trust`: for a
    high-quality render, where its detail is real (0..1). `broad`: see direct.finish()."""
    x = np.clip(rgb, 0, 1).astype(np.float32)
    luma = x @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    if e.highlights or e.shadows:
        hi = _smoothstep(np.clip((luma - 0.5) * 2, 0, 1))
        lo = _smoothstep(np.clip((0.5 - luma) * 2, 0, 1))
        delta = (e.highlights / 100.0) * 0.35 * hi + (e.shadows / 100.0) * 0.35 * lo
        x = np.clip(x + delta[..., None], 0, 1)
    if e.contrast:
        k = 1 + e.contrast / 100.0
        x = np.clip((x - 0.5) * k + 0.5, 0, 1)
    luma = x @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    if e.bw:
        x = np.repeat(luma[..., None], 3, -1)
    else:
        if e.saturation:
            x = luma[..., None] + (x - luma[..., None]) * (1 + e.saturation / 100.0)
        if e.vibrance:
            sat = x.max(-1) - x.min(-1)
            k = 1 + (e.vibrance / 100.0) * (1 - sat)
            x = luma[..., None] + (x - luma[..., None]) * k[..., None]
        x = np.clip(x, 0, 1)
    if e.denoise > 0:
        k = e.denoise / 100.0
        # chroma noise dominates on the F01: blur colour strongly, luma gently
        y = x @ np.array([0.299, 0.587, 0.114], np.float32)
        chroma = x - y[..., None]
        cb = _box(_box(chroma, 5), 5)
        mix = min(1.0, (1.4 if trust is None else 0.6) * k)     # the 3x render is clean already
        chroma = chroma * (1 - mix) + cb * mix
        # luma only lightly: at ~330 px every pixel of real detail matters
        yb = _box(y, 3)
        soft = 0.25 * k * (1 if trust is None else 1 - trust)
        y = y * (1 - soft) + yb * soft
        x = np.clip(y[..., None] + chroma, 0, 1)
    if e.sharpen > 0 and trust is not None:
        x = direct.finish(x, trust, e.sharpen / 50.0, broad)
    elif e.sharpen > 0:
        # unsharp mask on luma, radius ~5 px (the research repo's "enhanced still"
        # look); luma-only so it doesn't bring the colour speckle back
        a = (e.sharpen / 100.0) * 1.6
        y = x @ np.array([0.299, 0.587, 0.114], np.float32)
        r = max(3, int(round(5 * min(x.shape[:2]) / 330)) | 1)
        hp = y - _box(_box(y, r), 3)
        # coring: leave tiny (noise-sized) differences alone, sharpen real edges;
        # the threshold follows the image's own noise level (median |high-pass|)
        t = 1.5 * float(np.median(np.abs(hp))) + 1e-4
        hp = hp * _smoothstep(np.clip(np.abs(hp) / (2 * t), 0, 1))
        x = np.clip(x + (a * hp)[..., None], 0, 1)
    if e.vignette:
        H, W = x.shape[:2]
        yy, xx = np.mgrid[0:H, 0:W]
        r = np.hypot((yy - H / 2) / (H / 2), (xx - W / 2) / (W / 2)) / np.sqrt(2)
        v = 1 + (e.vignette / 100.0) * _smoothstep(np.clip(r * 1.2, 0, 1))
        x = np.clip(x * v[..., None], 0, 1)
    if e.grain > 0:
        rng = np.random.default_rng(seed)
        n = rng.normal(0, 0.06 * e.grain / 100.0, x.shape[:2]).astype(np.float32)
        x = np.clip(x + n[..., None], 0, 1)
    if e.flip:
        x = x[:, ::-1]
    if e.rotate:
        x = np.rot90(x, -(e.rotate // 90) % 4)
    return np.ascontiguousarray(x)


# ---------------------------------------------------------------------------
# light field

@dataclass
class View:
    """What to render: focus, depth of field and viewpoint."""
    slope: float = 0.0          # refocus (lens shift per view step)
    aperture: float = 99.0      # radius in views; large = all views (shallow DoF)
    u: float = 0.0              # viewpoint offset (views), vertical
    v: float = 0.0              # viewpoint offset (views), horizontal

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        o = cls()
        for k, val in (d or {}).items():
            if hasattr(o, k):
                setattr(o, k, float(val))
        return o


SLOPE_RANGE = (-1.5, 1.5)
FAR = -4.0                     # all-in-focus looks this far out when things lie beyond SLOPE_RANGE
FAR_SHARE = 0.01               # of the picture, clearly stuck at its far end
NEAR_GAP = 0.75                # a near subject is at least this far (slope) in front of the rest,
NEAR_SHARE = 0.2               # and fills this much of what the largest depth layer does
GUIDE_AGREES = 0.5             # correlation with the measured depth from which the AI's map may help to focus
NEARER = 3.0                   # auto-focus looks this near when NEAR_STUCK of the picture is at the
NEAR_STUCK = 0.05              # near end of SLOPE_RANGE, to see what is only just beyond it:
NEAR_BLUR = 0.2                # up to this far, a subject is still close to sharp at that end
SPOT_SURE = 0.4                # confidence around a clicked spot that overrules the sharpness there
VIEWS_VERSION = 1          # bump when despeckle / rectify change (cached views)


class LightField:
    """A decoded capture ready for interactive rendering."""

    _quick = None                  # quick_map() cache
    slope_range = SLOPE_RANGE      # refocus range (wider for a focus-bracket merge)
    map_range = SLOPE_RANGE        # what the all-in-focus map was searched in

    source = None                  # (raw, txt) paths, for the high-quality render
    cache_dir = None               # where load() keeps what it works out
    ai_depth = False               # depth_map(): an AI's guess from the picture instead of the measured depth
    depth_poor = False             # depth_map(): much of the measured depth is in doubt
    guide = None                   # depth_map(): (focus by the AI's map, how sure the measured one was), if they agree
    live = None                    # studio.live.Live, once prepare_live() has run
    _gain = None                   # sensor_gain, once read

    def __init__(self, cap, rect_up=1, views_cache=None, despeckled=False):
        """`views_cache`: a .npz to keep the rectified views in (they depend only
        on the decode, and despeckle + rectify are ~5 s of every open).
        `despeckled`: cap.L is already despeckle_views()'d (the decode cache)."""
        self.cap = cap
        L = cap.L.astype(np.float32)                       # (S,S,ny,nx,3) linear
        if L.ndim == 4:
            L = np.repeat(L[..., None], 3, -1)
        self._L, self._L_raw = (L, None) if despeckled else (None, L)   # else on first use
        self.S = L.shape[0]
        self.c = (self.S - 1) / 2.0
        g = cap.grid
        self.pitch = float(g.pitch)
        cy, cx = decode.microlens_centers(g)
        self.cy, self.cx = cy.ravel(), cx.ravel()
        self.H = int(np.ceil((self.cy.max() - self.cy.min()) / self.pitch)) + 1
        self.W = int(np.ceil((self.cx.max() - self.cx.min()) / self.pitch)) + 1
        self.y0, self.x0 = self.cy.min(), self.cx.min()
        if not self._load_views(views_cache):
            self._rectify()
            self._save_views(views_cache)
        self.white = None          # HDR: highlight level to roll off to 1.0
        if cap.color is not None and getattr(cap, "hdr", False):
            self.exposure, self.white = _color.hdr_exposure(self.center_linear(), cap.color)
        elif cap.color is not None:
            self.exposure = _color.exposure_for(self.center_linear(), cap.color)
        else:
            self.exposure = 1.0
        self.depth = None          # (depth, confidence) cache
        self.depth_source = "light field"
        self.stack = None          # (slopes, frames) cache
        self.ref = None            # camera JPG (uint8 RGB) for colour matching
        self._samples = None       # sensor samples for the high-quality render
        self._wb = None            # white balance worked out from the photo
        self._pale = None          # and how far to pull its shadows down

    # -- setup ---------------------------------------------------------
    @property
    def L(self):
        """Sub-aperture views (S,S,ny,nx,3), hot/cold pixels clamped. Only the
        HQ render and rectification read them, so the clamp runs on demand."""
        if self._L is None and getattr(self, "_L_raw", None) is not None:
            L = self._L_raw
            for a in range(L.shape[0]):
                for b in range(L.shape[1]):
                    L[a, b] = despeckle(L[a, b])
            self._L, self._L_raw = L, None
        return self._L

    @L.setter
    def L(self, v):
        self._L, self._L_raw = v, None

    def _load_views(self, path):
        """Rectified views + per-view gains from `path`, if it matches this decode."""
        if not path or not os.path.exists(path):
            return False
        try:
            z = np.load(path)
            ok = (int(z["version"]) == VIEWS_VERSION and int(z["decode"]) == pipeline.DECODE_VERSION
                  and z["R"].shape == (self.S, self.S, self.H, self.W, 3))
            if ok:
                self.R = z["R"].astype(np.float32)
                self.gain = z["gain"].astype(np.float32)
            return ok
        except Exception:          # noqa: BLE001 - unreadable: rebuild
            return False

    def _save_views(self, path):
        if not path:
            return
        try:
            tmp = path + ".tmp.npz"
            np.savez(tmp, R=self.R.astype(np.float16), gain=self.gain,
                     version=np.array(VIEWS_VERSION), decode=np.array(pipeline.DECODE_VERSION))
            os.replace(tmp, path)
        except OSError:
            pass

    def _rectify(self):
        S = self.S
        y = (self.cy - self.y0) / self.pitch
        x = (self.cx - self.x0) / self.pitch
        R = np.zeros((S, S, self.H, self.W, 3), np.float32)
        for a in range(S):
            for b in range(S):
                vals = self.L[a, b].reshape(-1, 3)
                acc, ws = _splat(y, x, vals, self.H, self.W)
                R[a, b] = _normalize(acc, ws)
        # per-view devignetting: match each view's brightness to the centre
        ca, cb = int(round(self.c)), int(round(self.c))
        ref = max(float(np.median(R[ca, cb])), 1e-6)
        self.gain = np.ones((S, S), np.float32)
        for a in range(S):
            for b in range(S):
                m = max(float(np.median(R[a, b])), 1e-6)
                self.gain[a, b] = np.clip(ref / m, 0.5, 4.0)
                R[a, b] *= self.gain[a, b]
        self.R = R

    def center_linear(self):
        ca = int(round(self.c))
        return self.R[ca, ca]

    def _view_weights(self, view: View):
        S, c = self.S, self.c
        a, b = np.mgrid[0:S, 0:S]
        da, db = a - c - view.u, b - c - view.v
        r = np.hypot(da, db)
        rad = max(view.aperture, 0.0)
        # always keep the circular sensor-limited aperture (corners are vignetted)
        inside_lens = np.hypot(a - c, b - c) <= c + 0.5
        if rad < 1.0:          # pinhole: bilinear between the nearest views
            w = np.clip(1 - np.abs(da), 0, 1) * np.clip(1 - np.abs(db), 0, 1)
        else:
            w = np.clip(rad + 0.5 - r, 0, 1)
        w = w * inside_lens
        if w.sum() <= 0:
            w = (r == r.min()).astype(float)
        return w

    # -- rendering -----------------------------------------------------
    def render_linear(self, view: View, even=False):
        """Fast 1x render (rectified views, fractional shifts). `even`: the same
        resampling blur at every slope (shift_even), for measuring focus."""
        shift = shift_even if even else shift_bilinear
        w = self._view_weights(view)
        acc = np.zeros(self.R.shape[2:], np.float32)
        tot = 0.0
        for a in range(self.S):
            for b in range(self.S):
                if w[a, b] <= 0:
                    continue
                acc += w[a, b] * shift(self.R[a, b], view.slope * (a - self.c),
                                                view.slope * (b - self.c))
                tot += w[a, b]
        return acc / max(tot, 1e-9)

    def samples(self):
        """This photo's sensor pixels, ready for extralytro.direct (kept: ~5 s to make)."""
        if self._samples is None and self.source:
            frame = pipeline.sensor_frame(*self.source, grid=self.cap.grid)
            self._samples = direct.collect(frame, self.cap.grid, self.cap.calib.bayer, hdr=self.cap.hdr)
        return self._samples

    def _direct(self, view, slope, plain, progress=None):
        """(3x linear picture, trust) from the sensor pixels, or None if there are none or
        the aperture lets too few through. `slope`: focus, or an (H,W) map of it."""
        s = self.samples()
        if progress:
            progress(0.4)
        s = s and direct.stop_down(s, view.aperture, view.u, view.v)
        if s is None:
            return None
        out, trust, *_ = direct.render(s, direct.off_zero(slope), direct.align(plain), parts=True,
                                      ends=self.map_range)
        if progress:
            progress(1.0)
        return out, trust

    def render_hq(self, view: View, up=HQ, progress=None):
        """(linear picture at `up`x the lenslet resolution, trust or None). 3x works from
        the sensor pixels; other sizes, and apertures too small for that, enlarge the
        1x render."""
        plain = self.render_linear(view)
        out = self._direct(view, view.slope, plain, progress) if up == HQ else None
        return out or (np.maximum(direct.enlarge(plain, up), 0), None)

    def render_hq_linear(self, view: View, up=HQ, progress=None):
        return self.render_hq(view, up, progress)[0]

    @property
    def wb(self):
        """White balance worked out from the photo (extralytro.look)."""
        if self._wb is None:
            self._wb = look.white_balance(self.render_linear(View()), self.cap.color, self.sensor_gain or look.GAIN_MAX)
        return self._wb

    @property
    def sensor_gain(self):
        """The sensor's analog gain for this photo; 0 if unknown or merged."""
        if self._gain is None:
            try:
                info = lfp_meta.capture_info(self.source[1]) if self._is_one_photo() and self.white is None else {}
                self._gain = float(info.get("analog_gain") or 0)
            except Exception:          # noqa: BLE001
                self._gain = 0.0
        return self._gain

    @property
    def pale(self):
        """How far to pull the shadows down, 0 for most photos (extralytro.look)."""
        if self._pale is None:
            merged = self.white is not None or self.cap.color is None
            self._pale = 0.0 if merged else look.paleness(
                self.render_linear(View()), self.cap.color, self.exposure, self.wb)
        return self._pale

    def develop(self, lin, edits: Edits | None = None, seed=0, trust=None):
        """Linear render -> display-ready float sRGB [0,1] with edits applied."""
        e = edits or Edits()
        lin = apply_edits_linear(lin, e)
        if self.cap.color is not None:
            out = look.develop(lin, self.cap.color, self.exposure, e.look / 100.0,
                               self.wb if e.auto_wb else None, self.white, full=2.0 ** e.exposure,
                               pale=self.pale, gain=self.sensor_gain)
        else:
            out = np.clip(lin * self.exposure, 0, 1) ** (1 / 2.2)
        return self._finish_display(out, e, seed, trust)

    def brightened(self, edits: Edits | None = None):
        """Stops the photo is brightened by on its own, before the exposure slider."""
        e = edits or Edits()
        return float(np.log2(max(look.exposed(self.exposure, e.look / 100.0), 1e-6)))

    def _finish_display(self, out, e, seed=0, trust=None):
        if e.match_jpg and self.ref is not None:
            out = _color.match_reference(out, _resize_ref(self.ref, out.shape))
        # brightened by more than 2 stops, what broad sharpening finds is mostly noise
        push = self.brightened(e)
        return apply_edits_display(out, e, seed=seed, trust=trust,
                                   broad=1 - _smoothstep(float(np.clip((push - 2) / 1.2, 0, 1))))

    def render(self, view: View, edits: Edits | None = None, hq=False, up=HQ,
               progress=None):
        lin, trust = self.render_hq(view, up, progress) if hq else (self.render_linear(view), None)
        return self.develop(lin, edits, trust=trust)

    # -- live 3x -------------------------------------------------------
    @staticmethod
    def full_view():
        return View()

    def prepare_live(self, progress=None, make=True):
        """Get render_live() ready: from the cache, or by a full 3x render (some 20 s; not
        with make=False). False for a focus merge, which has no single sensor picture."""
        from .live import Live
        if self.live is None and self._is_one_photo():
            live = Live.read(self.cache_dir, (self.H, self.W)) if self.cache_dir else None
            if live is None and make:
                live = Live.make(self, progress)
                if live and self.cache_dir:
                    live.save(self.cache_dir)
            self.live = live
        return self.live is not None

    def render_live(self, view: View | None, edits: Edits | None = None, exact=True):
        """3x display picture of any focus, aperture and viewpoint in a moment; None =
        everything in focus. After prepare_live(). See Live.render."""
        return self.live.render(self, view, edits or Edits(), exact)

    @staticmethod
    def finish_last(img, e):
        """The edits that only make sense on the finished size: grain, turning."""
        if not (e.grain or e.rotate or e.flip):
            return img
        return apply_edits_display(img, Edits(sharpen=0, denoise=0, grain=e.grain, rotate=e.rotate, flip=e.flip))

    def render_all_in_focus(self, edits: Edits | None = None, up=1, lin=None,
                            progress=None):
        """Developed all-in-focus picture. `lin`: an all_in_focus_linear() result
        of this field, to skip the focal stack. 3x recovers detail like the HQ
        render, with the focus following the depth found in the stack;
        focus-bracket merges are enlarged by interpolation."""
        if up == HQ and self.live:                          # the very same picture
            return self.develop(self.live.big, edits, trust=self.live.trust)
        if lin is None:
            lin = self.all_in_focus_linear(
                progress=(lambda p: progress(0.3 * p)) if progress else None)
        if up == HQ and self._is_one_photo():
            hq = self._direct(View(), self.dff[0], lin,
                              (lambda p: progress(0.3 + 0.7 * p)) if progress else None)
            if hq is not None:
                return self.develop(hq[0], edits, trust=hq[1])
        img = self.develop(lin, edits)
        if up > 1:
            from .upscale import lanczos
            img = lanczos(img, up)
        return img

    def _is_one_photo(self):
        """True for one decoded photo: its sensor pixels are there to work from."""
        return getattr(self, "members", None) is None

    # -- focus tools ---------------------------------------------------
    def focus_at(self, y, x, win=None, steps=33):
        """Slope that makes the neighbourhood of (y, x) (1x pixel coords) sharpest.

        On smooth spots, such as a cheek, the sharpest thing nearby can be the plants
        behind it. Where the views clearly agree on another focus right there, that wins.
        Where nothing was measured, such as a blank wall, the AI's depth map helps, if the
        user chose it and it is ready."""
        there, sure = self._focus_there(y, x, win)
        if not sure:
            guided = self._guided_focus(y, x)
            if guided is not None:
                return guided
        slope = self.focus_search(y, x, win, steps)[0]
        return there if sure and abs(there - slope) > 0.25 else slope

    def _guided_focus(self, y, x, r=3):
        """Focus at a spot by the chosen AI map, or None: not chosen, not ready, or measured there."""
        guide = self.guide                      # may be made in another thread meanwhile
        if not self.ai_depth or guide is None:
            return None
        y, x = int(np.clip(y, 0, self.H - 1)), int(np.clip(x, 0, self.W - 1))
        at = slice(max(0, y - r), y + r + 1), slice(max(0, x - r), x + r + 1)
        focus, sure = guide
        return float(np.median(focus[at])) if sure[at].mean() < 0.5 else None

    def _focus_there(self, y, x, win=None):
        """(focus at the spot by quick_map, whether that is clear)."""
        slope, conf = self.quick_map()
        ky, kx = self.H / slope.shape[0], self.W / slope.shape[1]
        r = (win or max(12, self.H // 14)) / 3
        yy, xx = np.mgrid[0:slope.shape[0], 0:slope.shape[1]]
        near = np.exp(-(((yy + 0.5) * ky - y) ** 2 + ((xx + 0.5) * kx - x) ** 2) / (2 * r * r))
        w = near * conf
        at = np.linspace(*SLOPE_RANGE, 25)
        layer = [w * np.clip(1.5 - np.abs(slope - s) / 0.25, 0, 1) for s in at]
        share = [float(v.sum()) for v in layer]
        k = int(np.argmax(share))
        total = float(w.sum())
        sure = total > SPOT_SURE * float(near.sum()) and share[k] > 0.6 * total
        return float((layer[k] * slope).sum() / max(share[k], 1e-9)), sure

    def focus_search(self, y, x, win=None, steps=33):
        """focus_at's (slope, sharpness there) over SLOPE_RANGE."""
        win = win or max(12, self.H // 14)
        pad = int(np.ceil(abs(SLOPE_RANGE[1]) * self.c)) + 2
        y0, y1 = int(max(0, y - win - pad)), int(min(self.H, y + win + pad))
        x0, x1 = int(max(0, x - win - pad)), int(min(self.W, x + win + pad))
        crop = self.R[:, :, y0:y1, x0:x1].mean(-1)
        cy, cx = int(y - y0), int(x - x0)
        slopes = np.linspace(*SLOPE_RANGE, steps)
        scores = []
        for s in slopes:
            acc = np.zeros(crop.shape[2:], np.float32)
            for a in range(self.S):
                for b in range(self.S):
                    if np.hypot(a - self.c, b - self.c) <= self.c + 0.5:
                        acc += shift_even(crop[a, b], s * (a - self.c),
                                              s * (b - self.c))
            # Smooth before measuring: a fractional shift blurs the views a little and
            # a zero shift doesn't, so raw detail makes slope 0 look sharpest
            # everywhere (seen on macro shots: 0.00 at every point).
            sh = _sharpness(_blur(acc, 3, 2))
            scores.append(sh[max(0, cy - win):cy + win, max(0, cx - win):cx + win].mean())
        scores = np.array(scores)
        k = int(np.argmax(scores))
        if 0 < k < len(slopes) - 1:
            c0, c1, c2 = scores[k - 1:k + 2]
            den = c0 - 2 * c1 + c2
            d = 0.5 * (c0 - c2) / den if abs(den) > 1e-12 else 0.0
            return float(slopes[k] + np.clip(d, -1, 1) * (slopes[1] - slopes[0])), float(scores[k])
        return float(slopes[k]), float(scores[k])

    def autofocus(self, steps=25):
        """Default focus for a photo: a clear near subject if there is one
        (near_subject), else the slope whose open-aperture render has the most
        centre-weighted detail. Measured on a lightly smoothed luma so sensor
        noise doesn't count as detail. (Slope 0 is often wrong: on real F01
        captures the best plane was at -0.5..0 depending on the shot.)"""
        wgt = _centred(self.H, self.W)
        lo, hi = self.slope_range
        steps = int(round(steps * (hi - lo) / (SLOPE_RANGE[1] - SLOPE_RANGE[0])))
        slopes = np.linspace(lo, hi, steps)
        single = getattr(self, "members", None) is None
        if single:          # grey from the start: a third of the work
            w = self._view_weights(View(aperture=99.0))
            views = [(a - self.c, b - self.c, w[a, b] / w.sum(), self.R[a, b].mean(-1))
                     for a in range(self.S) for b in range(self.S) if w[a, b] > 0]

        def detail_at(s):
            if single:
                g = sum(k * shift_even(v, s * da, s * db) for da, db, k, v in views)
            else:
                g = self.render_linear(View(slope=float(s), aperture=99.0), even=True).mean(-1)
            # see focus_search: one box pass still favours slope 0
            return _sharpness(_blur(g, 3, 2))
        with ThreadPoolExecutor(4) as pool:
            detail = list(pool.map(detail_at, slopes))
        best = _peak(slopes, [float((d * wgt).sum() / wgt.sum()) for d in detail])
        near = self.near_subject(best) if single else None
        return best if near is None else near

    def quick_map(self):
        """focus_map at half size (four times faster, and surer on smooth surfaces):
        (slope, confidence), kept for the next question."""
        if self._quick is None:
            self._quick = self._half_size_map(SLOPE_RANGE[1])
        return self._quick

    def _half_size_map(self, nearest):
        R = self.R.mean(-1)
        R = R[:, :, :self.H // 2 * 2, :self.W // 2 * 2]
        R = (R[:, :, ::2, ::2] + R[:, :, 1::2, ::2] + R[:, :, ::2, 1::2] + R[:, :, 1::2, 1::2]) / 4
        slope, conf = focus_map(R[..., None], _eighths(nearest) / 2)
        return slope * 2, conf

    def near_subject(self, than):
        """Focus of a clear subject well in front of `than`, or None.

        Detail alone favours textured surroundings: plants behind a face, a kitchen
        behind a toy. So this counts how much of the picture lies at each depth, however
        faint its detail. A subject has a fair share of it and empty depth behind it;
        a floor or table running towards the camera has no such gap. What is nearer than
        the range reaches can't be made sharp and doesn't count, unless only just."""
        slope, conf = self.quick_map()
        w = conf * _centred(*slope.shape)
        end = nearest = SLOPE_RANGE[1]
        stuck = slope >= end - 0.06             # at the end of the range or anywhere beyond
        reach = ~stuck
        if (w * stuck).sum() > NEAR_STUCK * w.sum():
            nearest = NEARER
            slope, conf = self._half_size_map(nearest)
            w = conf * _centred(*slope.shape)
            reach = slope < end + NEAR_BLUR
        at = _eighths(nearest)
        layer = [w * np.clip(1.5 - np.abs(slope - s) / 0.25, 0, 1) for s in at]
        share = np.array([v.sum() for v in layer])
        sharp = np.array([(v * reach).sum() for v in layer])
        k0 = int(np.abs(at - than).argmin())
        for k in range(len(at) - 2, k0, -1):
            if (at[k] - than >= NEAR_GAP and sharp[k] >= max(sharp[k - 1], sharp[k + 1])
                    and sharp[k] > NEAR_SHARE * share.max()
                    and share[k0:k].min() < 0.5 * sharp[k]):
                v = layer[k] * reach
                return min(float((v * slope).sum() / v.sum()), end)
        return None

    def focal_stack(self, n=12, aperture=99.0, progress=None, span=None):
        slopes = np.linspace(*(span or self.slope_range), n)
        frames = []
        for i, s in enumerate(slopes):
            frames.append(self.render_linear(View(slope=float(s), aperture=aperture)))
            if progress:
                progress((i + 1) / n)
        self.stack = (slopes, np.stack(frames))
        return self.stack

    def all_in_focus_linear(self, n=17, progress=None):
        single = getattr(self, "members", None) is None
        part = (lambda a, b: (lambda p: progress(a + (b - a) * p)) if progress else None)
        if single:
            slope, conf = self._focus_map(part(0, 0.6))
            self.dff = (slope, 1.0 + conf)
        lo, hi = self.map_range if single else self.slope_range       # same density over a wider range
        n = max(n, int(round(n * (hi - lo) / (SLOPE_RANGE[1] - SLOPE_RANGE[0]))))
        slopes, frames = self.focal_stack(n, progress=part(0.6 if single else 0, 1), span=(lo, hi))
        if single:
            at = np.interp(slope, slopes, np.arange(n))
            k = np.clip(at.astype(int), 0, n - 2)[None, ..., None]
            t = (at[..., None] - k[0]).astype(np.float32)
            return (np.take_along_axis(frames, k, 0)[0] * (1 - t)
                    + np.take_along_axis(frames, k + 1, 0)[0] * t)
        out, idx, w = fuse_focal_stack(frames)
        # dff confidence keeps the old "ratio" form: depth_map uses clip(c - 1, 0, 1)
        self.dff = (np.interp(idx, np.arange(len(slopes)), slopes).astype(np.float32), 1.0 + w)
        return out

    def _focus_map(self, progress=None):
        lo, hi = span = self.slope_range
        slope, conf = focus_map(self.R, np.linspace(lo, hi, 25), progress=progress)
        # behind a close-up, things can lie far beyond the range. Rare, so only then look there
        if lo > FAR and np.mean((slope < lo + 0.05) & (conf > 0.3)) > FAR_SHARE:
            span = (FAR, hi)
            n = int(round(24 * (hi - FAR) / (hi - lo))) + 1
            slope, conf = focus_map(self.R, np.linspace(FAR, hi, n), progress=progress)
        self.map_range = span               # only now: a render in another thread may be using it
        return slope, conf

    def depth_map(self, guess=None, progress=None, force=False):
        """Relative depth (larger = nearer), plus how sure it is (0..1).

        Only what the views measured (for a focus merge: depth from focus over its focal
        stack, and disparity where that is confident), cleaned up by extralytro.depthvote:
        the photo only says which neighbours belong together. `guess`: a picture-to-depth
        model (DepthAnything) to use instead; it makes smooth, complete shapes by looking at
        the picture, and the measured depth only sets its scale. None = as `ai_depth` says;
        if that is changed while this runs, the result is returned but not kept.
        """
        if self.depth is not None and not force:
            return self.depth
        chosen = self.ai_depth if guess is None else None
        if chosen:
            guess = _auto_mono()
        aif = self.all_in_focus_linear(progress=(lambda p: progress(0.6 * p)) if progress else None)
        dff, dconf = self.dff
        c = np.clip(dconf - 1, 0, 1)
        clear = None
        d_lf = dff           # a nearer point comes into focus at a higher slope (== -disparity)
        if getattr(self, "members", None) is not None:       # focus merge: sharpness only so far
            disp, conf = lfdepth.disparity_subpixel(self.R, slopes=np.linspace(*SLOPE_RANGE, 17))
            d_lf = np.where(conf > 0.35, -disp, d_lf)
            c = np.clip(np.maximum(conf, c), 0, 1)
        else:
            s = self.samples()
            clear = 1 if s is None or s.clip is None else depthvote.unclipped(s)
            c = c * depthvote.inside(d_lf, self.c) * clear
        if progress:
            progress(0.7)
        photo = self.develop(aif)
        d_lf, c = depthvote.clean(d_lf, c, photo)
        poor, guide = False, None
        if clear is not None:           # measure again from each side, and compare
            lo, hi = self.map_range
            slopes = np.linspace(lo, hi, int(round(24 * (hi - lo) / (SLOPE_RANGE[1] - SLOPE_RANGE[0]))) + 1)

            alike = depthvote.guides(depthvote.halve(photo), shrink=2)

            def tidy(m, mc):
                mc = mc * depthvote.inside(m, self.c) * clear
                return depthvote.clean(depthvote.halve(m), depthvote.halve(mc), alike)[0]
            maps = []
            with ThreadPoolExecutor(2) as pool:
                for use in depthvote.sides(self.S):         # one by one: each uses several threads
                    maps.append(pool.submit(tidy, *focus_map(self.R, slopes, use=use)))
                    if progress:
                        progress(0.7 + 0.07 * len(maps))
                maps = [m.result() for m in maps]
            c, share = depthvote.doubt(d_lf, c, maps)
            poor = share >= depthvote.POOR
        source = "measured by the light field"
        if guess is not None:
            m = guess.predict(_color.to8(photo))
            fused, (a, _b) = lfdepth.fuse_metric(m, d_lf, c, conf_thresh=0.4)
            r = np.corrcoef(m.ravel(), d_lf.ravel())[0, 1]
            # Only trust the light-field scale when it agrees with the AI ordering;
            # on far/flat scenes the F01 baseline gives noise and the fit can flip.
            if a > 0 and np.isfinite(r) and r > 0.2:
                if r > GUIDE_AGREES and self._is_one_photo():
                    guide = np.clip(lfdepth.anchor(fused, d_lf, c), *self.slope_range), c
                d_lf, source = fused, "AI guess, on the light field's scale"
            else:
                d_lf = (m - m.min()) / max(float(np.ptp(m)), 1e-9)
                source = "AI guess only: too little measured here"
            c = np.full_like(c, 0.5)                # a guess, however neat
        depth = (d_lf.astype(np.float32), c.astype(np.float32))
        if chosen is None or chosen == self.ai_depth:
            self.depth_poor, self.depth_source, self.guide = poor, source, guide
            self.depth = depth
        if progress:
            progress(1.0)
        return depth


def _resize_ref(ref, shape):
    from PIL import Image
    if ref.shape[:2] == shape[:2]:
        return ref
    return np.asarray(Image.fromarray(ref).resize((shape[1], shape[0]), Image.LANCZOS))


_MONO = []


def forget_mono():
    """Look for the AI packages again next time (they can be added while running)."""
    _MONO.clear()


def _auto_mono():
    """Depth Anything v2 (small) if torch/transformers are installed, else None."""
    if not _MONO:
        try:
            import torch  # noqa: F401
            import transformers  # noqa: F401
            from extralytro.monodepth import DepthAnythingV2
            _MONO.append(DepthAnythingV2("small"))
        except Exception:          # noqa: BLE001
            _MONO.append(None)
    return _MONO[0]


# ---------------------------------------------------------------------------
# loading / caching

def load(raw_path, txt_path=None, cache_dir=None, cache_name="lightfield.npz",
         _plain=False) -> LightField:
    """Decode a capture (cached as a compact .npz next to the library item).
    A merged focus bracket (a <stem>.FOCUS.json beside the RAW) loads all its
    frames as one studio.focusmerge.FocusMergeLightField."""
    if not _plain:
        from . import focusmerge
        side = focusmerge.sidecar_for(raw_path)
        if side:
            return focusmerge.load(side, cache_dir)
    cache = os.path.join(cache_dir, cache_name) if cache_dir else None
    if cache_dir and os.path.isdir(cache_dir):      # AI upscales of versions before 0.5, 60-250 MB each
        _remove(cache_dir, lambda name: name.startswith("enhanced_x") and name.endswith(".npy"))
    views = os.path.join(cache_dir, cache_name.replace("lightfield", "views")) if cache_dir else None
    from extralytro import darkframe
    dark = None if pipeline.is_hdr(raw_path) else darkframe.path_for(raw_path)
    master = None if pipeline.is_hdr(raw_path) else pipeline.auto_master(
        txt_path or pipeline.find_txt(raw_path))
    newest = max([os.path.getmtime(raw_path)] + [os.path.getmtime(p) for p in (dark, master) if p])
    if cache and os.path.exists(cache) and os.path.getmtime(cache) >= newest:
        try:
            if views and os.path.exists(views) and os.path.getmtime(views) < os.path.getmtime(cache):
                os.remove(views)           # from an older decode
            lf = _load_cache(cache, raw_path, txt_path, views)
            lf.source, lf.cache_dir = (raw_path, txt_path), cache_dir
            return lf
        except Exception:          # noqa: BLE001 - stale/corrupt/old cache: rebuild
            pass
    cap = pipeline.load_light_field(raw_path, txt_path=txt_path)
    cap.L = despeckle_views(cap.L)     # once, here; the cache keeps the result
    if cache:
        os.makedirs(cache_dir, exist_ok=True)
        _drop_derived(cache_dir)   # no longer matches
        g = cap.grid
        np.savez(cache, L=cap.L.astype(np.float16),
                 grid=np.array([g.pitch, g.oy, g.ox, g.ny, g.nx, g.samples,
                                g.rotation, float(g.hexgrid), g.row_pitch or 0.0]),
                 version=np.array(pipeline.DECODE_VERSION), hot=np.array(cap.hot),
                 despeckled=np.array(1), dark=np.array(json.dumps(cap.dark) if cap.dark else ""))
        if os.path.exists(views):
            os.remove(views)
    lf = LightField(cap, views_cache=views, despeckled=True)
    lf.source, lf.cache_dir = (raw_path, txt_path), cache_dir
    return lf


def _drop_derived(cache_dir):
    """Remove what was computed from a previous decode."""
    from .live import FILE
    _remove(cache_dir, lambda name: name == FILE)


def _remove(cache_dir, which):
    for name in os.listdir(cache_dir):
        if which(name):
            try:
                os.remove(os.path.join(cache_dir, name))
            except OSError:
                pass


def _load_cache(cache, raw_path, txt_path, views=None):
    from extralytro import lfp_meta
    from extralytro.decode import GridSpec
    z = np.load(cache)
    if "version" not in z.files or int(z["version"]) != pipeline.DECODE_VERSION:
        raise ValueError("light-field cache from an older decoder")
    txt = txt_path or pipeline.find_txt(raw_path)
    if not pipeline.is_hdr(raw_path):
        hot = pipeline.auto_hot_pixels(txt)
        if int(z["hot"]) != (0 if hot is None else len(hot)):
            raise ValueError("decoded with a different hot-pixel map")   # e.g. map fetched since
        from extralytro import darkframe
        had = str(z["dark"]) if "dark" in z.files else ""
        if bool(had) != bool(darkframe.path_for(raw_path)):
            raise ValueError("dark frame added or removed since decoding")
        master = pipeline.auto_master(txt)
        used = (json.loads(had) if had else {}).get("master")
        if used != (os.path.basename(master) if master else None):
            raise ValueError("master dark added or removed since decoding")
    p = z["grid"]
    grid = GridSpec(pitch=p[0], oy=p[1], ox=p[2], ny=int(p[3]), nx=int(p[4]),
                    samples=int(p[5]), rotation=p[6], hexgrid=bool(p[7]),
                    row_pitch=(p[8] or None))
    calib = lfp_meta.parse(txt)
    cc = lfp_meta.parse_color(txt)
    L = z["L"].astype(np.float32)
    hot_n = int(z["hot"]) if "hot" in z.files else 0
    dark_info = json.loads(str(z["dark"])) if "dark" in z.files and str(z["dark"]) else None
    if "despeckled" not in z.files:        # cache from before 2026-12-07: convert once
        data = {k: z[k] for k in z.files}
        z.close()
        L = despeckle_views(L)
        data.update(L=L.astype(np.float16), despeckled=np.array(1))
        st = os.stat(cache)
        tmp = cache + ".tmp.npz"
        np.savez(tmp, **data)
        os.replace(tmp, cache)
        os.utime(cache, (st.st_atime, st.st_mtime))   # same decode: views cache stays valid
    cap = pipeline.Capture(L=L, grid=grid, calib=calib, color=cc,
                           hdr=pipeline.is_hdr(raw_path), hot=hot_n, dark=dark_info)
    return LightField(cap, views_cache=views, despeckled=True)
