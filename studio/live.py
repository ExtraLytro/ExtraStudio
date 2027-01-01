"""Live 3x: refocus and change the viewpoint at the detail of the 3x render.

A full 3x render takes seconds per focus setting. This makes one, with everything in
focus, and uses it for all settings: where the chosen focus is sharp its detail is
blended into the quick 1x view, and for another viewpoint it is moved by the focus map.
Tested on 12 simulated scenes with known truth, clean and dim: refocusing comes out about
as close to the truth as a full render at that focus, a moved viewpoint closer than
upscaling the views with a neural network did, on all 12.
"""
from __future__ import annotations
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import numpy as np

from extralytro import direct, pipeline

VERSION = 1                 # bump when the 3x render changes: saved ones are made again
SHARP = (0.1, 0.4)          # distance from the chosen focus: below = its detail shows in
#                             full, above = blurred. At full aperture; further at smaller
FILE = "live3x.npz"


class Live:
    """One photo's all-in-focus 3x picture, ready to be looked at in any way."""

    def __init__(self, plain, big, trust, slope):
        self.plain, self.big, self.trust, self.slope = plain, big, trust, slope
        self._done = None           # (edits, the big picture with them)
        self._small = None          # (view, edits, the 1x picture with them)

    # -- making, keeping -------------------------------------------------
    @classmethod
    def make(cls, lf, progress=None):
        """From the sensor pixels (some 20 s), or None where there are none."""
        def part(a, b):
            return (lambda p: progress(a + (b - a) * p)) if progress else None
        with ThreadPoolExecutor(1) as other:        # neither needs the other
            samples = other.submit(lf.samples)
            plain = lf.all_in_focus_linear(progress=part(0, 0.3))
            samples.result()
        got = lf._direct(lf.full_view(), lf.dff[0], plain, part(0.3, 1.0))
        return got and cls(plain, got[0], got[1], lf.dff[0])

    def save(self, folder):
        try:
            os.makedirs(folder, exist_ok=True)
            p = os.path.join(folder, FILE)
            tmp = p + ".tmp.npz"
            np.savez(tmp, version=np.array([VERSION, pipeline.DECODE_VERSION]),
                     plain=self.plain.astype(np.float16), big=self.big.astype(np.float16),
                     trust=(np.clip(self.trust, 0, 1) * 255 + 0.5).astype(np.uint8), slope=self.slope.astype(np.float32))
            os.replace(tmp, p)
        except OSError:
            pass                    # a full disk: made again next time

    @classmethod
    def read(cls, folder, shape):
        """The saved one for a photo of `shape` (1x pixels), or None."""
        try:
            with np.load(os.path.join(folder, FILE)) as z:
                if tuple(z["version"]) != (VERSION, pipeline.DECODE_VERSION) or z["slope"].shape != tuple(shape):
                    return None
                return cls(z["plain"].astype(np.float32), z["big"].astype(np.float32),
                           z["trust"].astype(np.float32) / 255, z["slope"])
        except Exception:           # noqa: BLE001 - none yet, or unreadable: make it again
            return None

    # -- looking ---------------------------------------------------------
    def render(self, lf, view, edits, exact=True):
        """Display picture at 3x; `view` None = everything in focus. exact=False: quick
        while an adjustment is being dragged (the change of the 1x view is put on top of the
        big picture as it was). Returns (picture, whether it is exact)."""
        still = replace(edits, grain=0.0, rotate=0, flip=False)        # those come last
        done, small = self._done, self._small
        at = None if view is None else tuple(view.to_dict().values())
        lin = self.plain if view is None else lf.render_linear(view)
        now = lf.develop(lin, still)
        ready = done is not None and done[0] == still
        if ready or exact or done is None:
            if not ready:
                done = self._done = (still, lf.develop(self.big, still, trust=self.trust))
            big, ready = done[1], True
            self._small = (at, still, now)
        else:
            if small is None or small[:2] != (at, done[0]):
                small = self._small = (at, done[0], lf.develop(lin, done[0]))
            big = np.clip(done[1] + direct.enlarge(now - small[2], direct.UP), 0, 1)
        out = big
        if view is not None:
            out = self._seen(lf, view, big, direct.enlarge(now, direct.UP))
        return lf.finish_last(out, edits), ready

    def _seen(self, lf, view, big, small):
        """The sharp `big` picture where `view` is in focus, the 1x one elsewhere."""
        (dy, dx), reach = self._eye(lf, view)
        up, s, q = direct.UP, view.slope, self.slope
        if abs(dy) + abs(dx) > 0.02:
            # what is at p from there was at p + (q - s) * d, q its own focus
            y, x = np.mgrid[:q.shape[0], :q.shape[1]].astype(np.float32)
            for _ in range(4):
                q = direct._at(self.slope, y + (q - s) * dy, x + (q - s) * dx)
            q = direct.enlarge(q, up)
            y, x = np.mgrid[:big.shape[0], :big.shape[1]].astype(np.float32)
            big = direct._at(big, y + up * (q - s) * dy, x + up * (q - s) * dx)
        else:
            q = direct.enlarge(q, up)
        k = 1 - direct._smooth(np.abs(q - s) * reach, SHARP)
        return small + k[..., None].astype(np.float32) * (big - small)

    @staticmethod
    def _eye(lf, view):
        """Where the part of the lens in use sits (views from the centre), and its size
        beside the whole lens."""
        a, b = np.mgrid[0:lf.S, 0:lf.S] - lf.c

        def of(w):
            w = w / w.sum()
            y, x = float((w * a).sum()), float((w * b).sum())
            return (y, x), float(np.sqrt((w * ((a - y) ** 2 + (b - x) ** 2)).sum()))
        at, size = of(lf._view_weights(view))
        # one view between four others is a point, whatever the four weigh
        return at, 0.0 if view.aperture < 1 else min(size / max(of(lf._view_weights(lf.full_view()))[1], 1e-6), 1.0)
