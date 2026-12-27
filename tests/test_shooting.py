"""Offline tests for manual exposure (extralytro.shooting + capture), against the
fake USB camera in test_usb.py, which mimics the settings-DB behaviour seen on
hardware (2026-12-06).

    python tests/test_shooting.py
"""
import json
import math
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from extralytro import capture as capmod, safety, shooting as S  # noqa: E402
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


def test_safety_allows_exactly_the_settings_writes_shooting_uses():
    allowed = {k: kind for (_, kind), keys in safety.SETTINGS_WRITES.items() for k in keys}
    # compensation goes through rfievcomp, not a settings write
    assert allowed == {k: v for k, v in S.KEYS.items() if k != "ExposureCompensation"}


def test_auto_ev_and_nd():
    _, be = _shoot(exposure=S.Exposure(ev=-1.0, nd=S.ND_IN))
    shot = be.shots[0]
    assert shot["EnableManualControls"] is False
    # -1 real stop is -0.5 in the camera's unit, and it went through rfievcomp,
    # so auto exposure used it (a settings write would not have)
    assert shot["ExposureCompensation"] == -0.5
    assert be.shot_ev == [-0.5]
    assert "rfievcomp -0.500000" in be.sent
    assert shot["NDFilterManualOverrideEnabled"] and shot["NDFilterManualEngaged"]
    assert be.settings == ORIGINAL
    assert be.live_ev == 0.0                         # restored with rfievcomp too


def test_ev_scaled_to_camera_units():
    assert S.Exposure(ev=2).settings()["ExposureCompensation"] == 1.0
    assert abs(S.Exposure(ev=-1 / 3).settings()["ExposureCompensation"] + 1 / 6) < 1e-12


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


def test_bracket_offsets_order():
    assert S.bracket_offsets(3, 1) == [0, -1, 1]
    assert S.bracket_offsets(5, 2 / 3) == [0, -2 / 3, 2 / 3, -4 / 3, 4 / 3]
    try:
        S.bracket_offsets(4, 1)
    except ValueError:
        return
    raise AssertionError("even counts have no middle frame")


def test_shift_uses_shutter_then_iso_and_reports_clamping():
    base = S.Exposure(manual=True, shutter=1 / 60, iso=400)
    e, got = S.shift(base, -1)
    assert abs(e.shutter - 1 / 120) < 1e-12 and e.iso == 400 and got == -1
    fast = S.Exposure(manual=True, shutter=1 / 250, iso=400)
    e, got = S.shift(fast, -1)                    # shutter at its limit: ISO halves
    assert e.shutter == S.SHUTTER_MIN and e.iso == 200 and got == -1
    e, got = S.shift(S.Exposure(manual=True, shutter=1 / 250, iso=50), -2)
    assert e.iso == 50 and got == 0                # nothing left to give
    e, got = S.shift(S.Exposure(manual=True, shutter=8, iso=3200), 1)
    assert got == 0
    # ISO above 794 adds no sensor gain: a bracket can't count on it
    e, got = S.shift(S.Exposure(manual=True, shutter=8, iso=400), 2)
    assert e.iso == S.ISO_REAL_MAX and abs(got - math.log2(794 / 400)) < 1e-3
    e, got = S.shift(S.Exposure(manual=True, shutter=1 / 250, iso=3200), -1)   # really 794
    assert e.iso == 397 and abs(got + 1) < 1e-2
    assert max(S.ISO_STOPS) <= 800


def test_metering_parse_and_base():
    log = ("\tGRS Exposure duration: 16607.660156 us Actual: 16605.33 us\r\n"
           "\tTarget Gain: 15.88 Analog Gain: 15.88 Digital Gain:  1.0\r\n")
    t, g = S.parse_metering(log)
    assert abs(t - 0.01660766) < 1e-9 and g == 15.88
    b = S.metered_base(t, g, nd=True)
    assert b.manual and b.iso == 794 and b.nd == S.ND_IN
    assert S.parse_metering("no capture here") is None


def _bracket(base, offsets, be_kw=None, **kw):
    cam, be = _cam(**(be_kw or {}))
    t = _fast()
    w, capmod.BETWEEN_FRAMES = capmod.BETWEEN_FRAMES, 0
    try:
        frames = capmod.bracket(cam, base, offsets, **kw)
    finally:
        capmod.BETWEEN_FRAMES = w
        _restore_timing(t)
    return frames, be


def test_manual_bracket_one_session():
    base = S.Exposure(manual=True, shutter=1 / 60, iso=400)
    frames, be = _bracket(base, S.bracket_offsets(3, 1))
    assert [f["ev"] for f in frames] == [0, -1, 1]
    assert be.sent.count("rfiusb 0") == 1 and be.sent.count("rfiusb 1") == 1
    shutters = [round(s["ExposureManualValue"], 6) for s in be.shots]
    assert shutters == [round(1 / 60, 6), round(1 / 120, 6), round(1 / 30, 6)], shutters
    assert be.settings == ORIGINAL and be.flash == ORIGINAL


def test_auto_bracket_meters_from_first_frame():
    frames, be = _bracket(S.Exposure(), S.bracket_offsets(3, 1))
    assert len(be.shots) == 3
    assert be.shots[0]["EnableManualControls"] is False          # metering frame
    m = frames[0]["metered"]
    assert m.iso == 794 and abs(m.shutter - 0.01660766) < 1e-9
    dark, bright = be.shots[1], be.shots[2]
    assert dark["EnableManualControls"] and bright["EnableManualControls"]
    assert abs(dark["ExposureManualValue"] - 0.01660766 / 2) < 1e-6
    assert abs(bright["ExposureManualValue"] - 0.01660766 * 2) < 1e-6
    assert dark["SensorGainManualValue"] == 794 / 50
    # ND reported out by the lens driver -> forced out for the manual frames
    assert dark["NDFilterManualOverrideEnabled"] and not dark["NDFilterManualEngaged"]
    assert be.settings == ORIGINAL and be.flash == ORIGINAL


def test_auto_bracket_keeps_nd_in_when_metering_used_it():
    cam, be = _cam()
    be.auto_nd = True                               # lens driver: "ND filter is in"
    t = _fast()
    w, capmod.BETWEEN_FRAMES = capmod.BETWEEN_FRAMES, 0
    try:
        frames = capmod.bracket(cam, S.Exposure(), [0, -1, 1])
    finally:
        capmod.BETWEEN_FRAMES = w
        _restore_timing(t)
    assert frames[0]["metered"].nd == S.ND_IN
    assert be.shots[1]["NDFilterManualEngaged"] is True
    assert be.settings == ORIGINAL


def test_bracket_error_still_restores():
    cam, be = _cam()
    be.auto_meter = (16607.66, 15.88)
    orig = capmod._shoot_once
    calls = []

    def flaky(c, usb, wait=True):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("camera ignored the press")
        return orig(c, usb, wait)
    capmod._shoot_once = flaky
    t = _fast()
    try:
        capmod.bracket(cam, S.Exposure(manual=True), [0, -1, 1])
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected the error to surface")
    finally:
        capmod._shoot_once = orig
        _restore_timing(t)
    assert be.settings == ORIGINAL and be.flash == ORIGINAL
    assert be.sent[-1] == "rfiusb 1"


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


def _table():
    from extralytro import lens
    from test_lens import TABLE_TEXT
    return lens.parse_table(TABLE_TEXT)


def _focus_bracket(base, count=3, zoom=860, focus=700):
    from extralytro import lens
    cam, be = _cam()
    be.lens_zoom, be.lens_focus = zoom, focus
    t = _fast()
    w, capmod.BETWEEN_FRAMES = capmod.BETWEEN_FRAMES, 0
    lw, lens.USB_VIEW_WAKE = lens.USB_VIEW_WAKE, 0
    try:
        tbl = _table()
        frames = capmod.focus_bracket(cam, tbl, capmod.focus_positions(tbl, zoom, count), base)
    finally:
        capmod.BETWEEN_FRAMES = w
        lens.USB_VIEW_WAKE = lw
        _restore_timing(t)
    return frames, be


def test_focus_positions_span_far_to_near():
    tbl = _table()
    assert capmod.focus_positions(tbl, 860, 3) == [706, 731, 756]
    assert capmod.focus_positions(tbl, 100, 5) == [830, 978, 1126, 1273, 1421]
    assert capmod.focus_positions(tbl, 860, 1) == [706]
    from extralytro import lens
    assert lens.macro_focus(tbl, 860) == 756 + 75          # 1.5 x the 50-step span
    assert capmod.focus_positions(tbl, 860, 3, macro=True) == [706, 768, 831]
    assert lens.macro_focus(tbl, 100) == 1421               # capped at the table's largest


def test_manual_focus_bracket_one_session_same_exposure():
    base = S.Exposure(manual=True, shutter=1 / 60, iso=400)
    frames, be = _focus_bracket(base)
    assert [f["focus"] for f in frames] == [706, 731, 756]
    assert be.shot_focus == [706, 731, 756]
    assert len({round(s["ExposureManualValue"], 6) for s in be.shots}) == 1
    assert be.sent.count("rfiusb 0") == 1 and be.sent.count("rfiusb 1") == 1
    assert be.lens_focus == 700 and be.lens_zoom == 860      # focus put back
    assert be.settings == ORIGINAL and be.flash == ORIGINAL


def test_auto_focus_bracket_meters_once_then_locks():
    frames, be = _focus_bracket(S.Exposure(), count=3)
    assert be.shots[0]["EnableManualControls"] is False      # metering frame
    assert frames[0]["exposure"] is None and frames[0]["metered"].iso == 794
    rest = be.shots[1:]
    assert all(s["EnableManualControls"] for s in rest)
    assert all(abs(s["ExposureManualValue"] - 0.01660766) < 1e-6 for s in rest)
    assert be.lens_focus == 700
    assert be.settings == ORIGINAL and be.flash == ORIGINAL


def test_focus_bracket_error_puts_focus_back():
    cam, be = _cam()
    be.lens_zoom, be.lens_focus = 860, 700
    orig = capmod._shoot_once
    calls = []

    def flaky(c, usb, wait=True):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("camera ignored the press")
        return orig(c, usb, wait)
    from extralytro import lens
    capmod._shoot_once = flaky
    t = _fast()
    lw, lens.USB_VIEW_WAKE = lens.USB_VIEW_WAKE, 0
    try:
        capmod.focus_bracket(cam, _table(), [706, 731, 756], S.Exposure(manual=True))
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected the error to surface")
    finally:
        capmod._shoot_once = orig
        lens.USB_VIEW_WAKE = lw
        _restore_timing(t)
    assert be.lens_focus == 700 and be.sent[-1] == "rfiusb 1"
    assert be.settings == ORIGINAL


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "tests passed")
