"""Live dark frames: the camera's own closed-shutter frame shot right after a photo.

`rfidarkframe 1` (RAM-only flag in RfiCapture, fw 1.0a208) makes every following
still capture power the lens driver off, so the mechanical shutter stays shut
for a normal-length exposure, and tags the .TXT with darkFrame: true. It stays
set until `rfidarkframe 0`. Verified on the F01 2026-12-07: frames come out
dark with the lens uncovered (scene correlation 0.03), the factory hot pixels
show up, the lens position is unchanged and C:\\T2CALIB\\HOTPIXEL.RAW is not
touched.

What a dark frame is good for, measured on that camera:

* The black level is not the metadata's fixed 168. It moves with exposure,
  gain and temperature and differs per colour channel: 162..166 at 1/2 s ISO
  400, 125..142 at 2 s ISO 3200, 192..207 in the factory frame (1/4 s ISO 793),
  with a smooth top-to-bottom gradient of up to 12 levels (rows read later
  collect more dark current). Decoding with 168 then crushes or lifts the
  shadows and tints them. `level_map` takes a smoothed per-channel map of the
  dark frame; it is subtracted without adding noise.
* Per-pixel subtraction is NOT done: one frame's random noise (std 26 at 1/16 s
  ISO 3200, 42 at 2 s) is larger than the fixed pattern it would remove (17,
  36), so it made shadows noisier (31.4 vs 31.0 and 58.8 vs 52.3) in tests.
* Long exposures grow extra hot pixels beyond the factory map; `hot_pixels`
  finds them in the dark frame and decode repairs them with the factory ones.
"""
from __future__ import annotations

import os

import numpy as np

SUFFIX = ".DARK"          # <stem>.DARK.RAW / <stem>.DARK.TXT beside the photo
BLOCK = 128               # smoothing block, in pixels of one Bayer channel
HOT_SIGMA = 8.0           # live hot pixel: excess over neighbours > 8 robust sigmas
HOT_FLOOR = 60.0          # ... and at least this many levels
MATCH = 0.02              # exposure must match within 2 %


def path_for(raw_path):
    """The dark frame stored beside a photo's RAW, or None."""
    p = os.path.splitext(raw_path)[0] + SUFFIX + ".RAW"
    return p if os.path.exists(p) else None


def is_dark_txt(txt_path) -> bool:
    """True if the .TXT says the capture is a dark frame (rfidarkframe)."""
    try:
        raw = open(txt_path, "rb").read()
    except OSError:
        return False
    import re
    m = re.search(rb'"darkFrame"\s*:\s*(true|false)', raw)
    return bool(m and m.group(1) == b"true")


def exposure_matches(photo_info: dict, dark_info: dict) -> bool:
    """Same shutter time and ISO (lfp_meta.capture_info dicts)."""
    try:
        s0, s1 = float(photo_info["shutter_s"]), float(dark_info["shutter_s"])
        i0, i1 = float(photo_info["iso"]), float(dark_info["iso"])
    except (KeyError, TypeError, ValueError):
        return False
    return abs(s0 - s1) <= MATCH * s0 and abs(i0 - i1) <= MATCH * i0


def _channel_map(ch: np.ndarray, block: int) -> np.ndarray:
    """Block medians of one Bayer channel, bilinearly upsampled to its size."""
    h, w = ch.shape
    ny, nx = max(1, h // block), max(1, w // block)
    ys = np.linspace(0, h, ny + 1).astype(int)
    xs = np.linspace(0, w, nx + 1).astype(int)
    med = np.empty((ny, nx), np.float32)
    for i in range(ny):
        for j in range(nx):
            med[i, j] = np.median(ch[ys[i]:ys[i + 1], xs[j]:xs[j + 1]])
    cy = (ys[:-1] + ys[1:] - 1) / 2.0           # block centres
    cx = (xs[:-1] + xs[1:] - 1) / 2.0
    yi = np.clip(np.interp(np.arange(h), cy, np.arange(ny)), 0, ny - 1)
    xi = np.clip(np.interp(np.arange(w), cx, np.arange(nx)), 0, nx - 1)
    y0 = np.minimum(yi.astype(int), ny - 2) if ny > 1 else np.zeros(h, int)
    x0 = np.minimum(xi.astype(int), nx - 2) if nx > 1 else np.zeros(w, int)
    fy = (yi - y0)[:, None] if ny > 1 else np.zeros((h, 1))
    fx = (xi - x0)[None, :] if nx > 1 else np.zeros((1, w))
    y1 = np.minimum(y0 + 1, ny - 1)
    x1 = np.minimum(x0 + 1, nx - 1)
    a = med[y0][:, x0]
    b = med[y0][:, x1]
    c = med[y1][:, x0]
    d = med[y1][:, x1]
    return ((a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy).astype(np.float32)


def level_map(dark: np.ndarray, block: int = BLOCK) -> np.ndarray:
    """Smoothed dark level for every sensor pixel, per Bayer channel (float32).

    Block medians ignore hot pixels and random noise; what is left is each
    channel's black level and its slow shading across the frame."""
    dark = np.asarray(dark, np.float32)
    out = np.empty_like(dark)
    for i in (0, 1):
        for j in (0, 1):
            out[i::2, j::2] = _channel_map(dark[i::2, j::2], block)
    return out


def hot_pixels(dark: np.ndarray, level: np.ndarray | None = None,
               sigma: float = HOT_SIGMA, floor: float = HOT_FLOOR) -> np.ndarray:
    """Flat indices of pixels that stand out in this dark frame (uint32).

    A pixel counts if it exceeds the median of its 8 same-colour neighbours by
    more than `sigma` robust standard deviations (and by `floor` levels)."""
    from .hotpixel import neighbour_excess
    dark = np.asarray(dark, np.float32)
    ex = neighbour_excess(dark)
    sub = ex[::4, ::4]
    s = 1.4826 * float(np.median(np.abs(sub - np.median(sub))))
    thr = max(sigma * s, floor)
    return np.flatnonzero(ex > thr).astype(np.uint32)


def correct(bayer: np.ndarray, level: np.ndarray, black: float) -> np.ndarray:
    """Replace the nominal black level with the measured one: the result has
    black at `black` everywhere, so the rest of decode is unchanged."""
    return np.asarray(bayer, np.float32) - level + np.float32(black)


def read_bayer(raw_path, order="msb") -> np.ndarray:
    """A camera .RAW as a (H, W) float32 Bayer frame."""
    from . import rawfmt
    need = rawfmt.WIDTH * rawfmt.HEIGHT * 3 // 2
    with open(raw_path, "rb") as f:
        data = f.read()[:need]
    b = rawfmt.unpack12(data, order=order)[:rawfmt.WIDTH * rawfmt.HEIGHT]
    return b.reshape(rawfmt.HEIGHT, rawfmt.WIDTH).astype(np.float32)


def prepare(bayer, black, factory_hot=None, dark_path=None, order="msb"):
    """The cleanup every decoder applies to a sensor frame before anything else:
    with a dark frame, its smoothed level replaces the nominal `black` and its
    own hot pixels are repaired too; the factory hot pixels always are.
    Returns (bayer float32, info dict or None)."""
    from . import hotpixel
    bayer = np.asarray(bayer, np.float32)
    if factory_hot is not None and not len(factory_hot):
        factory_hot = None
    info = None
    repair = factory_hot
    if dark_path:
        dk = read_bayer(dark_path, order)
        level = level_map(dk)
        live = hot_pixels(dk, level)
        bayer = correct(bayer, level, black)
        extra = live if factory_hot is None else np.setdiff1d(live, factory_hot)
        info = dict(summary(level), hot=int(len(extra)), path=os.path.basename(dark_path))
        repair = extra if factory_hot is None else np.union1d(factory_hot, extra)
    if repair is not None and len(repair):
        bayer = hotpixel.repair(bayer, np.asarray(repair, np.uint32))
    return bayer, info


def summary(level: np.ndarray) -> dict:
    """Per-channel medians and the spread of the level map, for the UI/logs."""
    ch = [float(np.median(level[i::2, j::2])) for i in (0, 1) for j in (0, 1)]
    return {"channels": [round(c, 1) for c in ch],
            "min": round(float(level.min()), 1), "max": round(float(level.max()), 1)}
