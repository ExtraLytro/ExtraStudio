"""Grid-origin refinement on synthetic lenslet images with a known true origin.

    .venv/Scripts/python tests/test_calib_refine.py
"""
import dataclasses
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from extralytro import calib_refine  # noqa: E402
from extralytro.decode import GridSpec  # noqa: E402

BLACK = 168.0
N = 1200


def _grid(oy=9.42, ox=13.31):
    return GridSpec(pitch=10.0, oy=oy, ox=ox, ny=136, nx=118, samples=9,
                    rotation=0.003312, hexgrid=True, row_pitch=8.6628)


def _lenslet_image(true, level=1500.0, seed=0, scene=True):
    """Hex lenslet discs centred on `true`'s lattice, times a scene, plus noise."""
    rng = np.random.default_rng(seed)
    b1, b2 = calib_refine.lattice_vectors(true)
    B = np.column_stack([b1, b2])
    yy, xx = np.mgrid[0:N, 0:N].astype(np.float64)
    ab = np.linalg.inv(B) @ np.stack([xx.ravel() - true.ox, yy.ravel() - true.oy])
    fl = np.floor(ab)
    r = np.full(xx.size, np.inf)
    for da in (0, 1):                      # nearest centre among the cell corners
        for db in (0, 1):
            c = B @ (fl + np.array([[da], [db]]))
            d = np.stack([xx.ravel() - true.ox, yy.ravel() - true.oy]) - c
            r = np.minimum(r, np.hypot(d[0], d[1]))
    disc = np.clip(1 - (r / 5.2) ** 2, 0.03, 1).reshape(N, N)
    img = disc
    if scene:                              # edges, gradient and a dark corner
        sc = 0.3 + 0.7 * (xx / N)
        sc[200:500, 300:700] *= 3.0
        sc[800:, :400] *= 0.05
        img = img * sc
    bayer = np.ones((N, N))
    bayer[0::2, 0::2] = 0.6                # colour mosaic
    bayer[1::2, 1::2] = 1.4
    v = BLACK + level * img * bayer
    v += rng.normal(0, 3 + 0.02 * np.sqrt(np.maximum(v - BLACK, 0)), v.shape)
    return np.clip(np.round(v), 0, 4095).astype(np.float32)


def _err(g, true):
    return abs(g.oy - true.oy), abs(g.ox - true.ox)


def test_finds_true_origin_bright_and_dark():
    meta = _grid()
    true = dataclasses.replace(meta, oy=meta.oy + 2.67, ox=meta.ox - 0.14)
    for level in (2500.0, 120.0, 25.0):    # bright, dim, very dim (near black)
        img = _lenslet_image(true, level=level, seed=int(level))
        g = calib_refine.refine_origin(img, meta, patch=1000, black=BLACK)
        ey, ex = _err(g, true)
        assert ey < 0.15 and ex < 0.15, (level, g.oy, g.ox, true.oy, true.ox)


def test_estimates_black_when_not_given():
    meta = _grid()
    true = dataclasses.replace(meta, oy=meta.oy - 1.3, ox=meta.ox + 3.1)
    img = _lenslet_image(true, level=800.0, seed=3)
    g = calib_refine.refine_origin(img, meta, patch=1000)
    ey, ex = _err(g, true)
    assert ey < 0.2 and ex < 0.2, (g.oy, g.ox, true.oy, true.ox)


def test_same_answer_for_every_exposure_of_a_scene():
    """The HDR bug: frames of one bracket must decode on the same grid."""
    meta = _grid()
    true = dataclasses.replace(meta, oy=meta.oy + 2.6)
    got = [calib_refine.refine_origin(_lenslet_image(true, level=lv, seed=i), meta,
                                      patch=1000, black=BLACK)
           for i, lv in enumerate((60.0, 240.0, 960.0))]
    oys = [g.oy for g in got]
    oxs = [g.ox for g in got]
    assert max(oys) - min(oys) < 0.15 and max(oxs) - min(oxs) < 0.15, (oys, oxs)


def test_black_frame_keeps_metadata_grid():
    meta = _grid()
    rng = np.random.default_rng(1)
    img = (BLACK + rng.normal(0, 3, (N, N))).astype(np.float32)
    g = calib_refine.refine_origin(img, meta, patch=1000, black=BLACK)
    assert (g.oy, g.ox) == (meta.oy, meta.ox)


def test_fold_cell_shows_a_centred_disc_on_the_true_grid():
    true = _grid()
    P, B = calib_refine.fold_cell(_lenslet_image(true, scene=False), true, patch=1000,
                                  black=BLACK)
    dy, dx, contrast = calib_refine.disc_offset(P, B)
    assert abs(dy) < 0.1 and abs(dx) < 0.1 and contrast > 3, (dy, dx, contrast)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "calib_refine tests passed")
