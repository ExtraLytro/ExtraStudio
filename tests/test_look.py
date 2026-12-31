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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
