"""Offline tests for cleaning up measured depth (extralytro.depthvote).

    python tests/test_depthvote.py     (needs numpy)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from extralytro import depthvote  # noqa: E402

H, W = 120, 150
TRUE = np.full((H, W), -0.4, np.float32)
TRUE[35:85, 50:100] = 0.6                       # a near square before a wall
PHOTO = np.where(TRUE[..., None] > 0, np.float32([0.7, 0.3, 0.2]), np.float32([0.3, 0.4, 0.5]))


def _measured(stray=0.15, seed=0):
    rng = np.random.default_rng(seed)
    m = TRUE + rng.normal(0, 0.08, TRUE.shape)
    wrong = rng.random(TRUE.shape) < stray
    return np.where(wrong, rng.uniform(-1.5, 1.5, TRUE.shape), m).astype(np.float32)


def test_stray_measurements_are_outvoted_and_edges_stay():
    m = _measured()
    d, sure = depthvote.clean(m, np.ones_like(m), PHOTO)
    assert np.abs(d - TRUE).mean() < 0.15 * np.abs(m - TRUE).mean()
    assert np.abs(d - TRUE)[30:90, 45:105].max() < 0.3      # also right at the square's edge
    assert sure.min() > 0.9


def test_no_depth_comes_from_the_photo():
    """Shapes the views saw no depth in stay out, however plain in the photo."""
    photo = PHOTO.copy()
    photo[10:30, 10:40] = 0.9
    m = np.random.default_rng(1).normal(-0.4, 0.05, TRUE.shape).astype(np.float32)
    d, _ = depthvote.clean(m, np.ones_like(m), photo)
    assert np.ptp(d) < 0.12 and abs(np.median(d) + 0.4) < 0.02


def test_says_where_it_is_unsure():
    m, trust = np.random.default_rng(1).normal(-0.4, 0.05, TRUE.shape).astype(np.float32), np.ones(TRUE.shape, np.float32)
    trust[:, 110:] = 0                          # nothing measured there
    _, sure = depthvote.clean(m, trust, np.zeros((H, W, 3), np.float32))
    assert sure[:, :90].min() > 0.9 and sure[:, 130:].max() < 0.1
    noise = np.random.default_rng(2).uniform(-1.5, 1.5, TRUE.shape).astype(np.float32)
    _, sure = depthvote.clean(noise, np.ones_like(noise), np.zeros((H, W, 3), np.float32))
    assert sure.mean() < 0.4                    # plenty of votes, no agreement


def test_rim_where_views_look_past_the_picture():
    m = depthvote.inside(np.full((40, 40), 1.0, np.float32), 3)
    assert m[3, 20] == 0 and m[4, 20] == 1 and m[20, -4] == 0
    assert depthvote.inside(np.zeros((40, 40), np.float32), 3)[1, 1] == 1


def test_overexposed_spots_have_no_vote():
    y, x = (v.ravel().astype(np.float32) for v in np.mgrid[0:30, 0:30])

    class S:
        H, W, ly, lx, clip = 30, 30, y, x, (y == 10) & (x == 12)
    u = depthvote.unclipped(S)
    assert u[8:13, 10:15].max() == 0 and u.sum() == 900 - 25


def test_doubt_where_the_sides_disagree():
    sure = np.ones(TRUE.shape, np.float32)
    rng = np.random.default_rng(4)
    same = [TRUE + rng.normal(0, 0.01, TRUE.shape) for _ in range(4)]
    s, share = depthvote.doubt(TRUE, sure, same)
    assert s.min() > 0.9 and share == 0
    off = [m.copy() for m in same]
    off[0][:, :60] += 0.8                       # seen from the left, much of it is elsewhere
    s, share = depthvote.doubt(TRUE, sure, off)
    assert s[:, :60].max() < 0.1 and s[:, 60:].min() > 0.9 and share > depthvote.POOR
    half, _ = depthvote.doubt(TRUE, sure, [depthvote.halve(m) for m in off])
    assert half.shape == TRUE.shape and ((half < 0.5) == (s < 0.5)).mean() > 0.98
    # the same small differences matter when the whole photo is hardly any deeper
    s, share = depthvote.doubt(TRUE * 0.03, sure, same)
    assert share > depthvote.POOR
    assert depthvote.doubt(TRUE, np.zeros_like(sure), same)[1] == 1       # nothing measured


def test_halve():
    a = np.arange(15, dtype=np.float32).reshape(3, 5)
    assert depthvote.halve(a).tolist() == [[3, 5, 6.5], [10.5, 12.5, 14]]
    assert depthvote.halve(np.ones((5, 4, 3))).shape == (3, 2, 3)


def test_sides_are_halves():
    for use in depthvote.sides(7):
        assert use.sum() == 28 and use[3, 3]


def test_box_is_the_plain_mean():
    a = np.random.default_rng(3).random((20, 26, 2)).astype(np.float32)
    p = np.pad(a, [(4, 4), (4, 4), (0, 0)], mode="edge")
    want = np.stack([[p[y:y + 9, x:x + 9].mean((0, 1)) for x in range(26)] for y in range(20)])
    assert np.abs(depthvote._box(a, 4) - want).max() < 1e-5


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
