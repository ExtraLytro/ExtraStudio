"""Merge a focus bracket into one light field with a longer refocus range.

A focus bracket (extralytro.capture.focus_bracket) is N light fields of one
scene, each shot with the main lens focused a little nearer. Each frame refocuses
well over SLOPE_RANGE around its own focus plane; together they cover more.

The frames are NOT merged pixel by pixel: moving the main lens changes which
depth lands on the microlens plane, so the frames are differently sheared
copies of the scene's light field. Instead the merged item keeps every frame
and puts them on ONE refocus axis ("global slope", in frame 0's units):

    global slope g  =  local slope s_i  +  offset_i        (offset_0 = 0)

A render at g uses the frame whose local slope g - offset_i is nearest 0
(refocusing least is sharpest: fewer interpolated shifts), cross-fading
between neighbours around the midpoint so the focus slider has no jump.

Measured once at merge time, stored in <stem>.FOCUS.json:
  * alignment: focusing "breathes" (the image scale changes slightly) and the
    frames can be a pixel apart. Each frame's centre view is registered to
    frame 0's (scale about the centre + shift; on the F01 at wide zoom a
    3-shot bracket measured scale 1.0025 and shifts under 1 px).
  * offsets: per-pixel depth-from-focus on each frame, with an exact
    Fourier-domain refocus (the interactive renderer's bilinear shifts blur
    fractional slopes, so integer slopes always look sharpest, which pulls
    every estimate to 0, 1, ...). Adjacent frames' best slopes differ by the
    offset where the same object is sharp in both: the mode of that difference.
    Pixels sharp near slope 0 in both frames are left out: that is fixed
    sensor / microlens pattern, sharp at 0 in every frame.
  * fallback / search window: the camera's own infinity lambda per frame. On
    the F01 at wide zoom an offset of ~0.70 slope matched ~7.85 lambda
    (LAMBDA_SLOPE); at ~4x zoom 1.69 matched 22.2 (0.076). So once one offset
    is measured, the later predictions are rescaled by measured / predicted,
    and the search window grows with the step.
"""
from __future__ import annotations

import json
import os

import numpy as np

from .engine import (HQ, LightField, SLOPE_RANGE, View, _box, _sharpness, _smoothstep)

SIDECAR = ".FOCUS.json"
LAMBDA_SLOPE = 0.089        # refocus slope per infinity-lambda unit (F01 at wide; 0.076 at ~4x zoom)
MEASURE_SLOPES = np.linspace(-3.0, 3.0, 61)
FIXED_PATTERN = 0.25        # |slope| near 0 in both frames: sensor / lenslet pattern
PRIOR_WINDOW = 0.35         # search the measured offset this close to the lambda one
MIN_PIXELS = 1500
MIN_FRACTION = 0.05          # ...and 5 % of the frame (a 4x bracket's frame 3 on a
                            # scene with nothing that near gave 2381 px = 2 %: noise)
MIN_MATCH = 0.5             # registration below this is noise (real: 0.89-0.97)
BLEND = 0.3                 # cross-fade over the middle 30 % between two frames


# ---------------------------------------------------------------------------
# geometry

def warp(img, w):
    """Resample img (H, W[, C]) by w = (scale, dy, dx): scaled about the centre,
    then shifted. Maps a frame into frame 0's pixel grid."""
    s, dy, dx = (float(v) for v in w)
    if s == 1.0 and dy == 0.0 and dx == 0.0:
        return img
    H, W = img.shape[:2]
    cy, cx = (H - 1) / 2.0, (W - 1) / 2.0
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    sy = np.clip((yy - cy - dy) / s + cy, 0, H - 1.001)
    sx = np.clip((xx - cx - dx) / s + cx, 0, W - 1.001)
    y0, x0 = sy.astype(np.int32), sx.astype(np.int32)
    fy, fx = sy - y0, sx - x0
    if img.ndim == 3:
        fy, fx = fy[..., None], fx[..., None]
    return (img[y0, x0] * (1 - fy) * (1 - fx) + img[y0 + 1, x0] * fy * (1 - fx)
            + img[y0, x0 + 1] * (1 - fy) * fx + img[y0 + 1, x0 + 1] * fy * fx
            ).astype(img.dtype, copy=False)


def warp_views(R, w):
    """warp() every rectified view (S, S, H, W, 3), in one pass."""
    s, dy, dx = (float(v) for v in w)
    if s == 1.0 and dy == 0.0 and dx == 0.0:
        return R
    S1, S2, H, W = R.shape[:4]
    cy, cx = (H - 1) / 2.0, (W - 1) / 2.0
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    sy = np.clip((yy - cy - dy) / s + cy, 0, H - 1.001)
    sx = np.clip((xx - cx - dx) / s + cx, 0, W - 1.001)
    y0, x0 = sy.astype(np.int32), sx.astype(np.int32)
    fy, fx = (sy - y0)[..., None], (sx - x0)[..., None]
    out = np.empty_like(R)
    for a in range(S1):                 # per row of views: bounded temporaries
        v = R[a]
        out[a] = (v[:, y0, x0] * ((1 - fy) * (1 - fx)) + v[:, y0 + 1, x0] * (fy * (1 - fx))
                  + v[:, y0, x0 + 1] * ((1 - fy) * fx) + v[:, y0 + 1, x0 + 1] * (fy * fx))
    return out


def _detail(img):
    """Log-luma high-pass, for registration (exposure and vignetting cancel)."""
    g = np.log(np.maximum(img.mean(-1) if img.ndim == 3 else img, 0) + 1e-3)
    g = _box(g, 3)
    return g - _box(_box(g, 15), 15)


def _phase_shift(a, b):
    """(dy, dx) that moves b onto a, sub-pixel, and the correlation peak."""
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    A, B = np.fft.fft2(a * win), np.fft.fft2(b * win)
    X = A * np.conj(B)
    c = np.real(np.fft.ifft2(X / (np.abs(X) + 1e-9)))
    k = np.unravel_index(int(np.argmax(c)), c.shape)
    out = []
    for ax, n in enumerate(c.shape):
        i = k[ax]
        p = [c[tuple(((i + o) % n) if d == ax else k[d] for d in range(2))] for o in (-1, 0, 1)]
        den = p[0] - 2 * p[1] + p[2]
        d = 0.5 * (p[0] - p[2]) / den if abs(den) > 1e-12 else 0.0
        v = i + float(np.clip(d, -0.5, 0.5))
        out.append(v - n if v > n / 2 else v)
    return out[0], out[1], float(c[k])


def _ncc(a, b, m=16):
    a, b = a[m:-m, m:-m], b[m:-m, m:-m]
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / np.sqrt((a * a).sum() * (b * b).sum() + 1e-12))


def register(ref_img, img, scales=np.arange(0.97, 1.0301, 0.0025)):
    """(scale, dy, dx) mapping img onto ref_img (both (H, W[, 3]) linear), and
    the normalised correlation it reaches."""
    a = _detail(ref_img)
    g = _detail(img)
    best = None
    for s in scales:
        ws = warp(g, (s, 0, 0))
        dy, dx, _ = _phase_shift(a, ws)
        if abs(dy) > 8 or abs(dx) > 8:
            continue
        sc = _ncc(a, warp(g, (s, dy, dx)))
        if best is None or sc > best[0]:
            best = (sc, float(s), dy, dx)
    if best is None:
        return (1.0, 0.0, 0.0), 0.0
    # finer scale around the best, shift re-measured each time
    sc0, s0, dy0, dx0 = best
    for s in np.arange(s0 - 0.002, s0 + 0.00201, 0.0005):
        ws = warp(g, (s, 0, 0))
        dy, dx, _ = _phase_shift(a, ws)
        sc = _ncc(a, warp(g, (s, dy, dx)))
        if sc > best[0]:
            best = (sc, float(s), dy, dx)
    sc, s, dy, dx = best
    return (round(float(s), 5), round(float(dy), 3), round(float(dx), 3)), sc


# ---------------------------------------------------------------------------
# refocus offsets

def focus_profile(lf, w=(1.0, 0.0, 0.0), slopes=MEASURE_SLOPES):
    """Per-pixel sharpest slope (sub-step), its confidence, and whether it hit
    the end of the sweep — from an exact (Fourier-shift) refocus of `lf`'s
    rectified views, warped by `w` into frame 0's grid."""
    S, c, H, W = lf.S, lf.c, lf.H, lf.W
    fy = np.fft.fftfreq(H)[:, None]
    fx = np.fft.fftfreq(W)[None, :]
    F = []
    for a in range(S):
        for b in range(S):
            if np.hypot(a - c, b - c) <= c + 0.5:
                g = np.log(np.maximum(lf.R[a, b].mean(-1), 0) + 1e-3)
                F.append((a - c, b - c, np.fft.fft2(warp(g, w))))
    sh = np.empty((len(slopes), H, W), np.float32)
    for i, s in enumerate(slopes):
        acc = np.zeros((H, W), np.complex128)
        for da, db, f in F:
            acc += f * np.exp(-2j * np.pi * s * (fy * da + fx * db))
        img = np.real(np.fft.ifft2(acc)) / len(F)
        sh[i] = _box(_box(_sharpness(img), 9), 9)
    k = sh.argmax(0)
    kk = np.clip(k, 1, len(slopes) - 2)
    c0, c1, c2 = (np.take_along_axis(sh, (kk + o)[None], 0)[0] for o in (-1, 0, 1))
    den = c0 - 2 * c1 + c2
    d = np.where(np.abs(den) > 1e-12, 0.5 * (c0 - c2) / np.where(den == 0, 1, den), 0.0)
    best = slopes[kk] + np.clip(d, -1, 1) * (slopes[1] - slopes[0])
    conf = sh.max(0) / (sh.mean(0) + 1e-9)
    edge = (k == 0) | (k == len(slopes) - 1)
    return best.astype(np.float32), conf.astype(np.float32), edge


def measure_offset(pa, pb, prior=None, conf=1.6, margin=16, window=PRIOR_WINDOW):
    """Offset of frame b's refocus axis from frame a's (g = s_b + offset_b,
    offset_b - offset_a = s_a - s_b), from two focus_profile()s. Returns
    (offset, pixels used) or (None, n) if there is no clear answer."""
    (a, ca, ea), (b, cb, eb) = pa, pb
    ok = (ca > conf) & (cb > conf) & ~ea & ~eb
    ok &= ~((np.abs(a) < FIXED_PATTERN) & (np.abs(b) < FIXED_PATTERN))
    ok[:margin] = ok[-margin:] = False
    ok[:, :margin] = ok[:, -margin:] = False
    d = (a - b)[ok]
    if prior is not None:
        d = d[np.abs(d - prior) < window]
    need = max(MIN_PIXELS, int(MIN_FRACTION * a.size))
    if d.size < need:
        return None, int(d.size)
    bins = np.arange(d.min() - 0.05, d.max() + 0.1, 0.025)
    h, e = np.histogram(d, bins)
    h = np.convolve(h, [1, 2, 3, 2, 1], "same")
    mode = e[int(np.argmax(h))] + 0.0125
    near = d[np.abs(d - mode) < 0.1]
    if near.size < need:
        return None, int(near.size)
    return float(np.median(near)), int(near.size)


def lambda_offsets(lambdas):
    """Offsets predicted from each frame's infinity lambda (camera metadata)."""
    if any(v is None for v in lambdas):
        return None
    return [LAMBDA_SLOPE * (float(v) - float(lambdas[0])) for v in lambdas]


def measure(lfs, lambdas=None, progress=None):
    """Alignment and refocus offsets for a focus bracket's light fields
    (frame 0 = the farthest focus). Returns a list of per-frame dicts."""
    say = progress or (lambda *_: None)
    prior = lambda_offsets(lambdas) if lambdas else None
    ref_img = lfs[0].render_linear(View(slope=0.0, aperture=0.0))
    frames = [{"warp": [1.0, 0.0, 0.0], "match": 1.0, "offset": 0.0, "how": "reference"}]
    for i, lf in enumerate(lfs[1:], 1):
        say(f"Aligning frame {i + 1} of {len(lfs)}…")
        w, sc = register(ref_img, lf.render_linear(View(slope=0.0, aperture=0.0)))
        if sc < MIN_MATCH:          # no detail in common (a blank wall): don't guess
            w = (1.0, 0.0, 0.0)
        frames.append({"warp": list(w), "match": round(sc, 3)})
    profiles = []
    for i, lf in enumerate(lfs):
        say(f"Measuring focus in frame {i + 1} of {len(lfs)}…")
        profiles.append(focus_profile(lf, frames[i]["warp"]))
    scale = 1.0         # measured / lambda-predicted so far (0.089 at wide, ~0.076 at 4x)
    for i in range(1, len(lfs)):
        raw = prior[i] - prior[i - 1] if prior else None
        step = raw * scale if prior else None
        win = max(PRIOR_WINDOW, 0.2 * abs(step)) if prior else PRIOR_WINDOW
        d, n = measure_offset(profiles[i - 1], profiles[i], prior=step, window=win)
        if d is not None and raw is not None and abs(raw) > 0.2:
            scale = d / raw
        if d is None and step is not None:
            d, how = step, "metadata"
        elif d is None:
            raise ValueError(f"Couldn't measure how far frame {i + 1}'s focus is from "
                             f"frame {i}'s (too little detail in focus in both).")
        else:
            how = "measured"
        frames[i]["offset"] = round(frames[i - 1]["offset"] + d, 4)
        frames[i]["how"] = how
        frames[i]["pixels"] = n
        if prior:
            frames[i]["lambda_offset"] = round(prior[i], 4)
        say(f"Frame {i + 1}: focus offset {frames[i]['offset']:+.2f} ({how})")
    return frames


# ---------------------------------------------------------------------------
# the merged light field

class FocusMergeLightField(LightField):
    """Several aligned light fields on one refocus axis (see module doc).

    Looks like frame 0's LightField (R, L, cap, exposure, ...) so depth,
    exports and the editor work unchanged; rendering and focusing use every
    frame. `slope_range` is the combined refocus range."""

    def __init__(self, members, frames):
        ref = members[0]
        self.__dict__.update({k: v for k, v in ref.__dict__.items() if k not in ("_L", "_L_raw")})
        self.members = members
        self.offsets = np.array([f["offset"] for f in frames], np.float64)
        self.warps = [tuple(f["warp"]) for f in frames]
        for m, w in zip(members[1:], self.warps[1:]):
            m.R = warp_views(m.R, w)
        self.slope_range = (SLOPE_RANGE[0] + float(self.offsets.min()),
                            SLOPE_RANGE[1] + float(self.offsets.max()))
        self.depth = None
        self.stack = None

    @property
    def L(self):
        return self.members[0].L          # (shared with frame 0: despeckled once)

    @L.setter
    def L(self, v):
        self.members[0].L = v

    def _mix(self, g):
        """[(member index, weight)] for global slope g."""
        o = self.offsets
        order = np.argsort(o)
        if g <= o[order[0]]:
            return [(int(order[0]), 1.0)]
        if g >= o[order[-1]]:
            return [(int(order[-1]), 1.0)]
        k = int(np.searchsorted(o[order], g)) - 1
        i, j = int(order[k]), int(order[k + 1])
        t = (g - o[i]) / max(o[j] - o[i], 1e-9)
        t = float(_smoothstep(np.clip((t - 0.5) / BLEND + 0.5, 0, 1)))
        return [(i, 1 - t), (j, t)] if 0 < t < 1 else [(j if t >= 1 else i, 1.0)]

    def _member_view(self, i, view):
        return View(slope=view.slope - float(self.offsets[i]), aperture=view.aperture,
                    u=view.u, v=view.v)

    def render_linear(self, view: View, even=False):
        out = None
        for i, w in self._mix(view.slope):
            mv = self._member_view(i, view)
            img = (self.members[i].render_linear(mv, even=True) if even
                   else self.members[i].render_linear(mv)) * w
            out = img if out is None else out + img
        return out

    def render_hq(self, view: View, up=HQ, progress=None):
        mix = self._mix(view.slope)
        out = trust = None
        for n, (i, w) in enumerate(mix):
            def prog(p, n=n):
                if progress:
                    progress((n + p) / len(mix))
            img, tr = self.members[i].render_hq(self._member_view(i, view), up, prog)
            s, dy, dx = self.warps[i]
            to = (s, dy * up, dx * up)
            img = warp(img, to) * w
            out = img if out is None else out + img
            if tr is not None:
                tr = warp(tr[..., None], to)[..., 0] * w
                trust = tr if trust is None else trust + tr
        return out, trust

    def focus_at(self, y, x, win=None, steps=33):
        best = None
        for m, off in zip(self.members, self.offsets):
            s, score = m.focus_search(y, x, win, steps)
            if best is None or score > best[1]:
                best = (s + float(off), score)
        return float(np.clip(best[0], *self.slope_range))


def write_sidecar(path, frames, files):
    """<stem>.FOCUS.json: per frame its RAW/TXT (file names in the item folder),
    alignment and refocus offset."""
    d = {"frames": [dict(f, raw=r, txt=t) for f, (r, t) in zip(frames, files)]}
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(d, fp, indent=2)


def sidecar_for(raw_path):
    p = os.path.splitext(raw_path)[0] + SIDECAR
    return p if os.path.exists(p) else None


def load(sidecar, cache_dir=None):
    """The merged light field described by a .FOCUS.json (frames decoded with
    their own caches, cache/lightfield_f<i>.npz)."""
    from . import engine
    with open(sidecar, encoding="utf-8") as fp:
        frames = json.load(fp)["frames"]
    folder = os.path.dirname(sidecar)
    paths = [(os.path.join(folder, f["raw"]), os.path.join(folder, f["txt"])) for f in frames]
    for p in (p for pair in paths for p in pair):       # before any slow decode
        if not os.path.exists(p):
            raise FileNotFoundError(f"focus merge frame missing: {p}")
    members = []
    for i, (raw, txt) in enumerate(paths):
        members.append(engine.load(raw, txt, cache_dir=cache_dir,
                                   cache_name=f"lightfield_f{i}.npz", _plain=True))
    return FocusMergeLightField(members, frames)
