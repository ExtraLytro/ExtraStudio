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
        px = self.pitch_px * self.scale_x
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
