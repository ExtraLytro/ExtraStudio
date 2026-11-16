"""Apply the camera's own colour pipeline (from the per-capture metadata).

The raw is sensor-linear; the camera's JPG looks good because it applies black
subtraction, white balance, an RGB->sRGB colour matrix and a gamma curve. Using
those same parameters (parsed by lfp_meta.parse_color) makes our decode match the
JPG's tone and colour instead of the flat, grey-world look.

    cc = lfp_meta.parse_color(txt)
    lin = color.linearize(bayer, cc)      # black-subtract + normalise (pre-demosaic)
    rgb = decode.demosaic(lin, 'bggr')    # demosaic the linear frame
    out = color.develop(rgb, cc)          # WB -> CCM -> auto-exposure -> gamma -> 8-bit-ish
"""
from __future__ import annotations
import numpy as np


def linearize(bayer: np.ndarray, cc) -> np.ndarray:
    """Black-subtract and normalise a raw Bayer frame to ~[0,1] (pre-demosaic)."""
    return np.clip((bayer.astype(np.float32) - cc.black) / (cc.white - cc.black),
                   0, None)


def _wb_ccm(rgb_linear: np.ndarray, cc) -> np.ndarray:
    c = np.asarray(rgb_linear, dtype=np.float64).copy()
    r, g, b = cc.wb
    c[..., 0] *= r
    c[..., 1] *= g
    c[..., 2] *= b
    ccm = np.asarray(cc.ccm, dtype=np.float64).reshape(3, 3)
    return np.clip(c @ ccm.T, 0, None)             # RGB -> sRGB (still linear)


def exposure_for(rgb_linear: np.ndarray, cc, target_pct: float = 99.0,
                 target_level: float = 0.9) -> float:
    """Auto-exposure gain so target_pct percentile of luma maps to target_level.

    Compute once on the centre view and reuse across a refocus stack so the
    frames share one exposure (no flicker).
    """
    c = _wb_ccm(rgb_linear, cc)
    luma = c @ np.array([0.2126, 0.7152, 0.0722])
    return target_level / max(float(np.percentile(luma, target_pct)), 1e-6)


def develop(rgb_linear: np.ndarray, cc, exposure: float | None = None,
            target_pct: float = 99.0, target_level: float = 0.9) -> np.ndarray:
    """WB -> colour matrix -> exposure -> gamma. Returns float RGB in [0,1].

    `exposure` multiplies the linear signal before gamma; if None it is chosen so
    the `target_pct` percentile of luma maps to `target_level` (auto-exposure).
    """
    c = _wb_ccm(rgb_linear, cc)
    if exposure is None:
        luma = c @ np.array([0.2126, 0.7152, 0.0722])
        exposure = target_level / max(float(np.percentile(luma, target_pct)), 1e-6)
    c = np.clip(c * exposure, 0, 1)
    return (c ** cc.gamma).astype(np.float32)


def denoise_chroma(rgb: np.ndarray, k: int = 5) -> np.ndarray:
    """Blur the colour (chroma) but keep luma detail — kills the colour speckle
    from a single noisy angular view without softening edges. Opponent-space: a
    box blur of (rgb - luma) added back to luma.
    """
    a = np.asarray(rgb, dtype=np.float64)
    if a.ndim != 3:
        return rgb
    luma = a @ np.array([0.2126, 0.7152, 0.0722])
    chroma = a - luma[..., None]
    pad = k // 2
    cs = np.cumsum(np.cumsum(np.pad(chroma, ((pad, pad), (pad, pad), (0, 0)),
                                    mode="reflect"), 0), 1)
    cs = np.pad(cs, ((1, 0), (1, 0), (0, 0)))
    H, W = a.shape[:2]
    blur = (cs[k:k + H, k:k + W] - cs[:H, k:k + W]
            - cs[k:k + H, :W] + cs[:H, :W]) / (k * k)
    return np.clip(luma[..., None] + blur, 0, 1).astype(np.float32)


def _boxblur3(a, k):
    pad = k // 2
    ap = np.pad(a, ((pad, pad), (pad, pad), (0, 0)), mode="reflect")
    cs = np.cumsum(np.cumsum(ap, 0), 1)
    cs = np.pad(cs, ((1, 0), (1, 0), (0, 0)))
    H, W = a.shape[:2]
    return (cs[k:k + H, k:k + W] - cs[:H, k:k + W]
            - cs[k:k + H, :W] + cs[:H, :W]) / (k * k)


def unsharp_mask(rgb: np.ndarray, amount: float = 1.0, radius: int = 5) -> np.ndarray:
    """Sharpen by adding back the high-pass. Recovers detail a soft decode loses."""
    a = np.asarray(rgb, dtype=np.float64)
    if a.ndim != 3:
        a = a[..., None]
    out = np.clip(a + amount * (a - _boxblur3(a, radius)), 0, 1)
    return out[..., 0] if rgb.ndim == 2 else out.astype(np.float32)


def match_reference(rgb: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Per-channel mean/std colour transfer to a reference image (e.g. the camera
    JPG). Use when a reference render is available as the colour baseline."""
    a = np.asarray(rgb, dtype=np.float64).copy()
    r = np.asarray(ref, dtype=np.float64)
    if r.max() > 1.5:
        r = r / 255.0
    for ch in range(3):
        s = a[..., ch]
        d = r[..., ch]
        a[..., ch] = (s - s.mean()) / (s.std() + 1e-6) * d.std() + d.mean()
    return np.clip(a, 0, 1).astype(np.float32)


def to8(img01: np.ndarray) -> np.ndarray:
    return (np.clip(img01, 0, 1) * 255).astype(np.uint8)
