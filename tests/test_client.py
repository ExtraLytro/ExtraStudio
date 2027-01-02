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


def test_safety_blocks_raw_media_reads():
    for c in ["sdread 0 1", "sdread 0 1 1", "nandread 0", "mdirect 5 0 0 1 0", "smed FLASH"]:
        assert safety.classify(c) == "blocked", c
    assert safety.classify("dump c 2147487744 16") == "ok"
    assert safety.classify("txt") == "ok"

def test_console_only_reads():
    for c in ("ver", "dir I:\\", "rfibat", "rfitamron ?", "help dir", " rfisettings Exp "):
        assert safety.check_console(c) == c.strip()
    for c in ("", "rfilua3 rfi.monitor('format I:')", "rfilua", "rfilua2 i:/lua/x.lua",
              "repeat 1 format I:", "rfisfc 1", "fc 0x80000000", "wl 0x80000000 0", "!script x",
              "rfibat w 1", "rfitamron af 700", "del I:\\X", "reboot", "ver; format I:",
              "ver\nformat I:", "cpu 1", "rfisetsetting bool X 1", "format I:"):
        try:
            safety.check_console(c)
        except safety.BlockedCommand:
            continue
        raise AssertionError(f"Console allowed {c!r}")
    assert safety.classify("repeat 1 format I:") == "blocked"


def test_safety_rfiinject_by_event():
    ok = ["rfiinject touch-down 64 64", "rfiinject verbose touch-up 1 2",
          "rfiinject slider-down 50", "rfiinject button-down 0", "rfiinject button-up 0"]
    for c in ok:
        assert safety.classify(c) == "ok", c
    assert safety.classify("rfiinject button-down 1") == "risky"
    assert safety.classify("rfiinject verbose button-up 1") == "risky"
    for c in ["rfiinject usb 1 0", "rfiinject verbose usb 0 1", "rfiinject", "rfiinject bogus"]:
        assert safety.classify(c) == "blocked", c
    try:
        safety.check("rfiinject usb 1 0")
        assert False, "should be blocked"
    except safety.BlockedCommand as e:
        assert "USB" in str(e)


NEVER_SEND = [
    "rfimcutest", "rfimcudump 0 16", "rfimcutestalive", "RfiMcuTestPin", "rfimcuflash x",
    "rfimcusetserno x",
    "rfilenslambda", "rfilensconv", "RFILENSCONV", " rfilensconv x", "rfifsck", "rfifsck A:",
    "rfibat w", "rfibat w 1 2", "rfibat\tw 1", "RfiBat W 1", "rfibat 1",
    "rfiwifimode off", "rfiwifimode OFF", "rfiwifimode off sync", "rfiwifimode bogus",
    "rfiresetsetting EnableManualControls", "rfiresetsetting",
    "rfisetsetting", "rfisetsettingex", "rfisetsetting string ManualESSID x",
    "rfisetsetting bool SomeOtherKey 1",
    # known keys with a setter, type or value that isn't the verified one
    "rfisetsettingex int EnableManualControls 1", "rfisetsettingex bool EnableManualControls 1",
    "rfisetsetting float ExposureManualValue 0.01", "rfisetsettingex float ExposureCompensation 1.0",
    "rfisetsetting bool EnableManualControls 2", "rfisetsetting bool EnableManualControls 1 2",
    "rfisetsettingex float ExposureManualValue nan", "rfisetsettingex float ExposureManualValue",
]


def test_safety_blocks_the_never_use_list():
    for c in NEVER_SEND:
        assert safety.classify(c) == "blocked", c
        try:
            safety.check(c)
        except safety.BlockedCommand:
            continue
        raise AssertionError(f"{c!r} should be blocked")


def test_safety_allows_what_studio_sends():
    for c in ["rfibat", " rfibat ", "rfiidle 0", "rfiidle 1", "rfiwifimode", "rfiwifimode share",
              "rfiwifimode sync", "rfisettings", "rfisettings Exp", "rfievcomp -0.500000",
              "rfigetsetting x EnableManualControls", "rfigetsettingex float ExposureManualValue",
              "rfisetsetting bool EnableManualControls 1", "rfisetsetting bool NDFilterManualEngaged 0",
              "rfisetsettingex float ExposureManualValue 0.008000",
              "rfisetsettingex float SensorGainManualValue 8.000000"]:
        assert safety.classify(c) == "ok", c


def test_blocked_command_never_reaches_the_client_transport():
    cam = LytroClient(host="127.0.0.1", port=1, keepalive=False)    # never connected
    sent = []
    cam._transact = sent.append
    for c in NEVER_SEND:
        try:
            cam.shell(c)
        except safety.BlockedCommand:
            continue
        raise AssertionError(f"{c!r} should be blocked")
    assert sent == []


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


def _download_blob(**fake_kw):
    import os
    blob = os.urandom(3 * 1024 * 1024 + 12345)      # several big chunks, odd tail
    srv = FakeCamera(blob=blob, **fake_kw)
    srv.start()
    time.sleep(0.1)
    with LytroClient(host="127.0.0.1", port=srv.port, keepalive=False) as cam:
        with cam._lock:
            cam._send(P.get_camera_info())
            cam._recv()
            data = cam._read_stream()
        return blob, data, srv, cam.read_chunk


def test_big_chunk_download_is_byte_exact():
    # the fake sends at most 256 KB per reply, so this also covers short replies
    blob, data, srv, chunk = _download_blob()
    assert data == blob
    assert max(srv.read_sizes) > 0xFFFF, "should ask for more than 64 KB"
    assert chunk > 0xFFFF


def test_read_size_never_exceeds_cap():
    from extralytro.client import READ_CHUNK_MAX
    srv = FakeCamera(blob=b"x" * (READ_CHUNK_MAX * 2 + 7))
    srv.start()
    time.sleep(0.1)
    with LytroClient(host="127.0.0.1", port=srv.port, keepalive=False,
                     read_chunk=1 << 30) as cam:
        with cam._lock:
            cam._send(P.get_camera_info()); cam._recv()
            assert len(cam._read_stream()) == READ_CHUNK_MAX * 2 + 7
    assert max(srv.read_sizes) <= READ_CHUNK_MAX


def test_big_chunk_falls_back_when_camera_refuses():
    blob, data, srv, chunk = _download_blob(max_read=0xFFFF)
    assert data == blob
    assert chunk == 0xFFFF
    assert srv.read_sizes[0] > 0xFFFF and all(s <= 0xFFFF for s in srv.read_sizes[1:])


def test_dropped_download_reconnects_and_retries():
    """Over Wi-Fi the camera twice closed the connection mid-download right
    after a shot; a fresh connection read the file fine."""
    import os
    blob = os.urandom(2 * 1024 * 1024 + 99)
    srv = FakeCamera(blob=blob)
    srv.start()
    time.sleep(0.1)
    with LytroClient(host="127.0.0.1", port=srv.port, keepalive=False, timeout=3) as cam:
        cam.unlock()
        srv.unlocked = False
        srv.drop_after = len(srv.read_sizes) + 2              # mid-file
        seen = []
        data = cam.download_file(r"I:\DCIM\103PHOTO\IMG_0001.RAW",
                                 progress=lambda got, total: seen.append((got, total)))
        assert data == blob
        assert seen[-1] == (len(blob), len(blob)) and len(seen) > 2
        assert srv.connections == 2 and srv.unlocked        # unlocked again after reconnecting
        assert len(cam.download_file(r"I:\DCIM\103PHOTO\IMG_0001.TXT")) == len(blob)


def test_stopping_ends_a_download_and_keeps_the_link():
    """Closing Studio mid-download: no retry, and the last command still works."""
    import os
    from extralytro import camops
    from extralytro.client import DownloadStopped
    srv = FakeCamera(blob=os.urandom(5 * 1024 * 1024))
    srv.start()
    time.sleep(0.1)
    with LytroClient(host="127.0.0.1", port=srv.port, keepalive=False, timeout=3) as cam:
        cam.unlock()
        before = len(srv.read_sizes)

        def progress(got, total):
            cam.stopping.set()
        for _ in range(2):                                    # the second doesn't even start
            try:
                camops.fetch(cam, r"I:\DCIM\103PHOTO\IMG_0001.RAW", "never.RAW", progress=progress)
                assert False, "should have stopped"
            except DownloadStopped:
                pass
        assert len(srv.read_sizes) == before + 1 and not os.path.exists("never.RAW")
        cam.shell("rfiidle 1", read=False)
        assert srv.connections == 1


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
