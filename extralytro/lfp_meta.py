"""Parse a first-gen Lytro per-capture .TXT (JSON) into usable calibration.

The .TXT beside each IMG_xxxx.RAW holds the devices block with the microlens
array (mla) and sensor geometry. This turns it into a decode.GridSpec and the
Bayer pattern, so a real capture decodes with the camera's own calibration
instead of guessed numbers.

Grid origin from metadata alone is only approximate (Lytro's sign/anchor
conventions are fiddly); `GridSpec` rotation/pitch/hex are exact, and the origin
can be refined against the actual lenslet grid later. See FINDINGS.md.
"""
from __future__ import annotations
from dataclasses import dataclass
import json

from .decode import GridSpec

try:
    import numpy as _np
    _SQRT3_2 = float(_np.sqrt(3) / 2)
except Exception:                      # numpy optional for parsing
    _SQRT3_2 = 0.8660254037844386


@dataclass
class ColorCalib:
    black: float            # raw black level
    white: float            # raw white level (saturation)
    wb: tuple               # (r, g, b) white-balance gains
    ccm: list               # 3x3 RGB->sRGB matrix, row-major (9 floats)
    gamma: float            # output encoding gamma


@dataclass
class CameraCalib:
    pixel_pitch: float      # metres
    lens_pitch: float       # metres (microlens centre spacing)
    rotation: float         # radians
    scale_x: float
    scale_y: float
    offset_x: float         # metres, MLA vs sensor centre
    offset_y: float
    tiling: str             # e.g. "hexUniformRowMajor"
    bayer: str              # e.g. "bggr"
    width: int
    height: int
    # The lenslet images are projections of the exit pupil through the MLA,
    # which sits sensorOffset.z (25 um) above the sensor, so their spacing is
    # the lens pitch magnified by 1 + z / exitPupilOffset.z (0.02-0.08 %
    # across zoom and focus). Matches the factory MLACALIBRATION step to
    # 0.05 per mille and the scale residual measured on 96 frames.
    pupil_mag: float = 0.0

    @property
    def pitch_px(self) -> float:
        return self.lens_pitch / self.pixel_pitch

    @property
    def is_hex(self) -> bool:
        return "hex" in self.tiling.lower()

    def to_gridspec(self, samples: int = 9) -> GridSpec:
        """Best-effort GridSpec covering the whole frame.

        pitch/rotation/hex come straight from calibration; origin is derived from
        the sensor offset about the image centre and is good to ~1 microlens
        (refine against the lenslet grid for sub-pixel depth work).
        """
        px = self.pitch_px * self.scale_x * (1.0 + self.pupil_mag)
        row = px * (_SQRT3_2 if self.is_hex else 1.0) * (self.scale_y / self.scale_x)
        cx = self.width / 2.0 + self.offset_x / self.pixel_pitch
        cy = self.height / 2.0 + self.offset_y / self.pixel_pitch
        nx = int(self.width / px) - 2
        ny = int(self.height / row) - 2
        ox = cx - (nx // 2) * px
        oy = cy - (ny // 2) * row
        return GridSpec(pitch=px, oy=oy, ox=ox, ny=ny, nx=nx, samples=samples,
                        rotation=self.rotation, hexgrid=self.is_hex, row_pitch=row)


def _devices(meta_txt_path: str):
    j = json.load(open(meta_txt_path, encoding="utf-8", errors="replace"))
    frame = j["master"]["picture"]["frameArray"][0]["frame"]
    return frame["metadata"]["devices"], j


def parse(meta_txt_path: str) -> CameraCalib:
    dev, j = _devices(meta_txt_path)
    mla = dev["mla"]
    sensor = dev["sensor"]
    sc = mla.get("scaleFactor", {"x": 1.0, "y": 1.0})
    off = mla.get("sensorOffset", {"x": 0.0, "y": 0.0})
    mosaic = sensor.get("mosaic", {})
    z = float(off.get("z", 0.0) or 0.0)
    epd = float(dev.get("lens", {}).get("exitPupilOffset", {}).get("z", 0.0) or 0.0)
    # infinite pupil distance (the factory table's 1e4 m) means no magnification
    mag = z / epd if z > 0 and 0 < epd < 1e3 else 0.0
    # Bayer: "upperLeftPixel" names the (0,0) colour; map to a 4-char pattern.
    ulp = str(mosaic.get("upperLeftPixel", "b")).lower()
    bayer = {"b": "bggr", "r": "rggb", "gr": "grbg", "gb": "gbrg"}.get(ulp, "bggr")
    w = int(dev["sensor"].get("pixelFormat", {}).get("width", 0)) or 3280
    h = int(dev["sensor"].get("pixelFormat", {}).get("height", 0)) or 3280
    return CameraCalib(
        pixel_pitch=float(sensor["pixelPitch"]),  # noqa: E128
        lens_pitch=float(mla["lensPitch"]),
        rotation=float(mla.get("rotation", 0.0)),
        scale_x=float(sc.get("x", 1.0)),
        scale_y=float(sc.get("y", 1.0)),
        offset_x=float(off.get("x", 0.0)),
        offset_y=float(off.get("y", 0.0)),
        tiling=str(mla.get("tiling", "hexUniformRowMajor")),
        bayer=bayer,
        width=w, height=h,
        pupil_mag=mag,
    )


def parse_color(meta_txt_path: str) -> ColorCalib:
    """Pull the camera's colour pipeline (black/white, WB, CCM, gamma)."""
    dev, j = _devices(meta_txt_path)
    frame = j["master"]["picture"]["frameArray"][0]["frame"]
    img = frame["metadata"]["image"]
    col = img["color"]
    pf = img["rawDetails"]["pixelFormat"]
    wbg = col["whiteBalanceGain"]
    return ColorCalib(
        black=float(pf["black"]["r"]),
        white=float(pf["white"]["r"]),
        wb=(float(wbg["r"]),
            (float(wbg["gr"]) + float(wbg["gb"])) / 2.0,
            float(wbg["b"])),
        ccm=[float(x) for x in col["ccmRgbToSrgbArray"]],
        gamma=float(col.get("gamma", 1 / 2.2)),
    )


# ---- capture info (what the camera recorded about each shot) ---------------

def _get(d, *path, default=None):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def shutter_text(seconds):
    if not seconds:
        return None
    if seconds >= 0.5:
        return f"{seconds:.1f} s"
    return f"1/{round(1 / seconds)} s"


def rotation_from_accel(ax, ay, az):
    """Display rotation (degrees clockwise) from the accelerometer sample.

    Verified on a real F01: held level, gravity reads along +y (42 photos); pointed
    up/down, z dominates (rotation undefined -> 0). Verified 2026-12-08: upside
    down (USB port up) reads -y and needs 180; held sideways with gravity along
    +x the picture needs 270 (the usual right-handed guess, 90, showed it upside
    down), so -x needs 90.
    """
    if max(abs(ax), abs(ay)) < 0.5 * abs(az) or max(abs(ax), abs(ay)) < 0.35:
        return 0                                   # pointing up/down: keep as-is
    if abs(ay) >= abs(ax):
        return 0 if ay > 0 else 180
    return 270 if ax > 0 else 90


def capture_info(meta_txt_path: str) -> dict:
    """Readable capture details from a capture's .TXT (EXIF-like)."""
    j = json.load(open(meta_txt_path, encoding="utf-8", errors="replace"))
    fr = j["master"]["picture"]["frameArray"][0]["frame"]
    m, pm = fr.get("metadata", {}), fr.get("privateMetadata", {})
    dev = m.get("devices", {})
    acc = (_get(dev, "accelerometer", "sampleArray") or [{}])[0]
    exp_s = _get(dev, "shutter", "frameExposureDuration")
    nd = _get(dev, "ndfilter", "exposureBias")
    info = {
        "date": _get(dev, "clock", "zuluTime"),
        "camera": " ".join(x for x in (_get(m, "camera", "make"), _get(m, "camera", "model")) if x),
        "serial": _get(pm, "camera", "serialNumber"),
        "firmware": (_get(m, "camera", "firmware") or "").split(",")[0] or None,
        "shutter_s": exp_s,
        "shutter": shutter_text(exp_s),
        "iso": _get(dev, "sensor", "iso"),
        # the sensor's real gain (green): ISO above ~794 still records 15.875
        "analog_gain": _get(dev, "sensor", "analogGain", "gr"),
        "nd_stops": nd,
        "exposure_bias": _get(m, "image", "modulationExposureBias"),
        "mode": _get(m, "modes", "creative"),
        "manual": _get(m, "modes", "manualControls"),
        "exposure_mode": _get(m, "modes", "exposureDurationMode"),
        "iso_mode": _get(m, "modes", "isoMode"),
        "nd_mode": _get(m, "modes", "ndFilterMode"),
        "zoom_step": _get(dev, "lens", "zoomStep"),
        "focus_step": _get(dev, "lens", "focusStep"),
        "infinity_lambda": _get(dev, "lens", "infinityLambda"),
        "lens_temp_c": _get(dev, "lens", "temperature"),
        "soc_temp_c": _get(dev, "soc", "temperature"),
        "accel": (acc.get("x"), acc.get("y"), acc.get("z")) if acc else None,
    }
    if info["accel"] and None not in info["accel"]:
        info["rotation"] = rotation_from_accel(*info["accel"])
    # a reset camera clock starts at 2011-01-01: flag those dates as unreliable
    d = info["date"] or ""
    info["date_reliable"] = not d.startswith("2011-")
    return info


def describe(info: dict):
    """[(label, text)] rows for display."""
    rows = []
    d = info.get("date")
    if d:
        rows.append(("Taken", d.replace("T", " ").replace(".000Z", " UTC")
                     + ("" if info.get("date_reliable", True) else "  (camera clock was not set)")))
    if info.get("shutter"):
        rows.append(("Shutter", info["shutter"]))
    if info.get("iso"):
        rows.append(("ISO", str(info["iso"])))
    if info.get("nd_stops") is not None:
        rows.append(("ND filter", f"{info['nd_stops']:.1f} stops" if info["nd_stops"] > 0.05 else "off"))
    if info.get("mode"):
        modes = [f"{k} {info[k + '_mode']}" for k in ("exposure", "iso", "nd")
                 if info.get(k + "_mode")]
        rows.append(("Mode", f"{info['mode']}" + (f" ({', '.join(modes)})" if modes else "")))
    if info.get("zoom_step") is not None:
        rows.append(("Lens", f"zoom step {info['zoom_step']}, focus step {info.get('focus_step')}"))
    if info.get("lens_temp_c") is not None:
        rows.append(("Temperature", f"lens {info['lens_temp_c']:.0f} °C, processor "
                     f"{(info.get('soc_temp_c') or 0):.0f} °C"))
    if info.get("rotation") is not None:
        rows.append(("Held", {0: "level", 90: "rotated right", 180: "upside down",
                              270: "rotated left"}[info["rotation"]]))
    if info.get("camera"):
        rows.append(("Camera", f"{info['camera']} {info.get('serial') or ''}".strip()))
    if info.get("firmware"):
        rows.append(("Firmware", info["firmware"]))
    return rows
