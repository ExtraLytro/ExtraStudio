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
    """Black-subtract and normalise a raw Bayer frame to ~[0,1] (pre-demosaic).

    Noise puts dark pixels below 0 as often as above. They stay there: cut off, the
    averages made from them later come out too bright, a grey haze over dim photos."""
    return (bayer.astype(np.float32) - cc.black) / (cc.white - cc.black)


def neutralize_clipped(rgb: np.ndarray, wb, lo: float = 0.9, hi: float = 1.0) -> np.ndarray:
    """Make clipped highlights neutral instead of pink.

    `rgb` is demosaiced sensor-linear data where 1.0 is saturation. A pixel
    clipped in every channel is (1, 1, 1) on the sensor, which white balance
    turns into the WB gains themselves, and the colour matrix then into a magenta
    cast (seen on lamps and windows). From `lo` to `hi` (of the brightest
    channel) each pixel is blended toward grey at its brightest white-balanced
    level, so blown areas come out white with a smooth edge. Returned in sensor
    units again (WB divided back out), so the rest of the pipeline is unchanged.
    """
    w = np.asarray(wb, dtype=np.float32)
    t = np.clip((rgb.max(axis=-1, keepdims=True) - lo) / (hi - lo), 0, 1)
    if not t.any():
        return rgb
    bal = rgb * w
    grey = bal.max(axis=-1, keepdims=True)
    return ((bal + t * (grey - bal)) / w).astype(np.float32)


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
            target_pct: float = 99.0, target_level: float = 0.9,
            white: float | None = None) -> np.ndarray:
    """WB -> colour matrix -> exposure -> gamma. Returns float RGB in [0,1].

    `exposure` multiplies the linear signal before gamma; if None it is chosen so
    the `target_pct` percentile of luma maps to `target_level` (auto-exposure).
    `white` (HDR): the exposed luma level to fit under 1.0 with a highlight
    roll-off instead of clipping (see hdr_exposure).
    """
    c = _wb_ccm(rgb_linear, cc)
    if exposure is None:
        luma = c @ np.array([0.2126, 0.7152, 0.0722])
        exposure = target_level / max(float(np.percentile(luma, target_pct)), 1e-6)
    c = c * exposure
    if white is not None:
        c = rolloff(c, white)
    c = np.clip(c, 0, 1)
    return (c ** cc.gamma).astype(np.float32)


LUMA = np.array([0.2126, 0.7152, 0.0722])


def hdr_exposure(rgb_linear: np.ndarray, cc, white_pct: float = 99.95):
    """(exposure, white) for a merged HDR view.

    Mid-tones get the exposure the reference frame alone would get (auto
    exposure on the view with highlights clipped at the reference's white), so
    an HDR looks like the normal photo; `white` is where its brightest real
    highlights land after that exposure, for rolloff() to fit under 1.0.
    """
    exposure = exposure_for(np.minimum(rgb_linear, 1.0), cc)
    luma = _wb_ccm(rgb_linear, cc) @ LUMA
    white = float(np.percentile(luma, white_pct)) * exposure
    return exposure, max(white, 1.0)


def rolloff(c: np.ndarray, white: float, knee: float = 0.6) -> np.ndarray:
    """Compress luma above `knee` so `white` maps to 1.0, with slope 1 at the
    knee (no visible kink). Hue is kept by scaling RGB together. No-op when
    white <= 1."""
    if white <= 1.0:
        return c
    luma = c @ LUMA
    d, r = white - knee, 1.0 - knee
    a = d * r / (d - r)
    over = np.maximum(luma - knee, 0)
    new = np.where(luma > knee, knee + over / (1 + over / a), luma)
    scale = new / np.maximum(luma, 1e-9)
    return c * scale[..., None]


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
