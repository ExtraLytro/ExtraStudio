"""Cleans up the light field's measured depth, using the photo to tell surfaces apart.

Every trusted measurement votes for its own depth at the pixels around it, more so where
the photo looks alike (a guided filter: He, Sun and Tang 2013; on votes: Hosni et al.
2011). The middle of the votes wins, so stray measurements are outvoted, and edges settle
on edges of the photo. No depth comes from the photo itself. Where too few trusted
measurements are near, or they don't agree, the result says so.

On 12 simulated scenes with known depth the error fell by 21% (clean) and 8% (dim).
"""
from __future__ import annotations

import numpy as np

REACH = (24, 8)             # px around, widest first: nearer votes take over where there are enough. Wider
#                             still did better on big simulated shapes, but smears thin real ones
ALIKE = 5e-4                # how alike (variance of display colours) counts as one surface
STEP = 0.05                 # depth (slope) between two ballot boxes
ENOUGH = 0.06               # votes, of 1, that settle a pixel
DIFFER = 0.15               # of the photo's depth: more between the sides is doubtful
POOR = 0.2                  # share of the photo in doubt that makes a poor depth map
RIM = 14                    # px left out of that share: few views see the rim
AGREE = 0.6                 # share of the votes that must be close to the winner


def _box(a, r):
    """Mean over (2r+1)^2 pixels, edges repeated, by running sums."""
    k = 2 * r + 1
    for axis in (0, 1):
        pad = [(0, 0)] * a.ndim
        pad[axis] = (r + 1, r)
        s = np.cumsum(np.pad(a, pad, mode="edge"), axis, dtype=np.float64)
        s = np.moveaxis(s, axis, 0)
        # the extra row in front makes the first sum start from nothing
        a = np.moveaxis((s[k:] - s[:-k]) / k, 0, axis).astype(np.float32)
    return a


def _guided(photo, r):
    """A smoother over radius r that stops at edges of the photo: votes (H,W,K) -> same."""
    H, W, c = photo.shape
    mean = _box(photo, r)
    cov = _box((photo[..., :, None] * photo[..., None, :]).reshape(H, W, c * c), r).reshape(H, W, c, c)
    cov = cov - mean[..., :, None] * mean[..., None, :]
    inv = np.linalg.inv(cov.astype(np.float64) + ALIKE * np.eye(c)).astype(np.float32)

    def smooth(v):
        K = v.shape[-1]
        m = _box(v, r)
        cv = _box((photo[..., :, None] * v[..., None, :]).reshape(H, W, c * K), r).reshape(H, W, c, K)
        a = inv @ (cv - mean[..., :, None] * m[..., None, :])
        b = m - (mean[..., None, :] @ a)[..., 0, :]
        a = _box(a.reshape(H, W, c * K), r).reshape(H, W, c, K)
        return (photo[..., None, :] @ a)[..., 0, :] + _box(b, r)
    return smooth


def inside(slope, views):
    """1 where all views look at the scene, 0 at the rim where at this depth some look
    past the picture (`views`: steps from the centre view to the outermost)."""
    H, W = slope.shape
    y, x = np.mgrid[:H, :W]
    rim = np.minimum(np.minimum(y, H - 1 - y), np.minimum(x, W - 1 - x))
    return (rim >= np.abs(slope) * views + 1).astype(np.float32)


def unclipped(samples):
    """0 in and right beside spots where the sensor was overexposed: nothing to compare
    there, and their glow looks like an object of its own. With only red or blue (a
    quarter of the samples each) gone, the other colours still measure.
    `samples`: direct.Samples."""
    H, W = samples.H, samples.W
    y = np.clip(np.rint(samples.ly), 0, H - 1).astype(np.int64)
    x = np.clip(np.rint(samples.lx), 0, W - 1).astype(np.int64)
    at = y * W + x
    share = (np.bincount(at, samples.clip, H * W) / np.maximum(np.bincount(at, minlength=H * W), 1)).reshape(H, W)
    return (_box((share > 0.6).astype(np.float32), 2) < 1e-3).astype(np.float32)


def sides(S):
    """Which of S x S views to measure depth from alone: left, right, top, bottom half.
    Noise, a lamp's glow or one thing hiding another mislead each half differently. (Two
    halves that both reach all around make the same mistakes: they caught 4% of them.)"""
    a, b = np.mgrid[:S, :S] - (S - 1) / 2
    return b <= 0, b >= 0, a <= 0, a >= 0


def doubt(depth, sure, maps):
    """(sureness, share in doubt) after comparing depth maps from different `sides`:
    where they differ by much of the photo's whole depth, it isn't sure after all."""
    known = depth[sure > 0.5]
    if known.size < 0.02 * depth.size:
        return sure, 1.0
    lo, hi = np.quantile(known, [0.03, 0.97])
    differ = 2 * np.std(np.stack(maps), axis=0) / max(float(hi - lo), 1e-3)
    if differ.shape != sure.shape:              # compared at half size, which is four times faster
        y, x = (np.arange(n) / 2 - 0.25 for n in sure.shape)
        rows = np.stack([np.interp(x, np.arange(differ.shape[1]), r) for r in differ])
        i = np.clip(y, 0, len(rows) - 1)
        k = np.minimum(i.astype(int), len(rows) - 2)
        t = (i - k)[:, None]
        differ = rows[k] * (1 - t) + rows[k + 1] * t
    sure = (sure * np.clip(1.5 - differ / DIFFER, 0, 1)).astype(np.float32)
    inner = sure[RIM:-RIM, RIM:-RIM] if min(sure.shape) > 4 * RIM else sure
    return sure, float((inner < 0.5).mean())


def guides(photo, shrink=1):
    """What clean() needs of a photo (display colours, H,W,3), to share between maps."""
    photo = np.asarray(photo, np.float32)
    return [_guided(photo, r // shrink) for r in REACH]


def halve(a):
    """Half the size, each pixel the mean of 2 x 2 (an odd last row or column repeated)."""
    a = np.pad(a, [(0, a.shape[0] % 2), (0, a.shape[1] % 2)] + [(0, 0)] * (a.ndim - 2), mode="edge")
    return (a[::2, ::2] + a[1::2, ::2] + a[::2, 1::2] + a[1::2, 1::2]) / 4


def clean(slope, conf, photo):
    """`slope`: measured depth (H,W); `conf`: how far to trust it, 0..1; `photo`: display
    colours (H,W,3) of the same size, or its guides(). Returns (depth, sureness 0..1)."""
    smoothers = photo if isinstance(photo, list) else guides(photo)
    lo, hi = float(slope.min()), float(slope.max())
    n = min(65, max(5, int(np.ceil((hi - lo) / STEP)) + 1))
    boxes = np.linspace(lo, max(hi, lo + 1e-3), n).astype(np.float32)
    step = float(boxes[1] - boxes[0])
    trust = np.clip(conf, 0, 1).astype(np.float32) ** 2
    votes = np.clip(1 - np.abs(slope[..., None] - boxes) / step, 0, 1) * trust[..., None]
    votes = votes.astype(np.float32)
    out, sure = slope.astype(np.float32), np.zeros_like(trust)
    for r, smooth in zip(REACH, smoothers):
        v = np.maximum(smooth(votes), 0)
        total = v.sum(-1)
        # the middle vote, then the mean of those close to it
        run = np.cumsum(v, -1) / np.maximum(total, 1e-9)[..., None]
        middle = boxes[(run >= 0.5).argmax(-1)]
        close = v * (np.abs(boxes - middle[..., None]) < 2.5 * step)
        some = close.sum(-1)
        mean = (close * boxes).sum(-1) / np.maximum(some, 1e-9)
        t = np.clip(total / ENOUGH, 0, 1)
        t = t * t * (3 - 2 * t) * np.clip(some / np.maximum(total, 1e-9) / AGREE, 0, 1)
        out = out + t * (mean - out)
        if r < REACH[0]:                    # the widest only fills in
            sure = np.maximum(sure, t)
    return out.astype(np.float32), sure.astype(np.float32)
