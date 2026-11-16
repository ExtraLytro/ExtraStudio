"""Tests for the light-field effects (synthetic, needs numpy)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from extralytro import lffx


def _two_depth_lf(S=7, ny=48, nx=48):
    """Left half at disparity 0, right half at disparity 2 — different focal planes."""
    c = S // 2
    rng = np.random.default_rng(0)
    base = rng.random((ny, nx)).astype(np.float32)
    L = np.zeros((S, S, ny, nx), np.float32)
    for a in range(S):
        for b in range(S):
            far = base
            near = np.roll(np.roll(base, 2 * (a - c), 0), 2 * (b - c), 1)
            v = far.copy()
            v[:, nx // 2:] = near[:, nx // 2:]
            L[a, b] = v
    return L


def test_all_in_focus_shapes_and_sharpness():
    L = _two_depth_lf()
    aif, fidx = lffx.all_in_focus(L, np.arange(-3, 3.01, 1.0))
    assert aif.shape == L.shape[2:]
    assert fidx.shape == L.shape[2:]
    # the two halves should prefer different focal slices
    left = np.median(fidx[10:-10, 5:20])
    right = np.median(fidx[10:-10, 28:43])
    assert left != right


def test_wiggle_frame_count_and_shape():
    L = np.zeros((7, 7, 20, 20, 3), np.float32)
    frames = lffx.wiggle_frames(L, n=10)
    assert len(frames) == 10
    assert frames[0].shape == (20, 20, 3)


def test_view_bilinear_blends_neighbors():
    L = np.zeros((7, 7, 4, 4, 3), np.float32)
    L[3, 3] = 0.0
    L[3, 4] = 1.0
    mid = lffx._view_bilinear(L, 3.0, 3.5)       # halfway between the two views
    assert np.allclose(mid, 0.5, atol=1e-6)


def test_wiggle_is_smooth_between_frames():
    # bilinear sub-view sampling -> small change between consecutive frames
    rng = np.random.default_rng(3)
    L = rng.random((7, 7, 24, 24, 3)).astype(np.float32)
    frames = lffx.wiggle_frames(L, n=24)
    diffs = [np.abs(frames[i + 1] - frames[i]).mean() for i in range(len(frames) - 1)]
    # no single step dominates (would mean a jarring jump)
    assert max(diffs) < 3 * (np.mean(diffs) + 1e-6)


def test_lock_chroma_removes_colour_variation():
    # frames with the same luma but wildly different colour -> after lock_chroma
    # their colour (R-G) should be identical frame to frame.
    rng = np.random.default_rng(4)
    luma = rng.random((12, 12))
    frames = []
    for tint in ([1, 0.5, 0.5], [0.5, 1, 0.5], [0.5, 0.5, 1]):
        frames.append(np.clip(luma[..., None] * np.array(tint), 0, 1).astype(np.float32))
    locked = lffx.lock_chroma(frames)
    rg = [f[..., 0] - f[..., 1] for f in locked]
    assert np.allclose(rg[0], rg[1], atol=1e-5) and np.allclose(rg[1], rg[2], atol=1e-5)


def test_anaglyph_combines_views():
    L = np.random.default_rng(1).random((7, 7, 16, 16, 3)).astype(np.float32)
    out = lffx.anaglyph(L)
    c = 3
    # red channel comes from a left view, green/blue from a right view
    assert np.allclose(out[..., 0], L[c, 0][..., 0])
    assert np.allclose(out[..., 1], L[c, -1][..., 1])


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nlffx tests done")
