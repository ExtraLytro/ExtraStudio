"""Zoom and focus motors (`rfitamron`), kept inside the factory-calibrated range.

`rfitamron ?` reads the lens driver; `rfitamron az <step>` / `af <step>` move the
zoom / focus motors (verified on the test camera, 2026-12-07: 929 -> 860 in < 1.5 s,
motors stopped on target, positions kept when the camera goes back to its USB
screen). Lower zoom steps are telephoto; 982 is the wide end.

Zoom alone is not enough. The camera keeps focus on an "infinity" curve tied
to zoom (its photos have infinity lambda ~5 at (zoom, focus) (860, 703),
(905, 660), (963, 608), (982, 592)), and the factory calibration
C:\\T1CALIB\\MLACALIBRATION.TXT lists, per zoom position, the focus positions it
was calibrated at, the first being that infinity focus (860 -> 706, 982 ->
595). A shot zoomed to 860 with focus left at 608 recorded infinity lambda -21
and was blurred at every refocus; with focus at 706 it recorded 4.5 and was
sharp. So set_zoom moves zoom, then focus to the interpolated infinity focus.

Over USB the lens is unpowered on the "USB connected" screen (Power State 0),
so moves happen in the viewfinder (`rfiusb 0` ... `rfiusb 1`, the same switch
capture.capture uses). Targets are clamped to the calibrated zoom range and to
the calibrated focus range for that zoom (+ a margin for focus bracketing).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

CALIB_PATH = r"C:\T1CALIB\MLACALIBRATION.TXT"     # on the camera (a plain download)
USB_VIEW_WAKE = 3.0           # s after `rfiusb 0` before the lens driver is powered
MOVE_TIMEOUT = 8.0            # s to wait for a motor to reach its target

_ZOOM_RE = re.compile(r"Zoom at (\d+)")
_FOCUS_RE = re.compile(r"Focus at (\d+)")


@dataclass
class LensTable:
    """Per-zoom calibrated focus positions (from MLACALIBRATION.TXT)."""
    zoom: list            # zoom steps, ascending
    focus: list           # focus steps calibrated at each zoom (nonzero), same order

    @property
    def zoom_range(self):
        return self.zoom[0], self.zoom[-1]

    def _interp(self, z, pick):
        zs = self.zoom
        z = min(max(z, zs[0]), zs[-1])
        for i in range(len(zs) - 1):
            if zs[i] <= z <= zs[i + 1]:
                t = (z - zs[i]) / (zs[i + 1] - zs[i]) if zs[i + 1] != zs[i] else 0.0
                return pick(self.focus[i]) * (1 - t) + pick(self.focus[i + 1]) * t
        return float(pick(self.focus[-1]))

    def infinity_focus(self, zoom) -> int:
        """The focus step for infinity at this zoom (the camera's default)."""
        return int(round(self._interp(zoom, lambda f: f[0])))

    def focus_range(self, zoom, margin=0):
        """(lowest, highest) calibrated focus step at this zoom, +/- margin."""
        lo = self._interp(zoom, min)
        hi = self._interp(zoom, max)
        return int(round(lo - margin)), int(round(hi + margin))


def parse_table(text) -> LensTable:
    """LensTable from MLACALIBRATION.TXT (JSON followed by a NUL + sha1 line)."""
    d, _ = json.JSONDecoder().raw_decode(text.lstrip("\ufeff"))
    pairs = []
    for z, fs in zip(d["zoomPosition"], d["focusPosition"]):
        fs = [int(f) for f in fs if f]
        if fs:
            pairs.append((int(z), fs))
    if len(pairs) < 2:
        raise ValueError("calibration has fewer than two zoom positions")
    pairs.sort()
    return LensTable([z for z, _ in pairs], [f for _, f in pairs])


def load_table(path) -> LensTable | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return parse_table(f.read())
    except (OSError, ValueError, KeyError):
        return None


def parse_state(text):
    """(zoom, focus) from `rfitamron ?` output; None for a value not found."""
    z = _ZOOM_RE.search(text or "")
    f = _FOCUS_RE.search(text or "")
    return (int(z.group(1)) if z else None, int(f.group(1)) if f else None)


def _sh(cam, cmd, timeout=5.0):
    try:
        return cam.shell(cmd, timeout=timeout)
    except TypeError:                     # the Wi-Fi client's shell has no timeout
        return cam.shell(cmd)


def state(cam):
    return parse_state(_sh(cam, "rfitamron ?"))


def _wait(cam, which, target):
    end = time.monotonic() + MOVE_TIMEOUT
    while True:
        z, f = state(cam)
        now = z if which == "zoom" else f
        if now == target:
            return now
        if time.monotonic() > end:
            raise RuntimeError(f"lens {which} stopped at {now}, not {target}")
        time.sleep(0.3)


class _LensPowered:
    """Over USB, switch to the viewfinder (lens powered) for the move."""

    def __init__(self, cam):
        self.cam = cam
        self.usb = getattr(cam, "transport", "") == "usb"

    def __enter__(self):
        if self.usb:
            _sh(self.cam, "rfiusb 0", timeout=4)
            time.sleep(USB_VIEW_WAKE)
        return self

    def __exit__(self, *exc):
        if self.usb:
            try:
                _sh(self.cam, "rfiusb 1", timeout=4)
            except Exception:             # noqa: BLE001
                if exc[0] is None:        # don't hide the error that got us here
                    raise


def _move(cam, which, target):
    cmd = "az" if which == "zoom" else "af"
    _sh(cam, f"rfitamron {cmd} {int(target)}", timeout=10)
    return _wait(cam, which, int(target))


def _once_more_after_reset(fn):
    """Lens moves are absolute, so after a USB reset (usb.DeviceReset) running
    the whole move again is harmless; it is tried once more."""
    from .usb import DeviceReset
    try:
        return fn()
    except DeviceReset:
        return fn()


def set_zoom(cam, table: LensTable, zoom, progress=None):
    return _once_more_after_reset(lambda: _set_zoom(cam, table, zoom, progress))


def _set_zoom(cam, table: LensTable, zoom, progress=None):
    """Zoom to `zoom` (clamped to the calibrated range) with focus at infinity.
    Returns the (zoom, focus) reached."""
    lo, hi = table.zoom_range
    z = int(round(min(max(zoom, lo), hi)))
    f = table.infinity_focus(z)
    with _LensPowered(cam):
        if progress:
            progress(f"Zooming to step {z}…")
        _move(cam, "zoom", z)
        if progress:
            progress(f"Focusing for zoom {z} (focus step {f})…")
        _move(cam, "focus", f)
    return z, f


FOCUS_MARGIN = 60      # focus steps allowed beyond the calibrated range at a zoom
MACRO_SPAN = 1.5       # macro: past the calibrated near focus by 1.5x the calibrated span
MACRO_MAX = 100        # ... but never more than this many steps


def macro_focus(table: LensTable, zoom) -> int:
    """The nearest focus step a macro bracket goes to at this zoom.

    The factory calibration stops well short of the lens's close focus: at 1x
    (zoom 957) it covers 618..668, yet the camera itself focused at 821 on an
    object touching the lens, and a shot at 739 was the sharp one for it (668
    soft, 816 past it; 2026-12-07). So: the calibrated near focus plus 1.5x
    the calibrated span (668 + 75 at 1x), at most 100 steps further, and never
    beyond the largest focus step calibrated at any zoom (the motor is known to
    go there)."""
    lo, hi = table.focus_range(zoom)
    extra = min(MACRO_MAX, MACRO_SPAN * max(hi - lo, 0))
    top = max(max(f) for f in table.focus)
    return int(round(min(hi + extra, top)))


def set_focus(cam, table: LensTable, focus, zoom=None, powered=False, macro=False):
    if powered:                           # the caller owns the session: no retry here
        return _set_focus(cam, table, focus, zoom, powered, macro)
    return _once_more_after_reset(lambda: _set_focus(cam, table, focus, zoom, powered, macro))


def _set_focus(cam, table: LensTable, focus, zoom=None, powered=False, macro=False):
    """Move focus to `focus`, clamped to the calibrated range at the current zoom
    (+/- FOCUS_MARGIN). `powered`: the caller already has the lens powered."""
    if zoom is None:
        zoom = state(cam)[0]
    if zoom is None:
        raise RuntimeError("could not read the zoom position")
    lo, hi = table.focus_range(zoom, FOCUS_MARGIN)
    if macro:                             # `macro`: up to macro_focus() instead
        hi = max(hi, macro_focus(table, zoom))
    f = int(round(min(max(focus, lo), hi)))
    if powered:
        return _move(cam, "focus", f)
    with _LensPowered(cam):
        return _move(cam, "focus", f)
