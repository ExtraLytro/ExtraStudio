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


def capture(cam, settle=2.0) -> str:
    """Trigger a light-field capture (rficapture) and return the monitor output.

    Autofocus is irrelevant for a light field — you refocus later — so this just
    fires the shutter. `settle` gives the camera time to write the file.

    rficapture only injects a shutter-button press. Over USB the camera sits on
    its "USB connected" screen (RfiUiSleepModeUsbConnected), which ignores the
    shutter, so nothing is captured. `rfiusb 0` switches the screen back to the
    main viewfinder (RfiUiViewModeEnterMain; it doesn't touch the USB stack) and
    `rfiusb 1` returns to the USB screen. Verified on hardware 2026-12-06: the
    USB link stays up and the capture completes (~2.5 s) with every file.
    """
    usb = getattr(cam, "transport", "") == "usb"
    if usb:
        cam.shell("rfiusb 0", timeout=4)
        time.sleep(USB_VIEW_WAKE)
    try:
        out = cam.shell("rficapture")
        time.sleep(settle)
    finally:
        if usb:
            cam.shell("rfiusb 1", timeout=4)
    return out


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
