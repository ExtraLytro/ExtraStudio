"""One call from a raw capture to a decoded (optionally colour) light field.

Ties together rawfmt (unpack), lfp_meta (calibration from the .TXT), calib_refine
(sub-pixel grid origin), colour (black/WB/CCM/gamma) and decode (sub-aperture
slicing). The scripts and any analysis use this instead of repeating the steps.

    r = pipeline.load_light_field("captures/IMG_0024.RAW")   # finds the .TXT
    L = r.L                      # (S,S,ny,nx,3) linear RGB, outer ring dropped
    img = r.develop(decode.center_view(L))   # 8-bit-ready sRGB, shared exposure
"""
from __future__ import annotations
from dataclasses import dataclass
import os

import numpy as np

from . import rawfmt, decode, lfp_meta, calib_refine, hotpixel, darkframe, linenoise
from . import color as _color

# Bump when decoding changes what a capture decodes to, so cached light fields
# (studio engine) are rebuilt. 2: grid origin from calib_refine's folding method.
# 3: clipped highlights neutralised before slicing (no magenta lamps/windows).
# 4: factory hot pixels repaired (extralytro.hotpixel) when the camera's map is known.
# 5: lenslet pitch magnified by the exit-pupil projection (lfp_meta pupil_mag).
# 6: a dim photo keeps its scale when its hot pixels are repaired (was up to 5x too bright).
# 7: values below black are kept until after averaging (no grey haze over dim photos);
#    row and column noise taken out of dim photos (linenoise).
DECODE_VERSION = 7


def find_txt(raw_path: str):
    """The capture's metadata .TXT sits beside the .RAW (same stem)."""
    stem = os.path.splitext(raw_path)[0]
    for ext in (".TXT", ".txt"):
        if os.path.exists(stem + ext):
            return stem + ext
    return None


@dataclass
class Capture:
    L: np.ndarray            # light field (S,S,ny,nx,3) — linear RGB if colour
    grid: object             # the (refined) GridSpec used
    calib: object            # CameraCalib or None
    color: object            # ColorCalib or None
    _exposure: float = None  # shared auto-exposure, computed lazily
    hdr: bool = False        # merged bracket: linear values may exceed 1.0
    hot: int = 0             # factory hot pixels repaired (0: no map for this camera)
    dark: dict = None        # live dark frame used (darkframe.summary + extra hot pixels)

    @property
    def has_color(self):
        return self.color is not None and self.L.ndim == 5

    def develop(self, img_linear: np.ndarray, denoise: bool = False) -> np.ndarray:
        """Apply the camera colour pipeline with a stable shared exposure.

        `denoise` runs a chroma-only denoise, worth it for a single noisy angular
        view (centre view, anaglyph); refocus frames are already averaged.
        """
        if not self.has_color:
            return np.clip(img_linear, 0, 1) ** (1 / 2.2)
        if self._exposure is None:
            self._exposure = _color.exposure_for(decode.center_view(self.L),
                                                 self.color)
        out = _color.develop(img_linear, self.color, exposure=self._exposure)
        return _color.denoise_chroma(out) if denoise else out


def load_light_field(raw_path, txt_path=None, samples=9, refine=True,
                     develop_color=True, drop_ring=1, order="msb", hot_pixels="auto",
                     dark="auto", master="auto") -> Capture:
    """Decode a .RAW into a Capture. Needs the .TXT for calibration/colour.

    Without a .TXT it cannot know the grid, so it raises; pass one explicitly or
    keep it beside the raw. `drop_ring` trims the vignetted outer views.
    `hot_pixels`: the camera's hot-pixel map (extralytro.hotpixel), repaired
    before anything else reads the raw. "auto" (default) looks the capture's
    serial up in the registered maps; None skips the repair.
    `dark`: a live dark frame's RAW path (extralytro.darkframe). "auto" uses
    <stem>.DARK.RAW beside the raw if there is one; None ignores it. Its
    smoothed level replaces the nominal black level and its hot pixels are
    repaired with the factory ones.
    `master`: a master dark's path; "auto" looks one up for this camera,
    shutter and sensor gain (darkframe.find_master); None ignores it.
    """
    txt_path = txt_path or find_txt(raw_path)
    if not txt_path:
        raise FileNotFoundError(
            f"no .TXT calibration beside {raw_path}; pass txt_path=")
    calib = lfp_meta.parse(txt_path)
    cc = lfp_meta.parse_color(txt_path) if develop_color else None
    hdr = is_hdr(raw_path)
    dark_info = None
    if hdr:
        dark = None
    if isinstance(hot_pixels, str):
        hot_pixels = auto_hot_pixels(txt_path) if hot_pixels == "auto" else None

    if hdr:
        # merged bracket (extralytro.hdr): already linear, black 0, white 1.0
        lin = np.load(raw_path).astype(np.float32)
        # sensor-like values (black level included) for the grid refinement, which
        # otherwise lands on a different microlens origin and darkens every view
        blk, wht = (cc.black, cc.white) if cc is not None else (168.0, 4095.0)
        bayer = np.minimum(lin, 1.0) * (wht - blk) + blk
    else:
        need = rawfmt.WIDTH * rawfmt.HEIGHT * 3 // 2
        data = open(raw_path, "rb").read()[:need]
        bayer = rawfmt.unpack12(data, order=order)[:rawfmt.WIDTH * rawfmt.HEIGHT]
        bayer = bayer.reshape(rawfmt.HEIGHT, rawfmt.WIDTH).astype(np.float32)
        if hot_pixels is not None and not len(hot_pixels):
            hot_pixels = None
        if dark == "auto":
            dark = darkframe.path_for(raw_path)
        if master == "auto":
            master = auto_master(txt_path)
        bayer, dark_info = darkframe.prepare(bayer, cc.black if cc is not None else 168.0,
                                             hot_pixels, dark, order, master,
                                             typical=_full_gain(txt_path))

    grid = calib.to_gridspec(samples=samples)
    fixed = hdr_grid(raw_path) if hdr else None
    if fixed:
        # decode the merge exactly like its reference frame (see hdr.reference_grid)
        import dataclasses
        grid = dataclasses.replace(grid, oy=fixed["oy"], ox=fixed["ox"])
    elif refine:
        grid = calib_refine.refine_origin(
            bayer, grid, black=cc.black if cc is not None else None)

    if hdr:
        rgb = decode.demosaic(lin, calib.bayer, normalize=False)
    elif cc is not None:
        # 1.0 is saturation already. Don't scale by the brightest pixel: in a dim photo
        # that was a hot one, now repaired
        rgb = decode.demosaic(_quiet(_color.linearize(bayer, cc), grid, txt_path), calib.bayer, normalize=False)
        rgb = _color.neutralize_clipped(rgb, cc.wb)
    else:
        rgb = decode.demosaic(bayer, calib.bayer)

    L = decode.extract_subapertures(rgb, grid)
    if drop_ring:
        L = L[drop_ring:-drop_ring, drop_ring:-drop_ring]
    return Capture(L=L, grid=grid, calib=calib, color=cc, hdr=hdr,
                   hot=0 if hdr or hot_pixels is None else len(hot_pixels), dark=dark_info)


def _full_gain(txt_path):
    """Whether the sensor ran at (nearly) its highest gain, as it does in dim light."""
    try:
        return (lfp_meta.capture_info(txt_path).get("analog_gain") or 0) >= linenoise.MIN_GAIN
    except Exception:          # noqa: BLE001
        return False


def _quiet(frame, grid, txt_path):
    """Without the sensor's row and column noise, for photos at full gain."""
    return linenoise.remove(frame, grid) if _full_gain(txt_path) else frame


def sensor_frame(raw_path, txt_path=None, order="msb", grid=None):
    """The linear Bayer frame load_light_field() decodes (black removed, hot pixels and
    dark frame dealt with, 1.0 = saturation), before demosaicing. `grid`: the decoded
    capture's, needed to take out row and column noise."""
    if is_hdr(raw_path):
        return np.load(raw_path).astype(np.float32)
    txt_path = txt_path or find_txt(raw_path)
    cc = lfp_meta.parse_color(txt_path)
    n = rawfmt.WIDTH * rawfmt.HEIGHT
    with open(raw_path, "rb") as f:
        bayer = rawfmt.unpack12(f.read(n * 3 // 2), order=order)[:n]
    bayer = bayer.reshape(rawfmt.HEIGHT, rawfmt.WIDTH).astype(np.float32)
    bayer, _ = darkframe.prepare(bayer, cc.black, auto_hot_pixels(txt_path),
                                 darkframe.path_for(raw_path), order, auto_master(txt_path),
                                 typical=_full_gain(txt_path))
    frame = _color.linearize(bayer, cc)
    return frame if grid is None else _quiet(frame, grid, txt_path)


def auto_master(txt_path):
    """The registered master dark for this capture's camera, shutter and gain."""
    from . import hotpixel
    try:
        i = lfp_meta.capture_info(txt_path)
    except Exception:          # noqa: BLE001
        return None
    if darkframe.is_dark_txt(txt_path):
        return None
    return darkframe.find_master(hotpixel._DIRS, i.get("serial"), i.get("shutter_s"),
                                 i.get("analog_gain"))


def auto_hot_pixels(txt_path):
    """The registered hot-pixel map for the camera that took this capture."""
    try:
        serial = lfp_meta.capture_info(txt_path).get("serial")
    except Exception:          # noqa: BLE001
        return None
    return hotpixel.for_serial(serial)


def hdr_grid(npy_path):
    """The reference frame's grid origin saved beside a merged HDR, or None."""
    import json
    p = os.path.splitext(npy_path)[0] + ".GRID.json"
    try:
        with open(p, encoding="utf-8") as f:
            g = json.load(f)
    except (OSError, ValueError):
        return None
    from .hdr import GRID_METHOD
    # sidecars from the old phase refinement are unreliable: refine afresh
    return g if g.get("method") == GRID_METHOD else None


def is_hdr(path) -> bool:
    """A merged HDR frame (extralytro.hdr) instead of a camera .RAW."""
    return str(path).lower().endswith(".npy")
