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


def test_refocus_finds_plane():
    lf = _synthetic_lf()
    s = lf.focus_at(lf.H / 2, lf.W / 2, win=10)
    assert abs(s - 0.5) < 0.2, s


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
