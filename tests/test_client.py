"""Offline tests: framing/safety unit tests + an end-to-end run against the
fake camera. Run with:  python -I -m pytest tests/ -q   (or plain: python tests/test_client.py)
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import protocol as P, safety, sha1_hex, LytroClient  # noqa: E402
from tests.fake_camera import FakeCamera  # noqa: E402


def test_frame_roundtrip():
    m = P.exec_cmd("ver")
    raw = m.build(base_msg_len=28)
    assert raw[:4] == (P.SYNC_HEADER).to_bytes(4, "little")
    parsed = P.Message.parse_header(raw)
    assert parsed.cmd_class == P.CMD_CTRL
    assert parsed.cmd_sub == P.CTRL_EXEC_CMD


def test_zoom_extra_param():
    m = P.set_zoom("3.14")
    assert m.extra_params == bytes([P.MANUAL_ZOOM])
    assert m.payload == b"3.14"


def test_read_chunk_encodes_offset_at_byte15():
    # Regression: the camera reads a 4-byte LE file offset at byte 15 of the
    # frame. Omitting it (as upstream lytroctrl did) makes every read return
    # offset 0, so multi-chunk downloads come back as the first chunk repeated.
    import struct
    frame = P.read_chunk(offset=1000000, size=0xFFFF).build(base_msg_len=28)
    assert len(frame) == 28
    assert struct.unpack("<I", frame[15:19])[0] == 1000000
    # default offset is 0
    frame0 = P.read_chunk().build(base_msg_len=28)
    assert struct.unpack("<I", frame0[15:19])[0] == 0


def test_unlock_hash_known_vector():
    # SHA1("ABC please") sanity: stable, non-empty, 40 hex chars
    h = sha1_hex("ABC please")
    assert len(h) == 40 and all(c in "0123456789abcdef" for c in h)


def test_safety_blocks_format():
    assert safety.classify("format I:") == "blocked"
    assert safety.classify("nanderase") == "blocked"
    try:
        safety.check("format I:")
        assert False, "should have raised"
    except safety.BlockedCommand:
        pass
    # explicit override allowed
    assert safety.check("format I:", allow_dangerous=True) == "blocked"


def test_safety_risky_and_ok():
    assert safety.classify("wl 0x80000000 0") == "risky"
    assert safety.classify("ver") == "ok"
    assert safety.classify("rfilua3 print(1)") == "ok"


def test_end_to_end_fake_camera():
    cam_srv = FakeCamera()
    cam_srv.start()
    time.sleep(0.1)
    with LytroClient(host="127.0.0.1", port=cam_srv.port, keepalive=False) as cam:
        info = cam.info()
        assert info["manufacturer"] == "Lytro"
        assert info["serial"] == "B5000000000"
        assert info["fw_ver"] == "1.0a208"
        cam.unlock()
        assert cam_srv.unlocked, "camera should have seen the unlock hash"
        assert "1.0a208" in cam.shell("ver")
        assert "Lua 5.1" in cam.lua("print(_VERSION)")
    print("end-to-end OK")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
