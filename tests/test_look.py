"""Contrast and shading like Lytro Desktop's. Run: python tests/test_look.py"""
import os
import sys
from types import SimpleNamespace
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np  # noqa: E402
from extralytro import color, look  # noqa: E402

CC = SimpleNamespace(wb=(1.1, 1.0, 1.3), gamma=0.41666, black=168.0, white=4095.0,
                     ccm=[3.11, -1.94, -0.17, -0.36, 1.64, -0.28, 0.08, -1.16, 2.08])


def test_strength_zero_is_todays_picture():
    im = np.random.default_rng(0).random((40, 50, 3)).astype(np.float32)
    assert np.abs(look.develop(im, CC, 1.2, 0.0) - color.develop(im, CC, exposure=1.2)).max() < 1e-3


def test_black_and_white_stay_and_order_is_kept():
    v = np.linspace(0, 1, 500)
    c = look.curve(v, CC.gamma)
    assert c[0] < 1e-3 and 0.8 < c[-1] < 0.9 and (np.diff(c) >= 0).all()
    assert look.curve(np.array([1.3]), CC.gamma)[0] > 0.99       # the shoulder leaves room above 1
    c = look.curve(v, CC.gamma, shoulder=False)
    assert c[0] == 0 and abs(c[-1] - 1) < 1e-6 and (np.diff(c) >= 0).all()


def test_grey_stays_grey():
    grey = np.ones((30, 30, 1)) * np.linspace(0.02, 1.5, 30)[None, :, None]
    m = np.asarray(CC.ccm).reshape(3, 3)
    out = look.develop(grey * (np.linalg.inv(m) @ np.ones(3)) / np.asarray(CC.wb), CC, 1.0)
    assert np.ptp(out, axis=-1).max() < 5e-3


def test_white_balance_makes_a_grey_scene_grey():
    a, b = look.LIGHT
    light = np.array([1.05, 1.0, np.exp(a + b * np.log(1.05))])
    scene = np.random.default_rng(0).uniform(0.1, 0.5, (200, 200, 1)) * np.ones(3)
    cam = SimpleNamespace(**{**vars(CC), "wb": (1.05, 1.0, 1.25)})      # the camera's: too yellow
    raw = scene @ np.linalg.inv(np.asarray(CC.ccm).reshape(3, 3)).T / light
    got = np.array(look.white_balance(raw, cam))
    assert np.abs(got / light - 1).max() < 0.05
    assert abs(got[2] / light[2] - 1) < abs(1.25 / light[2] - 1) / 2


def test_exposure_has_a_floor_and_a_ceiling():
    assert 1.1 < look.exposed(0.73) < 1.4          # blown-out sky: the rest isn't left dark
    assert 2.9 < look.exposed(3.0) < 3.1           # in between: as it is
    assert 14 < look.exposed(100.0) < 16           # shot in the dark: stays dark
    assert look.exposed(0.73, 0.0) == 0.73         # "Camera colours" is unchanged


def test_hdr_highlights_are_rolled_off():
    im = np.ones((20, 20, 1)) * np.linspace(0.1, 4, 20)[None, :, None] * np.ones(3)
    want = color.develop(im, CC, exposure=0.8, white=3.0)
    assert np.abs(look.develop(im, CC, 0.8, 0.0, white=3.0) - want).max() < 1e-3


def test_white_balance_follows_warm_lamps():
    """Lamp-lit kitchens: Lytro Desktop went about 0.17 (ln red) past the camera's setting."""
    a, b = look.LIGHT
    light = np.array([0.80, 1.0, np.exp(a + b * np.log(0.80))])
    scene = np.random.default_rng(0).uniform(0.1, 0.5, (200, 200, 1)) * np.ones(3)
    cam = SimpleNamespace(**{**vars(CC), "wb": (0.93, 1.0, 1.30)})
    raw = scene @ np.linalg.inv(np.asarray(CC.ccm).reshape(3, 3)).T / light
    assert np.abs(np.array(look.white_balance(raw, cam)) / light - 1).max() < 0.08


def test_white_balance_reaches_a_2700k_bulb():
    """The camera's setting barely moves for one: white doors came out pink. A scene that
    is plausible near its setting stays there."""
    cam = SimpleNamespace(**{**vars(CC), "wb": (0.95, 1.0, 1.29)})
    to_raw = np.linalg.inv(np.asarray(CC.ccm).reshape(3, 3)).T
    scene = np.random.default_rng(0).uniform(0.1, 0.5, (200, 200, 1)) * np.ones(3)
    lamp = np.array([0.70, 1.0, 2.05])                      # three white doors, measured
    got = np.array(look.white_balance(scene @ to_raw / lamp, cam))
    assert np.abs(np.log(got / lamp)).max() < 0.08, got
    day = np.array([1.0, 1.0, np.exp(look.LIGHT[0])])
    scene[:, :150] *= (1.0, 0.75, 0.45)                     # mostly wooden floor, in daylight
    got = np.array(look.white_balance(scene @ to_raw / day, cam))
    assert np.abs(np.log(got / day)).max() < 0.12, got


def test_in_sunlight_the_camera_counts_for_more():
    """Lawns and trees: with little grey about, greens came out cool and skin pink."""
    cam = SimpleNamespace(**{**vars(CC), "wb": (1.15, 1.0, 1.22)})
    to_raw = np.linalg.inv(np.asarray(CC.ccm).reshape(3, 3)).T
    scene = np.random.default_rng(0).uniform(0.1, 0.5, (200, 200, 1)) * np.ones(3)
    off = np.array([1.05, 1.0, np.exp(look._light(np.log(1.05)))])    # grey for another light
    near = [abs(np.log(look.white_balance(scene @ to_raw / off, cam, gain)[0] / 1.15))
            for gain in (4.0, look.GAIN_MAX)]
    assert near[0] < near[1] - 0.005, near                             # in the dark it counts as before


def test_white_wall_by_a_lamp_stays_white():
    """Where only red is full on the sensor, it was at least as bright as the others."""
    wb = np.array([0.72, 1.0, 2.1])
    wall = np.linspace(0.3, 1.0, 60)[None, :, None] / wb * np.ones((60, 1, 1))
    out = look.develop(np.minimum(wall, 1.0).astype(np.float32), CC, 0.9, wb=wb)
    want = look.develop(wall.astype(np.float32) * 0.7, CC, 0.9 / 0.7, wb=wb)           # nothing full
    assert np.ptp(want, axis=-1).max() < 0.02 and np.ptp(out, axis=-1).max() < 0.06, np.ptp(out, axis=-1).max()
    leaf = np.ones((60, 60, 3), np.float32) * (0.2, 0.5, 0.1)                           # nothing full: untouched
    assert np.array_equal(look._refill(leaf, leaf), leaf)


def test_a_red_shirt_in_the_sun_keeps_its_colour():
    """Folds where red is full get it back from the rest of the shirt; white stays white."""
    light = np.full((330, 330, 1), 0.5) + 1.0 * (np.arange(330) % 110 < 40)[None, :, None]
    shirt = (light * (1.0, 0.4, 0.35)).astype(np.float32)
    seen = np.minimum(shirt, 1.0)
    wb = np.asarray(CC.wb, np.float32)
    got = look._true_red(seen * wb, seen)[20:-20, 20:-20, 0]
    want = (shirt * wb)[20:-20, 20:-20, 0]
    off = np.abs(got - want)[:, (np.arange(330) % 110 < 36)[20:-20]].mean()
    assert off < 0.15 * 1.5, off                                # it was a third too dark
    grey = np.minimum(light / wb, 1.0).astype(np.float32)
    tint = [np.ptp(look.develop(grey, CC, 1.0, wb=wb), axis=-1).mean()]
    keep, look._true_red = look._true_red, lambda x, raw: x
    try:
        tint.append(np.ptp(look.develop(grey, CC, 1.0, wb=wb), axis=-1).mean())
    finally:
        look._true_red = keep
    assert tint[0] < tint[1] + 0.005, tint                      # no pinker than without
    dim = shirt * 0.4                                           # nothing full: untouched
    assert np.array_equal(look._true_red(dim, dim), dim)


def test_glow_of_a_flame_is_warm_and_white_stays_white():
    y, x = np.mgrid[:330, :330]
    far = np.hypot(y - 165, x - 165)
    raw = np.ones((330, 330, 3), np.float32) * (0.6, 0.5, 0.3)          # a lit cake
    raw[far < 30] = (1.1, 1.1, 0.8)                                     # its glow
    raw[far < 8] = 1.2                                                  # the flame
    out = np.ones_like(raw)
    out[far >= 30] = (0.9, 0.75, 0.6)
    got = look._glow(out, raw)
    ring = got[(far > 23) & (far < 28)]
    assert (ring[:, 2] < 0.9).all() and (ring[:, 0] > 0.97).all(), ring.mean(0)
    assert got[far < 5].min() > 0.99
    cool = np.ones_like(raw)
    cool[far >= 30] = (0.7, 0.72, 0.75)                                 # a cloud
    assert np.abs(look._glow(cool, raw) - cool).max() < 1e-6


def test_colour_fades_where_the_sensor_cannot_tell():
    tint = np.array([1.3, 0.9, 0.8], np.float32)
    def colour(level, gain):
        out = look.develop(np.full((40, 40, 3), level, np.float32) * tint, CC, 8.0, gain=gain)[20, 20]
        return np.ptp(out) / max(out.max(), 1e-6)
    assert colour(0.0008, look.GAIN_MAX) < 0.75 * colour(0.0008, 0)
    assert colour(0.02, look.GAIN_MAX) > 0.97 * colour(0.02, 0)         # measured well enough
    assert colour(0.0015, 1.0) > 0.97 * colour(0.0015, 0)               # low gain: a finer black level


def test_dark_colours_are_richer_than_the_same_colour_in_the_light():
    im = np.ones((30, 30, 3), np.float32) * (0.50, 0.40, 0.45)
    im[:15] *= 0.12
    out = look.develop(im, CC, 1.3)
    spread = [np.ptp(out[y, 15]) / out[y, 15].max() for y in (5, 25)]
    assert spread[0] > 1.3 * spread[1]


def test_only_a_pale_photo_gets_deeper_shadows():
    def shot(dark, bright, share=0.7, grain=0.05):
        im = np.ones((120, 120, 3), np.float32) * bright
        im[:, :int(120 * share)] = dark
        return im * np.random.default_rng(0).normal(1, grain, (120, 120, 1)).astype(np.float32)
    stone = shot(0.10, 0.7)                             # nothing dark, on bright ground
    p = look.paleness(stone, CC, 1.3)
    assert p > 0.1
    a, b = look.develop(stone, CC, 1.3), look.develop(stone, CC, 1.3, pale=p)
    left, right = np.s_[20:100, 10:70], np.s_[20:100, 95:110]
    assert b[left].mean() < a[left].mean() - 0.05
    assert b[left].mean(-1).std() > 1.2 * a[left].mean(-1).std()    # more contrast in the stone
    assert np.abs(b[right] - a[right]).max() < 0.02     # the bright ground stays
    assert look.paleness(shot(0.01, 0.7), CC, 1.3) == 0         # has dark parts
    assert look.paleness(shot(0.3, 0.3), CC, 1.3) == 0          # one even surface
    assert look.paleness(stone / 8, CC, 10.4) == 0              # shot in the dark
    y = np.linspace(0, 1, 500)[:, None, None] * np.ones(3)
    assert np.diff(look.deepen(y, 1.0)[:, 0, 0]).min() >= 0     # never turns tones around


def test_colour_boost_keeps_the_hue_and_does_not_clip():
    im = np.full((30, 30, 3), 0.25, np.float32)
    im[:15] = (0.55, 0.32, 0.16)
    im[15:] = (0.9, 0.35, 0.12)
    keep = look.COLOUR
    try:
        look.COLOUR = 1.0
        a = look.develop(im, CC, 1.3)
        look.COLOUR = 1.3
        b = look.develop(im, CC, 1.3)
    finally:
        look.COLOUR = keep
    for y in (5, 25):
        p, q = a[y, 15] - np.median(a[y, 15]), b[y, 15] - np.median(b[y, 15])
        assert np.ptp(b[y, 15]) >= np.ptp(a[y, 15]) - 1e-6
        assert np.abs(p / np.ptp(p) - q / np.ptp(q)).max() < 1e-3
    assert b.min() >= min(0.0, a.min()) - 1e-4 and b.max() <= max(1.0, a.max()) + 1e-4


def test_blown_out_sky_is_neutral_and_bright():
    im = np.full((40, 40, 3), 0.2, np.float32)
    im[:20] = 1.2                                       # full on the sensor in every colour
    out = look.develop(im, CC, 1.1)[5, 20]
    assert out.min() > 0.93 and out.max() - out.min() < 0.01
    dim = look.develop(im * 0.5, CC, 1.1, full=0.5)[5, 20]       # exposure turned down one stop
    assert dim.max() - dim.min() < 0.01


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
