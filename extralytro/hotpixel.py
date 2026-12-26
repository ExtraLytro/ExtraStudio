"""Hot-pixel repair from the camera's factory dark frame.

Every F01 carries a dark frame from the factory, C:\\T2CALIB\\HOTPIXEL.RAW (same
packed 12-bit layout as a capture; ISO 793, 1/4 s, ~43 C). Its brightest pixels
are hot on every shot: on the test camera the ~15k pixels standing > 600 above their
same-colour neighbours stand out in real captures too, by ~20 levels at ISO 200
and ~200 at ISO 3200 (correlation with the dark frame 0.66; measured
2026-12-07). In a light field each one lands in a single view of a single
microlens, so it shows as a coloured speck in that view and a faint dot in
refocused images.

The repair replaces those pixels with the median of their 8 same-colour
neighbours (2 px away in the Bayer mosaic) before anything else touches the
raw. It never subtracts the dark frame: dark current scales with exposure, gain
and temperature, and a scaled subtraction would add the dark frame's own noise.

A map is just the flat indices of the hot pixels (uint32, a few tens of KB),
saved per camera serial.
"""
from __future__ import annotations

import os

import numpy as np

from . import rawfmt

# a pixel is hot when it stands this far above its same-colour neighbours in
# the factory dark frame (raw levels). See the module docstring.
THRESHOLD = 600.0
MIN_LEVEL = 1000.0           # ...and is this bright in absolute terms

_OFFSETS = [(dy, dx) for dy in (-2, 0, 2) for dx in (-2, 0, 2) if dy or dx]


def load_raw(path) -> np.ndarray:
    """A packed 12-bit sensor dump (capture .RAW or HOTPIXEL.RAW) as float32."""
    need = rawfmt.WIDTH * rawfmt.HEIGHT * 3 // 2
    with open(path, "rb") as f:
        data = f.read(need)
    if len(data) < need:
        raise ValueError(f"{path}: {len(data)} bytes, expected {need}")
    a = rawfmt.unpack12(data)[:rawfmt.WIDTH * rawfmt.HEIGHT]
    return a.reshape(rawfmt.HEIGHT, rawfmt.WIDTH).astype(np.float32)


def _neighbour_median(a, rows, cols):
    h, w = a.shape
    vals = []
    for dy, dx in _OFFSETS:
        r = rows + dy
        c = cols + dx
        # mirror at the edges so the neighbour keeps the same Bayer colour
        r = np.where(r < 0, r + 4, np.where(r >= h, r - 4, r))
        c = np.where(c < 0, c + 4, np.where(c >= w, c - 4, c))
        vals.append(a[r, c])
    return np.median(np.stack(vals), axis=0)


def neighbour_excess(a) -> np.ndarray:
    """a minus the median of each pixel's 8 same-colour neighbours (whole frame)."""
    h, w = a.shape
    out = np.empty_like(a)
    for y0 in (0, 1):
        for x0 in (0, 1):
            p = a[y0::2, x0::2]
            q = np.pad(p, 1, mode="reflect")
            ph, pw = p.shape
            st = np.stack([q[1 + dy:1 + dy + ph, 1 + dx:1 + dx + pw]
                           for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx])
            out[y0::2, x0::2] = p - np.median(st, axis=0)
    return out


def map_from_dark(dark, threshold=THRESHOLD, min_level=MIN_LEVEL) -> np.ndarray:
    """Flat indices (uint32) of the hot pixels in a dark frame."""
    dark = np.asarray(dark, dtype=np.float32)
    hot = (dark > min_level) & (neighbour_excess(dark) > threshold)
    return np.flatnonzero(hot).astype(np.uint32)


def repair(bayer, hot) -> np.ndarray:
    """Copy of `bayer` with the pixels at flat indices `hot` replaced."""
    out = np.array(bayer, dtype=np.float32, copy=True)
    if hot is None or len(hot) == 0:
        return out
    hot = np.asarray(hot, dtype=np.int64)
    rows, cols = np.divmod(hot, out.shape[1])
    out[rows, cols] = _neighbour_median(bayer, rows, cols)
    return out


def save_map(path, hot):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part.npy"
    np.save(tmp, np.asarray(hot, dtype=np.uint32))
    os.replace(tmp, path)


def load_map(path):
    try:
        m = np.load(path)
    except (OSError, ValueError):
        return None
    return m.astype(np.uint32) if m.ndim == 1 else None


# -- per-camera maps ---------------------------------------------------------
# Maps live in <dir>/<serial>/hotpixels.npy. Studio registers its library's
# _calibration folder; decode looks a capture's serial up here.

DARK_PATH = r"C:\T2CALIB\HOTPIXEL.RAW"     # on the camera (a plain download)
MAP_NAME = "hotpixels.npy"
_DIRS: list = []
_CACHE: dict = {}


def register_dir(path):
    """Look for per-camera maps under `path` (first registered wins)."""
    path = os.path.abspath(path)
    if path not in _DIRS:
        _DIRS.insert(0, path)
    _CACHE.clear()


def map_path(root, serial):
    return os.path.join(root, serial, MAP_NAME)


def for_serial(serial):
    """The hot-pixel map for a camera serial, or None if there is none yet."""
    if not serial:
        return None
    if serial not in _CACHE:
        found = None
        for d in _DIRS:
            found = load_map(map_path(d, serial))
            if found is not None:
                break
        _CACHE[serial] = found
    return _CACHE[serial]


def build_map(dark_raw_path, root, serial):
    """Make and save <root>/<serial>/hotpixels.npy from a HOTPIXEL.RAW file."""
    hot = map_from_dark(load_raw(dark_raw_path))
    save_map(map_path(root, serial), hot)
    _CACHE.pop(serial, None)
    return hot
