"""Merge an exposure bracket into one HDR light field.

The merge happens on the raw sensor frames, BEFORE demosaic and microlens
decoding: every frame of a tethered bracket hits the same sensor pixels under
the same microlenses, so a per-pixel merge keeps the full light field (refocus,
depth, viewpoint) and avoids colour fringes from merging clipped channels.

Steps:
  1. Each frame -> black-subtracted, white-normalised linear Bayer (0..1).
  2. Exposure ratio of each frame to the reference (frame 0 = the metered one),
     measured from the data: median per-pixel ratio over pixels that are
     well-exposed in both. The metadata ratio (shutter x gain) is the fallback
     and a sanity check. (On the F01, a nominal +1 EV frame measured +0.94 EV.)
  3. Radiance = weighted mean of (value / ratio). Weights favour long
     exposures (better SNR) and drop to 0 near clipping and near black. Pixels
     clipped in every frame take the darkest frame's value.

The result is linear, in units of the reference frame's white level (so values
above 1.0 are highlights the reference clipped). It is saved as float16 .npy
next to a copy of the reference .TXT, and pipeline.load_light_field decodes it
like a RAW (see pipeline.load_hdr_bayer).
"""
from __future__ import annotations

import json
import math
import os
import shutil

import numpy as np

from . import darkframe, hotpixel, lfp_meta, rawfmt

CLIP = 0.92          # normalised level treated as (near) clipped
DARK = 0.015         # below this a value is mostly noise
# calib_refine method behind a .GRID.json sidecar; "fold" sidecars predate the
# pupil-magnified pitch (lfp_meta.CameraCalib.pupil_mag), so their origin is off
GRID_METHOD = "fold-pupil"


def load_bayer(raw_path, txt_path):
    """(H, W) float32 linear Bayer in 0..1 (black subtracted, white = 1).
    A frame's live dark frame (<stem>.DARK.RAW, extralytro.darkframe) sets its
    black level and adds its hot pixels, as in the normal decoder."""
    cc = lfp_meta.parse_color(txt_path)
    from .pipeline import auto_master
    b, _ = darkframe.prepare(darkframe.read_bayer(raw_path), cc.black,
                             _factory_hot(txt_path), darkframe.path_for(raw_path),
                             master_path=auto_master(txt_path))
    return (b - cc.black) / (cc.white - cc.black)


def _factory_hot(txt_path):
    try:
        return hotpixel.for_serial(lfp_meta.capture_info(txt_path).get("serial"))
    except Exception:                    # noqa: BLE001
        return None


def _repaired(b, txt_path):
    """Factory hot pixels repaired, as the normal decoder does (extralytro.hotpixel)."""
    try:
        hot = hotpixel.for_serial(lfp_meta.capture_info(txt_path).get("serial"))
    except Exception:                    # noqa: BLE001
        hot = None
    return hotpixel.repair(b, hot) if hot is not None else b


def measure_ratio(ref, img, min_px=20000, lo=0.08, hi=0.4):
    """Brightness of `img` relative to `ref` (img ~= ratio * ref), or None if
    too few usable pixels.

    Pixels are chosen on the REFERENCE only (mid-tones, lo..hi) and the ratio
    is sum(img)/sum(ref): thresholding both frames biases the result (noise
    near a threshold on the darker frame pushes it up; seen: 0.537 instead of
    ~0.50 for -1 EV). Pixels the other frame clipped are dropped, which only
    trims the very top of the band for a brighter frame."""
    ok = (ref > lo) & (ref < hi) & (img < CLIP)
    n = int(ok.sum())
    if n < min_px:
        return None
    return float(img[ok].sum(dtype=np.float64) / ref[ok].sum(dtype=np.float64))


def _weight(v, ratio):
    """Trust in a normalised value v from a frame `ratio` times brighter."""
    hi = np.clip((CLIP - v) / 0.12, 0, 1)            # fade out towards clipping
    lo = np.clip(v / (DARK * 4), 0.05, 1)            # mostly-noise values count less
    return (hi * lo * ratio).astype(np.float32)


def merge(frames, nominal=None, progress=None):
    """frames: list of linear Bayer arrays, frames[0] = reference.
    nominal: optional list of metadata ratios (same order), used when a ratio
    can't be measured. Returns (radiance, ratios used, how each was found)."""
    ref = frames[0]
    ratios, how = [1.0], ["reference"]
    for i, f in enumerate(frames[1:], 1):
        r = measure_ratio(ref, f)
        if r is None and nominal:
            r, h = float(nominal[i]), "metadata"
        elif r is None:
            raise ValueError(f"frame {i + 1}: too few usable pixels to measure its exposure")
        else:
            h = "measured"
        ratios.append(r)
        how.append(h)
        if progress:
            progress(f"frame {i + 1}: {math.log2(r):+.2f} EV ({h})")
    acc = np.zeros_like(ref, dtype=np.float32)
    wsum = np.zeros_like(ref, dtype=np.float32)
    for f, r in zip(frames, ratios):
        w = _weight(f, r)
        acc += w * (f / r)
        wsum += w
    out = acc / np.maximum(wsum, 1e-12)
    # clipped everywhere: the darkest frame is the best (still clipped) guess
    darkest = int(np.argmin(ratios))
    dead = wsum <= 1e-6
    out[dead] = frames[darkest][dead] / ratios[darkest]
    return np.clip(out, 0, None), ratios, how


def nominal_ratios(txt_paths, gains=None):
    """Metadata exposure ratios (shutter x gain) relative to the first frame.
    `gains` overrides the per-frame sensor gain (the auto frame's .TXT ISO is
    not 50 x gain on the F01); otherwise ISO/50 from the .TXT is used."""
    out = []
    for i, p in enumerate(txt_paths):
        m = lfp_meta.capture_info(p)
        g = gains[i] if gains and gains[i] else (m["iso"] or 50) / 50.0
        nd = 2.0 ** -(m.get("nd_stops") or 0.0)
        out.append((m["shutter_s"] or 1.0) * g * nd)
    return [v / out[0] for v in out]


def reference_grid(ref_raw, ref_txt, samples=9):
    """The microlens grid origin the normal decoder uses for the reference RAW.

    The HDR is decoded with exactly this grid, so its mid-tones match the
    reference photo. "method" records which refinement made it; the decoder
    ignores sidecars from the old phase method, which was unreliable.)"""
    from . import calib_refine
    need = rawfmt.WIDTH * rawfmt.HEIGHT * 3 // 2
    px = rawfmt.unpack12(open(ref_raw, "rb").read()[:need])[:rawfmt.WIDTH * rawfmt.HEIGHT]
    b = _repaired(px.reshape(rawfmt.HEIGHT, rawfmt.WIDTH).astype(np.float32), ref_txt)
    cc = lfp_meta.parse_color(ref_txt)
    g = calib_refine.refine_origin(b, lfp_meta.parse(ref_txt).to_gridspec(samples=samples),
                                   black=cc.black if cc is not None else None)
    return {"oy": float(g.oy), "ox": float(g.ox), "method": GRID_METHOD}


def write_item(dst_dir, stem, radiance, ref_txt, grid=None):
    """Save the merged frame as <stem>.NPY (+ <stem>.TXT copied from the
    reference, + <stem>.GRID.json with the reference's grid origin) so the
    decoder treats it like a capture."""
    os.makedirs(dst_dir, exist_ok=True)
    path = os.path.join(dst_dir, f"{stem}.NPY")
    with open(path, "wb") as f:          # (np.save on a name would add ".npy")
        np.save(f, radiance.astype(np.float16))
    shutil.copy2(ref_txt, os.path.join(dst_dir, f"{stem}.TXT"))
    if grid:
        with open(os.path.join(dst_dir, f"{stem}.GRID.json"), "w", encoding="utf-8") as f:
            json.dump(grid, f)
    return path


def dynamic_range_gain(ratios):
    """Extra stops of range the bracket adds over the reference alone."""
    return math.log2(max(ratios) / min(ratios))
