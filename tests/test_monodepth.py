"""Mono-depth pipeline tests. The StubDepth path is fully offline; the real
Depth Anything v2 smoke test is skipped unless RUN_REAL_MONO=1 (it downloads
weights and runs a CPU model).

    .venv/Scripts/python tests/test_monodepth.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from extralytro import depth
from extralytro.monodepth import StubDepth, DepthAnythingV2, _to_uint8_rgb


def test_stub_default_ramp_shape():
    est = StubDepth()
    rgb = np.zeros((20, 30, 3), np.float32)
    d = est.predict(rgb)
    assert d.shape == (20, 30) and np.isfinite(d).all()


def test_stub_fusion_roundtrip():
    # truth metric depth; stub returns an affine-scrambled version of it; the
    # light field gives a noisy metric map. Fusion should recover the truth.
    yy, xx = np.mgrid[0:48, 0:48]
    truth = (0.5 + 0.4 * xx / 48 + 0.3 * (yy > 24)).astype(np.float64)
    est = StubDepth(truth=truth, a=0.4, b=-0.7, noise=0.002, seed=1)
    mono = est.predict(np.zeros((48, 48, 3)))
    rng = np.random.default_rng(2)
    lf = truth + rng.normal(0, 0.06, truth.shape)
    conf = np.clip(rng.random(truth.shape), 0, 1)
    fused, (a, b) = depth.fuse_metric(mono, lf, conf, conf_thresh=0.3)
    err_fused = np.sqrt(np.mean((fused - truth) ** 2))
    err_lf = np.sqrt(np.mean((lf - truth) ** 2))
    assert err_fused < err_lf and err_fused < 0.02, (err_fused, err_lf)


def test_to_uint8_rgb_from_float_gray():
    g = np.linspace(0, 1, 16).reshape(4, 4).astype(np.float32)
    out = _to_uint8_rgb(g)
    assert out.shape == (4, 4, 3) and out.dtype == np.uint8
    assert out.max() <= 255 and out.min() >= 0


def test_real_depth_anything_smoke():
    if os.environ.get("RUN_REAL_MONO") != "1":
        print("SKIP test_real_depth_anything_smoke (set RUN_REAL_MONO=1)")
        return
    rng = np.random.default_rng(0)
    rgb = (rng.random((64, 96, 3)) * 255).astype(np.uint8)
    d = DepthAnythingV2(size="small").predict(rgb)
    assert d.shape == (64, 96) and np.isfinite(d).all()
    print("real model output range:", float(d.min()), float(d.max()))


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nmonodepth tests done")
