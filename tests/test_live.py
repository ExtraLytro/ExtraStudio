"""Offline tests for the live 3x view (studio.live).

    python tests/test_live.py     (needs numpy and Pillow)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
from extralytro import direct, pipeline  # noqa: E402
from extralytro.decode import GridSpec  # noqa: E402
from studio import engine, live  # noqa: E402
from studio.engine import Edits, View  # noqa: E402

PLAIN = Edits(sharpen=0, denoise=0)
NEAR, FAR = 0.6, -0.4
H = W = 60


def _photo():
    """A near square in front of a far wall: (light field, live 3x made from the truth)."""
    rng = np.random.default_rng(3)
    wall, square = (np.repeat(direct._gauss(rng.random((3 * H, 3 * W)).astype(np.float32), 2.0)[..., None], 3, -1)
                    for _ in range(2))
    wall, square = ((t - t.mean()) / t.std() * 0.08 + m for t, m in ((wall, 0.3), (square, 0.5)))
    inside = np.zeros((3 * H, 3 * W), np.float32)
    inside[54:126, 54:126] = 1

    def seen(da, db):
        def move(t, q):
            return engine.shift_bilinear(t, -3 * q * da, -3 * q * db)
        m = move(inside[..., None], NEAR)
        return move(wall, FAR) * (1 - m) + move(square, NEAR) * m

    def small(t):
        return t.reshape(H, 3, W, 3, 3).mean((1, 3))
    L = np.stack([[small(seen(a - 2, b - 2)) for b in range(5)] for a in range(5)])
    grid = GridSpec(pitch=10.0, oy=5, ox=5, ny=H, nx=W, samples=5)
    lf = engine.LightField(pipeline.Capture(L=L, grid=grid, calib=None, color=None), despeckled=True)
    big = seen(0, 0)
    slope = np.where(small(np.repeat(inside[..., None], 3, -1))[..., 0] > 0.5, NEAR, FAR).astype(np.float32)
    lf.live = live.Live(small(big), big, np.ones(big.shape[:2], np.float32), slope)
    return lf, seen


LF, SEEN = _photo()
SQUARE, WALL = (slice(66, 114),) * 2, (slice(12, 42), slice(12, 168))

_R = np.maximum(*np.abs(np.mgrid[:3 * H, :3 * W] - 1.5 * H))
MID, RIM, EDGE = _R < 22, (_R >= 22) & (_R < 52), (_R >= 52) & (_R < 72)


def _off(a, b, where):
    return float(np.abs(a[where] - b[where]).mean())


def test_sharp_where_in_focus_blurred_elsewhere():
    sharp = LF.develop(LF.live.big, PLAIN)
    for s, here, there in ((NEAR, SQUARE, WALL), (FAR, WALL, SQUARE)):
        out, exact = LF.render_live(View(slope=s), PLAIN)
        one = direct.enlarge(LF.render(View(slope=s), PLAIN), 3)
        assert exact and out.shape == (3 * H, 3 * W, 3)
        assert _off(out, sharp, here) < 1e-4 < 0.2 * _off(one, sharp, here)
        assert _off(out, one, there) < 1e-4


def test_other_viewpoint():
    """Seen from the side, near and far move against each other as they really do."""
    for u, v in ((0.0, 2.0), (-1.0, 1.0), (1.5, 0.0)):
        for s in (NEAR, FAR, 0.1):
            def moved(t, k, u=u, v=v):
                return engine.shift_bilinear(t, 3 * k * u, 3 * k * v)
            want = LF.develop(moved(SEEN(u, v), s), PLAIN)
            out = LF.render_live(View(slope=s, aperture=0.0, u=u, v=v), PLAIN)[0]
            still = LF.develop(LF.live.big, PLAIN)
            assert _off(out, want, MID) < 0.005 and _off(out, want, EDGE) < 0.005, (u, v, s)
            # around the square a strip of wall comes into view that no picture had
            assert _off(out, want, RIM) < 0.5 * _off(still, want, RIM), (u, v, s)


def test_small_aperture_has_everything_sharp():
    out = LF.render_live(View(slope=NEAR, aperture=0.0), PLAIN)[0]
    assert np.abs(out - LF.develop(LF.live.big, PLAIN)).max() < 1e-4
    half = LF.render_live(View(slope=0.35, aperture=1.0), PLAIN)[0]
    full = LF.render_live(View(slope=0.35), PLAIN)[0]
    sharp = LF.develop(LF.live.big, PLAIN)
    assert _off(half, sharp, SQUARE) < _off(full, sharp, SQUARE)


def test_quick_while_adjusting():
    """A dragged slider shows nearly the exact picture, and says it isn't."""
    lf, _ = _photo()
    a, b = Edits(), Edits(exposure=0.15, contrast=5)
    for view in (View(slope=NEAR), None):
        assert lf.render_live(view, a)[1]
        was = lf.render_live(view, a)[0]
        quick, exact = lf.render_live(view, b, exact=False)
        assert not exact
        want, exact = lf.render_live(view, b)
        assert exact and np.abs(quick - want).mean() < 0.25 * np.abs(was - want).mean()
        assert lf.render_live(view, b, exact=False)[1]


def test_turning_and_grain_come_last():
    straight = LF.render_live(None, Edits())[0]
    turned = LF.render_live(None, Edits(rotate=90))[0]
    assert np.allclose(np.rot90(straight, -1), turned, atol=1e-6)
    grain = LF.render_live(None, Edits(grain=50))[0] - straight
    a = grain[40:-40, 40:-40, 0]
    assert a.std() > 0.01 and abs(np.corrcoef(a[:, 1:].ravel(), a[:, :-1].ravel())[0, 1]) < 0.1


def test_kept_between_sessions():
    with tempfile.TemporaryDirectory() as d:
        LF.live.save(d)
        got = live.Live.read(d, (H, W))
        assert np.abs(got.big - LF.live.big).max() < 1e-3 and np.array_equal(got.slope, LF.live.slope)
        assert live.Live.read(d, (H, W + 1)) is None
        lf, _ = _photo()
        lf.live, lf.cache_dir = None, d
        assert lf.prepare_live(make=False) and lf.live is not None
        was, live.VERSION = live.VERSION, live.VERSION + 1
        try:
            assert live.Live.read(d, (H, W)) is None
        finally:
            live.VERSION = was
        engine._drop_derived(d)
        assert not os.listdir(d) and live.Live.read(d, (H, W)) is None


def test_none_without_sensor_pixels():
    lf, _ = _photo()
    lf.live = None
    assert not lf.prepare_live() and lf.live is None
    lf.members = []                         # a focus merge
    assert not lf.prepare_live()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
