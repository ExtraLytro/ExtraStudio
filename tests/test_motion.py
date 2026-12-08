"""Motion trigger on synthetic live-view frames (128 x 128 grey, ~14 fps)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from studio.motion import MotionDetector, SENSITIVITY  # noqa: E402

FPS = 14.0


def _scene(seed=0):
    rng = np.random.default_rng(seed)
    base = np.kron(rng.uniform(40, 200, (16, 16)), np.ones((8, 8)))     # blocky room
    return base, rng


def _run(det, frames):
    return [i for i, f in enumerate(frames) if det.feed(f, i / FPS)]


def test_still_noisy_scene_never_fires():
    base, rng = _scene()
    frames = [base + rng.normal(0, 4, base.shape) for _ in range(400)]
    assert _run(MotionDetector(SENSITIVITY["High"]), frames) == []


def test_exposure_change_is_not_motion():
    base, rng = _scene(1)
    gain = lambda i: 1.0 if i < 100 else (1.25 if i < 200 else 0.8)      # auto exposure steps
    frames = [base * gain(i) + rng.normal(0, 4, base.shape) for i in range(300)]
    assert _run(MotionDetector(SENSITIVITY["Medium"]), frames) == []


def test_object_entering_fires_once_and_staying_is_quiet():
    base, rng = _scene(2)
    frames = []
    for i in range(400):
        f = base + rng.normal(0, 4, base.shape)
        if i >= 100:                         # walks in from the left, stops at x=60
            x = min(60, (i - 100) * 4)
            f[40:90, x:x + 30] = 250
        frames.append(f)
    hits = _run(MotionDetector(SENSITIVITY["Medium"], cooldown=5.0), frames)
    assert len(hits) == 1 and 100 <= hits[0] <= 105, hits


def test_sensitivity_sets_the_size_that_counts():
    base, rng = _scene(3)
    frames = []
    for i in range(200):
        f = base + rng.normal(0, 4, base.shape)
        if 100 <= i < 140:                   # a small thing (~1.5% of the frame) moving
            x = (i - 100) * 2
            f[60:76, x:x + 16] = 250
        frames.append(f)
    assert _run(MotionDetector(SENSITIVITY["Low"]), frames) == []
    assert len(_run(MotionDetector(SENSITIVITY["High"]), frames)) >= 1


def test_repeated_motion_fires_again_after_cooldown():
    base, rng = _scene(4)
    frames = []
    for i in range(500):
        f = base + rng.normal(0, 4, base.shape)
        for start in (100, 300):             # two separate passes
            if start <= i < start + 30:
                x = (i - start) * 4
                f[30:100, x:x + 24] = 10
        frames.append(f)
    hits = _run(MotionDetector(SENSITIVITY["Medium"], cooldown=3.0), frames)
    assert len(hits) == 2 and hits[0] < 110 and 300 <= hits[1] < 310, hits


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} motion tests passed")
