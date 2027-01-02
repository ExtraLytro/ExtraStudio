"""Offline tests for the Studio additions (formats, camera ops, engine, exports).

    .venv/Scripts/python tests/test_studio.py
"""
import json
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from extralytro import formats, camops, safety  # noqa: E402
from studio import engine, exports  # noqa: E402


def test_lfp_roundtrip():
    raw = os.urandom(formats.RAW_BYTES)
    txt = {"master": {"picture": {"frameArray": [{"frame": {
        "metadata": {"devices": {"x": 1}}, "privateMetadata": {"p": 2}}}]}}}
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.lfp")
        formats.write_lfp(p, raw, txt)
        lfp = formats.read_lfp(p)
        r, md, pm = lfp.raw_frame()
        assert r == raw and md == {"devices": {"x": 1}} and pm == {"p": 2}
        back = formats.lfp_to_txt_json(md, pm)
        assert back["master"]["picture"]["frameArray"][0]["frame"]["metadata"] == md


def test_lfp_is_what_lytro_desktop_reads():
    """Lytro Desktop 5 refuses sections whose version isn't 0 ("Truncated chunk")."""
    txt = {"master": {"picture": {"frameArray": [{"frame": {
        "metadata": {"a": 1}, "privateMetadata": {"p": 2}}}]}}}
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.lfp")
        formats.write_lfp(p, bytes(formats.RAW_BYTES), txt)
        data = open(p, "rb").read()
    assert struct.unpack(">II", data[8:16]) == (1, 0)
    pos, kinds = 16, []
    while pos < len(data):
        version, n = struct.unpack(">II", data[pos + 8:pos + 16])
        assert version == 0
        kinds.append(data[pos:pos + 8])
        pos += 96 + n
        pos += (-pos) % 16
    assert kinds == [formats.MAGIC_M] + 3 * [formats.MAGIC_C] and pos == len(data)


def test_lytro_desktop_5_library_raw():
    """raw.lfp in a Lytro Desktop 5 library lists its frames under "frames"."""
    meta = {"frames": [{"frame": {"metadataRef": "m", "privateMetadataRef": "p", "imageRef": "i"}}]}
    raw = bytes(formats.RAW_BYTES)
    got = formats.LFPFile(meta, {"m": b'{"a": 1}', "p": b'{"b": 2}', "i": raw}).raw_frame()
    assert got == (raw, {"a": 1}, {"b": 2})


def test_stk_parse():
    jp = [b"\xff\xd8\xff" + bytes([i]) * 50 + b"\xff\xd9" for i in range(3)]
    body = b"".join(struct.pack("<I", len(j)) + j for j in jp)
    head = struct.pack("<7I", 0, 50, 0, 12, 3, 320, 320)
    data = head + body
    w, h, frames = formats.read_stk(data)
    assert (w, h) == (320, 320) and frames == jp


def test_yuyv_gray():
    s = 4
    data = bytes([128, 128, 128, 128] * (s * s // 2))
    rgb = formats.yuyv_to_rgb(data, s)
    assert rgb.shape == (s, s, 3) and np.all(np.abs(rgb.astype(int) - 128) <= 1)


def test_delete_guard():
    cap = camops.Capture("100PHOTO", "IMG_0001", {"RAW": 10, "TXT": 5})

    class Cam:
        cmds = []

        def shell(self, c, allow_dangerous=False):
            safety.check(c, allow_dangerous=allow_dangerous)
            self.cmds.append(c)
            return ""

    cam = Cam()
    with tempfile.TemporaryDirectory() as d:
        try:
            camops.delete_capture(cam, cap, d)
            raise AssertionError("deleted without a backup")
        except RuntimeError:
            pass
        open(os.path.join(d, "IMG_0001.RAW"), "wb").write(b"x" * 10)
        open(os.path.join(d, "IMG_0001.TXT"), "wb").write(b"x" * 4)       # wrong size
        try:
            camops.delete_capture(cam, cap, d)
            raise AssertionError("deleted with a size mismatch")
        except RuntimeError:
            pass
        open(os.path.join(d, "IMG_0001.TXT"), "wb").write(b"x" * 5)
        camops.delete_capture(cam, cap, d)
    assert cam.cmds == [r"del I:\DCIM\100PHOTO\IMG_0001.RAW", r"del I:\DCIM\100PHOTO\IMG_0001.TXT"]
    assert not camops.DELETABLE.match(r"I:\DCIM\100PHOTO\*.*")
    assert not camops.DELETABLE.match(r"I:\FIRMWARE.TXT")


def test_parse_listing():
    txt = "IMG_0001.RAW  (A)  16137600\nIMG_0001.TXT (A) 12407\n.  (D) 0\n"
    got = [(m.group(1), int(m.group(2))) for m in camops.DIR_RE.finditer(txt)]
    assert ("IMG_0001.RAW", 16137600) in got and ("IMG_0001.TXT", 12407) in got


def test_uart_header_stripped():
    from extralytro.client import strip_uart_header
    assert strip_uart_header(b"\x01\x00\x00\x00@\x96N\x00008.JPG") == b"008.JPG"
    assert strip_uart_header(b"plain text") == b"plain text"


def test_listing_survives_firmware_log_and_cwd():
    """Real fw 1.0a208 output: a debug log message lands mid-line; the shell is
    in some other directory; every name must still come back whole."""
    log = "[00000206.782778] \x1b[34m[NetCommFG] IN: opcode=C6, length=1048575\r\n\x1b[m"
    listing = ("\r\n.                      (-)                  <DIR>\r\n"
               "IMG_0008.INF           (-)                    269\r\n"
               "IMG_0" + log + "008.JPG           (-)                2260000\r\n"
               "\tFree bytes:  5586747392\r\n")
    cmds = []

    class Cam:
        def shell(self, c, allow_dangerous=False):
            cmds.append(c)
            return listing

    got = dict(camops.list_folder(Cam(), "100PHOTO"))
    assert got == {"IMG_0008.INF": 269, "IMG_0008.JPG": 2260000}, got
    assert all(c == "dir I:\\DCIM\\100PHOTO" for c in cmds), cmds
    assert camops.storage_free(Cam()) == 5586747392


def test_parse_rfibat():
    """Format string from the fw 1.0a208 image (what the camera UI parses)."""
    txt = ("\x1b[m[00000012.000001] noise\r\nVbus: 1; Dplusdminus: 0;\r\n"
           "From power driver:\r\nBattery at 3.98 volts (64%), acquired at 76323214371\r\n"
           "From battery gauge:\r\n"
           "Average Current: 0.412000 A State of Charge: 73% Voltage: 3.981000 V "
           "Temperature: 27.500000 C\r\n")
    st = camops.parse_rfibat(txt)
    assert st["percent"] == 64 and st["gauge_percent"] == 73      # the screen's number
    assert abs(st["volts"] - 3.981) < 1e-6
    assert st["usb_power"] and st["charging"] and st["temp_c"] == 27.5
    assert camops.describe_battery(st).startswith("64% · charging")
    # no usable screen figure: the gauge's stands in
    for bad in (txt.replace("(64%)", "(123%)"), txt.replace("Battery at", "")):
        assert camops.parse_rfibat(bad)["percent"] == 73
    assert camops.describe_battery({}) == "unknown"


def test_stk_slices_split_strips():
    import io
    from PIL import Image
    jpegs = []
    for k in range(3):
        strip = np.zeros((1280, 320, 3), np.uint8)
        for i in range(4):
            strip[i * 320:(i + 1) * 320] = 20 * (4 * k + i)
        b = io.BytesIO()
        Image.fromarray(strip).save(b, "JPEG", quality=95)
        jpegs.append(b.getvalue())
    body = b"".join(struct.pack("<I", len(j)) + j for j in jpegs)
    data = struct.pack("<7I", 0, 50, 0, 12, 3, 320, 320) + body
    sl = formats.stk_slices(data)
    assert len(sl) == 12 and sl[0].shape == (320, 320, 3)
    assert [int(round(s.mean() / 20)) for s in sl] == list(range(12))


def test_old_default_views_get_autofocus():
    from studio.editor import _view_is_users, SETTINGS_VERSION
    old_default = {"view": {"slope": 0.0, "aperture": 4.0, "u": 0.0, "v": 0.0}}
    assert not _view_is_users(old_default)
    assert _view_is_users({"view": {"slope": 0.3, "aperture": 4.0, "u": 0, "v": 0}})
    assert _view_is_users({**old_default, "v": SETTINGS_VERSION})
    assert not _view_is_users({})


def test_autofocus_finds_plane():
    lf = _synthetic_lf(true_slope=0.5)
    assert abs(lf.autofocus() - 0.5) < 0.2


def _near_smooth_before_texture(near=1.0, far=-0.4, half=26, floor=False):
    """Views of a textured wall at `far` with a smooth, faintly marked disc at `near` before it
    (or, for `floor`, one textured surface running from far to near)."""
    from extralytro.decode import GridSpec
    from extralytro import pipeline
    S, N = 7, 128
    rng = np.random.default_rng(5)
    yy, xx = np.mgrid[0:N, 0:N].astype(float)
    wall = engine._blur(rng.random((N, N)), 3, 2)
    wall = 0.4 + 0.1 * (wall - wall.mean()) / wall.std()
    skin = engine._blur(rng.random((N, N)), 7, 2)
    skin = 0.5 + 0.03 * (skin - skin.mean()) / skin.std()
    L = np.zeros((S, S, N, N, 3), np.float32)
    for a in range(S):
        for b in range(S):
            def seen(img, s, a=a, b=b):
                y, x = (np.clip(p, 0, N - 1.001) for p in (yy + s * (a - 3), xx + s * (b - 3)))
                i, k = y.astype(int), x.astype(int)
                u, v = y - i, x - k
                return ((img[i, k] * (1 - v) + img[i, k + 1] * v) * (1 - u)
                        + (img[i + 1, k] * (1 - v) + img[i + 1, k + 1] * v) * u)
            if floor:
                v = seen(wall, far + (near - far) * yy / N)
            else:
                disc = ((yy - N / 2) ** 2 + (xx - N / 2) ** 2 < half ** 2).astype(float)
                m = seen(disc, near)
                v = seen(wall, far) * (1 - m) + seen(skin, near) * m
            L[a, b] = (v + rng.normal(0, 0.004, (N, N)))[..., None]
    grid = GridSpec(pitch=10.0, oy=5, ox=5, ny=N, nx=N, samples=S)
    return engine.LightField(pipeline.Capture(L=L, grid=grid, calib=None, color=None))


def test_autofocus_prefers_a_smooth_near_subject():
    lf = _near_smooth_before_texture()
    assert lf.near_subject(-0.4) is not None
    assert abs(lf.autofocus() - 1.0) < 0.2


def test_autofocus_takes_a_subject_at_the_near_end():
    """At the end of the range or just beyond, it is still close to sharp there."""
    for near in (1.5, 1.6):
        assert abs(_near_smooth_before_texture(near=near).autofocus() - 1.5) < 0.12, near


def test_autofocus_ignores_what_is_too_near_to_be_sharp():
    lf = _near_smooth_before_texture(near=2.2)
    assert abs(lf.autofocus() + 0.4) < 0.2


def test_autofocus_ignores_something_small_in_front():
    lf = _near_smooth_before_texture(half=8)
    assert abs(lf.autofocus() + 0.4) < 0.2


def test_a_floor_is_no_near_subject():
    lf = _near_smooth_before_texture(near=1.2, far=-0.8, floor=True)
    assert lf.near_subject(-0.4) is None


def test_click_on_a_smooth_spot_focuses_there():
    lf = _near_smooth_before_texture()
    for y, x in ((64, 64), (64, 46), (82, 64)):
        assert abs(lf.focus_at(y, x) - 1.0) < 0.25, (y, x)
    for y, x in ((20, 20), (105, 100)):
        assert abs(lf.focus_at(y, x) + 0.4) < 0.25, (y, x)


def test_clock_sync_and_idle():
    """Formats seen on a real F01: `rfigettimestamp` -> 'timestamp = <unix s>'."""
    import time

    class Cam:
        def __init__(self):
            self.t, self.cmds = 1294150102, []          # reset clock: 2011-01-04

        def shell(self, c, allow_dangerous=False):
            self.cmds.append(c)
            if c == "rfigettimestamp":
                return f"timestamp = {self.t}\r\n\\DCIM> "
            if c.startswith("rfisettimestamp "):
                self.t = int(c.split()[1])
                return "\\DCIM> "
            if c.startswith("rfiidle"):
                return ("Disabling" if c.endswith("0") else "Enabling") + " idle timeout\r\n"
            return ""

    cam = Cam()
    before, after, changed = camops.sync_clock(cam)
    assert before == 1294150102 and changed and abs(after - time.time()) < 5
    b2, a2, changed2 = camops.sync_clock(cam)           # already right: no write
    assert not changed2 and sum(c.startswith("rfisettimestamp") for c in cam.cmds) == 1
    assert camops.set_idle_timeout(cam, False) == "Disabling idle timeout"
    assert cam.cmds[-1] == "rfiidle 0"


def test_low_battery_releases_keep_awake():
    """Below 15% and not charging, Studio must not hold the camera awake."""
    assert camops.awake_ok({}) and camops.awake_ok({"percent": 15.0})
    assert not camops.awake_ok({"percent": 14.0, "charging": False})
    assert camops.awake_ok({"percent": 3.0, "charging": True})
    assert "draining" in camops.describe_battery(
        {"percent": 40.0, "usb_power": True, "amps": -0.12, "charging": False})

    from studio.camera_tab import job_session_setup

    class Cam:
        def __init__(self, pct, amps):
            self.cmds, self.pct, self.amps = [], pct, amps

        def shell(self, c, allow_dangerous=False):
            self.cmds.append(c)
            if c == "rfibat":
                # the gauge chip reads higher than the screen, as on the camera
                gauge = round(23.7 + 0.763 * self.pct)
                return (f"Battery at 3.60 volts ({self.pct}%), acquired at 1\r\n"
                        f"Average Current: {self.amps} A State of Charge: {gauge}% "
                        "Voltage: 3.6 V Temperature: 25.0 C Vbus: 1;")
            if c.startswith("rfiidle"):
                return "Disabling idle timeout\r\n"
            return ""

    low = Cam(9, -0.05)
    assert job_session_setup(low, False, True)[3] is None
    assert not any(c.startswith("rfiidle") for c in low.cmds)
    ok = Cam(80, -0.05)
    assert job_session_setup(ok, False, True)[3] is True and ok.cmds[-1] == "rfiidle 0"
    charging = Cam(9, 0.4)
    assert job_session_setup(charging, False, True)[3] is True


def test_rotation_from_accel():
    from extralytro.lfp_meta import rotation_from_accel
    assert rotation_from_accel(0.02, 0.95, 0.03) == 0      # level (real F01 data)
    assert rotation_from_accel(0.04, 0.38, 0.85) == 0      # pointing down (real)
    assert rotation_from_accel(0.02, -1.06, -0.06) == 180  # USB port up (real)
    assert rotation_from_accel(1.05, -0.05, -0.09) == 270  # sideways (real, 2026-12-08)
    assert rotation_from_accel(-0.95, 0.05, 0.1) == 90


def test_capture_info():
    import json
    import tempfile
    from extralytro import lfp_meta
    md = {"devices": {"clock": {"zuluTime": "2011-01-02T00:57:42.000Z"},
                      "shutter": {"frameExposureDuration": 1 / 35},
                      "sensor": {"iso": 3200}, "ndfilter": {"exposureBias": 0.0},
                      "accelerometer": {"sampleArray": [{"x": 0.0, "y": 0.95, "z": 0.05}]}},
          "modes": {"creative": "tap", "exposureDurationMode": "auto"},
          "camera": {"make": "Lytro, Inc.", "model": "F01", "firmware": "v1.0a208, x"}}
    txt = {"master": {"picture": {"frameArray": [{"frame": {
        "metadata": md, "privateMetadata": {"camera": {"serialNumber": "A1"}}}}]}}}
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "IMG.TXT")
        json.dump(txt, open(p, "w"))
        info = lfp_meta.capture_info(p)
    assert info["shutter"] == "1/35 s" and info["iso"] == 3200 and info["rotation"] == 0
    assert not info["date_reliable"]                    # reset camera clock
    rows = dict(lfp_meta.describe(info))
    assert "camera clock was not set" in rows["Taken"] and rows["ND filter"] == "off"


def _synthetic_lf(S=5, H=40, W=40, true_slope=0.5):
    """A light field of a textured plane at a known refocus slope."""
    from extralytro.decode import GridSpec
    from extralytro import pipeline
    rng = np.random.default_rng(1)
    tex = rng.random((H + 20, W + 20, 3)).astype(np.float32)
    c = (S - 1) / 2
    L = np.zeros((S, S, H, W, 3), np.float32)
    for a in range(S):
        for b in range(S):
            L[a, b] = engine.shift_bilinear(tex, -true_slope * (a - c), -true_slope * (b - c))[10:10 + H, 10:10 + W]
    grid = GridSpec(pitch=10.0, oy=5, ox=5, ny=H, nx=W, samples=S)
    cap = pipeline.Capture(L=L, grid=grid, calib=None, color=None)
    return engine.LightField(cap)


def test_box_is_the_plain_mean():
    im = np.random.default_rng(0).random((30, 41, 3)).astype(np.float32)
    exact = im.astype(np.float64)
    for k in (1, 3, 9, 15, 61):
        ap = np.pad(exact, [(k // 2, k // 2)] * 2 + [(0, 0)], mode="edge")
        want = np.stack([[ap[y:y + k, x:x + k].mean((0, 1)) for x in range(41)] for y in range(30)])
        assert np.abs(engine._box(im, k) - want).max() < 1e-6, k
        assert engine._box(im, k).shape == im.shape and engine._box(im, k).dtype == np.float32


def test_shift_repeats_the_edge():
    """Not the opposite side of the picture (it showed as a line of wrong colour)."""
    im = np.zeros((12, 12, 3), np.float32)
    im[-3:] = im[:, -3:] = 1.0
    assert engine.shift_bilinear(im, 2.4, 1.7)[:5, :5].max() == 0
    assert np.allclose(engine.shift_bilinear(im, 0.5, 0)[9], 0.5 * (im[9] + im[8]))


def test_refocus_finds_plane():
    lf = _synthetic_lf()
    s = lf.focus_at(lf.H / 2, lf.W / 2, win=10)
    assert abs(s - 0.5) < 0.2, s


def test_refocus_not_pulled_to_zero_by_sharp_views():
    """Real views are sharp (no resampling), so a zero shift keeps them sharper
    than any fractional shift. That made focus_at return 0 on macro shots."""
    from extralytro.decode import GridSpec
    from extralytro import pipeline
    S, H, W, up, true_slope = 5, 48, 48, 4, 0.75
    rng = np.random.default_rng(3)
    fine = np.repeat(rng.random(((H + 24) * up, (W + 24) * up)).astype(np.float32)[..., None], 3, -1)
    c = (S - 1) // 2
    L = np.zeros((S, S, H, W, 3), np.float32)
    for a in range(S):
        for b in range(S):
            dy, dx = (int(round(-true_slope * (a - c) * up)), int(round(-true_slope * (b - c) * up)))
            v = np.roll(fine, (dy, dx), (0, 1))
            v = v.reshape(H + 24, up, W + 24, up, 3).mean((1, 3))     # sensor pixels: no resampling blur
            L[a, b] = v[12:12 + H, 12:12 + W] + rng.normal(0, 0.02, (H, W, 3))
    grid = GridSpec(pitch=10.0, oy=5, ox=5, ny=H, nx=W, samples=S)
    lf = engine.LightField(pipeline.Capture(L=L, grid=grid, calib=None, color=None))
    s = lf.focus_at(H // 2, W // 2, win=12)
    assert abs(s - true_slope) < 0.2, s
    assert abs(lf.autofocus() - true_slope) < 0.2


def test_hq_and_exports():
    lf = _synthetic_lf()
    v, e = engine.View(slope=0.5, aperture=9), engine.Edits()
    hq = lf.render(v, e, hq=True, up=2)
    assert hq.shape[0] == 2 * lf.H and np.isfinite(hq).all()
    with tempfile.TemporaryDirectory() as d:
        exports.save_image(hq, os.path.join(d, "a.tif"))
        exports.save_depth_jpeg(hq, np.random.rand(lf.H, lf.W).astype(np.float32),
                                os.path.join(d, "b.jpg"))
        data = open(os.path.join(d, "b.jpg"), "rb").read()
        assert b"GDepth:Format" in data and b"http://ns.adobe.com/xmp/extension/" in data
        exports.living_picture(lf, e, os.path.join(d, "c.html"), n=4, up=1)
        assert "Click to refocus" in open(os.path.join(d, "c.html"), encoding="utf-8").read()


def test_views_cache_skips_rectify():
    lf0 = _synthetic_lf()
    cap = lf0.cap
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "views.npz")
        a = engine.LightField(cap, views_cache=p)
        assert os.path.exists(p)
        orig = engine.LightField._rectify
        engine.LightField._rectify = lambda self: (_ for _ in ()).throw(AssertionError("rectified"))
        try:
            b = engine.LightField(cap, views_cache=p)
        finally:
            engine.LightField._rectify = orig
        assert b._L is None                         # despeckle waits for the HQ render
        assert np.abs(b.R - a.R).max() < 2e-3 * max(1.0, float(a.R.max()))   # float16
        assert np.allclose(b.gain, a.gain)
        v = engine.View(slope=0.5, aperture=9)
        assert np.abs(b.render_linear(v) - lf0.render_linear(v)).max() < 2e-3
        assert np.allclose(b.L, lf0.L)              # lazily despeckled = eager result
        # a cache from another version (or shape) is rebuilt, not trusted
        z = dict(np.load(p))
        z["version"] = np.array(engine.VIEWS_VERSION + 1)
        np.savez(p, **z)
        c = engine.LightField(cap, views_cache=p)
        assert np.allclose(c.R, lf0.R)
        assert int(np.load(p)["version"]) == engine.VIEWS_VERSION


def test_edits_roundtrip():
    e = engine.Edits.from_dict({"contrast": 12, "bw": True, "bogus": 1})
    assert e.contrast == 12 and e.bw and engine.Edits.from_dict(e.to_dict()) == e
    json.dumps(e.to_dict())


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
            n += 1
    print(f"{n} tests passed")
