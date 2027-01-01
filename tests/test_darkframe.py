"""Live dark frame tests (no hardware; numbers modelled on the F01's darks).

    .venv/Scripts/python tests/test_darkframe.py
"""
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import darkframe as DF  # noqa: E402

H = W = 512
CH = {(0, 0): 128.0, (0, 1): 142.0, (1, 0): 130.0, (1, 1): 125.0}   # 2 s ISO 3200


def _dark(seed=0, noise=42.0, hot=()):
    rng = np.random.default_rng(seed)
    d = np.empty((H, W), np.float32)
    ramp = np.linspace(0, 4, H, dtype=np.float32)[:, None]          # rows read later
    for (i, j), v in CH.items():
        d[i::2, j::2] = v + ramp[i::2]
    d += rng.normal(0, noise, d.shape).astype(np.float32)
    for f in hot:
        d.ravel()[f] += 900
    return d


def test_level_map_recovers_channels_and_shading():
    lv = DF.level_map(_dark(), block=64)
    for (i, j), v in CH.items():
        ch = lv[i::2, j::2]
        assert abs(float(np.median(ch)) - (v + 2)) < 1.5, (i, j, np.median(ch))
        assert float(ch[-8:].mean() - ch[:8].mean()) > 1.0        # the gradient survives
    assert float(np.abs(np.diff(lv[0::2, 0::2], axis=1)).max()) < 2.0   # smooth: no noise


def test_correct_moves_black_to_nominal():
    d = _dark(seed=1)
    out = DF.correct(d, DF.level_map(d, block=64), 168.0)
    for i in (0, 1):
        for j in (0, 1):
            assert abs(float(np.median(out[i::2, j::2])) - 168.0) < 2.0
    assert abs(float(out.std()) - float(d.std())) < 3.0         # no added noise


def test_hot_pixels_found_without_false_alarms():
    rng = np.random.default_rng(2)
    hot = rng.choice(H * W, 60, replace=False)
    found = DF.hot_pixels(_dark(seed=3, hot=hot))
    assert set(hot.tolist()) <= set(found.tolist())
    assert len(found) <= 61                                     # pure noise stays below 8 sigma


def test_dark_txt_and_exposure_match():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.TXT")
        open(p, "w").write('{"x": {"darkFrame": true, "modulationFrame": false}}')
        assert DF.is_dark_txt(p)
        open(p, "w").write('{"x": {"darkFrame": false}}')
        assert not DF.is_dark_txt(p)
        assert not DF.is_dark_txt(os.path.join(d, "missing.TXT"))
    a = {"shutter_s": 0.5, "iso": 400}
    assert DF.exposure_matches(a, {"shutter_s": 0.5, "iso": 400})
    assert not DF.exposure_matches(a, {"shutter_s": 0.25, "iso": 400})
    assert not DF.exposure_matches(a, {"shutter_s": 0.5, "iso": 800})
    assert not DF.exposure_matches(a, {})


def _txt(path, dark, shutter=0.5, iso=400):
    md = {"devices": {"clock": {"zuluTime": "2026-12-07T21:42:49.000Z"},
                      "shutter": {"frameExposureDuration": shutter},
                      "sensor": {"iso": iso}},
          "image": {"darkFrame": dark}, "camera": {"model": "F01"}}
    txt = {"master": {"picture": {"frameArray": [{"frame": {
        "metadata": md, "privateMetadata": {"camera": {"serialNumber": "A1"}}}}]}}}
    json.dump(txt, open(path, "w"))


def _capture(lib, stem, dark, **kw):
    d = lib.item_dir("A1", "103PHOTO", stem)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, f"{stem}.RAW"), "wb").write(stem.encode() * 4)
    _txt(os.path.join(d, f"{stem}.TXT"), dark, **kw)
    return lib.finalize(d, stem, "A1", "103PHOTO")


def test_library_pairs_photo_and_dark_either_order():
    from studio.library import Library
    for dark_first in (False, True):
        with tempfile.TemporaryDirectory() as root:
            lib = Library(root)
            if dark_first:
                dk = _capture(lib, "IMG_0020", True)
                assert lib.link_dark(dk) is None                # no photo yet
                ph = _capture(lib, "IMG_0019", False)
                got = lib.link_dark(ph)
            else:
                ph = _capture(lib, "IMG_0019", False)
                assert lib.link_dark(ph) is None                # no dark yet
                dk = _capture(lib, "IMG_0020", True)
                got = lib.link_dark(dk)
            assert got is not None and got.stem == "IMG_0019"
            raw = os.path.join(ph.path, "IMG_0019.DARK.RAW")
            assert open(raw, "rb").read() == b"IMG_0020" * 4
            assert os.path.exists(os.path.join(ph.path, "IMG_0019.DARK.TXT"))
            assert DF.path_for(os.path.join(ph.path, "IMG_0019.RAW")) == raw
            names = [i.stem for i in lib.items()]
            assert names == ["IMG_0019"]                         # the dark item is hidden
            assert len(lib.items(hidden=True)) == 2
            photo = lib.find("A1", "103PHOTO", "IMG_0019")
            assert photo.meta["dark_frame"] == "IMG_0020"
            lib.delete(photo)
            assert lib.items(hidden=True) == []                  # its dark frame goes too


def test_library_refuses_mismatched_dark():
    from studio.library import Library
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        _capture(lib, "IMG_0019", False, shutter=0.5)
        dk = _capture(lib, "IMG_0020", True, shutter=2.0)
        assert lib.link_dark(dk) is None
        assert dk.meta.get("dark") and not dk.meta.get("dark_for")
        assert {i.stem for i in lib.items()} == {"IMG_0019", "IMG_0020"}   # left visible
        _capture(lib, "IMG_0021", False)
        assert lib.link_dark(lib.find("A1", "103PHOTO", "IMG_0021")) is None   # 0022 absent


def test_library_pairs_bracket_darks_by_name():
    from studio.library import Library
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        for n, sh in ((30, 0.25), (31, 0.5), (32, 1.0)):
            _capture(lib, f"IMG_00{n}", False, shutter=sh)
        assert lib.link_dark(lib.find("A1", "103PHOTO", "IMG_0032")) is None
        for n, (stem, sh) in zip((33, 34, 35), (("IMG_0030", 0.25), ("IMG_0031", 0.5),
                                               ("IMG_0032", 1.0))):
            dk = _capture(lib, f"IMG_00{n}", True, shutter=sh)
            dk.meta["dark_of"] = f"103PHOTO/{stem}"
            dk.save_meta()
            got = lib.link_dark(dk)
            assert got is not None and got.stem == stem
        assert sorted(i.stem for i in lib.items()) == ["IMG_0030", "IMG_0031", "IMG_0032"]
        assert lib.find("A1", "103PHOTO", "IMG_0032").meta["dark_frame"] == "IMG_0035"


def test_hdr_frames_use_their_dark_frame():
    from extralytro import hdr, rawfmt
    with tempfile.TemporaryDirectory() as d:
        img = np.full((rawfmt.HEIGHT, rawfmt.WIDTH), 300, np.uint16)
        dark = np.full_like(img, 140)
        dark[0::2, 1::2] = 150
        for name, a in (("IMG_0001.RAW", img), ("IMG_0001.DARK.RAW", dark)):
            open(os.path.join(d, name), "wb").write(rawfmt.pack12(a))
        txt = os.path.join(d, "IMG_0001.TXT")
        _txt(txt, False)
        j = json.load(open(txt))
        md = j["master"]["picture"]["frameArray"][0]["frame"]["metadata"]
        md["image"].update({"rawDetails": {"pixelFormat": {"black": {"r": 168, "gr": 168, "gb": 168, "b": 168},
                                                          "white": {"r": 4095, "gr": 4095, "gb": 4095, "b": 4095}}},
                            "color": {"whiteBalanceGain": {"r": 1, "gr": 1, "gb": 1, "b": 1},
                                      "ccmRgbToSrgbArray": [1, 0, 0, 0, 1, 0, 0, 0, 1]}})
        json.dump(j, open(txt, "w"))
        b = hdr.load_bayer(os.path.join(d, "IMG_0001.RAW"), txt)
        assert abs(float(np.median(b[0::2, 0::2])) * (4095 - 168) - 160) < 1    # 300 - 140
        assert abs(float(np.median(b[0::2, 1::2])) * (4095 - 168) - 150) < 1    # 300 - 150
        os.remove(os.path.join(d, "IMG_0001.DARK.RAW"))
        b = hdr.load_bayer(os.path.join(d, "IMG_0001.RAW"), txt)
        assert abs(float(np.median(b)) * (4095 - 168) - 132) < 1                # 300 - 168


class FakeCam:
    transport = "wifi"

    def __init__(self, fail=False):
        self.cmds, self.fail = [], fail

    def shell(self, cmd, timeout=None, **_):
        self.cmds.append(cmd)
        if cmd == "rficapture" and self.fail:
            raise IOError("link lost")
        return "[CAPTURE POOL] x\nCapture Done in 2000ms\n"


def test_dark_flag_always_cleared():
    from extralytro import capture
    cam = FakeCam()
    capture.dark_frame(cam, None, settle=0)
    assert cam.cmds[0] == "rfidarkframe 1" and cam.cmds[-1] == "rfidarkframe 0"
    cam = FakeCam(fail=True)
    try:
        capture.dark_frame(cam, None, settle=0)
    except IOError:
        pass
    assert cam.cmds[-1] == "rfidarkframe 0"


def test_dark_frame_failure_keeps_photos():
    from studio import camera_tab as CT
    from extralytro import camops, shooting as S
    cam = FakeCam()
    photos = [camops.Capture("103PHOTO", f"IMG_00{n}", {"RAW": 1, "TXT": 1}) for n in (29, 30)]
    calls = []

    def boom(cam_, ex, journal=None, settle=0):
        calls.append(ex)
        raise IOError("the camera's USB connection reset")
    saved = (CT.dark_exposure, CT.capmod.dark_frame, CT.camops.folders, CT.camops.list_captures)
    CT.dark_exposure = lambda cam_, cap: (S.Exposure(manual=True, shutter=0.25, iso=800), None)
    CT.capmod.dark_frame = boom
    CT.camops.folders = lambda cam_: ["103PHOTO"]
    CT.camops.list_captures = lambda cam_, since=None: []
    msgs = []
    try:
        out = CT.shoot_darks(cam, photos, progress=msgs.append)
    finally:
        CT.dark_exposure, CT.capmod.dark_frame, CT.camops.folders, CT.camops.list_captures = saved
    assert out == [] and len(calls) == 1                 # stopped after the first failure
    assert cam.cmds == ["rfidarkframe 0"]                 # flag cleared anyway
    assert any("stopped" in m for m in msgs)


def test_focus_merge_keeps_every_frames_dark():
    """The merged item holds copies of the frames; each frame's dark frame must
    go along, or frames 2.. decode without theirs."""
    from studio.library import Library
    from studio import engine, focusmerge
    with tempfile.TemporaryDirectory() as root:
        lib = Library(root)
        photos = [_capture(lib, f"IMG_00{n}", False) for n in (40, 41, 42)]
        for n, ph in zip((43, 44, 45), photos):
            dk = _capture(lib, f"IMG_00{n}", True)
            dk.meta["dark_of"] = f"103PHOTO/{ph.stem}"
            dk.save_meta()
            assert lib.link_dark(dk) is not None
        photos = [lib.find("A1", "103PHOTO", p.stem) for p in photos]
        saved = (engine.load, focusmerge.measure, lib._render_thumb)
        engine.load = lambda *a, **k: None
        focusmerge.measure = lambda lfs, lams, progress=None: [
            {"offset": float(i), "how": "test"} for i in range(len(lfs))]
        lib._render_thumb = lambda item: None
        try:
            m = lib.merge_focus(photos)
        finally:
            engine.load, focusmerge.measure, lib._render_thumb = saved
        for i, src in enumerate(("IMG_0043", "IMG_0044", "IMG_0045")):
            raw = os.path.join(m.path, "IMG_0040_FOCUS" + (f"_F{i}" if i else "") + ".RAW")
            dark = DF.path_for(raw)
            assert dark and open(dark, "rb").read() == src.encode() * 4, (i, dark)
            assert os.path.exists(dark[:-4] + ".TXT")


def _pattern_darks(n, size=256, fixed=20.0, noise=18.0, seed=0):
    """Darks sharing one per-pixel fixed pattern (as measured on the F01: random
    noise ~18, fixed pattern ~20 at 1/16 s ISO 794) plus fresh noise each."""
    rng = np.random.default_rng(seed)
    fp = rng.normal(0, fixed, (size, size)).astype(np.float32)
    base = np.full((size, size), 169.0, np.float32)
    return fp, [base + fp + rng.normal(0, noise, (size, size)).astype(np.float32)
                 for _ in range(n)]


def test_master_dark_beats_level_only():
    fp_true, darks = _pattern_darks(17)
    fp, level, hot = DF.build_master(darks[:16])
    test = darks[16]
    level_only = (test - DF.level_map(test))[8:-8, 8:-8].std()
    with_master = (test - DF.level_map(test) - fp)[8:-8, 8:-8].std()
    assert level_only > 25 and with_master < 20, (level_only, with_master)
    assert np.corrcoef(fp.ravel(), fp_true.ravel())[0, 1] > 0.95


def test_typical_black_without_a_dark_frame():
    bayer = np.full((8, 8), 170.0, np.float32)
    for k, off in enumerate(DF.TYPICAL):
        bayer[k // 2::2, k % 2::2] += off
    assert np.allclose(DF.prepare(bayer, 168.0, typical=True)[0], 170.0)
    assert np.allclose(DF.prepare(bayer, 168.0)[0], bayer)


def test_master_pattern_is_taken_off_as_strongly_as_it_is_there():
    fp_true, darks = _pattern_darks(16)
    fp, level, hot = DF.build_master(darks)
    rng = np.random.default_rng(9)
    for true in (0.0, 0.5, 0.95):
        photo = 168 + np.linspace(20, 200, 256)[None] + true * fp_true + rng.normal(0, 18, fp.shape)
        assert abs(DF.strength(photo.astype(np.float32), fp) - true) < 0.08, true


def test_master_dark_saved_found_and_applied():
    from extralytro import pipeline, hotpixel
    _, darks = _pattern_darks(9)
    with tempfile.TemporaryDirectory() as root:
        fp, level, hot = DF.build_master(darks[:8])
        name = DF.master_name(0.0625, 15.875)
        path = os.path.join(root, "A1", DF.MASTER_DIR, name)
        DF.save_master(path, fp, level, hot, {"frames": 8})
        assert DF.parse_master_name(name) == (0.0625, 15.875)
        assert DF.find_master([root], "A1", 0.0625, 15.875) == path
        assert DF.find_master([root], "A1", 0.0625, 7.9) is None       # other gain
        assert DF.find_master([root], "A1", 0.03, 15.875) == path      # a similar shutter will do
        assert DF.find_master([root], "A1", 0.5, 15.875) is None       # not one so different
        near = os.path.join(root, "A1", DF.MASTER_DIR, DF.master_name(1 / 60, 15.875))
        DF.save_master(near, fp, level, hot, {"frames": 8})
        assert DF.find_master([root], "A1", 1 / 50, 15.875) == near    # the nearest
        assert DF.find_master([root], "A1", 0.0625, 15.875) == path
        assert DF.find_master([root], "B2", 0.0625, 15.875) is None    # other camera
        # decode: master alone (no live dark) uses its level and pattern
        out, info = DF.prepare(darks[8], 168.0, master_path=path)
        assert info["master"] == name and info["master_frames"] == 8 and "path" not in info
        assert out[8:-8, 8:-8].std() < 0.8 * (darks[8] - DF.level_map(darks[8]))[8:-8, 8:-8].std()
        assert abs(float(np.median(out)) - 168.0) < 1.0
        # lookup from a photo's .TXT (serial, shutter, analog gain)
        txt = os.path.join(root, "p.TXT")
        _txt(txt, False, shutter=0.0625, iso=3200)
        j = json.load(open(txt))
        fr = j["master"]["picture"]["frameArray"][0]["frame"]
        fr["metadata"]["devices"]["sensor"]["analogGain"] = {"gr": 15.875}
        json.dump(j, open(txt, "w"))
        hotpixel.register_dir(root)
        try:
            assert pipeline.auto_master(txt) == path
            _txt(txt, True, shutter=0.0625)
            assert pipeline.auto_master(txt) is None                 # never on a dark itself
        finally:
            hotpixel._DIRS.remove(os.path.abspath(root))
            hotpixel._CACHE.clear()


def test_focus_bracket_shoots_darks_after_the_bracket():
    from studio import camera_tab as CT
    from extralytro import camops
    photos = [camops.Capture("104PHOTO", f"IMG_000{n}", {"RAW": 1, "TXT": 1}) for n in (1, 2, 3)]
    order = []
    listed = iter([[], photos])
    saved = (CT.camops.folders, CT.camops.list_captures, CT.lens.state, CT.capmod.focus_positions,
             CT.capmod.focus_bracket, CT.check_focus, CT.shoot_darks)
    CT.camops.folders = lambda cam_: ["104PHOTO"]
    CT.camops.list_captures = lambda cam_, since=None: next(listed, photos)
    CT.lens.state = lambda cam_: (957, 700)
    CT.capmod.focus_positions = lambda table, zoom, count, macro=False: [620, 680, 740]
    CT.capmod.focus_bracket = (lambda cam_, table, pos, base, journal=None, macro=False, progress=None:
                               order.append("bracket") or [{"focus": p, "exposure": None} for p in pos])
    CT.check_focus = lambda cam_, new, frames, progress: order.append("check")
    CT.shoot_darks = (lambda cam_, ph, journal=None, progress=None:
                      order.append(("darks", [c.stem for c in ph])) or [("D", c.key) for c in ph])
    try:
        new, frames, zoom, darks = CT.job_focus_bracket(FakeCam(), {}, 3, None, dark=True,
                                                        progress=lambda *_: None)
        assert order == ["bracket", "check", ("darks", ["IMG_0001", "IMG_0002", "IMG_0003"])]
        assert zoom == 957 and len(new) == 3 and [k for _, k in darks] == [c.key for c in photos]
        order.clear()
        listed = iter([[], photos])
        *_, darks = CT.job_focus_bracket(FakeCam(), {}, 3, None, progress=lambda *_: None)
        assert darks == [] and ("darks" not in [o[0] for o in order if isinstance(o, tuple)])
    finally:
        (CT.camops.folders, CT.camops.list_captures, CT.lens.state, CT.capmod.focus_positions,
         CT.capmod.focus_bracket, CT.check_focus, CT.shoot_darks) = saved


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} darkframe tests passed")
