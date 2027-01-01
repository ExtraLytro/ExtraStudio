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


def test_close_things_keep_their_detail_in_a_clean_photo():
    """All-in-focus at close focus, where the samples lie a bit unevenly."""
    scene, soft, raw = _photo(1.4)
    s = direct.collect(raw, BIG)
    near = np.full((s.H, s.W), 1.4, np.float32)
    # the 1x picture as the app makes it: views shifted back and averaged, so a bit blurred
    y, x = np.mgrid[:s.H, :s.W].astype(np.float32)
    plain = 0.0
    for a, b in [(a, b) for a in range(-4, 5) for b in range(-4, 5) if a * a + b * b <= 17]:
        a, b = 1.4 * a, 1.4 * b
        plain = plain + direct._at(direct._at(soft, (y + a) * 3 + 1, (x + b) * 3 + 1), y - a, x - b) / 57
    plain = np.repeat(plain[..., None], 3, -1).astype(np.float32)
    before, direct.EVEN_NEAR = direct.EVEN_NEAR, direct.EVEN
    try:
        was, strict = direct.render(s, near, plain, parts=True)[:2]
    finally:
        direct.EVEN_NEAR = before
    now, loose = direct.render(s, near, plain, parts=True)[:2]
    c = (slice(30, -30),) * 2
    assert loose[c].mean() > strict[c].mean() + 0.05, (loose[c].mean(), strict[c].mean())
    h, w = now.shape[:2]
    err = [np.abs(o.mean(-1) - scene[:h, :w])[c].mean() for o in (was, now)]
    assert err[1] < 0.9 * err[0], err                           # and it is real


def test_detail_reaches_the_border():
    """Near the border one half of the main lens sees nothing: the other pair decides."""
    scene, soft, raw = _photo(0.3)
    s = direct.collect(raw, BIG, fringe=False)
    plain = _plain(soft, s)
    out, trust = direct.render(s, 0.3, plain, parts=True, learned=False)[:2]
    H, W = trust.shape
    y, x = np.mgrid[:H, :W]
    d = np.minimum(np.minimum(y, x), np.minimum(H - 1 - y, W - 1 - x))
    rim = (d >= 8) & (d < 12)
    fine = lambda q: (q - direct._gauss(q.astype(np.float64), 4.0))[rim]                  # noqa: E731
    err = [np.sqrt(np.mean((fine(q) - fine(scene[:H, :W])) ** 2))
           for q in (direct.enlarge(plain, 3).mean(-1), out.mean(-1))]
    assert trust[rim].mean() > 0.5 and err[1] < 0.88 * err[0], (trust[rim].mean(), err)


def test_subject_at_focus_zero_gets_its_detail_a_step_beside_it():
    scene, soft, raw = _photo(0.01)
    s = direct.collect(raw, BIG, fringe=False)
    plain = _plain(soft, s)
    at, moved = (direct.render(s, f, plain, parts=True, learned=False)[:2] for f in (0.01, direct.off_zero(0.01)))
    H, W = moved[1].shape
    fine = lambda q: (q - direct._gauss(q.astype(np.float64), 4.0))[36:-36, 36:-36]       # noqa: E731
    err = [np.sqrt(np.mean((fine(q.mean(-1)) - fine(scene[:H, :W])) ** 2)) for q in (at[0], moved[0])]
    assert moved[1].mean() > at[1].mean() + 0.2 and err[1] < 0.9 * err[0], (at[1].mean(), moved[1].mean(), err)


def test_off_zero():
    d = direct.OFF_ZERO
    assert direct.off_zero(0.0) == np.float32(d) and direct.off_zero(-0.01) == -np.float32(d)
    assert direct.off_zero(-0.5) == -0.5 and direct.off_zero(0.3) == np.float32(0.3)
    line = np.linspace(-0.5, 1.0, 1501, dtype=np.float32)[None]
    out = direct.off_zero(line)[0]
    assert np.all(np.diff(out) >= -1e-6)                    # no fold, no jump
    assert np.diff(out).max() < 0.005 and np.abs(out - line[0]).max() < 2 * d + 1e-3
    assert np.mean(np.abs(out) < 0.05) < 0.04               # only on the way across
    assert np.allclose(direct.off_zero(-line), -out[None])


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


def test_dim_photo_clean_up_harms_neither_plain_areas_nor_texture():
    scene, soft, raw = _photo(0.3)
    rng = np.random.default_rng(0)
    for flat in (True, False):
        k = 0.012 / raw.mean()
        light = (np.full_like(raw, raw.mean()) if flat else raw) * k
        dim = (light + rng.normal(size=raw.shape) * np.sqrt(0.0055 * light + 2e-5)).astype(np.float32)
        s = direct.collect(dim, BIG, flat=False, fringe=False)
        plain = np.full((s.H, s.W, 3), 0.012, np.float32) if flat else _plain(soft * k, s)
        plain = plain + rng.normal(0, 0.0008, plain.shape).astype(np.float32)
        out = [direct.render(s, 0.3, plain, learned=q).mean(-1) / k for q in (False, True)]
        H, W = out[0].shape
        want = raw.mean() if flat else scene[:H, :W]
        err = [np.sqrt(np.mean((q - want)[36:-36, 36:-36] ** 2)) for q in out]
        assert err[1] < max(1.1 * err[0], 0.02 * raw.mean()), (flat, err)


def test_dim_clean_up_leaves_plain_walls_alone():
    wall = np.ones((150, 210, 3), np.float32) * (0.7, 1.3, 1.0)          # raw colours: grey isn't equal
    wall[:, 130:] *= 0.1                                                # something dark in front of it
    yy, xx = np.mgrid[:150, :210]
    cloud = 0.06 + 0.03 * np.sin(xx / 15) * np.cos(yy / 15)
    change = np.repeat(cloud[..., None], 3, -1).astype(np.float32)       # equal in each colour = pink
    change[:, 128:132] += 0.3                                           # and it firms up the edge
    got = direct._only_detail(wall, change)
    assert np.abs(got[20:-20, 20:90]).max() < 0.005                     # the wall is as it was
    assert np.abs(got[20:-20, 90:115]).max() < 0.05                     # and there's no halo
    assert got[20:-20, 129:131].mean() > 0.15                           # the edge is still firmer


def test_leaves_get_more_contrast_and_skin_does_not():
    rng = np.random.default_rng(5)
    y = direct._gauss(rng.normal(size=(150, 150)).astype(np.float32), 3.0)
    y = 0.45 + 0.05 * y / y.std()
    one = np.ones_like(y)
    for colour, more in (((0.85, 1.2, 0.6), True), ((1.25, 0.95, 0.8), False), ((1.0, 1.0, 1.0), False)):
        img = (y[..., None] * np.array(colour, np.float32)).astype(np.float32)
        got = np.std(direct._leaves(img, img.mean(-1), one) * one)
        assert (got > 0.002) == more, (colour, got)
        assert np.std(direct._leaves(img, img.mean(-1), 0 * one) * one) < 1e-6      # not where nothing is confirmed


def test_wide_colour_blotches_go_only_where_colour_is_a_guess():
    rng = np.random.default_rng(0)
    for noise, left in ((0.35, 0.45), (0.02, 1.01)):
        rest = rng.normal(0, noise, (128, 128, 3)).astype(np.float32)
        rest += np.stack([direct._gauss(rng.normal(0, noise, (128, 128)).astype(np.float32), 6.0) * 8
                          for _ in range(3)], -1)
        rest -= rest.mean(-1, keepdims=True)
        rest[:, 64:] += np.float32([0.6, -0.2, -0.4])                       # a real colour edge
        out = direct._even_colour(np.repeat(np.repeat(1 + rest, 3, 0), 3, 1) * 0.01, 3)[1::3, 1::3]
        out = out / out.mean(-1, keepdims=True) - 1

        def wide(a):
            a = np.stack([direct._gauss(a[..., c], 4.0) for c in range(3)], -1)[12:-12]
            return np.mean([a[:, k].std((0, 1)).mean() for k in (slice(12, 52), slice(76, 116))])
        assert wide(out) < left * wide(rest), (noise, wide(out), wide(rest))
        step = (out[:, 76:116].mean((0, 1)) - out[:, 12:52].mean((0, 1)))[0]
        want = (rest[:, 76:116].mean((0, 1)) - rest[:, 12:52].mean((0, 1)))[0]
        assert abs(step - want) < 0.2 * want, (noise, step, want)


def test_no_detail_beyond_the_focus_range():
    scene, soft, raw = _photo(1.5)
    s = direct.collect(raw, BIG, fringe=False)
    plain = _plain(soft, s)
    want = direct.enlarge(plain, 3).mean(-1)

    def added(at):
        out = direct.render(s, np.full((s.H, s.W), at, np.float32), plain).mean(-1)
        return np.abs(out - want)[36:-36, 36:-36].mean()
    assert added(1.5) < 0.1 * added(1.35), (added(1.5), added(1.35))


def test_dim_blur_beyond_the_focus_range_keeps_its_brightness():
    """clean() turned it pale when told the coverage was uneven there."""
    scene, soft, raw = _photo(1.5)
    k, rng = 0.012 / raw.mean(), np.random.default_rng(0)
    dim = (raw * k + rng.normal(size=raw.shape) * np.sqrt(0.0055 * raw * k + 2e-5)).astype(np.float32)
    s = direct.collect(dim, BIG, fringe=False)
    plain = _plain(soft * k, s)
    out = direct.render(s, np.full((s.H, s.W), 1.5, np.float32), plain)[36:-36, 36:-36]
    want = direct.enlarge(plain, 3)[36:-36, 36:-36]
    assert abs(out.mean() / want.mean() - 1) < 0.05 and np.abs(out - want).mean() < 0.15 * want.mean()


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


def test_finish_leaves_untrusted_fine_detail_alone():
    x = np.arange(60)
    fine = np.repeat((0.5 + 0.05 * (x % 2 * 2 - 1))[None, :, None], 60, 0).repeat(3, -1).astype(np.float32)
    broad = np.repeat((0.5 + 0.05 * np.sin(x / 2.5))[None, :, None], 60, 0).repeat(3, -1).astype(np.float32)
    no, yes = np.zeros((60, 60), np.float32), np.ones((60, 60), np.float32)

    def gain(im, trust, **k):
        return float(direct.finish(im, trust, **k)[20:40, 20:40].std() / im[20:40, 20:40].std())
    assert gain(fine, yes) > gain(fine, no) + 0.3           # finest detail: only where trusted
    assert gain(broad, no) > 1.1                            # broader detail: everywhere
    assert abs(gain(broad, no, broad=0.0) - 1) < 1e-4       # but not in a very noisy picture
    assert np.abs(direct.finish(fine, yes, 0.0) - fine).max() < 1e-6


def test_colour_blotches_go_and_colour_edges_stay():
    rng = np.random.default_rng(0)
    clean = np.ones((80, 80, 3), np.float32) * (0.30, 0.30, 0.30)
    clean[:, 40:] = (0.42, 0.26, 0.22)                      # same brightness, other colour
    small = clean + rng.normal(0, 0.012, clean.shape)
    small *= (clean.mean(-1) / small.mean(-1))[..., None]   # noise in the colour only
    big = np.repeat(np.repeat(small, 3, 0), 3, 1).astype(np.float32)
    want = np.repeat(np.repeat(clean, 3, 0), 3, 1)
    out = direct._even_colour(big, 3)
    flat = np.s_[30:-30, 30:90]

    def blotches(q):
        return np.stack([direct._gauss((q - want)[..., c].astype(np.float32), 3.0) for c in range(3)], -1)[flat].std()
    assert blotches(out) < 0.4 * blotches(big)
    across = out[30:-30, :, 0].mean(0)
    assert across[126] - across[113] > 0.9 * 0.12           # as sharp as before
    assert np.abs(out.mean(-1) - big.mean(-1)).max() < 1e-3    # brightness untouched


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
