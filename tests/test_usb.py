"""Offline tests for the USB client, against a fake SCSI backend that behaves like
the F01 did on hardware (2026-12-06): console replies trail the command, `dir`
lines end in "<DIR>", and Lua output arrives after the monitor prompt.

    python tests/test_usb.py
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import usb as U, camops, protocol as P, safety, sha1_hex  # noqa: E402
from tests.fake_camera import FakeCamera, dir_reply  # noqa: E402

SERIAL = "A100000000"


class FakeBackend:
    """Answers the vendor CDBs the way the camera does."""

    def __init__(self, files=None, lag=2, asleep=False):
        self.files = files or {}
        self.unlistable = ()      # folders the camera fails to list
        self.broken = ()          # files that come back short
        self.stream = b""
        self.uart = []            # queued console chunks
        self.lag = lag            # empty reads before a reply shows up
        self.sent = []
        self.unlocked = False
        # settings DB (RAM) and what was last saved to flash; the camera saves
        # on UI mode changes such as rfiusb 0/1
        self.settings = {"EnableManualControls": False, "ExposureManualValue": 0.0,
                         "SensorGainManualValue": 0.0, "ExposureCompensation": 0.0,
                         "NDFilterManualOverrideEnabled": False,
                         "NDFilterManualEngaged": False}
        self.flash = dict(self.settings)
        self.flash_history = []
        self.asleep = asleep      # an idle viewfinder eats the first shutter press
        self.shots = []           # settings in force for each capture
        self.live_ev = 0.0        # compensation auto exposure really uses
        self.shot_ev = []         # live_ev at each capture
        self.auto_meter = (16607.66, 15.88)   # what auto exposure picks (us, gain)
        self.auto_nd = False
        self.lens_zoom, self.lens_focus = 973, 617
        self.view = False         # viewfinder (lens powered) vs USB screen
        self.shot_focus = []      # lens focus step at each capture

    def _info(self):
        b = bytearray(644)
        b[0:11] = b"Lytro, Inc."
        b[256:256 + len(SERIAL)] = SERIAL.encode()
        b[384:391] = b"1.0a208"
        b[512:518] = b"v1.2.2"
        return bytes(b)

    def _queue(self, *chunks):
        self.uart += [b""] * self.lag + [c.encode() for c in chunks]

    def scsi(self, c, direction, data=b"", length=0):
        cls, sub, n = c[0], c[2], c[5]
        if (cls, sub) == (0xC2, 0x00):
            self.stream = self._info()
            return b""
        if (cls, sub) == (0xC2, 0x01):
            path = data.rstrip(b"\0").decode()
            self.stream = self.files.get(path, b"")[:-1 if path in self.broken else None]
            return b""
        if (cls, sub) == (0xC2, 0x03):
            self.stream = dir_reply(self.files, data.rstrip(b"\0").decode(), self.unlistable)
            return b""
        if (cls, sub) == (0xC6, 0x00):
            assert length == 4
            return struct.pack("<I", len(self.stream))
        if (cls, sub) == (0xC4, 0x01):
            if not self.stream:
                return b"\x00"           # what the camera sends for a missing file
            return self.stream[n * U.CHUNK:(n + 1) * U.CHUNK]
        if (cls, sub) == (0xC0, 0xFF):
            cmd = data.rstrip(b"\0").decode()
            self.sent.append(cmd)
            if cmd == sha1_hex(SERIAL + " please"):
                self.unlocked = True
                self._queue("boot log line\r\nMON> ")
            elif cmd.startswith("dir"):
                self._queue("\r\n.      (-)   <DIR>\r\n100PHOTO   (-)   <DIR>\r\n",
                            "IMG_0001.RAW   (-)   16137600\r\n"
                            "IMG_0001.TXT   (-)   12766\r\n\\DCIM\\100PHOTO>")
            elif cmd.startswith("rfilua3"):
                self._queue("MON> ", "Lua 5.1\r\n>")
            elif cmd.startswith("rfiusb "):
                self.view = cmd == "rfiusb 0"
                self.flash = dict(self.settings)
                self.flash_history.append(dict(self.flash))
                self._queue("ok\r\nMON> ")
            elif cmd.startswith("rfievcomp "):
                # saves the setting AND hands it to auto exposure (RfiIq.c);
                # a plain settings write only takes effect after a reboot
                v = float(cmd.split()[1])
                self.settings["ExposureCompensation"] = self.live_ev = v
                self._queue(f"Set exposure compensation to {v:.2f}\r\nMON> ")
            elif cmd.startswith(("rfigetsetting ", "rfisetsetting", "rfiresetsetting")):
                self._queue(self._setting_cmd(cmd) + "\r\nMON> ")
            elif cmd == "rficapture":
                if self.asleep:
                    self.asleep = False
                    self._queue("Initiating capture ...\r\nInjected button-down\r\nMON> ",
                                "BOOT: Entering main view mode\r\n")
                else:
                    self.shots.append(dict(self.settings))
                    self.shot_ev.append(self.live_ev)
                    self.shot_focus.append(self.lens_focus)
                    st = self.settings
                    if st["EnableManualControls"]:
                        us, gain = st["ExposureManualValue"] * 1e6, st["SensorGainManualValue"]
                    else:
                        us, gain = self.auto_meter
                    self._queue("Initiating capture ...\r\n[CAPTURE POOL] getting "
                                "semaphore\r\nMON> ",
                                f"\tGRS Exposure duration: {us:.6f} us Actual: {us:.6f} us\r\n"
                                f"\tTarget Gain: {gain:.2f} Analog Gain: {gain:.2f}\r\n",
                                "[MAIN] RfiMain Capture Done in 2160ms\r\n")
            elif cmd.startswith(("rfitamron af ", "rfitamron az ")):
                assert self.view, "lens moved on the USB screen (unpowered)"
                v = int(cmd.split()[2])
                if cmd.split()[1] == "af":
                    self.lens_focus = v
                else:
                    self.lens_zoom = v
                self._queue(f"Absolute Focusing to {v}\r\nMON> ")
            elif cmd == "rfitamron ?":
                self._queue(f"Focus at {self.lens_focus}...\r\nZoom at {self.lens_zoom}...\r\n"
                            "Shutter is open...\r\n"
                            f"ND filter is {'in' if self.auto_nd else 'out'}...\r\nMON> ")
            else:
                self._queue("ok\r\nMON> ")
            return b""
        if (cls, sub) == (0xC6, 0x02):
            return self.uart.pop(0) if self.uart else b""
        raise AssertionError(f"unexpected CDB {c.hex()}")

    def _setting_cmd(self, cmd):
        w = cmd.split()
        if w[0] == "rfigetsetting":
            k = w[2]
            v = self.settings[k]
            return f"{k} : {int(v) if isinstance(v, bool) else f'{v:.6f}'}"
        if w[0] == "rfisetsetting" and w[1] == "bool":
            assert isinstance(self.settings[w[2]], bool)
            self.settings[w[2]] = w[3] == "1"
            return "Setting set successfully"
        if w[0] == "rfisetsettingex" and w[1] == "float":
            assert isinstance(self.settings[w[2]], float)
            # on the real camera this write never reaches auto exposure
            assert w[2] != "ExposureCompensation", "use rfievcomp for compensation"
            self.settings[w[2]] = float(w[3])
            return "Setting set successfully"
        if w[0] == "rfisetsettingex" and w[1] == "bool":
            return "Setting failed"
        # `rfisetsettingex int` on a bool key adds a duplicate entry on the real
        # camera; Studio must never send it (or any other form)
        raise AssertionError(f"unexpected settings command {cmd!r}")

    def close(self):
        pass


def _cam(**kw):
    be = FakeBackend(**kw)
    cam = U.LytroUSBClient(be).connect()
    return cam, be


def test_info_and_unlock_drains_boot_log():
    cam, be = _cam()
    assert cam.info()["serial"] == SERIAL
    cam.unlock()
    assert be.unlocked
    assert "boot log" not in cam.shell("rfibat")


def test_download_is_exact_across_chunks():
    blob = os.urandom(3 * U.CHUNK + 123)
    cam, _ = _cam(files={r"I:\X.BIN": blob})
    seen = []
    assert cam.download_file(r"I:\X.BIN", progress=lambda *p: seen.append(p)) == blob
    assert seen == [(min(i * U.CHUNK, len(blob)), len(blob)) for i in range(1, 5)]


def test_missing_file_is_empty_not_a_stray_byte():
    cam, _ = _cam()
    assert cam.download_file(r"C:\NOPE.TXT") == b""


def test_backup_system_keeps_present_files_and_skips_missing():
    import tempfile
    calib = os.urandom(5000)
    cam, _ = _cam(files={r"C:\T1CALIB\MLACALIBRATION.TXT": calib,
                         r"B:\ASERIAL.TXT": b"A100000000\n"})
    with tempfile.TemporaryDirectory() as d:
        res = camops.backup_system(cam, d)
        assert res[r"C:\T1CALIB\MLACALIBRATION.TXT"] == "ok"
        assert res[r"A:\AGC.BIN"] == "missing"
        p = camops.system_local_path(d, r"C:\T1CALIB\MLACALIBRATION.TXT")
        assert open(p, "rb").read() == calib
        assert not os.path.exists(camops.system_local_path(d, r"A:\AGC.BIN"))
        kept = sum(len(f) for _, _, f in os.walk(os.path.join(d, "system")))
        assert kept == 2, kept
        again = camops.backup_system(cam, d)          # resumable
        assert again[r"C:\T1CALIB\MLACALIBRATION.TXT"] == "skip"


# files the firmware never names, like the test camera's other 61 white images
UNNAMED = {r"C:\T1CALIB\MOD_0003.RAW": b"white" * 999, r"C:\T1CALIB\GCFN_0100_0830.BIN": b"g" * 2105,
           r"C:\CALIB\ACC.TXT": b"x", r"C:\NEW\DEEP\DOWN.BIN": b"deep", r"B:\EMPTY.MRK": b""}


def _saved(d):
    root = os.path.join(d, "system")
    return sorted(os.path.relpath(os.path.join(p, f), root) for p, _, fs in os.walk(root) for f in fs)


def test_backup_system_finds_files_the_firmware_does_not_name():
    import tempfile
    files = {**UNNAMED, r"C:\T1CALIB\MOD_0002.RAW": b"w2", r"A:\AE.BIN": b"ae"}
    cam, be = _cam(files=files)
    with tempfile.TemporaryDirectory() as d:
        res = camops.backup_system(cam, d)
        assert {p for p, s in res.items() if s == "ok"} == set(files)
        for p, data in files.items():
            assert open(camops.system_local_path(d, p), "rb").read() == data, p
        assert len(_saved(d)) == len(files)          # no stray or .part files
        assert "NOT COMPLETE" not in camops.system_summary(res.values())
        # the camera rewrote one since: the first copy is kept, and it says so
        be.files[r"A:\AE.BIN"] = b"longer now"
        again = camops.backup_system(cam, d)
        assert again[r"A:\AE.BIN"] == "differs"
        assert open(camops.system_local_path(d, r"A:\AE.BIN"), "rb").read() == b"ae"
        assert all(s in ("skip", "missing", "differs") for s in again.values())


def test_backup_system_says_when_it_is_not_complete():
    import tempfile
    files = {**UNNAMED, r"C:\T1CALIB\MOD_0002.RAW": b"w2"}
    for unlistable, want in (
            (("C:\\",), {"C:\\"}),                 # its known folders are still read
            ((r"C:\T1CALIB",), {r"C:\T1CALIB"}),    # listed by C:, so it must be reported
            ((r"C:\NEW\DEEP",), {r"C:\NEW\DEEP"})):
        cam, be = _cam(files=files)
        be.unlistable = unlistable
        with tempfile.TemporaryDirectory() as d:
            res = camops.backup_system(cam, d)
            assert {p for p, s in res.items() if s == "NOT LISTED"} == want
            assert res[r"C:\T1CALIB\MOD_0002.RAW"] == "ok"      # the firmware's list still works
            assert "NOT COMPLETE" in camops.system_summary(res.values())
            if unlistable == ("C:\\",):
                assert res[r"C:\T1CALIB\MOD_0003.RAW"] == "ok"
    cam, be = _cam(files=files)
    be.broken = (r"C:\CALIB\ACC.TXT", r"C:\T1CALIB\MOD_0003.RAW")
    real, camops.time.sleep = camops.time.sleep, lambda s: None
    try:
        with tempfile.TemporaryDirectory() as d:
            res = camops.backup_system(cam, d)
            assert {p for p, s in res.items() if s == "FAIL"} == set(be.broken)
            assert "2 file(s)" in camops.system_summary(res.values())
            assert not any("ACC" in f or "MOD_0003" in f for f in _saved(d))
    finally:
        camops.time.sleep = real


def test_backup_system_refuses_names_that_leave_the_backup_folder():
    import tempfile

    class Cam:
        def dir_list(self, p):
            return [("../../evil.txt", 4, False), ("D:x", 4, False), ("ok.txt", 2, False),
                    ("LOOP", 0, True)]                # an endless folder tree

        def download_file(self, p, progress=None):
            return b"ok" if p.lower().endswith("ok.txt") else b""
    with tempfile.TemporaryDirectory() as d:
        res = camops.backup_system(Cam(), os.path.join(d, "b"))
        assert res["C:\\../../evil.txt"] == res["C:\\D:x"] == "NOT LISTED"
        assert os.listdir(d) == ["b"]
        assert all(f.endswith("ok.txt") for f in _saved(os.path.join(d, "b")))


def test_dir_list_is_the_same_over_wifi():
    from extralytro import LytroClient
    fake = FakeCamera(files=UNNAMED)
    fake.start()
    usb, _ = _cam(files=UNNAMED)
    with LytroClient(host="127.0.0.1", port=fake.port) as cam:
        want = [("MOD_0003.RAW", 4995, False), ("GCFN_0100_0830.BIN", 2105, False)]
        assert cam.dir_list(r"C:\T1CALIB") == usb.dir_list(r"C:\T1CALIB") == want
        assert ("T1CALIB", 0, True) in cam.dir_list("C:\\")
        for c in (cam, usb):
            try:
                c.dir_list(r"C:\NOPE")
            except IOError:
                continue
            raise AssertionError("a folder that isn't there must raise")


def test_damaged_folder_list_raises():
    good = dir_reply(UNNAMED, r"C:\T1CALIB")
    assert len(P.parse_dir_list(good)) == 2
    for bad in (b"", good[:6], good[:30], good[:-1], struct.pack("<II", 1, 10 ** 9)):
        try:
            P.parse_dir_list(bad)
        except ValueError:
            continue
        raise AssertionError(bad[:12])


def test_download_refuses_files_past_chunk_index_limit():
    cam, be = _cam()
    be.stream = b""
    be.files[r"I:\BIG.BIN"] = b"\0" * (U.MAX_CHUNKS * U.CHUNK + 1)
    try:
        cam.download_file(r"I:\BIG.BIN")
    except IOError:
        return
    raise AssertionError("should refuse files the 1-byte chunk index can't reach")


def test_dir_reads_past_DIR_lines_to_the_prompt():
    cam, _ = _cam()
    out = cam.shell(r"dir I:\DCIM\100PHOTO")
    assert "IMG_0001.TXT" in out, out


def test_list_folder_over_usb():
    cam, _ = _cam()
    names = dict(camops.list_folder(cam, "100PHOTO"))
    assert names == {"IMG_0001.RAW": 16137600, "IMG_0001.TXT": 12766}


def test_lua_output_after_prompt():
    cam, _ = _cam()
    assert "Lua 5.1" in cam.lua("print(_VERSION)")


def test_capture_over_usb_leaves_and_restores_usb_screen():
    from extralytro import capture as capmod
    cam, be = _cam()
    wake, capmod.USB_VIEW_WAKE = capmod.USB_VIEW_WAKE, 0
    try:
        capmod.capture(cam, settle=0)
    finally:
        capmod.USB_VIEW_WAKE = wake
    assert be.sent == ["rfiusb 0", "rficapture", "rfiusb 1"], be.sent


class _Flaky(FakeBackend):
    """Times out (errno 121) on the next `fails` commands of kind `on`."""
    fails = 0
    on = U.DATA_IN

    def scsi(self, c, direction, data=b"", length=0):
        if self.fails and direction == self.on:
            self.fails -= 1
            raise OSError(121, "SCSI pass-through failed")
        return super().scsi(c, direction, data, length)


def test_read_timeout_is_retried():
    be = _Flaky()
    cam = U.LytroUSBClient(be).connect()
    pause, U.READ_RETRY_PAUSE = U.READ_RETRY_PAUSE, 0
    try:
        be.fails = 1
        assert cam.info()["serial"] == SERIAL
    finally:
        U.READ_RETRY_PAUSE = pause


def test_command_send_timeout_is_not_retried():
    be = _Flaky()
    cam = U.LytroUSBClient(be).connect()
    be.fails, be.on = 1, U.DATA_OUT
    try:
        cam.shell("rficapture", read=False)
    except OSError:
        assert "rficapture" not in be.sent       # sent at most once (here: never)
        return
    raise AssertionError("a failed command send must surface, not be resent")


class _Vanishing(FakeBackend):
    """The handle dies (errno 55) on the next command, like a USB re-enumeration."""
    dead = False

    def scsi(self, c, direction, data=b"", length=0):
        if self.dead:
            raise OSError(55, "SCSI pass-through failed")
        return super().scsi(c, direction, data, length)


def test_lost_handle_reopens_unlocks_and_reports_reset():
    old_be = _Vanishing()
    new_be = FakeBackend()
    cam = U.LytroUSBClient()                         # opened its own backend: Studio's case
    cam._backend = old_be
    cam.unlock()
    old_be.dead = True
    real_open = U.open_backend
    U.open_backend = lambda: new_be
    sleep = U.time.sleep
    U.time.sleep = lambda s: None
    try:
        try:
            cam.shell("rfitamron af 900")
            raise AssertionError("expected DeviceReset")
        except U.DeviceReset:
            pass
        assert new_be.unlocked                       # reopened and unlocked again
        assert "rfitamron af 900" not in new_be.sent # the command itself is not resent
        cam.shell("rfibat")                          # and the client works again
        assert new_be.sent[-1] == "rfibat"
    finally:
        U.open_backend = real_open
        U.time.sleep = sleep


def test_lost_handle_on_injected_backend_just_raises():
    be = _Vanishing()
    cam = U.LytroUSBClient(be).connect()
    be.dead = True
    try:
        cam.shell("rfibat")
    except U.DeviceReset:
        raise AssertionError("an injected backend can't be reopened")
    except OSError as e:
        assert e.errno == 55
        return
    raise AssertionError("expected the OSError")


def test_safety_applies_over_usb():
    cam, be = _cam()
    try:
        cam.shell("rfical")
    except Exception:
        assert "rfical" not in be.sent
        return
    raise AssertionError("rfical must be blocked")


def test_never_use_list_applies_over_usb():
    cam, be = _cam()
    before = list(be.sent)
    for c in ("rfilenslambda", "rfilensconv", "rfibat w 1", "rfifsck", "rfiwifimode off",
              "rfisetsetting bool Other 1", "rfisetsettingex int EnableManualControls 1",
              "rfiresetsetting EnableManualControls"):
        try:
            cam.shell(c)
        except safety.BlockedCommand:
            continue
        raise AssertionError(f"{c!r} must be blocked")
    assert be.sent == before


def test_macos_usb_says_use_wifi():
    real = sys.platform
    sys.platform = "darwin"
    try:
        U.open_backend()
        assert False, "should raise"
    except ConnectionError as e:
        assert "Wi-Fi" in str(e) and "macOS" in str(e)
    finally:
        sys.platform = real

if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
