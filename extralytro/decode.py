"""Decode a Lytro lenslet frame into sub-aperture views, then refocus.

Pipeline:
    raw 12-bit lenslet image
      -> demosaic (GRBG)                       -> RGB lenslet image
      -> slice on the microlens grid           -> sub-aperture views  L[S,S,Ny,Nx,3]
      -> shift-and-add across views            -> refocused image at a chosen slope

This is a deliberately simple, correct-by-construction decoder for a RECTANGULAR
microlens grid: with an integer pitch it is the exact inverse of the synthetic
light-field builder in the tests, so the whole path is verifiable offline.

Real F01 calibration is hexagonal with a sub-pixel pitch and a small rotation.
For production-grade decoding feed the camera's own white-image calibration to
PlenoptiCam or the MATLAB Light Field Toolbox; `GridSpec` below is where measured
calibration (pitch, offset, rotation, hex) plugs in once pulled off the camera.
"""
from __future__ import annotations
from dataclasses import dataclass
import numpy as np


# ---- demosaic -----------------------------------------------------------

# Bayer tile -> which colour sits at (row%2, col%2). (0,0),(0,1),(1,0),(1,1).
_BAYER = {
    "rggb": ("R", "G", "G", "B"),
    "bggr": ("B", "G", "G", "R"),
    "grbg": ("G", "R", "B", "G"),
    "gbrg": ("G", "B", "R", "G"),
}


def demosaic(bayer: np.ndarray, pattern: str = "grbg", normalize: bool = True) -> np.ndarray:
    """Bilinear demosaic of a Bayer image -> (H,W,3) float32 in ~[0,1].

    `pattern` names the colour of the top-left 2x2 tile (e.g. 'bggr' for the
    first-gen Lytro F01). Simple and fast; good enough for sub-aperture work.
    `normalize` divides by the frame maximum (~1.0 for a normal linearised RAW);
    pass False for an HDR merge, whose values above 1.0 must keep their scale.
    """
    img = bayer.astype(np.float32)
    layout = _BAYER[pattern.lower()]
    chans = {"R": np.zeros_like(img), "G": np.zeros_like(img), "B": np.zeros_like(img)}
    for idx, (dy, dx) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1))):
        chans[layout[idx]][dy::2, dx::2] = img[dy::2, dx::2]
    R, G, B = chans["R"], chans["G"], chans["B"]

    def fill(ch):
        # average of available 4-neighbours where the channel is zero
        s = np.zeros_like(ch)
        n = np.zeros_like(ch)
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            sh = np.roll(np.roll(ch, dy, 0), dx, 1)
            m = sh > 0
            s += np.where(m, sh, 0)
            n += m
        filled = np.where(ch > 0, ch, np.divide(s, np.maximum(n, 1)))
        return filled

    R, G, B = fill(R), fill(G), fill(B)
    rgb = np.stack([R, G, B], axis=-1)
    if not normalize:
        return rgb.astype(np.float32)
    mx = float(rgb.max()) or 1.0
    return (rgb / mx).astype(np.float32)


def demosaic_grbg(bayer: np.ndarray) -> np.ndarray:
    """Back-compat alias for demosaic(..., 'grbg')."""
    return demosaic(bayer, "grbg")


# ---- microlens grid -----------------------------------------------------

@dataclass
class GridSpec:
    """Microlens grid geometry.

    Rectangular by default; set hexgrid=True and/or rotation for the real F01
    array. All of pitch/oy/ox/rotation are sub-pixel floats so measured
    calibration (from the camera's white image) plugs straight in.
    """
    pitch: float             # centre spacing within a row, pixels
    oy: float                # y of microlens (0,0) centre
    ox: float                # x of microlens (0,0) centre
    ny: int                  # rows of microlenses
    nx: int                  # columns of microlenses
    samples: int             # angular samples per side (S); views = S x S
    rotation: float = 0.0    # grid rotation about (oy,ox), radians
    hexgrid: bool = False    # odd rows offset by pitch/2 (hexagonal packing)
    row_pitch: float | None = None   # row spacing; default pitch*sqrt(3)/2 (hex)


def microlens_centers(grid: GridSpec):
    """Return (cy, cx), each (ny, nx), the sub-pixel centre of every microlens."""
    i = np.arange(grid.ny)[:, None].astype(np.float64)
    j = np.arange(grid.nx)[None, :].astype(np.float64)
    rp = grid.row_pitch
    if rp is None:
        rp = grid.pitch * (np.sqrt(3) / 2) if grid.hexgrid else grid.pitch
    hoff = (grid.pitch / 2.0) if grid.hexgrid else 0.0
    x = j * grid.pitch + hoff * (i % 2)       # broadcast to (ny, nx)
    y = i * rp + 0.0 * j
    if grid.rotation:
        ct, st = np.cos(grid.rotation), np.sin(grid.rotation)
        xr = ct * x - st * y
        yr = st * x + ct * y
        x, y = xr, yr
    return grid.oy + np.broadcast_to(y, (grid.ny, grid.nx)).copy(), \
        grid.ox + np.broadcast_to(x, (grid.ny, grid.nx)).copy()


def _bilinear(img: np.ndarray, y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Bilinear sample img at float coords (edge-clamped). Keeps a channel axis."""
    H, W = img.shape[:2]
    mc = img.ndim == 3
    x0 = np.floor(x).astype(int)
    y0 = np.floor(y).astype(int)
    wx = x - x0
    wy = y - y0

    def g(yy, xx):
        return img[np.clip(yy, 0, H - 1), np.clip(xx, 0, W - 1)]

    if mc:
        wx = wx[..., None]
        wy = wy[..., None]
    v00 = g(y0, x0); v01 = g(y0, x0 + 1)
    v10 = g(y0 + 1, x0); v11 = g(y0 + 1, x0 + 1)
    top = v00 * (1 - wx) + v01 * wx
    bot = v10 * (1 - wx) + v11 * wx
    return top * (1 - wy) + bot * wy


def extract_subapertures(img: np.ndarray, grid: GridSpec) -> np.ndarray:
    """Slice an (H,W[,C]) lenslet image into views L[S,S,ny,nx[,C]].

    View (a,b) samples, from under each microlens, the angular offset (a-c, b-c)
    from the microlens centre (c = S//2), in sensor axes. Uses sub-pixel bilinear
    sampling, so hexagonal/rotated grids with non-integer pitch work; for a
    rectangular integer grid it reduces to exact nearest sampling.
    """
    S = grid.samples
    c = S // 2
    multichannel = img.ndim == 3
    work = (img if multichannel else img[:, :, None]).astype(np.float64)
    cy, cx = microlens_centers(grid)
    C = work.shape[2]
    out = np.zeros((S, S, grid.ny, grid.nx, C), dtype=np.float64)
    for a in range(S):
        for b in range(S):
            out[a, b] = _bilinear(work, cy + (a - c), cx + (b - c))
    out = out.astype(img.dtype if img.dtype.kind == "f" else np.float32)
    return out if multichannel else out[..., 0]


def center_view(L: np.ndarray) -> np.ndarray:
    S = L.shape[0]
    return L[S // 2, S // 2]


def refocus(L: np.ndarray, slope: float) -> np.ndarray:
    """Shift-and-add refocus. slope=0 returns the mean of all views.

    Each view (a,b) is shifted by slope*(a-c, b-c) and averaged. Positive slope
    focuses nearer/farther depending on scene geometry; sweep it for a stack.
    """
    S = L.shape[0]
    c = S // 2
    multichannel = L.ndim == 5
    ny, nx = L.shape[2], L.shape[3]
    acc = np.zeros(L.shape[2:], dtype=np.float64)
    for a in range(S):
        for b in range(S):
            view = L[a, b].astype(np.float64)
            sy = slope * (a - c)
            sx = slope * (b - c)
            acc += _shift(view, sy, sx)
    return (acc / (S * S)).astype(np.float32)


def focal_stack(L: np.ndarray, slopes) -> np.ndarray:
    return np.stack([refocus(L, s) for s in slopes], axis=0)


def _shift(a: np.ndarray, sy: float, sx: float) -> np.ndarray:
    """Integer-rounded roll shift (fast; swap for bilinear if needed)."""
    iy, ix = int(round(sy)), int(round(sx))
    return np.roll(np.roll(a, iy, 0), ix, 1)
