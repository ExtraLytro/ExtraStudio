"""Offline tests for manual exposure (extralytro.shooting + capture), against the
fake USB camera in test_usb.py, which mimics the settings-DB behaviour seen on
hardware (2026-12-06).

    python tests/test_shooting.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from extralytro import capture as capmod, shooting as S  # noqa: E402
from test_usb import _cam  # noqa: E402

ORIGINAL = {"EnableManualControls": False, "ExposureManualValue": 0.0,
            "SensorGainManualValue": 0.0, "ExposureCompensation": 0.0,
            "NDFilterManualOverrideEnabled": False, "NDFilterManualEngaged": False}


def _fast():
    saved = capmod.USB_VIEW_WAKE, capmod.SETTINGS_WAKE, capmod.WAKE_RETRY
    capmod.USB_VIEW_WAKE = capmod.SETTINGS_WAKE = capmod.WAKE_RETRY = 0
    return saved


def _restore_timing(saved):
    capmod.USB_VIEW_WAKE, capmod.SETTINGS_WAKE, capmod.WAKE_RETRY = saved


def _shoot(be_kw=None, **kw):
    cam, be = _cam(**(be_kw or {}))
    t = _fast()
    try:
        capmod.capture(cam, settle=0, **kw)
    finally:
        _restore_timing(t)
    return cam, be


def test_iso_is_50_times_gain_and_shutter_in_seconds():
    v = S.Exposure(manual=True, shutter=1 / 125, iso=400).settings()
    assert v["SensorGainManualValue"] == 8.0
    assert abs(v["ExposureManualValue"] - 0.008) < 1e-12
    assert v["EnableManualControls"] is True
    assert v["ExposureCompensation"] == 0.0          # EV only applies in auto


def test_limits():
    for bad in (S.Exposure(manual=True, shutter=10), S.Exposure(manual=True, iso=6400),
                S.Exposure(ev=3), S.Exposure(nd="half")):
        try:
            bad.validate()
        except ValueError:
            continue
        raise AssertionError(f"{bad} should be rejected")
    S.Exposure(manual=True, shutter=1 / 250, iso=80).validate()
    S.Exposure(manual=True, shutter=8, iso=3200).validate()


def test_manual_shot_uses_settings_then_restores_them_everywhere():
    exp = S.Exposure(manual=True, shutter=1 / 125, iso=400)
    cam, be = _shoot(exposure=exp)
    assert len(be.shots) == 1
    shot = be.shots[0]
    assert shot["EnableManualControls"] is True
    assert abs(shot["ExposureManualValue"] - 0.008) < 1e-6
    assert shot["SensorGainManualValue"] == 8.0
    assert be.settings == ORIGINAL                   # RAM restored
    assert be.flash == ORIGINAL                      # last flash save is the original


def test_manual_settings_go_in_before_leaving_the_usb_screen():
    _, be = _shoot(exposure=S.Exposure(manual=True))
    first_set = next(i for i, c in enumerate(be.sent) if c.startswith("rfisetsetting"))
    assert first_set < be.sent.index("rfiusb 0")
    last_set = max(i for i, c in enumerate(be.sent) if c.startswith("rfisetsetting"))
    assert last_set < be.sent.index("rfiusb 1")      # restored before the save


def test_manual_switch_is_written_last():
    _, be = _shoot(exposure=S.Exposure(manual=True))
    sets = [c for c in be.sent if c.startswith("rfisetsetting")]
    assert sets[2] == "rfisetsetting bool EnableManualControls 1", sets


def test_bools_never_use_setsettingex():
    _, be = _shoot(exposure=S.Exposure(manual=True, nd=S.ND_IN))
    for c in be.sent:
        if "EnableManualControls" in c or "NDFilter" in c:
            assert not c.startswith("rfisetsettingex"), c


def test_auto_ev_and_nd():
    _, be = _shoot(exposure=S.Exposure(ev=-1.0, nd=S.ND_IN))
    shot = be.shots[0]
    assert shot["EnableManualControls"] is False
    assert shot["ExposureCompensation"] == -1.0
    assert shot["NDFilterManualOverrideEnabled"] and shot["NDFilterManualEngaged"]
    assert be.settings == ORIGINAL


def test_no_exposure_touches_no_settings():
    _, be = _shoot()
    assert not [c for c in be.sent if "setting" in c]
    assert be.shots == [ORIGINAL]


def test_auto_exposure_equal_to_camera_changes_nothing():
    _, be = _shoot(exposure=S.Exposure())
    assert not [c for c in be.sent if c.startswith("rfisetsetting")]


def test_idle_camera_gets_a_second_press():
    _, be = _shoot(be_kw={"asleep": True})
    assert be.sent.count("rficapture") == 2
    assert len(be.shots) == 1


def test_ignored_press_is_an_error_and_settings_still_restored():
    cam, be = _cam(asleep=True)
    orig_press = capmod._press_shutter

    def deaf(c):                                     # the camera never captures
        return c.shell("rfibat")
    capmod._press_shutter = deaf
    t = _fast()
    try:
        capmod.capture(cam, settle=0, exposure=S.Exposure(manual=True))
    except RuntimeError as e:
        assert "did not take the picture" in str(e)
    else:
        raise AssertionError("expected an error")
    finally:
        capmod._press_shutter = orig_press
        _restore_timing(t)
    assert be.settings == ORIGINAL and be.flash == ORIGINAL
    assert be.sent[-1] == "rfiusb 1"


class _WifiCam:
    """Wi-Fi-like client (no `transport`), sharing the USB fake's settings logic
    but with a console that shows no capture log."""

    def __init__(self):
        from test_usb import FakeBackend
        self.be = FakeBackend()
        self.sent = []

    def shell(self, cmd):
        self.sent.append(cmd)
        if cmd == "rficapture":
            self.be.shots.append(dict(self.be.settings))
            return "MON> "
        return self.be._setting_cmd(cmd) + "\r\nMON> "

    def read_uart(self):
        return ""


def test_wifi_shot_presses_once_and_restores():
    cam = _WifiCam()
    saved = capmod.WIFI_CAPTURE_TIME, _fast()
    capmod.WIFI_CAPTURE_TIME = 0
    try:
        capmod.capture(cam, settle=0, exposure=S.Exposure(manual=True, iso=1600))
    finally:
        capmod.WIFI_CAPTURE_TIME = saved[0]
        _restore_timing(saved[1])
    assert cam.sent.count("rficapture") == 1          # never a second picture
    assert not [c for c in cam.sent if c.startswith("rfiusb")]
    assert cam.be.shots[0]["SensorGainManualValue"] == 32.0
    assert cam.be.settings == ORIGINAL


def test_journal_recovers_an_interrupted_shot():
    cam, be = _cam()
    with tempfile.TemporaryDirectory() as d:
        j = os.path.join(d, "pending.json")
        shot = S.exposure_applied(cam, S.Exposure(manual=True, iso=800), journal=j)
        shot.start()                                 # ...and Studio dies here
        assert be.settings["EnableManualControls"] is True
        assert json.load(open(j))["EnableManualControls"] is False
        back = S.recover(cam, j)
        assert back and be.settings == ORIGINAL and not os.path.exists(j)
        assert S.recover(cam, j) is None             # nothing left to do


def test_journal_removed_after_normal_shot():
    with tempfile.TemporaryDirectory() as d:
        j = os.path.join(d, "pending.json")
        _shoot(exposure=S.Exposure(manual=True), journal=j)
        assert not os.path.exists(j)


def test_only_allowlisted_keys_can_be_written():
    cam, be = _cam()
    try:
        S.apply(cam, {"DHCPEnabled": False})
    except KeyError:
        assert not [c for c in be.sent if "DHCPEnabled" in c]
        return
    raise AssertionError("non-exposure settings must be refused")


def test_labels():
    assert S.shutter_label(1 / 125) == "1/125 s"
    assert S.shutter_label(2.0) == "2 s"
    assert S.Exposure(manual=True, shutter=1 / 60, iso=200).describe() == "manual 1/60 s, ISO 200"
    assert S.Exposure(ev=-1).describe() == "auto -1 EV"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
