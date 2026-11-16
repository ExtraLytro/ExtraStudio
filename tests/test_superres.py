"""Super-resolution tests. The YCbCr round-trip is always tested; the full
DistgSSR path is skipped unless torch+einops and the model/weights are present.

    .venv/Scripts/python tests/test_superres.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from extralytro import superres


def test_ycbcr_roundtrip():
    rng = np.random.default_rng(0)
    rgb = rng.random((12, 12, 3))
    back = superres._ycbcr2rgb(superres._rgb2ycbcr(rgb))
    assert np.allclose(rgb, back, atol=1e-6)


def test_central_5x5_crop():
    L = np.zeros((7, 7, 8, 8, 3), np.float32)
    L[1, 1] = 0.5
    c = superres._central_5x5(L)
    assert c.shape[:2] == (5, 5)
    # central 5x5 of a 7x7 starts at (1,1), so the marked view is at [0,0]
    assert np.allclose(c[0, 0], 0.5)


def _have_model():
    return (os.path.exists(superres._weights_path(2))
            and os.path.isdir(superres._BASICLFSR))


def test_super_resolve_runs():
    try:
        import torch, einops  # noqa: F401
    except Exception:
        print("SKIP test_super_resolve_runs (no torch/einops)")
        return
    if not _have_model():
        print("SKIP test_super_resolve_runs (model/weights absent)")
        return
    rng = np.random.default_rng(1)
    L = rng.random((5, 5, 48, 48, 3)).astype(np.float32)
    out = superres.super_resolve_lf(L, scale=2, prefer="cpu", denoise=False)
    assert out.shape == (5, 5, 96, 96, 3)
    assert np.isfinite(out).all()
    print("super-resolve OK", out.shape)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("superres tests done")
