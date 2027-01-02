"""Offline depth + fusion tests on synthetic light fields (needs numpy).

    .venv/Scripts/python tests/test_depth.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from extralytro import depth


def _lf_constant_disparity(S, ny, nx, d, seed=0):
    """A textured fronto-parallel plane at a known disparity d per view-step."""
    c = S // 2
    rng = np.random.default_rng(seed)
    base = rng.random((ny, nx)).astype(np.float32)
    L = np.zeros((S, S, ny, nx), np.float32)
    for a in range(S):
        for b in range(S):
            L[a, b] = np.roll(np.roll(base, d * (a - c), 0), d * (b - c), 1)
    return L


def test_disparity_recovers_constant_plane():
    for d in (0, 1, 2):
        L = _lf_constant_disparity(7, 60, 60, d, seed=d)
        slopes = np.arange(-4, 4.01, 1.0)
        disp, conf = depth.disparity(L, slopes)
        # ignore a border where the roll wraps
        core = disp[8:-8, 8:-8]
        med = float(np.median(core))
        assert abs(med - d) < 1e-6, (d, med)


def test_disparity_separates_two_depths():
    S, ny, nx = 7, 80, 80
    far = _lf_constant_disparity(S, ny, nx, 0, seed=1)
    near = _lf_constant_disparity(S, ny, nx, 3, seed=2)
    L = far.copy()
    L[:, :, :, 40:] = near[:, :, :, 40:]      # right half is the near plane
    disp, conf = depth.disparity(L, np.arange(-4, 4.01, 1.0))
    left = np.median(disp[20:60, 10:30])
    right = np.median(disp[20:60, 50:70])
    assert abs(left - 0) < 1e-6, left
    assert abs(right - 3) < 1e-6, right


def test_affine_fit_recovers_scale_shift():
    rng = np.random.default_rng(3)
    x = rng.random(2000)
    a0, b0 = 2.5, -1.3
    y = a0 * x + b0 + rng.normal(0, 0.01, x.shape)
    a, b = depth.affine_fit(x, y)
    assert abs(a - a0) < 0.05 and abs(b - b0) < 0.05, (a, b)


def test_fuse_metric_reduces_error():
    rng = np.random.default_rng(4)
    ny, nx = 64, 64
    # true metric depth: a smooth ramp + a step
    yy, xx = np.mgrid[0:ny, 0:nx]
    true = (0.5 + 0.3 * xx / nx + 0.2 * (yy > ny / 2)).astype(np.float64)
    # mono: sharp but affine-wrong (unknown scale/shift) + mild noise
    mono = (true - 0.4) / 1.8 + rng.normal(0, 0.005, true.shape)
    # lf depth: right scale but noisy and low-confidence in places
    lf = true + rng.normal(0, 0.08, true.shape)
    conf = np.clip(rng.random(true.shape), 0, 1)
    fused, (a, b) = depth.fuse_metric(mono, lf, conf, conf_thresh=0.3)
    err_lf = np.sqrt(np.mean((lf - true) ** 2))
    err_fused = np.sqrt(np.mean((fused - true) ** 2))
    # fusion should beat the raw (noisy) light-field depth
    assert err_fused < err_lf, (err_fused, err_lf)
    # and land near the true affine recovery
    assert err_fused < 0.02, err_fused


def test_disparity_subpixel_recovers_fractional_plane():
    # a plane shifted by a fractional disparity per view-step; the Fourier-shift
    # cost volume + parabola refine should recover it to sub-step accuracy.
    S, ny, nx = 7, 64, 64
    c = S // 2
    rng = np.random.default_rng(7)
    base = rng.random((ny, nx)).astype(np.float64)
    Fb = np.fft.fft2(base)
    fy = np.fft.fftfreq(ny)[:, None]
    fx = np.fft.fftfreq(nx)[None, :]
    d_true = 0.6
    L = np.zeros((S, S, ny, nx), np.float32)
    for a in range(S):
        for b in range(S):
            sy, sx = d_true * (a - c), d_true * (b - c)
            ramp = np.exp(-2j * np.pi * (fy * sy + fx * sx))
            L[a, b] = np.fft.ifft2(Fb * ramp).real
    disp, conf = depth.disparity_subpixel(L, np.arange(-2, 2.01, 0.25))
    core = disp[12:-12, 12:-12]
    assert abs(float(np.median(core)) - d_true) < 0.1, float(np.median(core))


def test_anchor_follows_what_was_measured():
    from extralytro.depth import anchor
    fused = np.zeros((120, 120), np.float32)
    fused[:, 60:] = 1.0
    truth = fused + 0.3                                 # the guess is off by this much
    sure = np.ones_like(fused)
    sure[50:70, 20:40] = 0                              # a gap in the measurements
    measured = np.where(sure > 0, truth, 9.0)
    assert np.abs(anchor(fused, measured, sure) - truth).max() < 0.02
    assert np.allclose(anchor(fused, measured, 0 * sure), fused)


def test_disparity_to_depth_monotonic():
    disp = np.array([[0.5, 1.0], [2.0, 4.0]], dtype=np.float32)
    dep = depth.disparity_to_depth(disp, focal_px=100.0, baseline=1.0)
    assert dep[0, 0] > dep[1, 1]               # smaller disparity -> farther


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "depth tests passed")
