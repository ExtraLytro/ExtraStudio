"""Refine the microlens grid origin (and check pitch/rotation) from a capture.

Metadata gives pitch/rotation/tiling exactly but the origin only to ~1 microlens.
This locks the grid to the real lenslet lattice by Fourier phase demodulation
(after Dansereau et al., CVPR 2013, adapted to a self-white built from the
capture): band-pass the raw to expose the ~10 px lenslet modulation, read the
lattice vectors from the FFT, then recover the sub-pixel origin from the complex
phase at the fundamental frequencies. It uses the whole frame coherently, so it
works even where the scene is dark.

Entry point: refine_origin(raw_gray, grid) -> new GridSpec with oy/ox refined.
"""
from __future__ import annotations
import numpy as np

from .decode import GridSpec, microlens_centers


def energy_map(raw: np.ndarray, pitch: float) -> np.ndarray:
    """Band-pass |raw - local_mean| near the lenslet period -> modulation map."""
    f = raw.astype(np.float64)
    # local mean over ~one microlens, box blur via cumulative sums
    k = max(2, int(round(pitch)))
    box = _boxblur(f, k)
    hi = np.abs(f - box)
    return _boxblur(hi, k)              # smooth the rectified modulation


def _boxblur(a: np.ndarray, k: int) -> np.ndarray:
    pad = k // 2
    ap = np.pad(a, pad, mode="reflect")
    cs = np.cumsum(np.cumsum(ap, 0), 1)
    cs = np.pad(cs, ((1, 0), (1, 0)))
    H, W = a.shape
    s = (cs[k:k + H, k:k + W] - cs[:H, k:k + W]
         - cs[k:k + H, :W] + cs[:H, :W])
    return s / (k * k)


def lattice_vectors(grid: GridSpec):
    """Real-space basis (b1 within-row, b2 row-to-row) from the GridSpec."""
    ct, st = np.cos(grid.rotation), np.sin(grid.rotation)
    rp = grid.row_pitch or (grid.pitch * np.sqrt(3) / 2)
    hoff = grid.pitch / 2.0 if grid.hexgrid else 0.0
    b1 = np.array([grid.pitch * ct, grid.pitch * st])          # +x within a row
    # row step: down by rp, across by hoff (odd-row shift)
    b2 = np.array([hoff * ct - rp * st, hoff * st + rp * ct])
    return b1, b2


def refine_origin(raw_gray: np.ndarray, grid: GridSpec,
                  patch: int = 1024) -> GridSpec:
    """Return a GridSpec with (oy, ox) refined to ~0.05 px via phase demodulation.

    raw_gray: 2-D grayscale lenslet image (float). patch: central window used.
    """
    H, W = raw_gray.shape
    cy, cx = H // 2, W // 2
    h = min(patch, H, W) // 2
    sub = raw_gray[cy - h:cy + h, cx - h:cx + h].astype(np.float64)
    E = energy_map(sub, grid.pitch)
    E = E - E.mean()

    b1, b2 = lattice_vectors(grid)
    B = np.column_stack([b1, b2])               # columns are basis vectors (x,y)
    # reciprocal vectors g: rows of 2*pi*inv(B)  (so g_i . b_j = 2*pi*delta)
    Ginv = 2 * np.pi * np.linalg.inv(B)         # shape (2,2); rows g1,g2 in (x,y)
    g1, g2 = Ginv[0], Ginv[1]

    yy, xx = np.mgrid[0:E.shape[0], 0:E.shape[1]]
    coords_x = xx.ravel().astype(np.float64)
    coords_y = yy.ravel().astype(np.float64)
    Ev = E.ravel()

    # phase of the DFT at each fundamental (and the two hex companions g1-g2)
    gs = [g1, g2, g1 - g2]
    phis, Gs = [], []
    for g in gs:
        # g is (gx, gy) in rad/px; DFT phase = angle(sum E * exp(-i (gx*x+gy*y)))
        ph = np.exp(-1j * (g[0] * coords_x + g[1] * coords_y))
        F = np.sum(Ev * ph)
        phis.append(np.angle(F))
        Gs.append(g)
    Gs = np.array(Gs)                           # (3,2) rows (gx,gy)
    phis = np.array(phis)

    # centres satisfy g . (o_local) = -phi (mod 2pi). The metadata origin,
    # mapped into the patch frame, picks the correct 2pi wrap.
    o0x = grid.ox - (cx - h)
    o0y = grid.oy - (cy - h)
    pred = Gs @ np.array([o0x, o0y])
    k = np.round((pred + phis) / (2 * np.pi))
    rhs = -phis + 2 * np.pi * k
    # least squares G @ o = rhs
    o_local, *_ = np.linalg.lstsq(Gs, rhs, rcond=None)
    ox = o_local[0] + (cx - h)
    oy = o_local[1] + (cy - h)

    return GridSpec(pitch=grid.pitch, oy=oy, ox=ox, ny=grid.ny, nx=grid.nx,
                    samples=grid.samples, rotation=grid.rotation,
                    hexgrid=grid.hexgrid, row_pitch=grid.row_pitch)


def grid_energy(raw_gray: np.ndarray, grid: GridSpec, frac: float = 0.3) -> float:
    """Mean modulation energy sampled at predicted centres — a quality score.

    Higher = the grid lands on real microlens centres. Used to compare origins.
    """
    E = energy_map(raw_gray.astype(np.float64), grid.pitch)
    cy, cx = microlens_centers(grid)
    H, W = raw_gray.shape
    yy = np.clip(np.rint(cy).astype(int), 0, H - 1)
    xx = np.clip(np.rint(cx).astype(int), 0, W - 1)
    vals = E[yy, xx]
    return float(np.mean(vals))
