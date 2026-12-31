"""3x light-field rendering straight from the sensor pixels.

The normal decode first resamples the demosaiced frame into 7x7 views, which
blurs detail across neighbouring lenses' pixels. Here every raw pixel is used
once, unresampled, at the place in the picture it really saw:

    position (lenslets) = lens centre + slope * (pixel offset from that centre)

(the projection algorithm of Liang & Ramamoorthi, "A Light Transport Framework
for Lenslet Light Field Cameras", ACM TOG 2015, sections 6.1 and 6.5). Then the
blur of a microlens, a disc one lenslet wide, is undone with one fixed filter. A disc that wide passes nothing at 1.22 cycles per lenslet, so
about 2x the lenslet resolution is the most there is to recover; 3x is the
canvas, not a promise.

Detail is kept only where opposite halves of the main lens agree on it, so noise
and out-of-focus areas stay smooth.

Clean-room: from the paper and our own decoder. Nothing here comes from Lytro's
software.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

UP = 3
RADIUS = 4.0            # use pixels this close to their lens centre (lens radius is ~5)
GATE = (0.2, 0.7)          # agreement between halves: below = noise or out of focus, above = detail
TRUST_PX = 3.0             # how local that decision is
STRENGTH = 15.0
SIZE_RGB = (0.0004, 0.0, 0.0007)   # the lens draws red and blue this much larger than green
                           # (median of 11 checkerboards and 5 photos, 4 F01 cameras or more)
LEVEL_PX = 6.0             # brightness broader than this follows the 1x picture
CLIPPED = 0.97             # of full scale: a sample this bright is blown out, its value unknown
SURE = (5.0, 12.0)         # detail power over noise power: below = noise, above = detail
                           # (1.5-4 left dark specks all over a noisy photo of grey fur)
EVEN = (0.055, 0.075)      # sample coverage unevenness: below = fine, above = no extra detail to
                           # be had (measured: 0.04-0.05 at most focus settings, 0.08-0.10 within
                           # about 0.05 of focus 0)
FOLD = (0.3, 0.9)          # all-in-focus: depth change (lenslets of shift per lenslet) to start / stop at
_PAD = 12


# ---- samples --------------------------------------------------------------

@dataclass
class Samples:
    """One entry per usable sensor pixel."""
    ly: np.ndarray      # lens centre, lenslets from the picture's corner
    lx: np.ndarray
    dy: np.ndarray      # offset from the lens centre, sensor pixels
    dx: np.ndarray
    val: np.ndarray     # linear value, lens falloff removed
    wt: np.ndarray      # confidence (falls with the falloff)
    ch: np.ndarray      # 0 R, 1 G, 2 B
    H: int              # picture size in lenslets
    W: int
    clip: np.ndarray | None = None     # blown out on the sensor
    centre: tuple = (0.0, 0.0)         # of the aperture: where its halves are split


def nearest_lens(grid, shape):
    """For every sensor pixel: (lens y, lens x, offset y, offset x, distance, lens
    number), sensor px."""
    rp = grid.row_pitch or (grid.pitch * np.sqrt(3) / 2 if grid.hexgrid else grid.pitch)
    hoff = grid.pitch / 2 if grid.hexgrid else 0.0
    ct, st = np.cos(grid.rotation), np.sin(grid.rotation)
    Y, X = np.mgrid[0:shape[0], 0:shape[1]].astype(np.float32)
    y, x = Y - grid.oy, X - grid.ox
    u, v = ct * x + st * y, -st * x + ct * y            # into the unrotated lattice
    best = None
    i0 = np.floor(v / rp)
    for i in (i0, i0 + 1):
        off = hoff * np.mod(i, 2)
        j = np.round((u - off) / grid.pitch)
        du, dv = u - (j * grid.pitch + off), v - i * rp
        d = du * du + dv * dv
        ok = (i >= 0) & (i < grid.ny) & (j >= 0) & (j < grid.nx)
        d = np.where(ok, d, np.inf)
        if best is None:
            best = [d, du, dv, i * grid.nx + j]
        else:
            m = d < best[0]
            best = [np.where(m, a, b) for a, b in zip((d, du, dv, i * grid.nx + j), best)]
    d, du, dv, lens = best
    dx, dy = ct * du - st * dv, st * du + ct * dv
    return Y - dy, X - dx, dy, dx, np.sqrt(d), lens


def _falloff(dy, dx, val, lens_mean, ch, bins=4):
    """Brightness of each spot under a lens relative to the lens mean, from the
    photo itself: the median over all lenses of value / lens mean, on a grid of
    1/bins px. Medians ignore the scene as long as it has no overall direction."""
    n = int(2 * (RADIUS + 1) * bins)
    q = (np.clip(((dy + RADIUS + 1) * bins).astype(np.int64), 0, n - 1) * n
         + np.clip(((dx + RADIUS + 1) * bins).astype(np.int64), 0, n - 1))
    out = np.ones(len(val), np.float32)
    ratio = val / np.maximum(lens_mean, 1e-5)
    good = (lens_mean > 0.01) & (lens_mean < 0.7)
    for c in range(3):
        m = np.flatnonzero((ch == c) & good)
        m = m[::max(1, len(m) // 600000)]
        o = m[np.lexsort((ratio[m], q[m]))]
        k, start, cnt = np.unique(q[o], return_index=True, return_counts=True)
        tab, seen = np.zeros(n * n), np.zeros(n * n)
        tab[k] = ratio[o][start + cnt // 2]
        seen[k] = np.minimum(cnt, 2000)
        tab, seen = (tab * seen).reshape(n, n), seen.reshape(n, n)
        ker = np.array([1, 2, 1]) / 4                     # light smoothing over bins
        for ax in (0, 1):
            tab, seen = [np.apply_along_axis(np.convolve, ax, t, ker, "same") for t in (tab, seen)]
        tab = (tab / np.maximum(seen, 1e-6)).ravel()
        s = ch == c
        out[s] = tab[q[s]]
    return np.clip(out, 0.05, 5)


def _falloff_regional(s_ly, s_lx, dy, dx, val, mean, ch, H, W, n=4):
    """_falloff() plus a coarse correction for each of n x n overlapping regions,
    blended between region centres: the main lens' cone tilts across the frame."""
    base = _falloff(dy, dx, val, mean, ch)
    gy, gx = np.clip(s_ly / H * n - 0.5, 0, n - 1), np.clip(s_lx / W * n - 0.5, 0, n - 1)
    num, den = np.zeros(len(val), np.float32), np.zeros(len(val), np.float32)

    def region(ij):
        w = np.clip(1 - abs(gy - ij[0]), 0, 1) * np.clip(1 - abs(gx - ij[1]), 0, 1)
        m = np.flatnonzero(w > 0)
        return m, w[m], _falloff(dy[m], dx[m], val[m] / base[m], mean[m], ch[m], bins=1)
    with ThreadPoolExecutor(4) as pool:
        for m, w, f in pool.map(region, [(i, j) for i in range(n) for j in range(n)]):
            num[m] += w * f
            den[m] += w
    return base * num / np.maximum(den, 1e-6)


def collect(bayer_lin, grid, pattern="bggr", radius=RADIUS, flat=True, fringe=True, hdr=False) -> Samples:
    """Samples from a linear (black removed, 1.0 = saturation) Bayer frame.
    hdr: a merged bracket, where values above 1.0 are real."""
    cy, cx, dy, dx, r, lens = nearest_lens(grid, bayer_lin.shape)
    from .decode import _BAYER, microlens_centers
    gy, gx = microlens_centers(grid)
    y0, x0 = gy.min(), gx.min()
    H = int(np.ceil((gy.max() - y0) / grid.pitch)) + 1
    W = int(np.ceil((gx.max() - x0) / grid.pitch)) + 1
    chan = np.zeros((2, 2), np.int8)
    for k, c in enumerate(_BAYER[pattern]):
        chan[k // 2, k % 2] = "RGB".index(c)
    Y, X = np.mgrid[0:bayer_lin.shape[0], 0:bayer_lin.shape[1]]
    ch = chan[Y % 2, X % 2]
    m = r <= radius
    val, ch = bayer_lin[m].astype(np.float32), ch[m]
    ly, lx = (cy[m] - y0) / grid.pitch, (cx[m] - x0) / grid.pitch
    dy, dx = dy[m], dx[m]
    fall = np.ones(len(val), np.float32)
    if flat:
        inv = lens[m].astype(np.int64)
        total = grid.ny * grid.nx
        mean = np.zeros(len(val), np.float32)
        for c in range(3):
            s = ch == c
            n = np.bincount(inv[s], minlength=total)
            t = np.bincount(inv[s], val[s], total) / np.maximum(n, 1)
            mean[s] = t[inv[s]]
        fall = _falloff_regional(ly, lx, dy, dx, val, mean, ch, H, W)
    if fringe:
        k = 1 / (1 + np.asarray(SIZE_RGB))[ch]
        ly, lx = (H - 1) / 2 + (ly - (H - 1) / 2) * k, (W - 1) / 2 + (lx - (W - 1) / 2) * k
    return Samples(ly.astype(np.float32), lx.astype(np.float32), dy, dx, val / fall,
                   np.clip(fall, 0, 1.5) ** 2, ch, H, W, np.zeros(len(val), bool) if hdr else val > CLIPPED)


def align(plain):
    """A whole 1x picture with its red and blue brought to the size of its green, to
    go with collect()'s samples."""
    H, W = plain.shape[:2]
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    out = np.array(plain, np.float32)
    for c in (0, 2):
        k = 1 + SIZE_RGB[c]
        out[..., c] = _at(plain[..., c], (H - 1) / 2 + (y - (H - 1) / 2) * k, (W - 1) / 2 + (x - (W - 1) / 2) * k)
    return out


def window(s: Samples, y0, x0, size, margin=14):
    """The samples of a `size` lenslets square at (y0, x0), renumbered from 0."""
    m = ((s.ly > y0 - margin) & (s.ly < y0 + size + margin)
         & (s.lx > x0 - margin) & (s.lx < x0 + size + margin))
    return Samples(s.ly[m] - y0, s.lx[m] - x0, s.dy[m], s.dx[m], s.val[m], s.wt[m],
                   s.ch[m], size, size, None if s.clip is None else s.clip[m])


def stop_down(s: Samples, aperture, u=0.0, v=0.0):
    """The samples a smaller aperture lets through, seen from viewpoint (u, v) (all
    in sensor px = views), or None when too few are left to work from."""
    if aperture >= RADIUS and not u and not v:
        return s
    w = np.clip(aperture + 0.5 - np.hypot(s.dy - u, s.dx - v), 0, 1)
    m = w > 0
    if aperture < 1 or w.sum() < 0.12 * len(w):
        return None
    return Samples(s.ly[m], s.lx[m], s.dy[m], s.dx[m], s.val[m], s.wt[m] * w[m], s.ch[m], s.H, s.W,
                   None if s.clip is None else s.clip[m], (u, v))


# ---- solver ---------------------------------------------------------------

def disc_kernel(diameter, over=16):
    """A disc `diameter` output pixels wide, area-sampled."""
    r = int(np.ceil(diameter / 2 + 0.5))
    n = 2 * r + 1
    t = (np.arange(n * over) + 0.5) / over - n / 2
    d = (np.hypot(*np.meshgrid(t, t)) <= diameter / 2).astype(np.float64)
    k = d.reshape(n, over, n, over).sum((1, 3))
    return k / k.sum()


def _conv(img, k):
    r = k.shape[0] // 2
    p = np.pad(img, r, mode="edge")
    out = np.zeros_like(img)
    H, W = img.shape
    for i in range(k.shape[0]):
        for j in range(k.shape[1]):
            if k[i, j]:
                out += k[i, j] * p[i:i + H, j:j + W]
    return out


class _Grid:
    """Bilinear look / spread between samples and the output grid."""

    def __init__(self, y, x, wt, h, w):
        self.h, self.w = h, w
        y0 = np.clip(np.floor(y), 0, h - 2).astype(np.int64)
        x0 = np.clip(np.floor(x), 0, w - 2).astype(np.int64)
        fy, fx = np.clip(y - y0, 0, 1), np.clip(x - x0, 0, 1)
        self.c = [((y0 + i) * w + x0 + j, ((fy if i else 1 - fy) * (fx if j else 1 - fx)).astype(np.float32))
                  for i in (0, 1) for j in (0, 1)]
        self.wt = wt

    def spread(self, v):
        v = v * self.wt
        return sum(np.bincount(i, k * v, self.h * self.w) for i, k in self.c).reshape(self.h, self.w)


def _at(m, y, x):
    """Bilinear lookup of a (H, W) or (H, W, C) picture in lenslet coordinates."""
    H, W = m.shape[:2]
    y, x = np.clip(y, 0, H - 1.001), np.clip(x, 0, W - 1.001)
    i, j = y.astype(np.int64), x.astype(np.int64)
    fy, fx = y - i, x - j
    if m.ndim == 3:
        fy, fx = fy[..., None], fx[..., None]
    return ((m[i, j] * (1 - fx) + m[i, j + 1] * fx) * (1 - fy)
            + (m[i + 1, j] * (1 - fx) + m[i + 1, j + 1] * fx) * fy)


_POOL = ThreadPoolExecutor(min(8, os.cpu_count() or 4))       # numpy lets go of the GIL


def _gauss(img, s):
    """Gaussian blur, in strips that fit the processor's cache."""
    r = max(1, int(3 * s))
    k = np.exp(-np.arange(r + 1) ** 2 / (2 * s * s))
    k /= k[0] + 2 * k[1:].sum()
    H, W = img.shape

    def strip(a):
        b = min(H, a + 48)
        rows = np.clip(np.arange(a - r, b + r), 0, H - 1)
        p, n = img[rows], b - a
        q = k[0] * p[r:r + n]
        for i in range(1, r + 1):
            q += k[i] * (p[r - i:r - i + n] + p[r + i:r + i + n])
        p = np.pad(q, ((0, 0), (r, r)), mode="edge")
        q = k[0] * q
        for i in range(1, r + 1):
            q += k[i] * (p[:, r - i:r - i + W] + p[:, r + i:r + i + W])
        return q
    return np.concatenate(list(_POOL.map(strip, range(0, H, 48))))


MERGE_BLUR = 1.0        # px, the smoothing that turns scattered samples into a picture


def _unblur(img, diameter, strength):
    """One-pass Wiener deblur of a merged picture: undoes the lens disc, the merge
    smoothing and the bilinear spread together. A fixed filter, so unlike the
    iterative solve it can't build a pattern that isn't in the merge."""
    p = 24
    q = np.pad(img, p, mode="reflect")
    h, w = q.shape
    fy, fx = np.fft.fftfreq(h)[:, None], np.fft.rfftfreq(w)[None]
    k = disc_kernel(diameter)
    K = np.zeros((h, w))
    r = k.shape[0] // 2
    K[:k.shape[0], :k.shape[0]] = k
    B = np.abs(np.fft.rfft2(np.roll(K, (-r, -r), (0, 1))))
    B = B * np.exp(-2 * (np.pi * MERGE_BLUR) ** 2 * (fy ** 2 + fx ** 2)) * (np.sinc(fy) * np.sinc(fx)) ** 2
    G = B * (1 + 1 / strength) / (B * B + 1 / strength)
    return np.fft.irfft2(np.fft.rfft2(q) * G, (h, w))[p:-p, p:-p]


def _smooth(x, lo_hi):
    x = np.clip((x - lo_hi[0]) / (lo_hi[1] - lo_hi[0]), 0, 1)
    return x * x * (3 - 2 * x)


def _steady(slope, up):
    """0..1 on the output grid: 0 where the focus map changes so fast that samples from
    the lens's rim would fold the picture over itself."""
    gy, gx = np.gradient(np.asarray(slope, np.float32))
    t = 1 - _smooth(_gauss(np.hypot(gy, gx), 0.8) * RADIUS, FOLD)
    return np.clip(enlarge(t, up), 0, 1)


def _noise(var, level, bins=24):
    """Noise power as a function of brightness: the calmest quarter of the picture at
    each level (the rest also holds parallax, which isn't noise)."""
    lv, v = level[::3, ::3].ravel(), var[::3, ::3].ravel()
    at = np.unique(np.quantile(lv, np.linspace(0, 1, bins + 1)))
    if len(at) < 3:
        return np.full(level.shape, np.quantile(v, 0.25), np.float32)
    k = np.clip(np.searchsorted(at, lv, side="right") - 1, 0, len(at) - 2)
    q = np.array([np.quantile(v[k == i], 0.25) if (k == i).any() else np.nan for i in range(len(at) - 1)])
    ok = np.isfinite(q)
    return np.interp(level, ((at[1:] + at[:-1]) / 2)[ok], q[ok]).astype(np.float32)


def _calmer(img, noise, s=4.0, k=2.0):
    """Flatten what is no stronger than the noise, keep what clearly is."""
    m = _gauss(img, s)
    v = _gauss(img * img, s) - m * m
    keep = np.clip(1 - k * noise / np.maximum(v, 1e-12), 0, 1)
    return m + _gauss(keep, 1.5) * (img - m)


def _colour(big, bl, Y, noise):
    """Colour (relative to brightness) for the sharp picture `Y`. `big`, the enlarged
    1x picture, is blurrier than Y, so near an edge its colour is a mix of both
    sides: take it from nearby pixels of the same brightness away from the edge.
    Elsewhere average it over similar neighbours, which removes colour noise."""
    L = np.log(np.maximum(Y, 1e-4))
    m = _gauss(L, 2.5)
    rough = np.sqrt(np.maximum(_gauss(L * L, 2.5) - m * m, 0))
    grain = np.sqrt(noise) / np.maximum(Y, 1e-4)                     # relative noise
    h2 = 2 * (0.12 + 2 * grain) ** 2
    pure = 1 / (1 + (rough / (0.08 + 2 * grain)) ** 4)
    C = big / bl[..., None]
    e = C - np.stack([_gauss(C[..., c], 4.0) for c in range(3)], -1)
    c2 = _noise(_gauss((e ** 2).sum(-1), 3.0), bl)                   # colour noise power
    r, step = 8, 2
    P = lambda a: np.pad(a, ((r, r), (r, r)) + ((0, 0),) * (a.ndim - 2), mode="edge")  # noqa: E731
    Lp, Cp, Bp, pp = P(L), P(C), P(bl), P(pure)
    H, W = Y.shape

    def part(rows):
        a, b = rows
        A, B = np.zeros((b - a, W, 3), np.float32), np.zeros((b - a, W, 3), np.float32)
        wa, wb = np.full((b - a, W), 1e-6, np.float32), np.full((b - a, W), 1e-6, np.float32)
        clean = np.zeros((b - a, W), np.float32)
        for i in range(-r, r + 1, step):
            for j in range(-r, r + 1, step):
                if i * i + j * j > r * r:
                    continue
                q = (slice(a + r + i, b + r + i), slice(r + j, r + j + W))
                d = (Lp[q] - L[a:b]) ** 2 / h2[a:b]
                close = np.exp(-(i * i + j * j) / (2 * 4.0 ** 2)) * Bp[q]
                w = np.exp(-d) * close
                far = ((Cp[q] - C[a:b]) ** 2).sum(-1)
                # halfway up an edge nothing clean is as bright: take the closest there is
                u = (np.exp(-d) + 0.03 * np.exp(-d / 9) + 1e-4) * close * pp[q]
                v = w * np.exp(-far / (12 * c2[a:b] + 1e-5))
                clean += close * pp[q]
                A += u[..., None] * Cp[q]
                B += v[..., None] * Cp[q]
                wa += u
                wb += v
        near = _smooth(clean / bl[a:b], (0.5, 2.5))          # enough clean pixels nearby (22 = all)
        return A / wa[..., None], B / wb[..., None], near
    cut = np.linspace(0, H, 5).astype(int)
    with ThreadPoolExecutor(4) as pool:
        A, B, near = (np.concatenate(k) for k in zip(*pool.map(part, zip(cut[:-1], cut[1:]))))
    edge = (_smooth(rough / (0.08 + 2 * grain), (0.8, 2.0)) * near)[..., None]
    return edge * A + (1 - edge) * B


def render(s: Samples, slope, plain, up=UP, blur=1.0, strength=STRENGTH, gate=GATE,
           window_px=TRUST_PX, parts=False):
    """`up`x linear RGB picture. `slope`: focus, a number or an (H, W) map for
    all-in-focus. `plain`: the (H, W, 3) 1x linear render of the same thing, for
    colour. blur: microlens diameter in lenslets. strength: assumed signal to
    noise power of the deblur.

    The picture is also made from the left, right, top and bottom halves of the
    main lens. Where opposite halves show the same fine detail it's real; where
    they don't it's noise, or something out of focus whose samples would leave a
    mesh, and the picture falls back to the smooth average. gate: agreement below
    which detail is dropped, and above which it's kept whole.
    parts=True returns (picture, trust 0..1, un-deblurred merge, unevenness)."""
    ly, lx, dy, dx = s.ly, s.lx, s.dy, s.dx
    if np.ndim(slope):
        y, x = ly, lx
        for _ in range(3):
            q = _at(slope, y, x)
            y, x = ly + q * dy, lx + q * dx
    else:
        y, x = ly + slope * dy, lx + slope * dx
    # every colour contributes to brightness: scale it by the local colour
    col = np.maximum(plain, 1e-4)
    lum = col.mean(-1)
    val, wt = np.empty(len(ly), np.float32), s.wt.copy()
    for c in range(3):
        m = s.ch == c
        k = np.clip(_at(lum / col[..., c], y[m], x[m]), 0.05, 20)
        val[m] = s.val[m] * k
        wt[m] /= k * (1 + 0.1 * k)      # a dark colour scaled up is mostly noise
    h, w = s.H * up + 2 * _PAD, s.W * up + 2 * _PAD
    c0 = (up - 1) / 2 + _PAD                   # pixel centres, not corners
    yy, xx = y * up + c0, x * up + c0
    inside = (yy > 0) & (yy < h - 1) & (xx > 0) & (xx < w - 1)
    quarter = (dy > s.centre[0]) * 2 + (dx > s.centre[1])
    blown = (np.zeros(len(val)) if s.clip is None else s.clip).astype(np.float32)

    def gather(k):
        sel = inside & (quarter == k)
        g = _Grid(yy[sel], xx[sel], wt[sel], h, w)
        return [_gauss(m, MERGE_BLUR) for m in
                (g.spread(val[sel]), g.spread(np.ones(int(sel.sum()), np.float32)), g.spread(blown[sel]))]

    with ThreadPoolExecutor(4) as pool:
        q = list(pool.map(gather, range(4)))

    def merge(ks):
        return sum(q[k][0] for k in ks) / np.maximum(sum(q[k][1] for k in ks), 1e-3)

    def fine(ks):
        z = merge(ks)
        z = _unblur(z, blur * up, strength)
        return z - _gauss(z, 2.0)
    base = merge(range(4))
    trust = 1.0
    for one, two in (((0, 1), (2, 3)), ((0, 2), (1, 3))):       # top/bottom, left/right
        a, b = fine(one), fine(two)
        r = _gauss(a * b, window_px) / (_gauss((a * a + b * b) / 2, window_px) + 1e-14)
        trust = np.minimum(trust, _smooth(r, gate))
        # halves differ by noise: chance agreement is no stronger than that
        n = _noise(_gauss((a - b) ** 2 / 4, 3.0), base)
        trust = trust * _smooth(_gauss(((a + b) / 2) ** 2, window_px) / np.maximum(n, 1e-14), SURE)
    # near focus 0 the samples pile up on the lens centres: both halves then agree on
    # the same aliasing, so the evenness of the coverage has the last word
    cover = sum(k[1] for k in q)
    mean = np.maximum(_gauss(cover, 4.0), 1e-3)
    uneven = np.sqrt(_gauss((cover / mean - 1) ** 2, 4.0))
    # blown-out samples only say "at least this bright": leave those areas as they are
    lost = _gauss(sum(k[2] for k in q), 1.5) / np.maximum(_gauss(cover, 1.5), 1e-3)
    even = _gauss(1 - _smooth(uneven, EVEN), 2.0) * (1 - _smooth(lost, (0.02, 0.25)))
    if np.ndim(slope):
        even = even * np.pad(_steady(slope, up), _PAD, mode="edge")
    trust = _gauss(trust, 1.0) * even
    # wide enough to flatten the 3 px mesh
    soft = [[_gauss(m, 1.7) for m in k[:2]] for k in q]

    def smooth(ks):
        return sum(soft[k][0] for k in ks) / np.maximum(sum(soft[k][1] for k in ks), 1e-3)
    calm = smooth(range(4))
    noise = np.minimum(*(_noise(_gauss((smooth(one) - smooth(two)) ** 2 / 4, 3.0), calm)
                         for one, two in (((0, 1), (2, 3)), ((0, 2), (1, 3)))))
    crop = (slice(_PAD, -_PAD),) * 2
    big = np.maximum(enlarge(plain, up), 0)
    bl = np.maximum(big.mean(-1), 1e-5)
    # only fine detail is new: broad brightness stays that of the 1x picture
    ref = np.pad(bl, _PAD, mode="edge")
    level = np.clip(_gauss(ref, LEVEL_PX) / np.maximum(_gauss(calm, LEVEL_PX), 1e-5), 0.5, 2)
    calm, base = calm * level, base * level
    calm = _calmer(ref * (1 - even) + calm * even, noise)              # uneven or blown out: 1x
    Y = calm + trust * (_unblur(base, blur * up, strength) - calm)
    seen = sum(k[1] for k in q)[crop] > 1e-2

    def bright(Yv):
        return np.where(seen, np.clip(Yv[crop], 0.2 * bl, 4 * bl), bl)
    Y = bright(Y)
    out = (_colour(big, bl, Y, noise[crop]) * Y[..., None]).astype(np.float32)
    if parts:
        return (out, trust[crop], (big * (bright(base) / bl)[..., None]).astype(np.float32),
                float(np.median(uneven)))
    return out


def finish(img, trust, amount=0.8, radius=1.5):
    """Crisp up a developed picture, only where the detail is trusted."""
    y = img.mean(-1)
    return np.clip(img + (amount * trust * (y - _gauss(y, radius)))[..., None], 0, 1)


def enlarge(img, up):
    """Bicubic enlargement that keeps pixel centres aligned."""
    from PIL import Image
    H, W = img.shape[:2]
    chans = img.reshape(H, W, -1)
    out = np.stack([np.asarray(Image.fromarray(chans[..., k].astype(np.float32)).resize(
        (W * up, H * up), Image.BICUBIC)) for k in range(chans.shape[-1])], -1)
    return out.reshape((H * up, W * up) + img.shape[2:])
