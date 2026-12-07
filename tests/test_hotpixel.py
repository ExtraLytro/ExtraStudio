"""Hot-pixel map and repair tests (synthetic frames; no hardware needed).

    .venv/Scripts/python tests/test_hotpixel.py
"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import hotpixel as H, rawfmt  # noqa: E402

HOT = [(10, 10), (11, 40), (200, 301), (0, 0), (63, 63)]   # includes a corner + an edge


def _dark(h=64, w=64, seed=0):
    rng = np.random.default_rng(seed)
    d = rng.normal(200, 5, (h, w)).astype(np.float32)
    for y, x in HOT:
        if y < h and x < w:
            d[y, x] = 3000
    return d


def test_map_finds_only_the_hot_pixels():
    d = _dark()
    got = set(H.map_from_dark(d).tolist())
    want = {y * 64 + x for y, x in HOT if y < 64 and x < 64}
    assert got == want, (sorted(got), sorted(want))


def test_bright_texture_is_not_hot():
    # a smooth bright patch (like a lit microlens) is bright but not an outlier
    d = _dark()
    d[20:40, 20:40] += 2000
    got = set(H.map_from_dark(d).tolist())
    # (a sharp corner of the patch can trip it; a dark frame has no such edges)
    assert all(not (22 <= i // 64 < 38 and 22 <= i % 64 < 38) for i in got)


def test_repair_uses_same_colour_neighbours():
    rng = np.random.default_rng(1)
    img = np.zeros((64, 64), np.float32)
    # a Bayer-like pattern: each colour plane has its own level
    img[0::2, 0::2], img[0::2, 1::2], img[1::2, 0::2], img[1::2, 1::2] = 100, 400, 600, 900
    img += rng.normal(0, 1, img.shape).astype(np.float32)
    clean = img.copy()
    hot = np.array([y * 64 + x for y, x in HOT if y < 64 and x < 64], np.uint32)
    img.flat[hot] = 4095
    fixed = H.repair(img, hot)
    assert np.abs(fixed.flat[hot] - clean.flat[hot]).max() < 5, fixed.flat[hot]
    untouched = np.ones(img.size, bool)
    untouched[hot] = False
    assert np.array_equal(fixed.flat[untouched], img.flat[untouched])
    assert img.flat[hot[0]] == 4095            # the input is not modified


def test_registry_and_build_from_raw_file():
    d = np.full((rawfmt.HEIGHT, rawfmt.WIDTH), 200, np.uint16)
    d[100, 100] = d[2000, 31] = 3500
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, "HOTPIXEL.RAW")
        with open(raw, "wb") as f:
            f.write(rawfmt.pack12(d.ravel()))
        root = os.path.join(tmp, "_calibration")
        H.register_dir(root)
        assert H.for_serial("SN1") is None
        H.build_map(raw, root, "SN1")
        m = H.for_serial("SN1")
        assert sorted(m.tolist()) == [100 * rawfmt.WIDTH + 100, 2000 * rawfmt.WIDTH + 31]
        assert H.for_serial("") is None and H.for_serial("OTHER") is None
        H._DIRS.remove(os.path.abspath(root))
        H._CACHE.clear()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} hotpixel tests passed")
