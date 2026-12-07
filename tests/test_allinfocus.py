"""All-in-focus fusion: no blotches of wrong slices on flat, noisy areas."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from studio.engine import _box, fuse_focal_stack


def _stack(n=9, size=96, seed=0):
    """Left half: texture sharpest in slice 2, right half: flat wall + noise."""
    rng = np.random.default_rng(seed)
    tex = rng.random((size, size))
    frames = []
    for i in range(n):
        img = np.full((size, size), 0.5)
        blur = abs(i - 2)
        t = tex.copy()
        for _ in range(blur):
            t = _box(t, 3)
        img[:, : size // 2] = t[:, : size // 2]
        img = img + rng.normal(0, 0.01, img.shape)      # independent noise per slice
        frames.append(np.repeat(img[..., None], 3, -1))
    return np.stack(frames).astype(np.float32)


def test_textured_side_picks_sharp_slice():
    frames = _stack()
    out, idx, w = fuse_focal_stack(frames)
    core = idx[20:-20, 10:38]
    assert abs(float(np.median(core)) - 2) < 0.6
    assert out.shape == frames.shape[1:]


def test_flat_side_is_smooth_and_low_confidence():
    frames = _stack()
    _, idx, w = fuse_focal_stack(frames)
    flat = idx[10:-10, 62:-10]
    assert float(w[10:-10, 62:-10].mean()) < 0.2
    # the old argmax scatters picks over all slices; the fill keeps it near the texture's depth
    assert float(flat.std()) < 1.0
    assert abs(float(np.median(flat)) - 2) < 1.5


if __name__ == "__main__":
    for k, fn in sorted(globals().items()):
        if k.startswith("test_"):
            fn()
            print("PASS", k)
