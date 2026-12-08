"""lfp_meta: the lenslet pitch includes the exit-pupil magnification."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from extralytro import lfp_meta  # noqa: E402


def _txt(path, epd):
    dev = {
        "mla": {"tiling": "hexUniformRowMajor", "lensPitch": 1.4e-05, "rotation": 0.0033,
                "scaleFactor": {"x": 1.0, "y": 1.0003},
                "sensorOffset": {"x": -9.4e-06, "y": -2.75e-06, "z": 2.5e-05}},
        "sensor": {"pixelPitch": 1.4e-06, "mosaic": {"upperLeftPixel": "b"},
                   "pixelFormat": {"width": 3280, "height": 3280}},
        "lens": {"exitPupilOffset": {"z": epd}},
    }
    j = {"master": {"picture": {"frameArray": [{"frame": {"metadata": {"devices": dev}}}]}}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(j, f)


def test_pitch_magnified_by_exit_pupil():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "IMG.TXT")
        # factory MLACALIBRATION: pupil 31.01 mm -> x step 10.00801 px
        _txt(p, 0.031013782501220703)
        g = lfp_meta.parse(p).to_gridspec()
        assert abs(g.pitch - 10.00806) < 2e-4
        assert abs(g.row_pitch / g.pitch - 0.8660254 * 1.0003) < 1e-6
        # the factory table's "infinite" pupil (1e4 m) means no magnification
        _txt(p, 10000.0)
        assert abs(lfp_meta.parse(p).to_gridspec().pitch - 10.0) < 1e-9


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
            n += 1
    print(f"{n} tests passed")
