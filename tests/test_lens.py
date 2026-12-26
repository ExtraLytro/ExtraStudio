"""Lens (zoom/focus) tests with a simulated lens driver; no hardware needed.

    .venv/Scripts/python tests/test_lens.py
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import lens  # noqa: E402

lens.USB_VIEW_WAKE = 0.0

# zoom/focus rows as in the test camera's MLACALIBRATION.TXT (subset), unsorted like
# the camera's, with the trailing NUL + sha1 line it has
TABLE_TEXT = json.dumps({
    "zoomPosition": [100, 360, 860, 982],
    "focusPosition": [[830, 1027, 1224, 1421, 0], [1221, 1315, 1409, 0, 0],
                      [706, 756, 0, 0, 0], [595, 645, 0, 0, 0]],
}) + "\n\x00sha1-d7da24d70ebba2f4d3b4cb91c6fce642087ce041"


class FakeLens:
    transport = "usb"

    def __init__(self, zoom=929, focus=608):
        self.zoom, self.focus = zoom, focus
        self.cmds = []
        self.view = False

    def shell(self, cmd, timeout=5.0):
        self.cmds.append(cmd)
        if cmd == "rfiusb 0":
            self.view = True
        elif cmd == "rfiusb 1":
            self.view = False
        elif cmd == "rfitamron ?":
            return f"Focus at {self.focus}...\nZoom at {self.zoom}...\nShutter is open...\n"
        else:
            m = re.match(r"rfitamron (az|af) (\d+)$", cmd)
            assert m, cmd
            assert self.view, "lens moved while unpowered (USB screen)"
            if m.group(1) == "az":
                self.zoom = int(m.group(2))
                return f"Absolute Zooming to {self.zoom}\n"
            self.focus = int(m.group(2))
            return f"Absolute Focusing to {self.focus}\n"
        return ""


def test_parse_table_and_infinity_focus():
    t = lens.parse_table(TABLE_TEXT)
    assert t.zoom == [100, 360, 860, 982]
    assert t.zoom_range == (100, 982)
    assert t.infinity_focus(860) == 706 and t.infinity_focus(982) == 595
    # between 860 and 982 it interpolates: 929 is (929-860)/122 of the way
    assert t.infinity_focus(929) == round(706 + (595 - 706) * 69 / 122)
    assert t.infinity_focus(5000) == 595 and t.infinity_focus(0) == 830   # clamped
    assert t.focus_range(860) == (706, 756)
    assert t.focus_range(860, margin=60) == (646, 816)


def test_parse_state():
    assert lens.parse_state("Focus at 608...\nZoom at 929...\n") == (929, 608)
    assert lens.parse_state("garbage") == (None, None)


def test_set_zoom_moves_zoom_then_focus_in_the_viewfinder():
    t = lens.parse_table(TABLE_TEXT)
    cam = FakeLens()
    assert lens.set_zoom(cam, t, 860) == (860, 706)
    moves = [c for c in cam.cmds if c.startswith("rfitamron a")]
    assert moves == ["rfitamron az 860", "rfitamron af 706"]
    assert cam.cmds[0] == "rfiusb 0" and cam.cmds[-1] == "rfiusb 1" and not cam.view


def test_set_zoom_clamps_to_the_calibrated_range():
    t = lens.parse_table(TABLE_TEXT)
    cam = FakeLens()
    assert lens.set_zoom(cam, t, 2000)[0] == 982
    assert lens.set_zoom(cam, t, -5)[0] == 100


def test_set_focus_clamps_around_the_calibrated_focus():
    t = lens.parse_table(TABLE_TEXT)
    cam = FakeLens(zoom=860, focus=706)
    assert lens.set_focus(cam, t, 2000) == 756 + lens.FOCUS_MARGIN
    assert lens.set_focus(cam, t, 0) == 706 - lens.FOCUS_MARGIN
    assert lens.set_focus(cam, t, 730) == 730


def test_motor_that_never_arrives_raises():
    t = lens.parse_table(TABLE_TEXT)

    class Stuck(FakeLens):
        def shell(self, cmd, timeout=5.0):
            if cmd.startswith("rfitamron az"):
                self.cmds.append(cmd)
                return "Absolute Zooming\n"        # never moves
            return super().shell(cmd, timeout)

    cam = Stuck()
    old = lens.MOVE_TIMEOUT
    lens.MOVE_TIMEOUT = 0.5
    try:
        lens.set_zoom(cam, t, 860)
        raise AssertionError("expected a timeout")
    except RuntimeError as e:
        assert "zoom" in str(e)
    finally:
        lens.MOVE_TIMEOUT = old
    assert cam.cmds[-1] == "rfiusb 1"              # back to the USB screen anyway


def test_move_is_repeated_once_after_a_usb_reset():
    from extralytro.usb import DeviceReset
    t = lens.parse_table(TABLE_TEXT)

    class ResetsOnce(FakeLens):
        resets = 1

        def shell(self, cmd, timeout=5.0):
            if cmd.startswith("rfitamron af") and self.resets:
                self.resets -= 1
                self.cmds.append("<reset>")
                raise DeviceReset("reset")
            return super().shell(cmd, timeout)

    cam = ResetsOnce()
    assert lens.set_zoom(cam, t, 860) == (860, 706)
    assert cam.cmds.count("rfiusb 0") == 2 and cam.cmds[-1] == "rfiusb 1"

    cam = ResetsOnce()
    cam.resets = 2                                  # a second reset is not retried
    try:
        lens.set_zoom(cam, t, 860)
        raise AssertionError("expected DeviceReset")
    except DeviceReset:
        pass


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} lens tests passed")
