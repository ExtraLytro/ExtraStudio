"""All-in-focus fusion: no blotches of wrong slices on flat, noisy areas."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from studio.engine import SLOPE_RANGE, LightField, _box, focus_map, fuse_focal_stack, shift_bilinear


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


def test_focus_map_ignores_the_halo_of_a_bright_sky():
    """A dim, faintly textured scene at one depth under a blown-out sky, and a nearer
    square: out of focus the sky's edge is the strongest detail around."""
    rng = np.random.default_rng(1)
    tex = _box(rng.random((120, 120)), 3) * 0.1 + 0.05
    near = _box(rng.random((120, 120)), 3) * 0.2 + 0.1
    tex[:30] = 1.0
    R = np.zeros((7, 7, 120, 120, 3), np.float32)
    for a in range(7):
        for b in range(7):
            v = shift_bilinear(tex, 0.5 * (a - 3), 0.5 * (b - 3))
            v[70:105, 40:80] = shift_bilinear(near, -0.6 * (a - 3), -0.6 * (b - 3))[70:105, 40:80]
            R[a, b] = np.minimum(v, 1)[..., None] + rng.normal(0, 0.003, (120, 120, 1))
    slope, conf = focus_map(R, np.linspace(-1.5, 1.5, 25))
    assert np.abs(slope[34:60, 10:-10] + 0.5).max() < 0.2       # right under the sky
    assert np.abs(slope[83:93, 54:66] - 0.6).max() < 0.2
    assert conf[34:60, 10:-10].mean() > 0.5


def test_depth_map_is_larger_for_nearer():
    """The Focus slider's near end is the higher slope, and depth is larger = nearer."""
    lf = LightField.__new__(LightField)
    rng = np.random.default_rng(2)
    far, near = (_box(rng.random((90, 90)), 3) for _ in range(2))
    lf.S, lf.c, lf.H, lf.W = 7, 3.0, 90, 90
    lf.R = np.zeros((7, 7, 90, 90, 3), np.float32)
    for a in range(7):
        for b in range(7):
            v = shift_bilinear(far, 0.5 * (a - 3), 0.5 * (b - 3))            # focus -0.5
            v[:, 45:] = shift_bilinear(near, -0.7 * (a - 3), -0.7 * (b - 3))[:, 45:]
            lf.R[a, b] = v[..., None]
    lf.depth = lf.source = lf._samples = None
    lf.develop = lambda img: np.clip(img, 0, 1)
    d, _ = lf.depth_map()
    assert np.median(d[20:-20, 60:80]) > np.median(d[20:-20, 10:30]) + 0.8
    assert lf.depth_source == "measured by the light field"
    assert not lf.depth_poor
    clean, lf.R = lf.R, lf.R + rng.normal(0, 1.5, lf.R.shape).astype(np.float32)
    _, sure = lf.depth_map(force=True)          # drowned in noise: says so
    assert lf.depth_poor and sure.mean() < 0.5
    lf.R = clean
    # an AI's guess is only used when asked for, and is never called sure
    from studio import engine
    asked, was = [], engine._auto_mono

    class Guess:
        def predict(self, img):
            asked.append(img.shape)
            return np.where(np.arange(90) >= 45, 1.0, 0.0)[None].repeat(90, 0)
    engine._auto_mono = Guess
    try:
        lf.depth_map(force=True)
        assert not asked
        lf.ai_depth = True
        g, sure = lf.depth_map(force=True)
        assert asked and "guess" in lf.depth_source and sure.max() <= 0.5
        assert abs(np.median(g[:, 60:80]) - np.median(d[20:-20, 60:80])) < 0.15
        # clicks: the guess helps only where nothing was measured, and only if chosen
        focus, sure = lf.guide
        assert lf._guided_focus(45, 70) is None                     # measured there
        sure[30:60, 55:85] = 0
        assert abs(lf._guided_focus(45, 70) - 0.7) < 0.2
        lf.ai_depth = False
        assert lf._guided_focus(45, 70) is None
        lf.ai_depth = True
        # the box changed while the map was being made: exports mustn't get the wrong one
        predict = Guess.predict

        def unticked(self, img):
            lf.ai_depth, lf.depth = False, None
            return predict(self, img)
        Guess.predict, lf.depth = unticked, None
        lf.depth_map()
        assert lf.depth is None
        lf.depth_map()
        assert lf.depth is not None and lf.depth_source == "measured by the light field"
        lf.ai_depth, Guess.predict = True, predict
        # a guess that disagrees with what was measured mustn't steer the focus
        Guess.predict = lambda self, img: np.arange(90.0)[:, None].repeat(90, 1)
        lf.depth_map(force=True)
        assert lf.guide is None
    finally:
        engine._auto_mono = was


def test_all_in_focus_looks_further_out_only_when_needed():
    rng = np.random.default_rng(3)
    far, near = (_box(rng.random((90, 90)), 3) for _ in range(2))
    for at, wider in ((-3.0, True), (-0.5, False)):
        lf = LightField.__new__(LightField)
        lf.S, lf.c, lf.H, lf.W = 7, 3.0, 90, 90
        lf.R = np.zeros((7, 7, 90, 90, 3), np.float32)
        for a in range(7):
            for b in range(7):
                v = shift_bilinear(far, -at * (a - 3), -at * (b - 3))
                v[:, 45:] = shift_bilinear(near, -0.7 * (a - 3), -0.7 * (b - 3))[:, 45:]
                lf.R[a, b] = v[..., None]
        out = lf.all_in_focus_linear()
        assert (lf.map_range[0] < SLOPE_RANGE[0]) == wider and lf.slope_range == SLOPE_RANGE
        assert abs(np.median(lf.dff[0][20:-20, 14:28]) - at) < 0.2
        assert np.corrcoef(out[20:-20, 14:28, 0].ravel(), far[20:-20, 14:28].ravel())[0, 1] > 0.85


if __name__ == "__main__":
    for k, fn in sorted(globals().items()):
        if k.startswith("test_"):
            fn()
            print("PASS", k)
