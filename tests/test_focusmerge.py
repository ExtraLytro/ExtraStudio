"""Focus-bracket merge tests (synthetic light fields; no hardware needed).

    .venv/Scripts/python tests/test_focusmerge.py
"""
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from studio import engine, focusmerge as FM  # noqa: E402
from studio.engine import View  # noqa: E402

S, N = 7, 96


def _texture(seed=0, n=N):
    rng = np.random.default_rng(seed)
    t = rng.random((n, n)).astype(np.float32)
    t = engine._box(t, 3)
    return 0.2 + 0.6 * (t - t.min()) / np.ptp(t)


def _fourier_shift(img, dy, dx):
    fy = np.fft.fftfreq(img.shape[0])[:, None]
    fx = np.fft.fftfreq(img.shape[1])[None, :]
    return np.real(np.fft.ifft2(np.fft.fft2(img) * np.exp(-2j * np.pi * (fy * dy + fx * dx))))


class FakeLF:
    """Just what focusmerge needs: rectified views R (S,S,H,W,3) and a renderer."""

    def __init__(self, planes, tag=0.0):
        """planes: [(texture, mask, slope at which it is sharp)]"""
        self.S, self.c, self.H, self.W = S, (S - 1) / 2, N, N
        R = np.zeros((S, S, N, N, 3), np.float32)
        for a in range(S):
            for b in range(S):
                v = np.zeros((N, N), np.float32)
                for tex, mask, s in planes:
                    # refocus at slope s shifts view (a, b) by s*(a-c): undo that here
                    v += mask * _fourier_shift(tex, -s * (a - self.c), -s * (b - self.c))
                R[a, b] = v[..., None]
        self.R = R
        self.tag = tag
        self.exposure, self.white = 1.0, None
        self.calls = []

    def render_linear(self, view):
        self.calls.append(view.slope)
        return np.full((N, N, 3), self.tag, np.float32)

    def focus_search(self, y, x, win=None, steps=33):
        return self.best, self.score


def _two_planes(s_top, s_bot):
    top = np.zeros((N, N), np.float32)
    top[:N // 2] = 1
    return [(_texture(1), top, s_top), (_texture(2), 1 - top, s_bot)]


def test_warp_identity_and_shift():
    t = _texture()
    assert FM.warp(t, (1.0, 0.0, 0.0)) is t
    w = FM.warp(t, (1.0, 2.0, -3.0))
    assert np.allclose(w[20:60, 20:60], t[18:58, 23:63], atol=1e-5)


def test_register_recovers_scale_and_shift():
    t = _texture(3, 160)
    moved = FM.warp(t, (1 / 1.004, -0.6, 0.8))        # what the second frame sees
    (s, dy, dx), score = FM.register(t, moved)
    assert abs(s - 1.004) < 0.0011, s
    assert abs(dy - 0.6) < 0.25 and abs(dx + 0.8) < 0.25, (dy, dx)
    assert score > 0.9


def test_focus_profile_finds_each_plane():
    lf = FakeLF(_two_planes(0.6, -0.9))
    best, conf, edge = FM.focus_profile(lf)
    m = 16
    top, bot = best[m:N // 2 - 8, m:-m], best[N // 2 + 8:-m, m:-m]
    assert abs(np.median(top) - 0.6) < 0.06, np.median(top)
    assert abs(np.median(bot) + 0.9) < 0.06, np.median(bot)
    assert not edge[m:-m, m:-m].mean() > 0.05


def test_measure_offsets_between_frames():
    # the same two planes, the second frame focused 0.7 nearer
    a = FakeLF(_two_planes(0.6, -0.9))
    b = FakeLF(_two_planes(0.6 - 0.7, -0.9 - 0.7))
    frames = FM.measure([a, b])
    assert frames[0]["offset"] == 0.0 and frames[0]["how"] == "reference"
    assert abs(frames[1]["offset"] - 0.7) < 0.05, frames[1]
    assert frames[1]["how"] == "measured"
    # with the camera's lambda: same answer, and the prediction is recorded
    frames = FM.measure([a, b], lambdas=[4.0, 4.0 + 0.7 / FM.LAMBDA_SLOPE])
    assert abs(frames[1]["offset"] - 0.7) < 0.05 and frames[1]["how"] == "measured"
    assert abs(frames[1]["lambda_offset"] - 0.7) < 1e-6


def test_fixed_pattern_at_zero_is_ignored():
    # a plane sharp at 0 in BOTH frames (sensor pattern) must not pull the offset to 0
    pat = np.zeros((N, N), np.float32)
    pat[N // 2:] = 1
    real = 1 - pat
    a = FakeLF([(_texture(4), real, 0.5), (_texture(5), pat, 0.0)])
    b = FakeLF([(_texture(4), real, -0.3), (_texture(5), pat, 0.0)])
    frames = FM.measure([a, b])
    assert abs(frames[1]["offset"] - 0.8) < 0.05, frames[1]


def test_flat_frames_fall_back_to_metadata():
    flat = [(np.full((N, N), 0.5, np.float32), np.ones((N, N), np.float32), 0.0)]
    a, b = FakeLF(flat), FakeLF(flat)
    frames = FM.measure([a, b], lambdas=[4.0, 12.0])
    assert frames[1]["how"] == "metadata"
    assert abs(frames[1]["offset"] - 8.0 * FM.LAMBDA_SLOPE) < 1e-6
    try:
        FM.measure([FakeLF(flat), FakeLF(flat)])
    except ValueError as e:
        assert "Couldn't measure" in str(e)
    else:
        raise AssertionError("no offset and no metadata must fail")


def _merged(offsets=(0.0, 0.7, 1.4)):
    flat = [(np.full((N, N), 0.5, np.float32), np.ones((N, N), np.float32), 0.0)]
    members = [FakeLF(flat, tag=float(i)) for i in range(len(offsets))]
    frames = [{"offset": o, "warp": [1.0, 0.0, 0.0]} for o in offsets]
    return FM.FocusMergeLightField(members, frames), members


def test_slope_range_and_routing():
    m, members = _merged()
    lo, hi = engine.SLOPE_RANGE
    assert np.allclose(m.slope_range, (lo, hi + 1.4))
    # far end and up to frame 0's own plane: frame 0 alone, at its own slope
    assert m._mix(-1.5) == [(0, 1.0)] and m._mix(0.0) == [(0, 1.0)]
    assert m._mix(0.1) == [(0, 1.0)]            # outside the cross-fade band
    assert m._mix(0.7) == [(1, 1.0)] and m._mix(2.9) == [(2, 1.0)]
    mid = dict(m._mix(0.35))                    # halfway: both, equal weight
    assert set(mid) == {0, 1} and abs(mid[0] - 0.5) < 1e-6
    img = m.render_linear(View(slope=0.35))
    assert np.allclose(img, 0.5)                # tags 0 and 1 blended 50/50
    m.render_linear(View(slope=1.6))
    assert abs(members[2].calls[-1] - 0.2) < 1e-9   # local slope = global - offset
    # weights always sum to 1 and change smoothly
    gs = np.linspace(-1.5, 2.9, 200)
    sums = [sum(w for _, w in m._mix(g)) for g in gs]
    assert np.allclose(sums, 1.0)


def test_focus_at_uses_the_sharpest_frame():
    m, members = _merged()
    for lf, best, score in zip(members, (1.5, 0.4, -0.6), (1.0, 3.0, 2.0)):
        lf.best, lf.score = best, score
    assert abs(m.focus_at(10, 10) - (0.4 + 0.7)) < 1e-9


def test_sidecar_round_trip():
    with tempfile.TemporaryDirectory() as d:
        raw = os.path.join(d, "IMG_0001_FOCUS.RAW")
        open(raw, "wb").close()
        open(raw[:-4] + ".TXT", "w").close()
        assert FM.sidecar_for(raw) is None
        frames = [{"offset": 0.0, "warp": [1.0, 0.0, 0.0], "how": "reference"},
                  {"offset": 0.69, "warp": [1.001, 0.04, 0.16], "how": "measured"}]
        p = os.path.join(d, "IMG_0001_FOCUS" + FM.SIDECAR)
        FM.write_sidecar(p, frames, [("IMG_0001_FOCUS.RAW", "IMG_0001_FOCUS.TXT"),
                                     ("IMG_0001_FOCUS_F1.RAW", "IMG_0001_FOCUS_F1.TXT")])
        assert FM.sidecar_for(raw) == p
        got = json.load(open(p))["frames"]
        assert got[1]["raw"] == "IMG_0001_FOCUS_F1.RAW" and got[1]["offset"] == 0.69
        try:                                    # a missing frame is a clear error
            FM.load(p)
        except FileNotFoundError as e:
            assert "F1.RAW" in str(e)
        else:
            raise AssertionError("missing frame must fail")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} focusmerge tests passed")
