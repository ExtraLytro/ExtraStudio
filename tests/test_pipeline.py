"""Pipeline tests. The end-to-end decode needs a real capture, so it is skipped
unless captures/IMG_0024.RAW (+ .TXT) is present; the find_txt logic is always
tested.

    .venv/Scripts/python tests/test_pipeline.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import pipeline

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "captures", "IMG_0024.RAW")


def test_find_txt(tmpdir=None):
    import tempfile
    d = tempfile.mkdtemp()
    raw = os.path.join(d, "IMG_9.RAW")
    open(raw, "wb").close()
    assert pipeline.find_txt(raw) is None
    open(os.path.join(d, "IMG_9.TXT"), "w").close()
    assert pipeline.find_txt(raw).endswith("IMG_9.TXT")


def test_load_light_field_real_capture():
    if not (os.path.exists(RAW) and pipeline.find_txt(RAW)):
        print("SKIP test_load_light_field_real_capture (no capture present)")
        return
    cap = pipeline.load_light_field(RAW, samples=9, refine=True)
    S = cap.L.shape[0]
    assert S == 7 and cap.L.ndim == 5            # 9x9 minus dropped ring -> 7x7
    assert cap.has_color
    from extralytro import decode
    dev = cap.develop(decode.center_view(cap.L))
    assert dev.shape[2] == 3 and 0.0 <= float(dev.min()) and float(dev.max()) <= 1.0
    print("real-capture pipeline OK", cap.L.shape)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\npipeline tests done")
