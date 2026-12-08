"""Motion trigger: watch the live view and say when something moves.

The F01's live view (Wi-Fi only) is a 128 x 128 H.264 stream at ~14 frames/s
(measured 2026-12-07). A picture over Wi-Fi takes ~2.5 s and the stream keeps
running through it (one ~1 s gap), so Studio can keep watching while it shoots.

The detector works on a 32 x 32 grey thumbnail of each frame against a slowly
updated background. A cell counts as changed when it differs from the
background by more than the frame's own noise allows, after removing any global
brightness change (compared as log brightness: the camera's auto exposure
scales the whole frame). It fires
when enough of the frame changed for a few frames in a row, then waits out a
cooldown so one movement gives one picture. No Qt here, so it can be tested.
"""
from __future__ import annotations

import numpy as np

SIZE = 32
# share of the frame that must change. On the F01 a still scene peaks at ~1.0%
# and a picture being taken at ~1.7% (measured 2026-12-07); a hand waved in
# front of the camera gave 5-20%.
SENSITIVITY = {"Low": 0.06, "Medium": 0.025, "High": 0.012}


class MotionDetector:
    def __init__(self, area=SENSITIVITY["Medium"], consecutive=3, cooldown=5.0,
                 warmup=10, alpha=0.08, min_level=0.08, k=5.0):
        self.area = float(area)          # fraction of cells that must change
        self.consecutive = int(consecutive)
        self.cooldown = float(cooldown)  # seconds after a trigger before the next
        self.warmup = int(warmup)        # frames to learn the background first
        self.alpha = float(alpha)        # background update rate per quiet frame
        self.min_level = float(min_level)   # smallest change that counts (log units, ~8%)
        self.k = float(k)
        self.reset()

    def reset(self):
        self.bg = None
        self.noise = None
        self.frames = 0
        self.run = 0
        self.last_trigger = -1e9
        self.score = 0.0
        self.relearn = False    # take the scene after a trigger as the new background

    @staticmethod
    def thumb(gray) -> np.ndarray:
        """(H, W) grey image -> SIZE x SIZE block means, as log brightness, so an
        exposure change shifts every cell by the same amount."""
        g = np.asarray(gray, np.float32)
        if g.ndim == 3:
            g = g.mean(-1)
        h, w = (g.shape[0] // SIZE) * SIZE, (g.shape[1] // SIZE) * SIZE
        g = g[:h, :w]
        return np.log(g.reshape(SIZE, h // SIZE, SIZE, w // SIZE).mean((1, 3)) + 8.0)

    def feed(self, gray, t: float) -> bool:
        """Add a frame taken at time `t` (seconds). True when it should shoot."""
        small = self.thumb(gray)
        self.frames += 1
        if self.bg is None:
            self.bg = small.copy()
            return False
        if self.relearn and t - self.last_trigger >= self.cooldown:
            # whatever arrived and stayed is now part of the scene
            self.bg, self.relearn, self.run = small.copy(), False, 0
            return False
        d = small - self.bg
        d = np.abs(d - np.median(d))          # ignore global brightness shifts
        mad = float(np.median(d))
        self.noise = mad if self.noise is None else 0.9 * self.noise + 0.1 * mad
        thr = max(self.k * 1.4826 * self.noise, self.min_level)
        changed = d > thr
        self.score = float(changed.mean())
        moving = self.score >= self.area
        # learn the background where nothing moves, fully during warm-up
        a = 0.5 if self.frames <= self.warmup else self.alpha
        upd = ~changed if moving else np.ones_like(changed)
        self.bg[upd] += a * (small[upd] - self.bg[upd])
        if self.frames <= self.warmup:
            return False
        self.run = self.run + 1 if moving else 0
        if self.run >= self.consecutive and t - self.last_trigger >= self.cooldown:
            self.last_trigger = t
            self.run = 0
            self.relearn = True
            return True
        return False
