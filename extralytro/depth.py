"""Depth from a decoded light field, and metric fusion with a mono depth model.

Two pieces:

1. `disparity()` — angular photo-consistency. For each candidate slope we shift
   every sub-aperture view to align at that slope and measure the variance across
   views per pixel; the slope with least variance is where that pixel's rays
   agree, i.e. its disparity. This is the standard correspondence cue and is
   correct-by-construction (a point at disparity d aligns at slope -d under the
   decode.refocus shift convention, so the returned disparity is -slope).

2. `fuse_metric()` — the useful trick for this camera. A monocular depth model
   (e.g. Depth Anything v2) gives a SHARP but only relative (affine-ambiguous)
   depth. The light field gives a NOISY but geometrically real depth. We fit the
   affine map (scale, shift) that best takes the mono depth onto the light-field
   depth at high-confidence pixels, then apply it — yielding a depth that is both
   sharp and on the light field's true scale. No mono model ships here; feed its
   output in as an array (see scripts/depth.py).

Without per-unit calibration the light-field depth scale is relative; with the
camera's calibration (focal length, microlens pitch, main-lens parameters) it
becomes metric. `disparity_to_depth` is where those constants plug in.
"""
from __future__ import annotations
import numpy as np

from .decode import _shift


def _to_gray(L: np.ndarray) -> np.ndarray:
    """Collapse an (S,S,ny,nx[,C]) light field to grayscale (S,S,ny,nx) float64."""
    g = L.astype(np.float64)
    if g.ndim == 5:
        g = g[..., :3].mean(axis=-1)
    return g


def cost_volume(L: np.ndarray, slopes) -> np.ndarray:
    """Per-pixel variance across views for each slope -> (K, ny, nx)."""
    g = _to_gray(L)
    S = g.shape[0]
    c = S // 2
    ny, nx = g.shape[2], g.shape[3]
    K = len(slopes)
    cost = np.empty((K, ny, nx), dtype=np.float64)
    n = S * S
    for k, s in enumerate(slopes):
        acc = np.zeros((ny, nx))
        acc2 = np.zeros((ny, nx))
        for a in range(S):
            for b in range(S):
                v = _shift(g[a, b], s * (a - c), s * (b - c))
                acc += v
                acc2 += v * v
        mean = acc / n
        cost[k] = acc2 / n - mean * mean
    return cost


def _view_ffts(g: np.ndarray):
    """FFT each view once; returns (F[S,S,ny,nx], fy, fx) for phase-ramp shifts."""
    ny, nx = g.shape[2], g.shape[3]
    F = np.fft.fft2(g, axes=(2, 3))
    fy = np.fft.fftfreq(ny)[:, None]
    fx = np.fft.fftfreq(nx)[None, :]
    return F, fy, fx


def cost_volume_subpixel(L: np.ndarray, slopes) -> np.ndarray:
    """Angular variance per pixel for fractional slopes via Fourier shifts.

    Sub-pixel accurate (no bilinear low-pass bias), which matters for the F01's
    ~1-2 px total disparity. Slopes may be fractional. Returns (K, ny, nx).
    """
    g = _to_gray(L)
    S = g.shape[0]
    c = S // 2
    ny, nx = g.shape[2], g.shape[3]
    F, fy, fx = _view_ffts(g)
    K = len(slopes)
    n = S * S
    cost = np.empty((K, ny, nx), dtype=np.float64)
    for k, s in enumerate(slopes):
        acc = np.zeros((ny, nx))
        acc2 = np.zeros((ny, nx))
        for a in range(S):
            for b in range(S):
                sy, sx = s * (a - c), s * (b - c)
                ramp = np.exp(-2j * np.pi * (fy * sy + fx * sx))
                v = np.fft.ifft2(F[a, b] * ramp).real
                acc += v
                acc2 += v * v
        mean = acc / n
        cost[k] = acc2 / n - mean * mean
    return cost


def disparity_subpixel(L: np.ndarray, slopes=None):
    """Sub-pixel disparity + confidence via Fourier-shift cost volume.

    Parabola-refines the cost minimum for sub-step accuracy. Returns
    (disparity, confidence); disparity is -slope (decode shift convention).
    """
    if slopes is None:
        slopes = np.arange(-2.0, 2.0 + 1e-9, 0.25)
    slopes = np.asarray(slopes, dtype=np.float64)
    cost = cost_volume_subpixel(L, slopes)
    best = np.argmin(cost, axis=0)
    # parabola refinement around the discrete minimum
    kk = np.clip(best, 1, len(slopes) - 2)
    c0 = np.take_along_axis(cost, (kk - 1)[None], 0)[0]
    c1 = np.take_along_axis(cost, kk[None], 0)[0]
    c2 = np.take_along_axis(cost, (kk + 1)[None], 0)[0]
    denom = (c0 - 2 * c1 + c2)
    delta = np.where(np.abs(denom) > 1e-12, 0.5 * (c0 - c2) / denom, 0.0)
    delta = np.clip(delta, -1, 1)
    step = slopes[1] - slopes[0]
    slope_ref = slopes[kk] + delta * step
    cmin = cost.min(axis=0)
    cmax = cost.max(axis=0)
    conf = (cmax - cmin) / (cmax + 1e-9)
    return (-slope_ref).astype(np.float32), conf.astype(np.float32)


def disparity(L: np.ndarray, slopes=None):
    """Estimate a per-pixel disparity map and a [0,1] confidence map.

    `slopes` is the search range (default -4..4 step 0.5). Returned disparity is
    in the same per-view-step units; confidence is the relative depth of the cost
    minimum (how clearly one slope wins), useful for weighting the fusion.
    """
    if slopes is None:
        slopes = np.arange(-4.0, 4.0 + 1e-9, 0.5)
    slopes = np.asarray(slopes, dtype=np.float64)
    cost = cost_volume(L, slopes)
    best = np.argmin(cost, axis=0)
    disp = -slopes[best]                       # slope -> disparity
    cmin = cost.min(axis=0)
    cmax = cost.max(axis=0)
    conf = (cmax - cmin) / (cmax + 1e-9)
    return disp.astype(np.float32), conf.astype(np.float32)


def disparity_to_depth(disp: np.ndarray, focal_px: float = 1.0,
                       baseline: float = 1.0, eps: float = 1e-3) -> np.ndarray:
    """Convert disparity to depth: depth = focal_px * baseline / disparity.

    With focal_px/baseline left at 1.0 this is relative depth. Supply the
    camera's values (from calibration) to get metric depth. Near-zero/negative
    disparities are clamped so the map stays finite.
    """
    d = np.where(np.abs(disp) < eps, np.sign(disp) * eps + eps, disp)
    return (focal_px * baseline / d).astype(np.float32)


def affine_fit(src: np.ndarray, dst: np.ndarray, weights=None, huber_iters=2):
    """Weighted (optionally robust) least-squares fit of a*src + b ~= dst.

    Returns (a, b). A couple of Huber reweighting passes blunt outliers from the
    noisy light-field depth.
    """
    x = np.asarray(src, dtype=np.float64).ravel()
    y = np.asarray(dst, dtype=np.float64).ravel()
    w = (np.ones_like(x) if weights is None
         else np.asarray(weights, dtype=np.float64).ravel())
    for _ in range(max(1, huber_iters)):
        sw = np.sqrt(np.maximum(w, 0))
        A = np.stack([x * sw, sw], axis=1)
        sol, *_ = np.linalg.lstsq(A, y * sw, rcond=None)
        a, b = float(sol[0]), float(sol[1])
        resid = np.abs(a * x + b - y)
        scale = 1.4826 * np.median(resid) + 1e-9
        k = 1.345 * scale
        hub = np.where(resid <= k, 1.0, k / np.maximum(resid, 1e-9))
        w = (np.ones_like(x) if weights is None
             else np.asarray(weights, dtype=np.float64).ravel()) * hub
    return a, b


def fuse_metric(mono_depth: np.ndarray, lf_depth: np.ndarray,
                lf_conf: np.ndarray, conf_thresh: float = 0.3):
    """Rescale a sharp relative mono depth onto the light field's real scale.

    Fits the affine map from mono_depth to lf_depth over confident pixels, then
    applies it everywhere. Returns (fused_depth, (a, b)).
    """
    mono = np.asarray(mono_depth, dtype=np.float64)
    lf = np.asarray(lf_depth, dtype=np.float64)
    conf = np.asarray(lf_conf, dtype=np.float64)
    mask = conf >= conf_thresh
    if mask.sum() < 16:                         # too few; fall back to all pixels
        mask = np.ones_like(conf, dtype=bool)
    a, b = affine_fit(mono[mask], lf[mask], weights=conf[mask])
    fused = (a * mono + b).astype(np.float32)
    return fused, (a, b)


def anchor(fused: np.ndarray, lf_depth: np.ndarray, sure: np.ndarray, sizes=(121, 61, 31)):
    """A rescaled mono depth (fuse_metric), pulled to the measured distances around each
    spot: the shapes stay the model's, the distances follow the light field where it was
    sure. `sizes`: widths (px) of the neighbourhood, widest first."""
    from .depthvote import _box

    def near(a, size):                          # two passes: no hard rim
        return _box(_box(a, size // 2), size // 2)
    w = np.asarray(sure, np.float32) ** 2
    off = (lf_depth - fused) * w
    add = np.zeros_like(w)
    for size in sizes:
        have = near(w, size)
        add = add + np.clip(have / 0.1, 0, 1) * (near(off, size) / np.maximum(have, 1e-6) - add)
    return (fused + add).astype(np.float32)
