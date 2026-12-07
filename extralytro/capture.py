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
    (`journal`: see shooting.exposure_applied). Over USB the settings must be in
    place BEFORE `rfiusb 0`: turning manual mode on while the viewfinder is up
    made the camera ignore the shutter press (seen twice on hardware). The
    camera saves settings to flash on UI mode changes, so the restore happens
    before `rfiusb 1` and the last save holds the original values.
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
            # wait for the camera to finish (~2-3 s) so a settings restore can't
            # land mid-capture
            out += wait_for(cam, CAPTURE_DONE, seen=out)
        else:
            # Wi-Fi: the console markers above are only verified over USB, so no
            # re-press here (it could take two pictures); just give the capture
            # time to finish before any restore.
            out = cam.shell("rficapture")
            if shot.changed:
                time.sleep(WIFI_CAPTURE_TIME)
        time.sleep(settle)
    finally:
        try:
            shot.restore()
        finally:
            if usb:
                cam.shell("rfiusb 1", timeout=4)
    return out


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
