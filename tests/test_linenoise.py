"""Row and column noise: found, taken out, never made up (synthetic frames).

    .venv/Scripts/python tests/test_linenoise.py
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from extralytro import linenoise  # noqa: E402
from extralytro.decode import GridSpec  # noqa: E402
from extralytro.direct import nearest_lens  # noqa: E402

LEVEL = 1 / 3927
GRID = GridSpec(pitch=10.0, ny=120, nx=104, oy=8.0, ox=8.0, rotation=0.0033, hexgrid=True, samples=7)


def _dim(seed=0):
    """A dim photo of soft shapes through the lenses: (frame, clean frame)."""
    rng = np.random.default_rng(seed)
    cy, cx, _, _, r, _ = nearest_lens(GRID, (1040, 1040))
    scene = 0.012 * (1 + 0.6 * np.sin(cx / 90) * np.cos(cy / 130)) + 0.02 * (cx > 600)
    clean = (scene * np.clip(1.1 - (r / 5.2) ** 4, 0, 1)).astype(np.float32)
    return clean + rng.normal(size=clean.shape) * np.sqrt(0.0055 * clean + 2e-5), clean


def test_lines_are_found_and_removed():
    y, clean = _dim()
    rng = np.random.default_rng(1)
    rows, cols = rng.normal(0, 4 * LEVEL, (1040, 2)), rng.normal(0, 4 * LEVEL, (1040, 2))
    z = y.copy()
    for c in (0, 1):
        z[:, c::2] += rows[:, c:c + 1]
        z[c::2] += cols[:, c][None]
    got_r, got_c = linenoise.measure(z.astype(np.float32), GRID)
    k = slice(30, -30)
    for got, true in ((got_r, rows), (got_c, cols)):
        true = np.stack([linenoise._rest(true[:, c]) for c in (0, 1)], 1)
        assert (true - got)[k].std() < 0.65 * true[k].std(), ((true - got)[k].std(), true[k].std())
    out = linenoise.remove(z.astype(np.float32), GRID)
    assert np.allclose(z - out, sum_lines(got_r, got_c), atol=1e-6)


def sum_lines(rows, cols):
    out = np.zeros((1040, 1040), np.float32)
    for c in (0, 1):
        out[:, c::2] += rows[:, c:c + 1]
        out[c::2] += cols[:, c][None]
    return out


def test_none_are_made_up():
    y, _ = _dim(3)
    for got in linenoise.measure(y.astype(np.float32), GRID):
        assert got.std() < 0.5 * LEVEL, got.std() / LEVEL


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
