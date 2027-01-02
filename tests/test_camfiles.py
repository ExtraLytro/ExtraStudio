"""Wi-Fi file upload and clean-up, against a fake camera. Run: python tests/test_camfiles.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import protocol as P  # noqa: E402


def test_put_file_native_flow():
    import threading
    from extralytro import camfiles

    class Cam:
        def __init__(self, refuse=False, write_reply=1, short=False):
            self._lock = threading.RLock()
            self.sent, self.file, self.refuse = [], bytearray(), refuse
            self.write_reply, self.short = write_reply, short

        def _send(self, m):
            self.sent.append(m)

        def _recv(self):
            m = self.sent[-1]
            r = P.Message(m.cmd_class, m.cmd_sub)
            if m.cmd_class == P.CMD_LOAD:
                r.length = 0 if self.refuse else len(m.payload)
            elif m.cmd_class == P.CMD_FW_UP:
                off = m.cmd_sub | int.from_bytes(m.extra_params, "little") << 8
                self.file[off:off + len(m.payload)] = m.payload
                r.length = self.write_reply      # the camera answers 1, not the byte count
            else:
                r.length = 0
            return r

        def download_file(self, path):
            self.sent.append(P.content_length())     # leaves the file open, like the camera
            return bytes(self.file[:-1] if self.short else self.file)

    data = bytes(range(256)) * 300
    cam = Cam()
    assert camfiles.put_file_native(cam, r"I:\XLYTRO\T.BIN", data, chunk=10000) == 8
    assert bytes(cam.file) == data and cam.sent[-1].cmd_class == P.CMD_CLR
    for bad in (r"C:\T1CALIB\X.TXT", r"I:\..\X.TXT", r"A:\X.BIN"):
        try:
            camfiles.put_file_native(cam, bad, b"x")
            assert False, bad
        except ValueError:
            pass
    try:
        camfiles.put_file_native(Cam(refuse=True), r"I:\XLYTRO\T.BIN", b"x")
        assert False
    except RuntimeError:
        pass
    for bad_cam in (Cam(write_reply=0), Cam(short=True)):    # refused write, short write
        try:
            camfiles.put_file_native(bad_cam, r"I:\XLYTRO\T.BIN", b"xyz")
            assert False
        except RuntimeError:
            pass
        assert bad_cam.sent[-1].cmd_class == P.CMD_CLR       # never left open


def test_delete_file_closes_the_transfer_first():
    import threading
    from unittest import mock
    from extralytro import camfiles
    path, log = r"I:\XLYTRO\T.BIN", []

    class Cam:
        _lock, there, is_open = threading.RLock(), True, True

        def _send(self, m):
            log.append(m.cmd_class)
            self.is_open = False

        def _recv(self):
            return P.Message(P.CMD_CLR, 0)

        def read_uart(self):
            return ""

        def shell(self, cmd, **k):
            if cmd.startswith("del") and not self.is_open:
                self.there = False
            return "T.BIN  (-)  3\r\n" if self.there else ""

    with mock.patch.object(camfiles.time, "sleep"):
        assert camfiles.delete_file(Cam(), path)
    assert log == [P.CMD_CLR]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
