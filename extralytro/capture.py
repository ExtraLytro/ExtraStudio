r"""Capture and download helpers for the first-gen Lytro (model F01).

These sit on top of LytroClient. The camera stores light-field captures on its
`I:\` volume (e.g. `I:\DCIM\...`). There are two ways to pull a capture:

  * by file path, with the generic LOAD_FILE read (most reliable / verified route);
  * by index, with the typed LOAD_PHOTO / LOAD_RAW / LOAD_CALIBRATION commands.

The exact on-camera file naming and the index-based framing still need to be
confirmed against real hardware; where that is so it is flagged NEEDS-HW below.
The file-path route works with the same read_stream the camera-info call uses and
is the recommended path until the typed commands are verified on a unit.
"""
from __future__ import annotations
import os
import re
import struct
import time

from . import protocol as P


USB_VIEW_WAKE = 3.0     # seconds for the viewfinder to start after `rfiusb 0`
SETTINGS_WAKE = 3.0     # seconds for the viewfinder to settle after an exposure change


def capture(cam, settle=2.0, exposure=None, journal=None) -> str:
    """Trigger a light-field capture (rficapture) and return the monitor output.

    Autofocus is irrelevant for a light field — you refocus later — so this just
    fires the shutter. `settle` gives the camera time to write the file.

    rficapture only injects a shutter-button press. Over USB the camera sits on
    its "USB connected" screen (RfiUiSleepModeUsbConnected), which ignores the
    shutter, so nothing is captured. `rfiusb 0` switches the screen back to the
    main viewfinder (RfiUiViewModeEnterMain; it doesn't touch the USB stack) and
    `rfiusb 1` returns to the USB screen. Verified on hardware 2026-12-06: the
    USB link stays up and the capture completes (~2.5 s) with every file.

    `exposure` (a shooting.Exposure) switches the camera's own manual mode /
    EV / ND settings on for this shot only and restores them afterwards
    (`journal`: see shooting.exposure_applied). The camera saves settings to
    flash on UI mode changes, so the restore happens before `rfiusb 1` and the
    last save holds the original values. (Manual mode can also be switched on
    inside the viewfinder: verified 2026-12-07. An earlier "ignored press" was
    the idle-wake press handled below.)
    """
    from .shooting import exposure_applied
    usb = getattr(cam, "transport", "") == "usb"
    shot = exposure_applied(cam, exposure, journal=journal)
    shot.start()
    try:
        if usb:
            cam.shell("rfiusb 0", timeout=4)
        if usb or shot.changed:
            time.sleep((USB_VIEW_WAKE if usb else 0) + (SETTINGS_WAKE if shot.changed else 0))
        out = _shoot_once(cam, usb, wait=shot.changed)
        time.sleep(settle)
    finally:
        try:
            shot.restore()
        finally:
            if usb:
                cam.shell("rfiusb 1", timeout=4)
    return out



DARK_ON, DARK_OFF = "rfidarkframe 1", "rfidarkframe 0"


def dark_frame(cam, exposure, journal=None, settle=2.0) -> str:
    """Shoot a live dark frame: a normal capture with the shutter kept closed.

    `rfidarkframe 1` sets a RAM-only flag that makes every following capture
    power the lens driver off (fw 1.0a208, verified 2026-12-07; see
    extralytro.darkframe). It is cleared here whatever happens, and Studio
    clears it again on every connect in case a session dies mid-shot.
    `exposure` should be the photo's exact shutter/ISO (manual)."""
    try:
        cam.shell(DARK_ON, timeout=5)
        return capture(cam, settle=settle, exposure=exposure, journal=journal)
    finally:
        cam.shell(DARK_OFF, timeout=5)


def clear_dark_flag(cam):
    """Make sure the next shot is a normal photo (harmless if never set)."""
    cam.shell(DARK_OFF, timeout=5)

# Console markers (fw 1.0a208). A real shot logs "[CAPTURE POOL] getting
# semaphore for [reserve capture buffer]" right after the injected press and
# ends with "[MAIN] RfiMain Capture Done in 2160ms". A press that only wakes
# an idle viewfinder logs "BOOT: Entering main view mode" and nothing else.
CAPTURE_STARTED = "[CAPTURE POOL]"
CAPTURE_DONE = "Capture Done"
WAKE_RETRY = 3.0
WIFI_CAPTURE_TIME = 5.0


def wait_for(cam, marker, timeout=12.0, poll=0.3, seen="") -> str:
    """Read the console until `marker` appears (or timeout). Returns the text."""
    out = ""
    end = time.monotonic() + timeout
    while marker not in seen + out and time.monotonic() < end:
        time.sleep(poll)
        out += cam.read_uart()
    return out


def _shoot_once(cam, usb, wait=True) -> str:
    """Press the shutter once and wait for the capture to finish."""
    if usb:
        out = _press_shutter(cam)
        if CAPTURE_STARTED not in out:
            # an idle camera spends the first press waking the viewfinder
            # ("BOOT: Entering main view mode", no capture); press once more
            time.sleep(WAKE_RETRY)
            out += _press_shutter(cam)
        if CAPTURE_STARTED not in out:
            raise RuntimeError("The camera did not take the picture (the shutter "
                               "press was ignored). Try again; if it keeps "
                               "happening, press any button on the camera to wake it.")
        # wait for the camera to finish (~2-3 s) so a settings change can't land
        # mid-capture
        return out + wait_for(cam, CAPTURE_DONE, seen=out)
    # Wi-Fi: the console markers are only verified over USB, so no re-press
    # here (it could take two pictures); give the capture time to finish.
    out = cam.shell("rficapture")
    if wait:
        out += wait_for(cam, CAPTURE_DONE, timeout=WIFI_CAPTURE_TIME, seen=out)
    return out


BETWEEN_FRAMES = 1.0     # after changing settings in the viewfinder (verified: 1 s)


def bracket(cam, base, offsets, journal=None, progress=None) -> list:
    """Shoot an exposure bracket in one viewfinder session (~4 s per frame).

    base: a shooting.Exposure. Manual: frames are shooting.shift(base, ev).
    Auto: the first offset must be 0; that frame is shot in auto (with base's EV
    and ND) and meters the rest. Its shutter and sensor gain come from the
    console log, its ND state from the lens driver, and the other frames are
    manual shifts of that. Returns one dict per frame, in shooting order:
    {"ev": achieved offset, "exposure": Exposure or None (auto), "metered": ...}.
    Settings are restored afterwards (journaled like capture()).
    """
    from . import shooting as S
    usb = getattr(cam, "transport", "") == "usb"
    frames = []
    shot = S.exposure_applied(cam, None, journal=journal)
    say = progress or (lambda *_: None)
    try:
        if usb:
            cam.shell("rfiusb 0", timeout=4)
            time.sleep(USB_VIEW_WAKE)
        if base.manual:
            plan = [S.shift(base, ev) for ev in offsets]
        else:
            if not offsets or offsets[0] != 0:
                raise ValueError("an auto bracket starts with the 0 EV frame")
            plain = base.ev == 0 and base.nd == S.ND_AUTO
            if shot.change(None if plain else base):
                time.sleep(BETWEEN_FRAMES)
            say(f"Frame 1/{len(offsets)}: auto ({base.describe()}), metering…")
            out = _shoot_once(cam, usb)
            m = S.parse_metering(out)
            if not m:
                raise RuntimeError("Couldn't read the auto exposure from the camera's "
                                   "log, so the bracket stopped after its first frame. "
                                   "Use Manual mode to bracket.")
            nd = S.nd_engaged(cam) if base.nd == S.ND_AUTO else base.nd == S.ND_IN
            metered = S.metered_base(m[0], m[1], nd)
            frames.append({"ev": 0.0, "exposure": None, "metered": metered})
            plan = [S.shift(metered, ev) for ev in offsets[1:]]
        for exp, ev in plan:
            n = len(frames) + 1
            say(f"Frame {n}/{len(offsets)}: {ev:+.2g} EV, {exp.describe()}")
            if shot.change(exp):
                time.sleep(BETWEEN_FRAMES)
            _shoot_once(cam, usb)
            frames.append({"ev": ev, "exposure": exp})
        time.sleep(1.0)
    finally:
        try:
            shot.restore()
        finally:
            if usb:
                cam.shell("rfiusb 1", timeout=4)
    return frames


def focus_positions(table, zoom, count, macro=False):
    """`count` focus steps from far (the camera's infinity focus) to the nearest
    calibrated focus at this zoom, evenly spaced (lens.LensTable). `macro`: on
    to lens.macro_focus() for subjects closer than the calibration covers."""
    from . import lens
    far = table.infinity_focus(zoom)
    near = lens.macro_focus(table, zoom) if macro else table.focus_range(zoom)[1]
    if count < 2 or near <= far:
        return [far]
    return [int(round(far + (near - far) * i / (count - 1))) for i in range(count)]


def focus_bracket(cam, table, positions, base, journal=None, progress=None,
                  macro=False) -> list:
    """Shoot one frame per focus step in one viewfinder session, with the same
    exposure for every frame: a manual `base` as given; otherwise the first frame
    is shot in auto and meters the rest (like bracket()). Focus and exposure
    settings are put back afterwards. Returns one dict per frame, in shooting
    order: {"focus": step asked for, "exposure": Exposure or None (auto),
    "metered": Exposure (first auto frame only)}."""
    from . import lens, shooting as S
    usb = getattr(cam, "transport", "") == "usb"
    say = progress or (lambda *_: None)
    zoom, focus0 = lens.state(cam)
    if zoom is None:
        raise RuntimeError("couldn't read the lens position")
    frames = []
    shot = S.exposure_applied(cam, None, journal=journal)
    try:
        if usb:
            cam.shell("rfiusb 0", timeout=4)
            time.sleep(USB_VIEW_WAKE)
        exp = base if base.manual else None
        for i, f in enumerate(positions):
            n = len(positions)
            # In the viewfinder the camera moves focus back by itself about a second
            # after a move (seen over Wi-Fi 2026-12-07, where settings round trips
            # are slow), so the exposure goes in first and the press follows the
            # focus move directly.
            if exp is not None and shot.change(exp):
                time.sleep(BETWEEN_FRAMES)
            got = lens.set_focus(cam, table, f, zoom=zoom, powered=True, macro=macro)
            if i == 0 and not base.manual:
                plain = base.ev == 0 and base.nd == S.ND_AUTO
                if shot.change(None if plain else base):
                    time.sleep(BETWEEN_FRAMES)
                say(f"Frame 1/{n}: focus {got}, auto exposure (metering)…")
                out = _shoot_once(cam, usb)
                m = S.parse_metering(out)
                if not m:
                    raise RuntimeError("Couldn't read the auto exposure from the camera's "
                                       "log, so the focus bracket stopped after its first "
                                       "frame. Use Manual mode to bracket.")
                nd = S.nd_engaged(cam) if base.nd == S.ND_AUTO else base.nd == S.ND_IN
                exp = S.metered_base(m[0], m[1], nd)
                frames.append({"focus": got, "exposure": None, "metered": exp})
                continue
            say(f"Frame {i + 1}/{n}: focus {got}, {exp.describe()}")
            _shoot_once(cam, usb)
            frames.append({"focus": got, "exposure": exp})
        time.sleep(1.0)
    finally:
        try:
            shot.restore()
        finally:
            try:
                if focus0 is not None:
                    lens.set_focus(cam, table, focus0, zoom=zoom, powered=True)
            finally:
                if usb:
                    cam.shell("rfiusb 1", timeout=4)
    return frames


def _press_shutter(cam) -> str:
    out = cam.shell("rficapture")
    return out + wait_for(cam, CAPTURE_STARTED, timeout=4.0, seen=out)


def list_dir(cam, path="I:\\DCIM") -> str:
    """List a directory on the camera (monitor `dir`). Returns raw text."""
    return cam.shell(f"dir {path}")


_IMG_RE = re.compile(r"(IMG_\d+\.\w+|\S+\.(?:RAW|raw|lfp|LFP|txt|TXT|128|json))")


def parse_dir(text: str):
    """Best-effort pull of filenames out of a `dir` listing (NEEDS-HW tuning)."""
    return _IMG_RE.findall(text)


def download_path(cam, cam_path: str, out_path: str) -> int:
    """Download a file from the camera by path. Returns bytes written."""
    data = cam.download_file(cam_path)
    _ensure_parent(out_path)
    with open(out_path, "wb") as f:
        f.write(data)
    return len(data)


def download_calibration(cam, out_path: str) -> int:
    r"""DISABLED. LOAD_CALIBRATION (0xC2/0x06) crashes the F01 on fw 1.0a208.

    The firmware tries to create a file on C:\ for this request, asserts ("File
    Create on C:\ drive is not allowed", RfiCoachFile.c:126) and reboots. The
    per-unit calibration is backed up by copying its files instead
    (camops.backup_system).
    """
    raise RuntimeError("LOAD_CALIBRATION crashes the F01 (fw 1.0a208); "
                       "camops.backup_system copies the calibration files instead")
    with cam._lock:
        cam._send(P.load_calibration())
        cam._recv()
        data = cam._read_stream()
    _ensure_parent(out_path)
    with open(out_path, "wb") as f:
        f.write(data)
    return len(data)


def download_raw_by_index(cam, index: int, out_path: str) -> int:
    """Pull a raw light field by photo index (LOAD_RAW 0xC2/0x0a). NEEDS-HW.

    The index space and whether a separate metadata read is required are not yet
    confirmed; prefer download_path() until this is verified on a unit.
    """
    with cam._lock:
        cam._send(P.load_raw(index))
        cam._recv()
        data = cam._read_stream()
    _ensure_parent(out_path)
    with open(out_path, "wb") as f:
        f.write(data)
    return len(data)


def capture_and_pull(cam, out_dir="captures", basename=None):
    """Full capture: shoot, find the new file on I:\\DCIM, download it.

    Returns the local path of the downloaded raw, or None if the new file could
    not be identified automatically (in which case list_dir()/download_path()
    let you grab it by hand).
    """
    before = set(parse_dir(list_dir(cam)))
    capture(cam)
    after = parse_dir(list_dir(cam))
    new = [f for f in after if f not in before]
    if not new:
        return None
    name = new[0]
    out = os.path.join(out_dir, basename or name)
    cam_path = "I:\\DCIM\\" + name
    download_path(cam, cam_path, out)
    return out


def _ensure_parent(path):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
