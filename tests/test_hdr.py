"""HDR merge tests on synthetic sensor frames (no capture needed).

    .venv/Scripts/python tests/test_hdr.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from extralytro import color, decode, hdr, pipeline  # noqa: E402


def _scene(h=600, w=600, seed=0):
    """Linear radiance spanning ~7 stops: a gradient plus a bright patch."""
    rng = np.random.default_rng(seed)
    y = np.linspace(-6, 0.6, w)[None, :].repeat(h, 0)
    rad = 2.0 ** y
    rad[200:260, 400:520] = 1.8                         # highlight the reference clips
    return (rad * (1 + 0.02 * rng.standard_normal((h, w)))).astype(np.float32)


def _shoot(rad, ratio, seed):
    """What the sensor records: scaled, noisy, quantised to 12 bits, clipped at 1."""
    rng = np.random.default_rng(seed)
    v = rad * ratio + rng.normal(0, 0.002, rad.shape)
    return np.clip(np.round(v * 3927) / 3927, -0.01, 1.0).astype(np.float32)


def test_measure_ratio_is_unbiased():
    rad = _scene()
    ref = _shoot(rad, 1.0, 1)
    for true in (0.25, 0.5, 2.0, 4.0):
        got = hdr.measure_ratio(ref, _shoot(rad, true, 2), min_px=1000)
        assert abs(got / true - 1) < 0.02, (true, got)


def test_merge_recovers_highlights_and_keeps_midtones():
    rad = _scene()
    frames = [_shoot(rad, r, i) for i, r in enumerate((1.0, 0.5, 2.0))]
    out, ratios, how = hdr.merge(frames)
    assert how == ["reference", "measured", "measured"]
    assert abs(ratios[1] - 0.5) < 0.01 and abs(ratios[2] - 2.0) < 0.04
    patch = out[200:260, 400:520]
    assert frames[0][200:260, 400:520].max() <= 1.0              # clipped in the ref
    assert abs(np.median(patch) - 1.8) < 0.05, np.median(patch)  # recovered
    mid = (rad > 0.1) & (rad < 0.4)
    assert abs(np.median(out[mid] / rad[mid]) - 1) < 0.02


def test_merge_reduces_shadow_noise():
    rad = _scene()
    frames = [_shoot(rad, r, i) for i, r in enumerate((1.0, 0.5, 2.0))]
    out, _, _ = hdr.merge(frames)
    dark = (rad > 0.02) & (rad < 0.04)
    err_ref = np.std(frames[0][dark] - rad[dark])
    err_hdr = np.std(out[dark] - rad[dark])
    assert err_hdr < 0.75 * err_ref, (err_ref, err_hdr)


def test_clipped_everywhere_uses_darkest_frame():
    rad = np.full((300, 300), 0.2, np.float32)
    rad[:50, :50] = 50.0                                       # beyond every frame
    frames = [_shoot(rad, r, i) for i, r in enumerate((1.0, 0.5, 2.0))]
    out, ratios, _ = hdr.merge(frames)
    assert abs(float(out[:50, :50].mean()) - 1 / ratios[1]) < 0.05


def test_metadata_fallback_and_error():
    flat = np.full((100, 100), 0.95, np.float32)               # nothing measurable
    out, ratios, how = hdr.merge([flat, flat * 0.5], nominal=[1.0, 0.5])
    assert how[1] == "metadata" and ratios[1] == 0.5
    try:
        hdr.merge([flat, flat * 0.5])
    except ValueError:
        return
    raise AssertionError("no ratio and no metadata must be an error")


def test_demosaic_keeps_hdr_scale_when_asked():
    b = np.full((8, 8), 0.5, np.float32)
    b[0, 0] = 2.0
    assert decode.demosaic(b, "bggr").max() <= 1.0 + 1e-6
    assert abs(decode.demosaic(b, "bggr", normalize=False).max() - 2.0) < 1e-6


def test_rolloff_smooth_and_fits_white():
    x = np.linspace(0, 2.5, 501)
    c = np.stack([x, x, x], -1)
    y = color.rolloff(c, white=2.5)[..., 1]
    assert np.allclose(y[x <= 0.6], x[x <= 0.6])               # untouched below the knee
    assert abs(y[-1] - 1.0) < 1e-6                             # white lands on 1.0
    assert np.all(np.diff(y) > 0)                              # monotonic
    slope = np.diff(y) / np.diff(x)
    assert abs(slope[np.searchsorted(x, 0.6)] - 1) < 0.02      # no kink at the knee
    assert np.array_equal(color.rolloff(c, 0.9), c)            # no-op when white <= 1


def test_write_item_and_grid_sidecar():
    d = tempfile.mkdtemp()
    txt = os.path.join(d, "ref.TXT")
    open(txt, "w").write("{}")
    grid = {"oy": 1.5, "ox": 2.5, "method": hdr.GRID_METHOD}
    p = hdr.write_item(os.path.join(d, "item"), "IMG_0001_HDR",
                       np.ones((4, 4), np.float32) * 1.5, txt, grid=grid)
    assert p.endswith("IMG_0001_HDR.NPY") and os.path.exists(p)      # no ".npy" added
    assert np.load(p).dtype == np.float16 and float(np.load(p)[0, 0]) == 1.5
    assert pipeline.is_hdr(p) and not pipeline.is_hdr(p[:-3] + "RAW")
    assert pipeline.hdr_grid(p) == grid
    # a sidecar from the old (unreliable) phase refinement is ignored
    json.dump({"oy": 1.5, "ox": 2.5}, open(p[:-4] + ".GRID.json", "w"))
    assert pipeline.hdr_grid(p) is None
    assert os.path.exists(os.path.join(d, "item", "IMG_0001_HDR.TXT"))


def test_library_bracket_set_expands_and_orders():
    from studio.library import Library
    root = tempfile.mkdtemp()
    lib = Library(root)

    def item(stem, bracket=None, serial="A1"):
        dd = lib.item_dir(serial, "102PHOTO", stem)
        os.makedirs(dd)
        open(os.path.join(dd, f"{stem}.RAW"), "wb").close()
        m = {"stem": stem, "serial": serial, "kind": "raw", "thumb_v": 99}
        if bracket:
            m["bracket"] = bracket
        json.dump(m, open(os.path.join(dd, "item.json"), "w"))

    bid = "2026-12-07T01:25:50"
    item("IMG_0016", {"id": bid, "index": 0, "count": 3, "ev": 0.0})
    item("IMG_0017", {"id": bid, "index": 1, "count": 3, "ev": -1.0})
    item("IMG_0018", {"id": bid, "index": 2, "count": 3, "ev": 1.0})
    item("IMG_0019", {"id": "other", "index": 0, "count": 3, "ev": 0.0})
    item("IMG_0020")
    pick = [it for it in lib.items() if it.stem == "IMG_0018"]
    got = [it.stem for it in lib.bracket_set(pick)]
    assert got == ["IMG_0016", "IMG_0017", "IMG_0018"], got     # reference first
    plain = [it for it in lib.items() if it.stem in ("IMG_0020",)]
    assert [it.stem for it in lib.bracket_set(plain)] == ["IMG_0020"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "hdr tests passed")
