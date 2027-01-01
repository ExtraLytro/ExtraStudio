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


def test_dim_photo_keeps_its_scale_without_its_hot_pixels():
    """The only full pixels of a dim photo are hot ones. Repairing them must not make the
    views brighter than the sensor frame the 3x render uses (it drew rings)."""
    import tempfile
    from types import SimpleNamespace
    import numpy as np
    from extralytro import decode, lfp_meta, rawfmt
    h, w = rawfmt.HEIGHT, rawfmt.WIDTH
    rng = np.random.default_rng(0)
    img = (168 + rng.uniform(20, 300, (h, w))).astype(np.uint16)
    hot = np.array([100 * w + 100, 900 * w + 700])
    img.flat[hot] = 4095
    cc = SimpleNamespace(black=168.0, white=4095.0, wb=(1.0, 1.0, 1.0))
    calib = SimpleNamespace(bayer="bggr", to_gridspec=lambda samples: None)
    keep = lfp_meta.parse, lfp_meta.parse_color, decode.extract_subapertures, pipeline.auto_hot_pixels
    with tempfile.TemporaryDirectory() as d:
        raw = os.path.join(d, "A.RAW")
        with open(raw, "wb") as f:
            f.write(rawfmt.pack12(img.ravel()))
        open(raw[:-3] + "TXT", "w").close()
        try:
            lfp_meta.parse, lfp_meta.parse_color = (lambda p: calib), (lambda p: cc)
            decode.extract_subapertures = lambda rgb, grid: rgb[None, None]
            pipeline.auto_hot_pixels = lambda p: hot
            views = pipeline.load_light_field(raw, refine=False, drop_ring=0, master=None).L
            sensor = pipeline.sensor_frame(raw)
        finally:
            lfp_meta.parse, lfp_meta.parse_color, decode.extract_subapertures, pipeline.auto_hot_pixels = keep
    assert abs(views.mean() / sensor.mean() - 1) < 0.02, views.mean() / sensor.mean()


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


def test_clipped_highlights_are_neutral():
    """A pixel clipped on the sensor must develop to grey, not the WB-gain pink;
    unclipped pixels must be left exactly as they were."""
    import types
    import numpy as np
    from extralytro import color
    cc = types.SimpleNamespace(wb=(1.13, 1.0, 1.23), gamma=1 / 2.2,
                               ccm=[1.6, -0.4, -0.2, -0.3, 1.5, -0.2, 0.0, -0.5, 1.5])
    rgb = np.array([[[1.0, 1.0, 1.0],          # fully clipped
                     [1.0, 0.95, 0.9],         # mostly clipped
                     [0.4, 0.5, 0.3]]],        # ordinary pixel
                   dtype=np.float32)
    before = color.develop(rgb, cc, exposure=1.0)
    assert before[0, 0, 0] - before[0, 0, 1] > 0.02          # the old pink cast
    fixed = color.neutralize_clipped(rgb, cc.wb)
    after = color.develop(fixed, cc, exposure=1.0)
    assert np.ptp(after[0, 0]) < 1e-3 and np.ptp(after[0, 1]) < 1e-3
    assert np.array_equal(fixed[0, 2], rgb[0, 2])
    plain = np.full((2, 2, 3), 0.5, np.float32)
    assert color.neutralize_clipped(plain, cc.wb) is plain   # no clipping: untouched


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\npipeline tests done")
