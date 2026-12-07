"""Refine the microlens grid origin from a capture.

Metadata gives pitch/rotation/tiling exactly but the origin only roughly (on the
F01 it is ~2.7 px off in y). This finds the real lenslet disc centres by folding
the frame onto one lattice cell: each pixel, divided by its local mean so the
scene cancels, is binned by its position within the cell. What remains is the
average lenslet image — a bright vignetted disc — and its centroid is the true
centre. It uses ~2.5 M pixels coherently, so it works on dark scenes too.

Entry point: refine_origin(raw_gray, grid, black=...) -> GridSpec with oy/ox refined.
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


# Real F01 frames fold to contrast >= 2.1 with halves agreeing within ~0.8 px
# (the darkest library photo); sensor noise alone folds to ~1.4 with halves
# ~9 px apart.
MIN_CONTRAST = 1.6      # folded disc brighter than its gaps by at least this
MAX_SPLIT = 1.5         # px: the two half-windows must agree this well


def fold_cell(raw: np.ndarray, grid: GridSpec, patch: int = 1600, bins: int = 48,
              black: float | None = None, centre=None):
    """Average the frame over one lenslet cell ("folding").

    Every pixel of a central window is mapped to its fractional position in the
    lattice cell around the metadata centre and divided by its local mean, so the
    scene cancels and only the lenslet image (a bright vignetted disc) is left.
    Returns (P, B): P[bins, bins] the mean normalised level over the cell in
    lattice coordinates (0.5, 0.5 = the metadata centre), B the 2x2 lattice basis
    (columns b1, b2 as (x, y)).
    """
    H, W = raw.shape
    cy, cx = centre or (H // 2, W // 2)
    k = max(2, int(round(2 * grid.pitch)))
    h = min(patch, H, W) // 2
    m = h + k                                   # margin so the local mean is local
    y0, y1 = max(cy - m, 0), min(cy + m, H)
    x0, x1 = max(cx - m, 0), min(cx + m, W)
    f = raw[y0:y1, x0:x1].astype(np.float64)
    if black is None:
        black = float(np.percentile(f, 0.5))
    f = np.maximum(f - black, 0.0)
    # balance the Bayer channels so the colour mosaic doesn't print on the cell
    for dy in (0, 1):
        for dx in (0, 1):
            c = f[(y0 + dy) % 2::2, (x0 + dx) % 2::2]
            c /= max(float(c.mean()), 1e-9)
    loc = _boxblur(f, k)
    sy, sx = slice(cy - h - y0, cy + h - y0), slice(cx - h - x0, cx + h - x0)
    sub, lm = f[sy, sx], loc[sy, sx]
    keep = (lm > 0.02 * max(float(lm.mean()), 1e-9)).ravel()   # skip black areas
    n = (sub / np.maximum(lm, 1e-9)).ravel()

    b1, b2 = lattice_vectors(grid)
    B = np.column_stack([b1, b2])
    yy, xx = np.mgrid[cy - h:cy + h, cx - h:cx + h]
    ab = np.linalg.inv(B) @ np.stack([xx.ravel() - grid.ox, yy.ravel() - grid.oy])
    ia = np.minimum(((ab[0] + 0.5) % 1.0 * bins).astype(int), bins - 1)
    ib = np.minimum(((ab[1] + 0.5) % 1.0 * bins).astype(int), bins - 1)
    idx = (ia * bins + ib)[keep]
    S = np.bincount(idx, n[keep], bins * bins)
    C = np.bincount(idx, None, bins * bins)
    return (S / np.maximum(C, 1)).reshape(bins, bins), B


def disc_offset(P: np.ndarray, B: np.ndarray):
    """(dy, dx, contrast): where the bright disc sits relative to the cell centre.

    Circular (torus) centroid of the above-median part of the folded cell, so a
    disc split across the cell border is handled.
    """
    nb = P.shape[0]
    q = np.maximum(P - np.median(P), 0.0)
    t = np.exp(2j * np.pi * (np.arange(nb) + 0.5) / nb)
    da = (np.angle(np.sum(q * t[:, None])) / (2 * np.pi)) % 1.0 - 0.5
    db = (np.angle(np.sum(q * t[None, :])) / (2 * np.pi)) % 1.0 - 0.5
    d = B @ np.array([da, db])
    return float(d[1]), float(d[0]), float(P.max() / max(P.min(), 1e-9))


def refine_origin(raw_gray: np.ndarray, grid: GridSpec, patch: int = 1600,
                  black: float | None = None) -> GridSpec:
    """Return a GridSpec whose (oy, ox) sits on the real lenslet disc centres.

    Folds a central window onto one lattice cell (fold_cell) and moves the origin
    to the centroid of the bright disc. On the F01 the metadata origin is ~2.7 px
    off in y; this lands within ~0.1 px and is the same on bright and dark scenes
    (checked on 64 photos from one camera). If the frame has no visible lenslet
    pattern (lens cap, black frame) the metadata grid is returned unchanged.

    raw_gray: 2-D lenslet image (sensor values). black: sensor black level
    (estimated from the frame if None).
    """
    import dataclasses
    H, W = raw_gray.shape
    if black is None:
        black = float(np.percentile(raw_gray[::7, ::7], 0.5))
    P, B = fold_cell(raw_gray, grid, patch=patch, black=black)
    dy, dx, contrast = disc_offset(P, B)
    if not np.isfinite(contrast) or contrast < MIN_CONTRAST:
        return grid
    # Two independent halves of the window must agree, or what was folded is
    # noise (black frame) rather than lenslet discs.
    q = min(patch, H, W) // 4
    halves = [disc_offset(*fold_cell(raw_gray, grid, patch=2 * q, black=black,
                                     centre=(H // 2 + s * q, W // 2)))
              for s in (-1, 1)]
    if np.hypot(halves[0][0] - halves[1][0], halves[0][1] - halves[1][1]) > MAX_SPLIT:
        return grid
    return dataclasses.replace(grid, oy=grid.oy + dy, ox=grid.ox + dx)


def refine_origin_phase(raw_gray: np.ndarray, grid: GridSpec,
                        patch: int = 1024) -> GridSpec:
    """Old Fourier-phase refinement, kept for comparison only.

    It demodulates |raw - local mean|, which peaks both on the discs and on the
    gaps between them, so its phase is ambiguous: on real F01 frames it landed
    anywhere within ~5 px and often put the "centre" view between lenslets
    (striped, magenta, washed-out images). Use refine_origin.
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
