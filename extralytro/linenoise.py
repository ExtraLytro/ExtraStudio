"""Row and column noise of the sensor, measured from the photo itself and taken out.

At full gain every row and every column of the F01's sensor is off by 2-3 levels (of
4096), differently in each photo. Random noise averages out in a picture, this doesn't:
in the dark fur of a cat, 5 levels above black, it draws a fine grid.

What a pixel should read is predicted from its lens: the lens' mean in that colour times
the usual pattern under a lens. What is left over, averaged along a row, is the row's own
error. Only what changes from row to row is taken, broad shading stays.
"""
from __future__ import annotations

import numpy as np

MIN_GAIN = 10.0            # analog gain from which it is worth it (at 4 it is a quarter as strong)
RADIUS = 4.6               # pixels this close to their lens centre
SPAN = 17                  # rows over which "broad" is measured


def _bins(d):
    return np.clip(((d + 5) * 2).astype(np.int32), 0, 19)


def _rest(o):
    k = SPAN // 2
    return o - np.convolve(np.pad(o, k, mode="edge"), np.ones(SPAN) / SPAN, "valid")


def measure(frame, grid):
    """(rows, cols): what to take off a linear Bayer frame, per row and colour (H, 2)
    and per column and colour (W, 2)."""
    from .direct import nearest_lens
    H, W = frame.shape
    _, _, dy, dx, r, lens = nearest_lens(grid, frame.shape)
    near, total = r <= RADIUS, grid.ny * grid.nx
    spot = _bins(dy) * 20 + _bins(dx)
    off, wt = np.zeros(frame.shape, np.float32), np.zeros(frame.shape, np.float32)
    for i in (0, 1):
        for j in (0, 1):
            at = (slice(i, None, 2), slice(j, None, 2))
            m = near[at]
            v, n, q = frame[at][m], lens[at][m].astype(np.int64), spot[at][m]
            mean = (np.bincount(n, v, total) / np.maximum(np.bincount(n, minlength=total), 1))[n]
            usual = np.bincount(q, v, 400) / np.maximum(np.bincount(q, mean, 400), 1e-9)
            e, up = v - mean * usual[q], np.maximum(mean, 0)
            s2 = 2.6e-5 + 0.0055 * up + (0.25 * up) ** 2        # noise, and detail under the lens
            lim = 2.5 * np.sqrt(s2)
            a, b = np.zeros(m.shape, np.float32), np.zeros(m.shape, np.float32)
            a[m], b[m] = np.clip(e, -lim, lim) / s2, 1 / s2
            off[at], wt[at] = a, b

    def lines(a, b):
        """Per line of `a` and colour. Both halves of the line must agree: what they
        don't share is chance, and the correction shrinks by its share."""
        out = np.zeros((len(a), 2), np.float32)
        half = a.shape[1] // 2
        for c in (0, 1):
            one, two = (_rest(a[:, h][:, c::2].sum(1) / np.maximum(b[:, h][:, c::2].sum(1), 1e-9))
                        for h in (slice(0, half), slice(half, None)))
            both = _rest(a[:, c::2].sum(1) / np.maximum(b[:, c::2].sum(1), 1e-9))
            k = slice(20, -20)
            real = np.mean([np.mean(one[k][p::2] * two[k][p::2]) for p in (0, 1)])
            share = np.clip(real / max(np.mean(both[k] ** 2), 1e-20), 0, 1)
            lim = 4 * np.median(np.abs(both)) + 1e-9
            out[:, c] = share * np.clip(both, -lim, lim)
        return out
    rows = lines(off, wt)
    for c in (0, 1):
        off[:, c::2] -= rows[:, c:c + 1] * wt[:, c::2]
    return rows, lines(off.T, wt.T)


def remove(frame, grid):
    """The frame without them."""
    rows, cols = measure(frame, grid)
    out = frame.copy()
    for c in (0, 1):
        out[:, c::2] -= rows[:, c:c + 1]
        out[c::2] -= cols[:, c][None]
    return out
