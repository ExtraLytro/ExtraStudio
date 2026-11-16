"""Light-field effects that make the most of the plenoptic data (no model needed).

- all_in_focus: a focal stack + per-pixel sharpest-slice selection -> an extended
  depth-of-field image where near and far are both sharp, plus a depth-from-focus
  index map (coarse, but cheap and robust).
- wiggle_frames: sub-aperture views around a circle -> frames for a parallax GIF.
- anaglyph: left/right views -> a red-cyan 3D image.

All operate on a decoded light field L[S,S,ny,nx(,C)]; colour frames are returned
linear (develop them with the capture's colour pipeline before saving).
"""
from __future__ import annotations
import numpy as np

from .decode import refocus, _shift


def _luma(img):
    return img @ np.array([0.2126, 0.7152, 0.0722]) if img.ndim == 3 else img


def _boxblur(a, k=5):
    pad = k // 2
    ap = np.pad(a, pad, mode="reflect")
    cs = np.cumsum(np.cumsum(ap, 0), 1)
    cs = np.pad(cs, ((1, 0), (1, 0)))
    H, W = a.shape
    return (cs[k:k + H, k:k + W] - cs[:H, k:k + W]
            - cs[k:k + H, :W] + cs[:H, :W]) / (k * k)


def sharpness(img, k=7):
    """Local gradient energy of luma, smoothed -> a focus measure map."""
    lu = _luma(img).astype(np.float64)
    gx = np.gradient(lu, axis=1)
    gy = np.gradient(lu, axis=0)
    return _boxblur(gx * gx + gy * gy, k)


def all_in_focus(L, slopes=None, k=7):
    """Return (composite, focus_index). Composite is sharp everywhere; focus_index
    is the slope-index that won each pixel (a coarse depth-from-focus map)."""
    if slopes is None:
        slopes = np.arange(-2.0, 2.0 + 1e-9, 0.25)
    stack = [refocus(L, float(s)) for s in slopes]
    sharp = np.stack([sharpness(f, k) for f in stack], axis=0)   # (K, ny, nx)
    idx = np.argmax(sharp, axis=0)
    out = np.zeros_like(stack[0])
    for kk, f in enumerate(stack):
        m = idx == kk
        out[m] = f[m]
    return out, idx.astype(np.float32)


def wiggle_frames(L, radius=None, n=24):
    """Views sampled on a circle of the given angular radius -> parallax frames.

    Defaults to one ring in from the edge: the outermost views are dark and noisy
    and make the animation flicker. Pair with a boomerang loop (see
    scripts/effects.py) to avoid a jarring wrap.
    """
    S = L.shape[0]
    c = S // 2
    if radius is None:
        radius = max(1, c - 1)           # avoid the vignetted outer ring
    frames = []
    for t in np.linspace(0, 2 * np.pi, n, endpoint=False):
        ay = c + radius * np.sin(t)
        ax = c + radius * np.cos(t)
        frames.append(_view_bilinear(L, ay, ax))   # smooth sub-view blend
    return frames


def _view_bilinear(L, ay, ax):
    """Bilinearly blend the 4 nearest sub-aperture views at fractional (ay, ax).

    Interpolating between views (instead of snapping to the nearest) makes a
    wiggle move smoothly rather than stepping between a handful of viewpoints.
    """
    S = L.shape[0]
    a0 = int(np.floor(ay)); b0 = int(np.floor(ax))
    wy = ay - a0; wx = ax - b0

    def v(a, b):
        return L[min(max(a, 0), S - 1), min(max(b, 0), S - 1)].astype(np.float64)

    top = v(a0, b0) * (1 - wx) + v(a0, b0 + 1) * wx
    bot = v(a0 + 1, b0) * (1 - wx) + v(a0 + 1, b0 + 1) * wx
    return (top * (1 - wy) + bot * wy).astype(np.float32)


_LW = np.array([0.2126, 0.7152, 0.0722])


def lock_chroma(frames, ref=None, flatten_luma=True, luma_blur=31):
    """Stabilise a wiggle so only the parallax moves — no colour or brightness flash.

    Two sources of flashing in a sub-aperture wiggle, both removed here:
      * colour: the views have lateral chromatic differences -> edges flash
        red/green. Fix: give every frame the same (static) colour.
      * brightness: the views have different lens vignetting -> the frame pulses
        dark/light and a bright blob drifts. Fix: replace each frame's
        low-frequency brightness envelope with a common one, keeping its
        high-frequency detail (the actual parallax).
    `ref` defaults to the frame-average. Frames are float [0,1].
    """
    arr = [np.asarray(f, dtype=np.float64) for f in frames]
    if np.ndim(arr[0]) != 3:                      # grayscale
        if not flatten_luma:
            return [a.astype(np.float32) for a in arr]
        ref_l = np.mean(arr, axis=0)
        ref_low = _boxblur(ref_l, luma_blur)
        return [np.clip(ref_low + (a - _boxblur(a, luma_blur)), 0, 1).astype(np.float32)
                for a in arr]
    ref = np.mean(arr, axis=0) if ref is None else np.asarray(ref, float)
    ref_luma = ref @ _LW
    ref_chroma = ref - ref_luma[..., None]
    ref_low = _boxblur(ref_luma, luma_blur) if flatten_luma else None
    out = []
    for a in arr:
        luma = a @ _LW
        if flatten_luma:
            luma = ref_low + (luma - _boxblur(luma, luma_blur))
        out.append(np.clip(ref_chroma + luma[..., None], 0, 1).astype(np.float32))
    return out


def anaglyph(L, baseline=None):
    """Red-cyan 3D from the horizontal extreme views. Returns a colour frame.

    The light field is low-parallax, so the 3D effect is subtle; strongest on
    close-ups. Expects a colour light field.
    """
    S = L.shape[0]
    c = S // 2
    if baseline is None:
        baseline = c
    left = L[c, max(0, c - baseline)]
    right = L[c, min(S - 1, c + baseline)]
    if left.ndim != 3:
        left = np.repeat(left[..., None], 3, -1)
        right = np.repeat(right[..., None], 3, -1)
    out = np.empty_like(left)
    out[..., 0] = left[..., 0]           # red from left eye
    out[..., 1] = right[..., 1]          # green/blue from right eye
    out[..., 2] = right[..., 2]
    return out
