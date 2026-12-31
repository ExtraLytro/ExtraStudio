"""Offline tests for the direct-from-sensor renderer (extralytro.direct).

    python tests/test_direct.py     (needs numpy and Pillow)
"""
import dataclasses
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from extralytro import decode, direct  # noqa: E402

G = decode.GridSpec(pitch=10.02, oy=8.3, ox=8.6, ny=46, nx=40, samples=9, rotation=0.001, hexgrid=True)
SIZE = (420, 420)


def test_nearest_lens_matches_centres():
    cy, cx, dy, dx, r, lens = direct.nearest_lens(G, SIZE)
    gy, gx = decode.microlens_centers(G)
    m = r < 5
    k = lens[m].astype(int)
    assert np.allclose(gy.ravel()[k], cy[m], atol=1e-3) and np.allclose(gx.ravel()[k], cx[m], atol=1e-3)
    assert np.allclose(np.hypot(dy, dx)[m], r[m], atol=1e-3)


def test_grey_card_stays_flat():
    """No detail in, none out: noise and lens falloff mustn't turn into a pattern."""
    r = direct.nearest_lens(G, SIZE)[4]
    rng = np.random.default_rng(0)
    raw = 0.4 * np.clip(1.15 - (r / 5.2) ** 2, 0.03, 1) * (1 + rng.normal(0, 0.03, SIZE))
    s = direct.collect(raw.astype(np.float32), G)
    plain = np.full((s.H, s.W, 3), float(np.median(s.val)), np.float32)
    for slope in (0.1, 0.35):
        out = direct.render(s, slope, plain)[24:-24, 24:-24].mean(-1)
        assert out.std() / out.mean() < 0.02, (slope, out.std() / out.mean())


def test_focus_zero_falls_back_to_the_plain_picture():
    """At focus 0 every sample sits on a lens centre: no extra detail exists, and
    the lens grid must not show."""
    big, size = dataclasses.replace(G, ny=138, nx=118), (1200, 1200)    # tiny frames look uneven at any focus
    rng = np.random.default_rng(1)
    r = direct.nearest_lens(big, size)[4]
    raw = (0.4 + 0.1 * rng.random(size)) * np.clip(1.15 - (r / 5.2) ** 2, 0.03, 1)
    s = direct.collect(raw.astype(np.float32), big)
    plain = np.full((s.H, s.W, 3), 0.45, np.float32)
    plain[::2] *= 0.9
    out, trust, _, uneven = direct.render(s, 0.0, plain, parts=True)
    assert uneven > direct.EVEN[1] and trust[24:-24, 24:-24].mean() < 0.05
    want = direct.enlarge(plain, 3)
    assert np.abs(out - want)[24:-24, 24:-24].mean() < 0.01
    assert direct.render(s, 0.3, plain, parts=True)[3] < direct.EVEN[0]


BIG, BIG_SIZE = dataclasses.replace(G, ny=138, nx=118), (1200, 1200)


def _photo(slope, seed=2):
    """(scene at 3x, sensor frame of it): each pixel sees the scene, blurred by a lens,
    at lens centre + slope * offset."""
    cy, cx, dy, dx, r, _ = direct.nearest_lens(BIG, BIG_SIZE)
    gy, gx = decode.microlens_centers(BIG)
    y, x = (cy - gy.min()) / BIG.pitch, (cx - gx.min()) / BIG.pitch
    rng = np.random.default_rng(seed)
    scene = direct._gauss(rng.random((3 * 130, 3 * 130)), 1.3)
    scene = 0.2 + 0.4 * (scene - scene.min()) / np.ptp(scene)
    soft = direct._conv(scene, direct.disc_kernel(3.0))
    raw = direct._at(soft, (y + slope * dy) * 3 + 1, (x + slope * dx) * 3 + 1)
    return scene, soft, (raw * np.clip(1.15 - (r / 5.2) ** 2, 0.03, 1)).astype(np.float32)


def _plain(soft, s):
    """What the 1x render would show: one value per lenslet."""
    y, x = np.mgrid[0:s.H, 0:s.W] * 3.0 + 1
    return np.repeat(direct._at(soft, y, x)[..., None], 3, -1).astype(np.float32)


def test_recovers_detail_and_a_flat_focus_map_is_one_focus():
    scene, soft, raw = _photo(0.3)
    s = direct.collect(raw, BIG, fringe=False)
    plain = _plain(soft, s)
    out = direct.render(s, 0.3, plain).mean(-1)
    m = (slice(45, 285),) * 2
    fine = lambda q: (q - direct._gauss(q, 4.0))[m]                                      # noqa: E731
    err = [np.sqrt(np.mean((fine(q.astype(np.float64)) - fine(scene)) ** 2))
           for q in (direct.enlarge(plain, 3).mean(-1), out)]
    assert err[1] < 0.8 * err[0], err
    same = direct.render(s, np.full((s.H, s.W), 0.3, np.float32), plain).mean(-1)
    assert np.abs(same - out)[m].max() < 1e-3


def test_faint_texture_under_noise_is_left_alone():
    """Half trusting it leaves dark specks: neither the texture nor smooth."""
    _, soft, raw = _photo(0.3)
    r = direct.nearest_lens(BIG, BIG_SIZE)[4]
    fall = np.clip(1.15 - (r / 5.2) ** 2, 0.03, 1)
    faint = (0.4 + 0.1 * (raw / fall - 0.4)) * fall
    noisy = faint * (1 + np.random.default_rng(3).normal(0, 0.12, BIG_SIZE))
    s = direct.collect(noisy.astype(np.float32), BIG, fringe=False)
    plain = _plain(0.4 + 0.1 * (soft - 0.4), s)
    trust = direct.render(s, 0.3, plain, parts=True)[1][45:-45, 45:-45]
    assert trust.mean() < 0.02 and trust.max() < 0.5, (trust.mean(), trust.max())


def test_focus_jump_keeps_the_plain_picture():
    """Where the focus map jumps, the samples fold over each other: no detail there is
    better than a false edge."""
    _, soft, raw = _photo(0.3)
    s = direct.collect(raw, BIG, fringe=False)
    focus = np.full((s.H, s.W), 0.3, np.float32)
    focus[:, s.W // 2:] = 1.4
    trust = direct.render(s, focus, _plain(soft, s), parts=True)[1]
    mid = 3 * (s.W // 2)
    assert trust[60:-60, mid - 2:mid + 2].max() < 0.1 and trust[60:-60, 45:mid - 45].mean() > 0.5


def test_aperture_and_viewpoint():
    _, _, raw = _photo(0.3)
    s = direct.collect(raw, BIG)
    assert direct.stop_down(s, 4.0) is s
    half = direct.stop_down(s, 2.0, 1.0, -0.5)
    assert np.hypot(half.dy - 1.0, half.dx + 0.5).max() <= 2.5 and half.centre == (1.0, -0.5)
    assert direct.stop_down(s, 0.0) is None


def test_hdr_values_above_one_are_not_blown_out():
    _, _, raw = _photo(0.3)
    assert direct.collect(raw * 4, BIG).clip.any() and not direct.collect(raw * 4, BIG, hdr=True).clip.any()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
