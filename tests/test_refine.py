"""The small network that finishes the 3x render (extralytro/refine.py)."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extralytro import refine  # noqa: E402


def _flat(h, w):
    x = np.zeros((refine.INPUTS, h, w), np.float32)
    x[8:10] = 1                                     # trusted, evenly covered
    return x


def test_weights_are_there_and_small():
    for name in ("refine", "dimlight"):
        assert refine.available(name)
        assert os.path.getsize(os.path.join(refine._HERE, name + ".npz")) < 4 << 20


def test_any_size_and_flat_stays_flat():
    for h, w in ((64, 64), (65, 71), (98, 131)):
        y = refine.refine(_flat(h, w))
        assert y.shape == (h, w) and np.isfinite(y).all()
        assert np.abs(y).max() < 0.15 and y[16:-16, 16:-16].std() < 0.01


def test_clean_any_size_and_flat_stays_flat():
    for h, w in ((64, 64), (65, 71), (98, 131)):
        y = refine.clean(np.concatenate([_flat(h, w), np.zeros((3, h, w), np.float32)]))
        assert y.shape == (3, h, w) and np.isfinite(y).all()
        assert np.abs(y[:, 16:-16, 16:-16]).max() < 0.15 and y[:, 16:-16, 16:-16].std((1, 2)).max() < 0.01


def test_layers_match_a_plain_sum():
    r = np.random.default_rng(0)
    x, w, b = r.random((3, 9, 8)).astype("f4"), r.random((5, 3, 3, 3)).astype("f4"), r.random(5).astype("f4")
    p = np.pad(x, ((0, 0), (1, 1), (1, 1)))
    for step in (1, 2):
        out = refine._conv(x, w, b, step)
        for i in range(out.shape[1]):
            for j in range(out.shape[2]):
                q = p[:, i * step:i * step + 3, j * step:j * step + 3]
                assert np.abs(out[:, i, j] - ((w * q).sum((1, 2, 3)) + b)).max() < 1e-4
    assert np.allclose(refine._double(np.ones((2, 4, 5), "f4")), 1)
    assert refine._double(x).shape == (3, 18, 16)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
